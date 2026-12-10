# Features

This document catalogs the capabilities the system actually implements, grouped by area, with the code that backs each one.

> **Authoritative reference:** On GitHub async behavior, `project_master_doc.md` supersedes this document (see the §5/§6 corrections below).

## 1. Natural-language agent query

**What:** A client sends one free-text `message`; the system routes and answers it.
**How:** `POST /api/agent/query` → `AgentQueryAPIView` → `run_supervisor` → LangGraph supervisor picks an agent.
**Backing code:** `ai/api/views.py`, `ai/supervisor/main.py`.

- No client-side intent classification — the supervisor LLM (`gpt-4o-mini`) chooses the agent from a prompt policy.
- Returns a uniform envelope (`status`/`selected_agent`/`result`/`error`/`meta`).

## 2. LLM supervisor routing

**What:** A supervisor agent routes to `document_agent`, `movie_agent`, or `github_agent`.
**How:** `langgraph_supervisor.create_supervisor([...], model, prompt).compile()`; the selected agent is recovered from the returned message stream via `_extract_selected_agent`.
**Backing code:** `ai/supervisor/main.py:15` (`get_supervisor`), `:61` (`_extract_selected_agent`).

- Routing prompt currently describes documents and movies (GitHub routing relies on name detection — see Caveats).

## 3. Document management (document_agent)

**What:** CRUD + search over a user's documents, owner-scoped and authorization-gated.
**How:** ReAct agent with six LangChain tools over the `Document` model.
**Backing code:** `ai/agents/document_agent.py`, `ai/tools/documents.py`, `documents/models.py`.

| Tool | Operation |
|------|-----------|
| `search_query_documents(query, limit=5)` | Search by title/content (`icontains`), owner-scoped, active only. |
| `list_documents(limit=5)` | List recent active documents (returns count + titles). |
| `get_document(document_id)` | Fetch one document by id. |
| `create_document(title, content)` | Create a new owned document. |
| `update_document(document_id, title?, content?)` | Partial update. |
| `delete_document(document_id)` | Hard delete. |

- All tools enforce a `limit` cap of 25 and require `user_id`.
- Every tool calls Permit.io `check(user_id, action, "document")` before touching data (see Feature 8).

## 4. Movie discovery (movie_agent)

**What:** Search movies and fetch movie details from TMDB.
**How:** ReAct agent with two tools wrapping the TMDB v3 REST client.
**Backing code:** `ai/agents/movie_agent.py`, `ai/tools/movie_discovery.py`, `tmdb/client.py`.

| Tool | Operation |
|------|-----------|
| `search_movies(query, limit=5)` | TMDB `/search/movie`; returns `NOT_FOUND` when `total_results == 0`; caps `limit` at 25. |
| `movies_detail(movie_id)` | TMDB `/movie/{id}`; returns `NOT_FOUND` if empty. |

- Results returned as `ToolResultContract` with `meta` (count/query/limit or movie_id).

## 5. GitHub issue creation (github_agent) — asynchronous (currently non-functional offload)

> **⚠️ Correction (verified `ai/supervisor/main.py:105,120`).** This is **not** offloaded off the request thread. `supervisor.invoke(...)` runs `github_agent` and the `create_github_issue` tool **synchronously** first; only then does `run_supervisor` dispatch a Celery task that runs the agent **again**. Result: the worker blocks for the full call (no latency benefit) **and** the issue is created twice. Authoritative: `project_master_doc.md` §2.

**What:** Create an issue in `owner/repo` from a natural-language request.
**How:** When the supervisor selects `github_agent`, the agent has *already executed synchronously* inside `supervisor.invoke(...)`; `run_supervisor` then dispatches `execute_github_issue_task.delay(...)` and returns `202` with a `task_id`; the Celery worker redundantly runs `run_github_agent` → `create_github_issue` tool → GitHub API a second time.
**Backing code:** `ai/agents/github_agent.py`, `ai/tools/github_tool.py`, `ai/tools/clients/github_client.py`, `ai/tasks.py`.

- The agent extracts `repo`, `title`, `body` (instructed not to guess missing values).
- GitHub HTTP status codes are mapped to structured error codes (401/403/404/422/429/5xx).
- Missing `GITHUB_TOKEN` → `CONFIG_ERROR`.
- The client uses a shared async `httpx` client with a 5s timeout.

## 6. Asynchronous task processing

**What:** *Intended* to offload slow/external GitHub work to a background worker. **As implemented this offload is ineffective** — the agent runs synchronously during `invoke` before the task is queued (see §5 correction), so the task is a redundant second execution rather than an offload.
**How:** Celery app (`neurocore/celery.py`) with Redis broker (db 0) and result backend (db 1); `autodiscover_tasks()` picks up `ai/tasks.py`.
**Backing code:** `neurocore/celery.py`, `ai/tasks.py`.

