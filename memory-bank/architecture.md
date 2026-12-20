# Architecture — OpsFlow (`v3.0.0`)

## 1. High-Level Request Flow

```text
Client (Token Auth + optional Idempotency-Key)
  │
  ├── POST /api/agent/query ──▶ AgentQueryAPIView
  │     ├─ ScopedRateThrottle (RedisCache DB 2, default 20/min)
  │     ├─ Validate message (<=4000) & agent (AgentRegistry)
  │     ├─ Atomic Request.objects.create() (UniqueConstraint replay -> 200/202 + X-Idempotent-Replay)
  │     └─ route_request() [Pre-Execution Router]
  │          ├─ Sync (document_agent): spec.handler() (LangGraph ReAct, recursion_limit=6)
  │          │     └─ Permit.io fail-closed RBAC + Document ORM ──▶ 200 OK
  │          └─ Async (github_agent): transaction.atomic() + transaction.on_commit()
  │                └─ execute_github_issue_task.delay() ──▶ 202 Accepted
  │
  ├── GET /api/agent/requests/<request_id> ──▶ AgentRequestStatusAPIView
  │     └─ Request.objects.select_related("response").get(request_id=..., user_id=str(request.user.id))
  │
  └── GET /health/ ──▶ HealthCheckAPIView (PostgreSQL SELECT 1 + Redis PING -> 200 / 503)
```

## 2. Key Components
- **Pre-Execution Router (`src/ai/supervisor/main.py` & `src/ai/core/registry.py`):**
  - `AgentRegistry` holds `AgentSpec(name, description, execution_mode, handler)` for `document_agent` (`sync`) and `github_agent` (`async`).
  - `route_request()` checks explicit `request.agent` first, then `"github" + "issue"` keywords, falling back to `ChatOpenAI` (`gpt-4o-mini`, `timeout=30`, `max_retries=2`).
  - Sync agents run directly via `spec.handler()` without a second supervisor LLM hop; async agents never run synchronously.
- **Pluggable Ticketing (`src/ai/tools/providers/`):**
  - `TicketProvider` ABC (`base.py`) implemented by `GitHubProvider` (`github_provider.py`), wrapping synchronous `GitHubClient` (`httpx.Client(timeout=5.0)`).
- **Async Worker (`src/ai/tasks.py`):**
  - `execute_github_issue_task` runs with `acks_late=True`, `max_retries=3`, `retry_backoff=True`, `retry_jitter=True`, `soft_time_limit=50`, `time_limit=60`, `SoftTimeLimitExceeded` handling (`TIMEOUT`), and a `status == "completed"` redelivery guard.
