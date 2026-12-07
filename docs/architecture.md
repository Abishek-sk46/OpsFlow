# Architecture

> **Authoritative reference:** On the GitHub async execution model, `project_master_doc.md` supersedes this document. The async path runs `github_agent` synchronously during `invoke` and again in Celery — see §4 below.

## 1. System context

neurocore is a single-service Django backend with one external-facing API. It orchestrates LLM agents that reach out to external systems (OpenAI, GitHub, TMDB, Permit.io) and persists everything to PostgreSQL. It *attempts* to offload GitHub work to a Celery worker over Redis, but that offload is currently ineffective (the agent runs synchronously first — see §4).

```text
                         ┌─────────────────────────────────────────────┐
                         │              neurocore (Django)              │
   HTTP client ─────────▶│  POST /api/agent/query                       │
                         │     │                                        │
                         │     ▼                                        │
                         │  DRF View ──▶ Supervisor (LangGraph) ──▶ Agent│
                         │     │              │                    │     │
                         │     │              │ github → Celery     │     │
                         │     ▼              ▼ task (.delay)        ▼     │
                         │  PostgreSQL    Redis broker         Tools ─────┼──▶ OpenAI
                         │  (audit)            │                          │──▶ GitHub API
                         └─────────────────────┼──────────────────────────┘──▶ TMDB API
                                               ▼                          └──▶ Permit.io PDP
                                        Celery worker
                                        (runs github_agent)
```

## 2. Layered design

The application is organized into clear layers, each with its own responsibility and its own slice of the structured trace/log.

| Layer | Code | Responsibility |
|-------|------|----------------|
| **API** | `ai/api/` | HTTP boundary: validate input, persist `Request`, call supervisor, shape the response envelope + status codes. |
| **Supervisor** | `ai/supervisor/main.py` | Build & invoke the LangGraph supervisor; extract result + selected agent; persist `Response`; async-dispatch GitHub. |
| **Agents** | `ai/agents/` | LangGraph ReAct agents (`document_agent`, `movie_agent`, `github_agent`) and sync wrappers returning `AgentResultContract`. |
| **Tools** | `ai/tools/` | LangChain `@tool` functions; per-call logging/tracing; `ToolResultContract` outputs; external client (`clients/github_client.py`). |
| **Core** | `ai/core/` | Cross-cutting primitives: contracts, error codes/exceptions/mapper, LLM factory, logger, tracing. |
| **Data** | `ai/models.py`, `documents/models.py` | ORM models for audit (`Request`/`Response`/`ToolExecution`) and domain (`Document`). |
| **Integrations** | `tmdb/`, `mypermit/`, `ai/tools/clients/` | Thin clients for TMDB, Permit.io, GitHub. |
| **Async** | `ai/tasks.py`, `neurocore/celery.py` | Celery app + GitHub task. |

The data flow is strictly top-down: **API → Supervisor → Agent → Tool → External system**, with results bubbling back as dataclass **contracts**.

## 3. Component responsibilities

### 3.1 API layer (`ai/api/views.py`)
`AgentQueryAPIView.post` is the single endpoint handler:
1. Generates `request_id` (`generate_request_id()` → UUID4) and a `TraceContext`.
2. Validates the body with `AgentQuerySerializer`; invalid → `400` `VALIDATION_ERROR`.
3. Persists a `Request` row (`status="pending"`).
4. Builds a `RequestContract` and calls `run_supervisor(...)`.
5. Maps the returned `SupervisorResultContract.status` to an HTTP status (`accepted→202`, `failure→400`, else `200`) and merges the trace into `meta`.

