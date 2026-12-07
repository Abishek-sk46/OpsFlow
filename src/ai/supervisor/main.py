from django.db import transaction
from langgraph_supervisor import create_supervisor

from ai.agents import get_document_agent, get_movie_discovery_agent
from ai.core.contracts import SupervisorResultContract
from ai.core.error_utils import map_exception_to_error_contract
from ai.core.exceptions import RoutingAppError
from ai.core.llm import get_llm
from ai.core.logger import log_event
from ai.core.registry import AgentRegistry, agent_registry
from ai.models import Request, Response
from ai.tasks import execute_github_issue_task


def get_supervisor(model=None, checkpointer=None):
    llm_model = model or get_llm()

    return create_supervisor(
        agents=[
            get_document_agent(),
            get_movie_discovery_agent(),
        ],
        model=llm_model,
        prompt=(
            "You manage a document management assistant (`document_agent`) "
            "and a movie discovery assistant (`movie_agent`).\n\n"

            "Routing rules:\n"
            "- If the request is about documents, send it to `document_agent`.\n"
            "- If the request is about movies, send it to `movie_agent`.\n\n"

            "Response rules:\n"
            "- Never just acknowledge.\n"
            "- After receiving a tool or agent's result, summarize it in plain language for the user.\n"
            "- If the tool returns a list (e.g., document titles), format it as a readable numbered list.\n"
            "- If nothing is found, politely tell the user there are no results."
        ),
    ).compile(checkpointer=checkpointer)


def route_request(request, registry: AgentRegistry = agent_registry, model=None) -> str:
    # Fast path 1: explicit agent override if registered
    requested_agent = getattr(request, "agent", None)
    if requested_agent and registry.get(requested_agent) is not None:
        return requested_agent

    # Fast path 2: clear GitHub issue intent
    message_lower = (request.message or "").lower()
    if "github" in message_lower and "issue" in message_lower:
        if registry.get("github_agent") is not None:
            return "github_agent"

    # Fallback: lightweight LLM classification using registry descriptions
    llm_model = model or get_llm()
    descriptions = registry.get_routing_descriptions()
    routing_prompt = (
        "Select the single best agent name for the user request from the list below.\n"
        "Respond with ONLY the exact agent name and nothing else.\n\n"
        f"Available agents:\n{descriptions}\n\n"
        f"User request: {request.message}"
    )

    llm_response = llm_model.invoke(routing_prompt)
    raw_choice = (
        llm_response.content
        if hasattr(llm_response, "content")
        else str(llm_response)
    ).strip().strip("`\"'")

    if registry.get(raw_choice) is not None:
        return raw_choice

    for spec in registry.list_agents():
        if spec.name in raw_choice:
            return spec.name

    raise RoutingAppError(
        message="Unable to route request to a registered agent",
        details={"llm_choice": raw_choice},
    )


def _extract_final_message(response):
    if not isinstance(response, dict):
        return str(response)

    messages = response.get("messages", [])
    if not messages:
        return ""

    last_message = messages[-1]

    if hasattr(last_message, "content"):
        return last_message.content

    if isinstance(last_message, dict):
        return last_message.get("content", "")

    return str(last_message)


def _extract_selected_agent(response):
    if not isinstance(response, dict):
        return None

    if response.get("selected_agent"):
        return response["selected_agent"]

    messages = response.get("messages", [])
    for message in reversed(messages):
        name = getattr(message, "name", None)
        if name in {"document_agent", "movie_agent", "github_agent"}:
            return name

        if isinstance(message, dict) and message.get("name") in {"document_agent", "movie_agent", "github_agent"}:
            return message["name"]

    return None


