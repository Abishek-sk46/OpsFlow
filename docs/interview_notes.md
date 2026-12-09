# OpsFlow — Architecture & Engineering Postmortem Notes

## 1. Core Problem Statement & Execution Architecture

**OpsFlow** is a multi-agent operational automation backend built with Django REST Framework, LangGraph, Celery, Redis, PostgreSQL, and Permit.io. It exposes a unified `POST /api/agent/query` entrypoint for two fundamentally different workloads:

- **Synchronous Runbook Operations (`200 OK`, `document_agent`):**
  - Low-latency read/write queries over user-scoped operational runbooks (`Document` model) protected by Permit.io RBAC (`read`, `create`, `update`, `delete`).
  - Routed via `route_request()` in `src/ai/supervisor/main.py` and executed directly via `spec.handler(...)` (`get_document_agent`) with `recursion_limit: 6`.
- **Asynchronous External Ticketing (`202 Accepted` + Polling, `github_agent`):**
  - High-latency / failure-prone external API mutations (creating GitHub issues via `GitHubProvider` -> `GitHubClient`).
  - `run_supervisor()` detects `spec.execution_mode == "async"` **before** invoking LangGraph, marks `Request` and `Response` as `"queued"`, and dispatches `execute_github_issue_task.delay(...)` inside `transaction.on_commit(...)`.
  - Clients poll `GET /api/agent/requests/<request_id>` (`AgentRequestStatusAPIView`), which fetches `Request` + `Response` in `<= 2` SQL queries (`select_related("response")`) scoped by `user_id=str(request.user.id)`.

---

## 2. Production Bugs Caught & Fixed (Phases 1–4)

### 2.1 Double-Execution of `github_agent` & Duplicate LLM Call on Sync Requests
- **Problem:** Originally, `run_supervisor` ran `create_supervisor(...).invoke(...)` synchronously for *all* requests (including `github_agent`), and then checked `if selected_agent == "github_agent":` to enqueue `execute_github_issue_task.delay(...)`—creating the GitHub issue twice. Sync requests also paid for two LLM calls (`route_request` + `create_supervisor`).
- **Root Cause:** Routing happened *after* LangGraph execution instead of *before* it.
- **Fix:** Added `AgentRegistry` (`src/ai/core/registry.py`) and pre-execution `route_request()` (`src/ai/supervisor/main.py`). Async specs short-circuit to Celery without touching LangGraph; sync specs invoke `spec.handler(...)` directly.
- **Lesson:** Separate *intent classification/routing* from *execution*; never let an async side-effecting agent sit inside a synchronous supervisor graph.

### 2.2 `Event loop is closed` Crash & Swallowed Errors in `GitHubClient`
- **Problem:** `GitHubClient` (`src/ai/tools/clients/github_client.py`) held a class-level `httpx.AsyncClient` and called `asyncio.new_event_loop()` / `loop.run_until_complete(...)` per call, risking `RuntimeError: Event loop is closed` across Celery tasks. It also caught `TimeoutException`/`RequestError` and returned `408`/`503` dicts, preventing Celery from retrying.
- **Root Cause:** Mixing a module/class-level `httpx.AsyncClient` (bound to one event loop) with ad-hoc sync-over-async wrappers inside synchronous Celery workers.
- **Fix:** Replaced with a synchronous `with httpx.Client(timeout=self.timeout) as client:` context manager, introduced `TransientGitHubError` for `429`/`5xx`, and let `TimeoutException`, `RequestError`, and `TransientGitHubError` propagate through `github_tool.py` and `github_agent.py` to Celery `autoretry_for`.
- **Lesson:** In sync Celery workers, use sync HTTP clients (`httpx.Client`) and reserve exceptions for transient failures so retry middleware can act on them.

### 2.3 Celery `transaction.on_commit()` Race & `OneToOneField` `Response` Crash
- **Problem:** Enqueuing a Celery task inside an open DB transaction allows fast workers to pick up the task before `Request` is committed (`Request.DoesNotExist`). Separately, `Response.objects.create(...)` on retries or missing `Response` rows during polling raised `IntegrityError` / `RelatedObjectDoesNotExist`.
- **Root Cause:** Broker dispatch wasn't synchronized with PostgreSQL commit boundaries, and `OneToOneField` reverse access wasn't guarded.
- **Fix:** Wrapped DB state updates (`status="queued"`) and `transaction.on_commit(lambda: execute_github_issue_task.delay(payload))` in `transaction.atomic()`, used `Response.objects.update_or_create(...)`, and handled `ObjectDoesNotExist` in `AgentRequestStatusAPIView`.
- **Lesson:** Always dispatch background jobs via `transaction.on_commit()`, and never assume a `OneToOneField` reverse relation exists on an in-flight async record.

### 2.4 Celery `acks_late=True` Redelivery Duplicate Tickets
- **Problem:** With `acks_late=True`, if a worker crashes *after* creating a GitHub issue and saving `Request.status = "completed"` (or before acking), Celery redelivers the task and runs `run_github_agent()` again.
- **Root Cause:** Task execution was not idempotent against an already-completed `Request`.
- **Fix:** Added a redelivery guard at the top of `execute_github_issue_task` (`src/ai/tasks.py`): if `request_obj.status == "completed"`, log `task_skipped_already_completed` and return early without calling `run_github_agent`. Also added explicit `SoftTimeLimitExceeded` handling (`error_code="TIMEOUT"`).
- **Lesson:** `acks_late=True` provides at-least-once delivery; every late-acked task needs an application-level completion guard.