### 3.2 Supervisor layer (`ai/supervisor/main.py`)
- `get_supervisor()` calls `langgraph_supervisor.create_supervisor([...agents], model, prompt).compile(checkpointer)`.
- `run_supervisor()`:
  - Looks up the `Request` row by `request_id`.
  - Invokes the compiled graph with `{"messages": [("user", message)]}` and a `configurable` carrying `user_id`/`request_id`.
  - `_extract_final_message` / `_extract_selected_agent` parse the returned message list.
  - **GitHub branch**: dispatches `execute_github_issue_task.delay(...)`, writes a `pending` `Response`, returns `accepted`.
  - **Sync branch**: marks `Request`/`Response` `success`, returns `success`.
  - **Exception branch**: maps to `ErrorContract`, marks `failure`, returns `failure`.

### 3.3 Agent layer (`ai/agents/`)
Each factory returns a `langgraph.prebuilt.create_react_agent` bound to:
- the LLM from `get_llm()`,
- a domain tool list,
- a system prompt,
- a unique `name` (`document_agent` / `movie_agent` / `github_agent`).

`movie_agent` and `github_agent` also expose `run_*` wrappers that invoke the agent and wrap the output in `AgentResultContract`. The GitHub wrapper (`run_github_agent`) is what the Celery task executes.

### 3.4 Tool layer (`ai/tools/`)
Tools are LangChain `@tool` functions receiving a `RunnableConfig`, from which they read `configurable` (`user_id`, `request_id`, `trace`). Each tool logs `tool_started` / `tool_succeeded` / `tool_failed` and returns a `ToolResultContract` (movies/GitHub) or dict/list (documents). The GitHub tool additionally writes `ToolExecution` rows and maps HTTP status codes to error codes.

### 3.5 Core layer (`ai/core/`)
- **contracts.py** — `RequestContract`, `ToolResultContract`, `AgentResultContract`, `SupervisorResultContract`, `ErrorContract` (all `@dataclass`).
- **error_codes.py** — the stable code vocabulary (`VALIDATION_ERROR`, `ROUTING_ERROR`, `TOOL_ERROR`, `NOT_FOUND`, `PERMISSION_DENIED`, `INTERNAL_ERROR`, …).
- **exceptions.py** — `AppError` base + `ValidationAppError`/`RoutingAppError`/`ToolAppError`/`AgentAppError`/`InternalAppError`.
- **error_utils.py** — `map_exception_to_error_contract` (AppError → its code; otherwise `INTERNAL_ERROR`).
- **llm.py** — `get_llm(model="gpt-4o-mini")` → `ChatOpenAI(temperature=0, api_key=settings.OPENAI_API_KEY)`.
- **logger.py** — `log_event(event, layer, request_id, **kwargs)` to the `ai` logger.
- **tracing.py** — `TraceContext`/`TraceStep` + `generate_request_id`.

## 4. Asynchronous architecture

> **⚠️ Correction (verified against `ai/supervisor/main.py`).** This path does **not** move GitHub work off the request thread. `supervisor.invoke(...)` (`main.py:105`) executes `github_agent` — including the `create_github_issue` tool — **synchronously** before `run_supervisor` reaches the dispatch at `:120`. The web worker is therefore already blocked for the full LLM + GitHub call when the `202` is returned (**no latency benefit**), and the Celery task then runs the agent **again** (duplicate issue + ~2× cost). The diagram below depicts only the redundant *second* execution. See `project_master_doc.md` §2 (authoritative) and `final_review.md` §1.

```text
run_supervisor: supervisor.invoke(...) ALREADY ran github_agent synchronously (main.py:105)
        │   then, redundantly, the same work is queued again:
        ▼
run_supervisor detects selected_agent == "github_agent"  (main.py:119)
        │
        ├─ execute_github_issue_task.delay({message, user_id, request_id, trace})
        │        │ (enqueued on Redis db 0)
        │        ▼
        │   Celery worker picks up task
        │        │
        │        ├─ SimpleNamespace(**request_data)
        │        ├─ run_github_agent(request_obj)  ──▶ github_agent ──▶ create_github_issue tool ──▶ GitHub API
        │        └─ serialize_result(...) → JSON-safe dict (stored in Redis db 1)
        │
        └─ API returns 202 { result: { task_id, message } }
```

