# OpsFlow (`v3.0.0`)

**Engineering Runbook & Incident Triage Backend** built with Django REST Framework, LangGraph, Celery, Redis, PostgreSQL, and Permit.io.

OpsFlow separates **fast, RBAC-protected internal runbook operations** (`200 OK` synchronous execution) from **slow, failure-prone external GitHub ticket creation** (`202 Accepted` asynchronous execution via Celery + Redis with status polling).

---

## Architecture

```mermaid
flowchart TD
    Client["Client (Authorization: Token + Idempotency-Key)"]
    API["DRF API: POST /api/agent/query\n(TokenAuthentication + Redis ScopedRateThrottle)"]
    DB[("PostgreSQL 16\nRequest + Response + ToolExecution\nUniqueConstraint(user_id, idempotency_key)")]
    Router["Pre-Execution Intent Router\n(AgentRegistry: explicit agent / keyword / LLM)"]
    SyncAgent["Sync Runbook Agent (document_agent)\nDirect spec.handler() + Permit.io fail-closed RBAC"]
    AsyncDispatch["Async Dispatch\ntransaction.on_commit() -> Celery"]
    Worker["Celery Worker + Redis 7\nacks_late=True, 3x backoff retries, redelivery guard"]
    Provider["TicketProvider -> GitHubProvider\nSync httpx.Client (5s timeout)"]
    Poll["GET /api/agent/requests/&lt;request_id&gt;\nselect_related('response'), owner-scoped 404 IDOR check"]

    Client --> API
    API --> DB
    API --> Router
    Router -- "execution_mode = sync" --> SyncAgent
    SyncAgent --> DB
    SyncAgent -- "200 OK" --> Client
    Router -- "execution_mode = async" --> AsyncDispatch
    AsyncDispatch --> DB
    AsyncDispatch -- "202 Accepted" --> Client
    AsyncDispatch --> Worker
    Worker --> Provider
    Worker --> DB
    Client -- "Poll" --> Poll
    Poll --> DB
```

---

## Key Engineering Features

- **Pre-Execution Hybrid Routing (`AgentRegistry`):** Routes requests *before* invoking LangGraph—explicit `agent` overrides and GitHub issue intents bypass unnecessary LLM calls, while sync runbook requests invoke `spec.handler()` directly (`recursion_limit: 6`).
- **Atomic User-Scoped Idempotency:** Enforced in PostgreSQL via a partial `UniqueConstraint(fields=["user_id", "idempotency_key"], condition=Q(idempotency_key__isnull=False))`. Concurrent or retried requests replay the existing `Request`/`Response` with `X-Idempotent-Replay: true` without re-running agents or re-enqueueing Celery.
- **Transactional Outbox Safety:** Async tasks are dispatched inside `django.db.transaction.on_commit(...)` after `Request` and `Response` are committed as `"queued"`, preventing worker `Request.DoesNotExist` races.
- **Fault-Tolerant Celery Execution:** `execute_github_issue_task` runs with `acks_late=True`, `max_retries=3`, `retry_backoff=True`, `retry_jitter=True`, `soft_time_limit=50`, `time_limit=60`, `SoftTimeLimitExceeded` -> `TIMEOUT` handling, and a completed-state redelivery guard.
- **Pluggable Ticketing (`TicketProvider`):** `GitHubProvider` wraps a synchronous `httpx.Client(timeout=5.0)` and raises `TransientGitHubError` on `429` / `5xx` so Celery retries transient failures while failing fast on `4xx` client errors.
- **Auth, IDOR Protection & Fail-Closed RBAC:** DRF `TokenAuthentication` + `IsAuthenticated` on all endpoints, owner-scoped `GET /api/agent/requests/<request_id>` (`404` on cross-user access), Redis-backed `ScopedRateThrottle`, and fail-closed Permit.io checks (`read`, `create`, `update`, `delete`) on runbooks.

For deep-dive design tradeoffs and bug postmortems across Phases 1–4, see **[memory-bank/docs/interview_notes.md](memory-bank/docs/interview_notes.md)**.

---

## Measured Local Benchmarks

Measured against the full Docker Compose stack (Django, Celery, PostgreSQL 16, Redis 7) using [benchmarks/run_benchmarks.py](benchmarks/run_benchmarks.py):

| Suite | Requests | p50 (ms) | p95 (ms) | min (ms) | max (ms) | Success % | 429s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Async `202 Accepted` (`github_agent`) | 20 | 120.23 | 149.27 | 70.79 | 150.12 | 100.0% | 0 |

| Concurrency & Idempotency Metric (50 concurrent / 10 keys) | Value |
| --- | ---: |
| Total Requests | 50 |
| `5xx` Errors | 0 |
| Unique `request_id`s Created | 10 (expected 10) |
| `X-Idempotent-Replay: true` Responses | 40 (expected 40) |
| Wall-Clock Duration | 1.368 s |

> *Note: At the default `20/min` `AGENT_QUERY_THROTTLE_RATE`, burst requests beyond quota return `HTTP 429 Too Many Requests` with `0` `5xx` errors; `AGENT_QUERY_THROTTLE_RATE=1000/min` was set locally to run the 50-request concurrency suite.*

Reproduce locally:
```bash
python benchmarks/run_benchmarks.py --base-url http://localhost:8000 --token <YOUR_DRF_TOKEN>
```

---

## API Reference

### 1. Submit Agent Query — `POST /api/agent/query`

```bash
curl -X POST http://localhost:8000/api/agent/query \
  -H "Authorization: Token <YOUR_DRF_TOKEN>" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: incident-checkout-001" \
  -d '{
    "message": "Create a GitHub issue in org/repo for checkout latency spike",
    "agent": "github_agent"
  }'
```

- Returns `202 Accepted` (`status: "accepted"`, `result.request_id`, `result.status: "queued"`) for async agents (`github_agent`).
- Returns `200 OK` (`status: "success"`, `result.message`) for sync agents (`document_agent`).
- Replays with the same `Idempotency-Key` include `X-Idempotent-Replay: true`.

### 2. Poll Request Status — `GET /api/agent/requests/<request_id>`

```bash
curl http://localhost:8000/api/agent/requests/<request_id> \
  -H "Authorization: Token <YOUR_DRF_TOKEN>"
```

- Returns `200 OK` with `request_id`, `status` (`pending` | `queued` | `processing` | `completed` | `failed`), `output_data`, `error_code`, `error_message`, `metadata`, and `created_at`.
- Returns `404 Not Found` if the request does not exist or belongs to another user.

### 3. Health Check & OpenAPI Docs — `GET /health/` & `GET /api/docs/`

- `GET /health/` — Public dependency check verifying live PostgreSQL (`SELECT 1`) and Redis (`PING`) connectivity (`200 OK` when healthy, `503 Service Unavailable` when degraded).
- `GET /api/docs/` — Public Swagger UI powered by `drf-spectacular`.
- `GET /api/schema/` — Public OpenAPI 3.0 JSON/YAML schema.

---

## Quick Start

### 1. Configure Environment & Start Docker Compose

```bash
cp .env.example .env
# Fill in SECRET_KEY, OPENAI_API_KEY, GITHUB_TOKEN, PERMIT_API_KEY
docker compose up -d --build
```

### 2. Create a User & DRF Auth Token

```bash
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py drf_create_token <username>
```

### 3. Run the Test Suite

```bash
cd src
pytest -v
```