def run_supervisor(
    request,
    model=None,
    checkpointer=None,
    request_id=None,
    trace=None,
    registry: AgentRegistry = agent_registry,
):
    request_obj = None
    if request_id:
        try:
            request_obj = Request.objects.get(request_id=request_id)
        except Request.DoesNotExist:
            request_obj = None

    try:
        log_event(
            event="supervisor_started",
            layer="supervisor",
            request_id=request_id or "unknown",
            message=request.message,
            user_id=request.user_id,
        )
        if trace:
            trace.add_step(
                layer="supervisor",
                event="supervisor_started",
                message=request.message,
                user_id=request.user_id,
            )

        selected_agent = route_request(request, registry=registry, model=model)
        spec = registry.get(selected_agent)
        if spec is None:
            raise RoutingAppError(
                message=f"Selected agent '{selected_agent}' is not registered",
                details={"selected_agent": selected_agent},
            )

        log_event(
            event="agent_selected",
            layer="supervisor",
            request_id=request_id or "unknown",
            selected_agent=spec.name,
            execution_mode=spec.execution_mode,
        )
        if trace:
            trace.add_step(
                layer="supervisor",
                event="agent_selected",
                selected_agent=spec.name,
                execution_mode=spec.execution_mode,
            )

        if spec.execution_mode == "async":
            payload = {
                "request_id": request_id,
                "message": request.message,
                "user_id": request.user_id,
                "agent": spec.name,
            }

            with transaction.atomic():
                if request_obj:
                    request_obj.status = "queued"
                    request_obj.save()

                    Response.objects.update_or_create(
                        request=request_obj,
                        defaults={
                            "status": "queued",
                            "output_data": {"message": "Request queued"},
                            "metadata": {"async": True},
                        },
                    )

                transaction.on_commit(
                    lambda: execute_github_issue_task.delay(payload)
                )

            log_event(
                event="task_queued",
                layer="celery",
                request_id=request_id or "unknown",
                agent=spec.name,
            )
            if trace:
                trace.add_step(
                    layer="celery",
                    event="task_queued",
                    agent=spec.name,
                )

            return SupervisorResultContract(
                status="accepted",
                selected_agent=spec.name,
                result={
                    "request_id": request_id,
                    "status": "queued",
                    "message": "Request queued for asynchronous processing",
                },
                error=None,
                meta={"async": True},
            )

        supervisor = get_supervisor(model=model, checkpointer=checkpointer)

        response = supervisor.invoke(
            {"messages": [("user", request.message)]},
            config={
                "recursion_limit": 6,
                "configurable": {
                    "user_id": request.user_id,
                    "request_id": request_id,
                },
            },
        )

        final_message = _extract_final_message(response)
        resolved_agent = _extract_selected_agent(response) or spec.name

        log_event(
            event="supervisor_succeeded",
            layer="supervisor",
            request_id=request_id or "unknown",
            selected_agent=resolved_agent,
        )
        if trace:
            trace.add_step(
                layer="supervisor",
                event="supervisor_succeeded",
                selected_agent=resolved_agent,
            )

        if request_obj:
            request_obj.status = "completed"
            request_obj.save()

            Response.objects.update_or_create(
                request=request_obj,
                defaults={
                    "output_data": {
                        "message": final_message,
                        "agent": resolved_agent,
                    },
                    "status": "completed",
                    "error_code": None,
                    "error_message": None,
                    "metadata": {},
                },
            )

        return SupervisorResultContract(
            status="success",
            selected_agent=resolved_agent,
            result={
                "message": final_message,
            },
            error=None,
            meta={},
        )

    except Exception as exc:
        error_contract = map_exception_to_error_contract(exc)

        log_event(
            event="supervisor_failed",
            layer="supervisor",
            request_id=request_id or "unknown",
            error_code=error_contract.code,
            error_message=error_contract.message,
        )
        if trace:
            trace.add_step(
                layer="supervisor",
                event="supervisor_failed",
                error_code=error_contract.code,
                error_message=error_contract.message,
            )

        if request_obj:
            request_obj.status = "failed"
            request_obj.save()

            Response.objects.update_or_create(
                request=request_obj,
                defaults={
                    "output_data": None,
                    "status": "failed",
                    "error_code": error_contract.code,
                    "error_message": error_contract.message,
                    "metadata": {},
                },
            )

        return SupervisorResultContract(
            status="failure",
            selected_agent=None,
            result=None,
            error=error_contract,
            meta={},
        )