- **Broker**: `redis://localhost:6379/0` · **Result backend**: `redis://localhost:6379/1`.
- **App bootstrap**: `neurocore/celery.py` → `Celery("neurocore")`, `config_from_object("django.conf:settings", namespace="CELERY")`, `autodiscover_tasks()`.
- **Task**: `execute_github_issue_task` (`@shared_task(bind=True)`) logs `task_started`/`task_completed`/`task_failed`.
- There is **no Celery beat / periodic schedule**; the only task is event-triggered.

## 5. Cross-cutting concerns

| Concern | Mechanism |
|---------|-----------|
| **Tracing** | `TraceContext.add_step(layer, event, **details)` accumulated through the request; serialized into `meta.steps`. |
| **Logging** | `log_event` emits a dict per event with `event`, `layer`, `request_id`, plus context to the `ai` logger. |
| **Error handling** | Try/except in supervisor + tools → `map_exception_to_error_contract` → `ErrorContract` → persisted + returned. |
| **Authorization** | Permit.io `check(user, action, "document")` (`async_to_sync`) inside every document tool. |
| **Identity** | `user_id` flows API → `RequestContract` → supervisor `configurable` → tools; used for ownership and authz. |
| **Persistence/audit** | `Request` (always), `Response` (per outcome), `ToolExecution` (GitHub tool only). |

## 6. Runtime topology

```text
┌────────────┐   HTTP    ┌─────────────────┐   ORM    ┌──────────────┐
│ HTTP client│──────────▶│ Django (WSGI)   │─────────▶│ PostgreSQL   │
└────────────┘           │ DRF + Supervisor│          │ :5433        │
                         └───────┬─────────┘          └──────────────┘
                                 │ .delay()
                                 ▼
                         ┌─────────────────┐  pop    ┌──────────────┐
                         │ Redis :6379     │◀───────▶│ Celery worker│
                         │ db0 broker      │          │ run_github_  │
                         │ db1 results     │          │ agent()      │
                         └─────────────────┘          └──────┬───────┘
                                                             │ httpx
                                                             ▼
                                                       GitHub API
```

External calls from the request path: OpenAI (LLM, every agent), TMDB (movie tools), Permit.io PDP (document tools). GitHub is reached only from the worker.

## 7. Design notes & risks (architecturally significant)

These shape how the system behaves and should be understood before changing it (full list in `docs/repository_truth.md`):

1. **GitHub may execute twice.** The supervisor graph is invoked (and may already run `github_agent`) *before* `run_supervisor` dispatches the Celery task that runs `run_github_agent` again. The async path is layered on top of the synchronous routing rather than replacing it.
2. **Supervisor prompt omits `github_agent`.** Routing relies on `_extract_selected_agent` recognizing the name, but the routing prompt only describes documents and movies.
3. **Tool outputs are dataclasses.** Movie/GitHub tools return `ToolResultContract` objects to a ReAct agent that expects serializable output.
4. **Import-time side effects.** `mypermit.client` instantiates the Permit client at import (raises without `PERMIT_API_KEY`); `GitHubClient` creates a shared `httpx.AsyncClient` at class-definition time with fragile event-loop handling under Celery.
5. **Audit asymmetry.** Only the GitHub tool writes `ToolExecution`; document/movie tool calls aren't recorded.
6. **Config is partly hardcoded.** DB credentials, Redis URLs, and the LLM model are in-code rather than env-driven; `DEBUG`/`SECRET_KEY` defaults are dev-only.

## 8. Extension points

- **New agent**: add a factory under `ai/agents/`, register it in `get_supervisor`, extend the routing prompt and the `_extract_selected_agent` name set.
- **New tool**: add an `@tool` in `ai/tools/`, append to the agent's tool list, follow the log/trace/contract pattern.
- **New async job**: add a `@shared_task` in `ai/tasks.py`; it is auto-discovered by the Celery app.
- **New error class**: add a code in `error_codes.py` and (optionally) a subclass in `exceptions.py`; the mapper handles the rest.
