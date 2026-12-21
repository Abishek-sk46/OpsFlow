# Features — OpsFlow (`v3.0.0`)

This document catalogs the implemented capabilities in OpsFlow and the exact modules backing each feature.

---

## 1. Pre-Execution Hybrid Intent Routing
- **What:** Routes inbound queries to `document_agent` (`sync`) or `github_agent` (`async`) *before* invoking any LangGraph agent.
- **How:** `route_request()` in `src/ai/supervisor/main.py` checks:
  1. Explicit `agent` field in `AgentRegistry` (`0` LLM calls).
  2. Keyword fast path (`"github"` and `"issue"` in message → `"github_agent"`, `0` LLM calls).
  3. LLM classification fallback (`ChatOpenAI(model="gpt-4o-mini", temperature=0, timeout=30, max_retries=2)`) using `registry.get_routing_descriptions()`.
- **Backing code:** `src/ai/core/registry.py`, `src/ai/supervisor/main.py`, `src/ai/core/llm.py`.

---

## 2. Synchronous Runbook Operations (`200 OK`, `document_agent`)
- **What:** CRUD and search over user-owned operational runbooks (`documents.Document`).
- **How:** `run_supervisor` invokes `spec.handler()` (`get_document_agent`) directly with `recursion_limit: 6` (eliminating duplicate supervisor LLM calls), persists `Request`/`Response` as `"completed"`, and returns `200 OK`.
- **Tools (`src/ai/tools/documents.py`):** `search_query_documents`, `list_documents`, `get_document`, `create_document`, `update_document`, `delete_document` (query `limit` capped at `25`, filtered by `owner_id=user_id, active=True`).

---

## 3. Fail-Closed Permit.io RBAC
- **What:** Per-action authorization for every runbook tool (`read`, `create`, `update`, `delete` on resource `"document"`).
- **How:** `src/mypermit/client.py` lazy-initializes `Permit` via `get_permit_client()`. `_check_runbook_permission` wraps `async_to_sync(permit.check)(f"{user_id}", action, "document")` in `try/except Exception`, logging `permit_check_failed` and denying access (`return False`) if Permit.io errors or times out.
- **Backing code:** `src/mypermit/client.py`, `src/ai/tools/documents.py`.

---

## 4. Asynchronous GitHub Ticketing (`202 Accepted` + Polling)
- **What:** Offloads GitHub issue creation so web workers never block on external API I/O.
- **How:**
  - `run_supervisor` commits `Request` and `Response` (`status="queued"`) inside `transaction.atomic()` and dispatches `execute_github_issue_task.delay(...)` via `transaction.on_commit(...)`, returning `202 Accepted` with `request_id`.
  - `GitHubProvider` (`TicketProvider` ABC) wraps synchronous `GitHubClient` (`with httpx.Client(timeout=5.0) as client:`), raising `TransientGitHubError` on `429` / `>= 500` and returning structured error dicts on non-retryable `4xx`.
  - `execute_github_issue_task` (`src/ai/tasks.py`) runs with `acks_late=True`, `autoretry_for=(httpx.TimeoutException, httpx.RequestError, TransientGitHubError)`, `max_retries=3`, `retry_backoff=True`, `retry_jitter=True`, `soft_time_limit=50`, `time_limit=60`, `SoftTimeLimitExceeded` (`TIMEOUT`) handling, a `completed` redelivery guard, and single `ToolExecution` logging.
- **Polling (`GET /api/agent/requests/<request_id>`):** `AgentRequestStatusAPIView` (`src/ai/api/views.py`) queries `Request.objects.select_related("response")` in `<= 2` SQL queries scoped by `user_id=str(request.user.id)`.

---

## 5. Atomic User-Scoped Idempotency (`X-Idempotent-Replay: true`)
- **What:** Prevents duplicate execution and duplicate GitHub tickets under concurrent retries.
- **How:** `Idempotency-Key` header (max `128` chars; `> 128` returns `400`) is stored with `user_id` under partial `UniqueConstraint` `unique_user_idempotency_key` (`src/ai/models.py`). On `IntegrityError`, `AgentQueryAPIView` replays the existing `Request`/`Response` with `X-Idempotent-Replay: true` (`202` if in-flight, `200` if `completed`, `400` if `failed`) without re-running agents or Celery.

---

## 6. Auth, IDOR Protection, Rate Limiting & Error Sanitization
- **Token Auth & Identity (`src/neurocore/settings.py`, `src/ai/api/serializers.py`):** Global DRF `TokenAuthentication` + `IsAuthenticated`; `user_id` is derived strictly from `request.user.id` (`message` capped at `4000` chars; `agent` validated against `agent_registry`).
- **IDOR Guard:** `GET /api/agent/requests/<request_id>` returns `404 Not Found` if the request belongs to another user.
- **Redis-Backed Throttling (`429 Too Many Requests`):** `ScopedRateThrottle` (`agent_query`, configurable via `AGENT_QUERY_THROTTLE_RATE`, default `"20/min"`) plus `AnonRateThrottle` (`"20/min"`) and `UserRateThrottle` (`"60/min"`) backed by `RedisCache`.
- **Error Sanitization (`src/ai/core/error_utils.py`):** Logs non-`AppError` exceptions internally and returns generic `INTERNAL_ERROR` (`details={}`) without exposing raw `str(exc)`.

---

## 7. Observability, OpenAPI Docs & Health Check
- **Structured Logging & Tracing:** `log_event()` (`src/ai/core/logger.py`) emits structured dicts to the `"ai"` console logger; `TraceContext` (`src/ai/core/tracing.py`) records per-layer steps in response/DB `metadata`.
- **Public Ops Endpoints (`src/neurocore/urls.py`):** `GET /health/` (live PostgreSQL `SELECT 1` + Redis `PING` with 2s timeout → `200` / `503`), `GET /api/schema/`, and `GET /api/docs/` (`drf-spectacular`).
- **Tests & Benchmarks:** `39 / 39` passing `pytest` tests (`src/tests/`, `src/conftest.py`) and reproducible Docker Compose benchmark script (`benchmarks/run_benchmarks.py`).