- Single task `execute_github_issue_task` (`@shared_task(bind=True)`); logs `task_started`/`task_completed`/`task_failed`; serializes the `AgentResultContract` to a JSON-safe dict.
- No periodic/scheduled jobs.

## 7. Persistence & audit trail

**What:** Every request, outcome, and (GitHub) tool call is stored.
**How:** Django ORM models written across the request lifecycle.
**Backing code:** `ai/models.py`, `ai/supervisor/main.py`, `ai/tools/github_tool.py`.

| Model | Captures |
|-------|----------|
| `Request` | request_id, user_id, input_text, status, created_at. |
| `Response` | structured `output_data`, status, `error_code`/`error_message`, metadata. |
| `ToolExecution` | tool name, input/output, status, error, timing (GitHub tool only). |

## 8. Authorization (Permit.io)

**What:** Per-action authorization for document operations.
**How:** `permit.check(f"{user_id}", action, "document")` via `async_to_sync` inside every document tool; denial raises and surfaces as an error.
**Backing code:** `mypermit/client.py`, `ai/tools/documents.py`.

- Actions checked: `read` (search/list/get), `create`, `update`, `delete`.
- The Permit client is built from `PERMIT_API_KEY` + `PERMIT_PDP_ENDPOINT`.

## 9. Structured tracing

**What:** An ordered, layer-tagged event trail per request, returned to the client.
**How:** `TraceContext.add_step(layer, event, **details)` accumulated through api → supervisor → tool → celery; serialized into `meta.steps`.
**Backing code:** `ai/core/tracing.py`, used throughout views/supervisor/tools.

- Every response carries `meta.request_id` (UUID4) for correlation.

## 10. Structured logging

**What:** Uniform structured log events at every layer.
**How:** `log_event(event, layer, request_id, **kwargs)` emits a dict to the `ai` logger.
**Backing code:** `ai/core/logger.py`.

- Events include `request_received`, `validation_failed`, `supervisor_started/succeeded/failed`, `agent_selected`, `task_dispatched`, `tool_started/succeeded/failed`, `task_started/completed/failed`.

## 11. Structured error handling

**What:** Exceptions become stable, typed error contracts.
**How:** `AppError` hierarchy + `map_exception_to_error_contract` → `ErrorContract {code, message, details}`; non-AppErrors map to `INTERNAL_ERROR`.
**Backing code:** `ai/core/exceptions.py`, `ai/core/error_utils.py`, `ai/core/error_codes.py`.

## 12. Admin interface

**What:** Django admin for `Document`.
**How:** `admin.site.register(Document)`.
**Backing code:** `documents/admin.py`.

- `Request`/`Response`/`ToolExecution` are **not** registered in admin.

## 13. Test suite

**What:** A pytest suite protecting the orchestration surfaces.
**How:** `pytest.ini` wires `neurocore.settings`; tests live under `src/tests/`.
**Backing code:** `src/tests/{api,contracts,supervisor,reliability,integration}/`, `src/TESTING.md`.

- Covers endpoint behavior, request validation, contract stability, supervisor flow, error mapping, GitHub + orchestration integration.
- `test_concurrency.py` (repo root) is a standalone threaded load script, not part of pytest.

## Feature → code map

| Feature | Primary code |
|---------|--------------|
| NL query endpoint | `ai/api/views.py`, `ai/api/serializers.py`, `ai/api/urls.py` |
| Supervisor routing | `ai/supervisor/main.py` |
| Document agent + tools | `ai/agents/document_agent.py`, `ai/tools/documents.py` |
| Movie agent + tools | `ai/agents/movie_agent.py`, `ai/tools/movie_discovery.py`, `tmdb/client.py` |
| GitHub agent + tool | `ai/agents/github_agent.py`, `ai/tools/github_tool.py`, `ai/tools/clients/github_client.py` |
| Async tasks | `ai/tasks.py`, `neurocore/celery.py` |
| Persistence | `ai/models.py`, `documents/models.py` |
| Authorization | `mypermit/client.py` |
| Tracing / logging / errors / LLM | `ai/core/*` |

## Caveats (feature behavior to verify)

1. **GitHub may run twice.** The supervisor graph invocation may already execute `github_agent` before `run_supervisor` dispatches the Celery task that runs it again. — `ai/supervisor/main.py:105`, `:119`.
2. **No async result endpoint.** The `202` returns a `task_id` but there's no API to fetch the eventual GitHub result; the synchronous `pending` `Response` is never updated by the worker.
3. **GitHub routing prompt gap.** The supervisor prompt names only documents/movies; GitHub selection depends on name detection in the message stream.
4. **Tool audit asymmetry.** Only the GitHub tool writes `ToolExecution`; document/movie tool calls are not recorded there.
5. **Unused inputs.** `context` and `constraints` are accepted and carried into `RequestContract` but never consumed downstream.