### 2.5 `ToolExecution.started_at` Overwritten by `auto_now_add=True`
- **Problem:** `execute_github_issue_task` passed `started_at=started_at` to `ToolExecution.objects.create(...)`, but Django's `auto_now_add=True` silently overwrote it with `timezone.now()` at insert time (after the tool had already finished).
- **Root Cause:** Django's `auto_now_add=True` ignores explicit values passed on creation.
- **Fix:** Changed `ToolExecution.started_at` in `src/ai/models.py` to `default=timezone.now` (migration `0004_alter_toolexecution_started_at.py`).
- **Lesson:** Use `default=timezone.now` whenever code needs to record a pre-computed timestamp.

### 2.6 Idempotency TOCTOU Race, Cross-User Collision & HTTP 500 on `>128`-Char Keys
- **Problem:** Check-then-create idempotency has a TOCTOU race under concurrent requests. Global keys collide across users, and `Idempotency-Key` values `> 128` chars caused PostgreSQL `DataError` (HTTP 500).
- **Root Cause:** Relying on `SELECT` before `INSERT`, missing user scoping, and unvalidated header length.
- **Fix:** Added a partial `UniqueConstraint(fields=["user_id", "idempotency_key"], condition=Q(idempotency_key__isnull=False))` in `src/ai/models.py`, caught `IntegrityError` inside `transaction.atomic()` in `AgentQueryAPIView` to replay with `X-Idempotent-Replay: true`, and validated `len(idempotency_key) <= 128` before DB writes.
- **Lesson:** Enforce idempotency at the database constraint layer, scope keys by tenant/user, and validate header bounds at the API edge.

### 2.7 Auth Spoofing, Polling IDOR, Missing `ChatOpenAI` Timeout & Fail-Open Permit.io Risk
- **Problem:** `AgentQuerySerializer` accepted `user_id` from the request body, `AgentRequestStatusAPIView` didn't filter by user (IDOR), `ChatOpenAI` had no `timeout`/`max_retries`, `permit_client` crashed imports if `PERMIT_API_KEY` was unset, and `permit.check` exceptions were unhandled.
- **Root Cause:** Trusting client-supplied identity, eager client initialization, and missing network timeouts/error boundaries.
- **Fix:** Enabled DRF `TokenAuthentication` + `IsAuthenticated`, derived `user_id` strictly from `request.user.id`, scoped `AgentRequestStatusAPIView` by `user_id=str(request.user.id)`, set `ChatOpenAI(timeout=30, max_retries=2)`, made `get_permit_client()` lazy, and wrapped `permit.check` in a fail-closed `_check_runbook_permission` helper.
- **Lesson:** Never trust client-supplied `user_id`, bound every external SDK call with timeouts, and make authorization checks fail closed.

---

## 3. Key Architecture Tradeoffs

| Decision | Chosen Approach | Alternative | Rationale & Tradeoff |
| --- | --- | --- | --- |
| **Execution Model** | Hybrid: Sync `200 OK` for Runbooks, Async `202 Accepted` for GitHub | All-sync or all-async | Keeps fast DB/RBAC queries sub-second without polling overhead while isolating slow/flaky GitHub API calls in Celery. |
| **Async Updates** | HTTP Polling (`GET /api/agent/requests/<id>`) | WebSockets / SSE | Simple, stateless, cache/load-balancer friendly, and `<= 2` SQL queries via `select_related("response")`. Trades push latency for operational simplicity. |
| **Idempotency** | PostgreSQL partial `UniqueConstraint` + `IntegrityError` replay | Redis `SETNX` locks only | Durable across Redis restarts and tied atomically to the `Request` row. Slightly higher DB write cost on collision, zero split-brain risk. |
| **Worker HTTP I/O** | Sync `httpx.Client` inside Celery | `httpx.AsyncClient` + `asyncio.run` | Celery prefork workers are synchronous; sync `httpx.Client` avoids event-loop lifecycle bugs at the cost of one connection per task. |
| **Extensibility** | `AgentRegistry` + `TicketProvider` ABC | Hardcoded `if/elif` chains + raw `GitHubClient` | Decouples routing metadata from execution and allows swapping/adding ticket providers (e.g., Jira, Linear) without changing tool contracts. |
| **Authorization** | Permit.io RBAC (`read`, `create`, `update`, `delete`) fail-closed | Django-only `owner_id` checks | Centralizes policy evaluation and auditability; adds an external PDP hop, mitigated by fail-closed error handling. |
| **Web Framework** | Django + DRF + Celery | FastAPI + ARQ | Built-in ORM, migrations, admin, `TokenAuthentication`, `ScopedRateThrottle`, and `transaction.on_commit` accelerated delivery. |

---

## 4. Technical Retry Duplicates vs. Semantic / Human Duplicates

OpsFlow distinguishes between two separate classes of duplicate ticket creation:

1. **Technical Retry Duplicates (Solved in Phases 1–3):**
   - Caused by client network retries, concurrent double-clicks, or Celery `acks_late=True` worker redeliveries.
   - Solved via user-scoped `Idempotency-Key` (`UniqueConstraint` + `X-Idempotent-Replay: true`) at the API layer and the `request_obj.status == "completed"` redelivery guard in `execute_github_issue_task`.
2. **Semantic / Human Duplicates (Planned for `v3.1.0`):**
   - Caused by two different requests (or different users/keys) describing the *same* incident in different words (e.g., *"checkout latency spike"* vs. *"slow checkout API"*).
   - **Planned `v3.1.0` Solution:** Add a **pre-flight search-before-create** step in `TicketProvider` / `github_agent` (querying open GitHub issues by keywords/embedding similarity and commenting on or linking an existing issue instead of opening a new one).
