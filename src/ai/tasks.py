from types import SimpleNamespace
import httpx
from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone

from ai.agents.github_agent import run_github_agent
from ai.core.error_codes import TIMEOUT
from ai.core.error_utils import map_exception_to_error_contract
from ai.core.logger import log_event
from ai.core.tracing import TraceContext
from ai.models import Request, Response, ToolExecution
from ai.tools.clients.github_client import TransientGitHubError


def _extract_agent_output_text(output) -> str:
    if isinstance(output, dict):
        messages = output.get("messages", [])
        if messages:
            last_message = messages[-1]
            if hasattr(last_message, "content"):
                return str(last_message.content)
            if isinstance(last_message, dict):
                return str(last_message.get("content", ""))
    return str(output) if output is not None else ""


def serialize_result(result):
    """
    Convert AgentResultContract → JSON-safe dict
    """
    return {
        "status": result.status,
        "agent": result.agent,
        "output": _extract_agent_output_text(result.output),
        "error": str(result.error) if result.error else None,
        "meta": result.meta,
    }


@shared_task(
    bind=True,
    autoretry_for=(httpx.TimeoutException, httpx.RequestError, TransientGitHubError),
    max_retries=3,
    retry_backoff=True,
    retry_jitter=True,
    acks_late=True,
    time_limit=60,
    soft_time_limit=50,
)
def execute_github_issue_task(self, request_data: dict):
    request_id = request_data.get("request_id")
    trace = TraceContext(request_id=request_id or "unknown")
    request_obj = None

    try:
        request_obj = Request.objects.get(request_id=request_id)
        if request_obj.status == "completed":
            log_event(
                event="task_skipped_already_completed",
                layer="celery",
                request_id=request_id or "unknown",
            )
            return {
                "status": "success",
                "agent": request_data.get("agent", "github_agent"),
                "output": "Already completed",
                "error": None,
                "meta": {"redelivery_skipped": True},
            }

        request_obj.status = "processing"
        request_obj.save()

        log_event(
            event="task_started",
            layer="celery",
            request_id=request_id or "unknown",
            payload=request_data,
        )
        trace.add_step(layer="celery", event="task_started")

        request_obj_ns = SimpleNamespace(
            message=request_data.get("message", ""),
            user_id=request_data.get("user_id"),
            request_id=request_id,
            trace=trace,
        )

        started_at = timezone.now()
        result = run_github_agent(request_obj_ns)
        finished_at = timezone.now()

        if result.status == "success":
            output_text = _extract_agent_output_text(result.output)
            output_payload = {
                "message": output_text,
                "agent": result.agent,
            }

            ToolExecution.objects.create(
                request=request_obj,
                tool_name="github_create_issue",
                input_data=request_data,
                output_data=output_payload,
                status="success",
                error_code=None,
                error_message=None,
                started_at=started_at,
                finished_at=finished_at,
            )

            log_event(
                event="task_completed",
                layer="celery",
                request_id=request_id or "unknown",
            )
            trace.add_step(layer="celery", event="task_completed")

            request_obj.status = "completed"
            request_obj.save()

            Response.objects.update_or_create(
                request=request_obj,
                defaults={
                    "output_data": output_payload,
                    "status": "completed",
                    "error_code": None,
                    "error_message": None,
                    "metadata": trace.to_dict(),
                },
            )

            return serialize_result(result)

        error_code = result.error.code if result.error else "AGENT_EXECUTION_FAILED"
        error_message = (
            result.error.message if result.error else "GitHub agent execution failed"
        )

        ToolExecution.objects.create(
            request=request_obj,
            tool_name="github_create_issue",
            input_data=request_data,
            output_data=None,
            status="failure",
            error_code=error_code,
            error_message=error_message,
            started_at=started_at,
            finished_at=finished_at,
        )

        log_event(
            event="task_failed",
            layer="celery",
            request_id=request_id or "unknown",
            error_code=error_code,
            error_message=error_message,
        )
        trace.add_step(
            layer="celery",
            event="task_failed",
            error_code=error_code,
            error_message=error_message,
        )

        request_obj.status = "failed"
        request_obj.save()

        Response.objects.update_or_create(
            request=request_obj,
            defaults={
                "output_data": None,
                "status": "failed",
                "error_code": error_code,
                "error_message": error_message,
                "metadata": trace.to_dict(),
            },
        )

        return serialize_result(result)

    except SoftTimeLimitExceeded as e:
        log_event(
            event="task_soft_time_limit_exceeded",
            layer="celery",
            request_id=request_id or "unknown",
            error_code=TIMEOUT,
            error_message="Task exceeded soft time limit",
        )
        trace.add_step(
            layer="celery",
            event="task_soft_time_limit_exceeded",
            error_code=TIMEOUT,
        )

        if request_obj is not None:
            request_obj.status = "failed"
            request_obj.save()

            Response.objects.update_or_create(
                request=request_obj,
                defaults={
                    "output_data": None,
                    "status": "failed",
                    "error_code": TIMEOUT,
                    "error_message": "Task execution timed out",
                    "metadata": trace.to_dict(),
                },
            )

        raise e

    except (httpx.TimeoutException, httpx.RequestError, TransientGitHubError) as e:
        retries = getattr(self.request, "retries", 0)
        max_retries = getattr(self, "max_retries", 3)
        retries_exhausted = retries >= max_retries
        error_contract = map_exception_to_error_contract(e)

        log_event(
            event="task_transient_error" if not retries_exhausted else "task_failed",
            layer="celery",
            request_id=request_id or "unknown",
            retries=retries,
            max_retries=max_retries,
            error_code=error_contract.code,
            error_message=error_contract.message,
        )
        trace.add_step(
            layer="celery",
            event="task_transient_error" if not retries_exhausted else "task_failed",
            retries=retries,
            error_code=error_contract.code,
            error_message=error_contract.message,
        )

        if retries_exhausted and request_obj is not None:
            request_obj.status = "failed"
            request_obj.save()

            Response.objects.update_or_create(
                request=request_obj,
                defaults={
                    "output_data": None,
                    "status": "failed",
                    "error_code": error_contract.code,
                    "error_message": error_contract.message,
                    "metadata": trace.to_dict(),
                },
            )

        raise e

    except Exception as e:
        error_contract = map_exception_to_error_contract(e)

        log_event(
            event="task_failed",
            layer="celery",
            request_id=request_id or "unknown",
            error_code=error_contract.code,
            error_message=error_contract.message,
        )
        trace.add_step(
            layer="celery",
            event="task_failed",
            error_code=error_contract.code,
            error_message=error_contract.message,
        )

        if request_obj is not None:
            request_obj.status = "failed"
            request_obj.save()

            Response.objects.update_or_create(
                request=request_obj,
                defaults={
                    "output_data": None,
                    "status": "failed",
                    "error_code": error_contract.code,
                    "error_message": error_contract.message,
                    "metadata": trace.to_dict(),
                },
            )

        raise e
