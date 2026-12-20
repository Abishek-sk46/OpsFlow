# API Design — OpsFlow (`v3.0.0`)

All `/api/agent/*` endpoints require `Authorization: Token <DRF_TOKEN>` (`TokenAuthentication` + `IsAuthenticated` in `src/neurocore/settings.py`).

## 1. Endpoints

| Method & Path | View | Auth & Throttling | Description |
| --- | --- | --- | --- |
| `POST /api/agent/query` | `AgentQueryAPIView` | `TokenAuthentication`, `IsAuthenticated`, `ScopedRateThrottle` (`agent_query`: `20/min` default) | Submit a runbook or GitHub issue request. |
| `GET /api/agent/requests/<request_id>` | `AgentRequestStatusAPIView` | `TokenAuthentication`, `IsAuthenticated` | Poll request status & result (`404` if missing or owned by another user). |
| `GET /health/` | `HealthCheckAPIView` | Public (`AllowAny`, unthrottled) | Live PostgreSQL (`SELECT 1`) + Redis (`PING`) health check (`200` / `503`). |
| `GET /api/schema/` | `SpectacularAPIView` | Public (`AllowAny`) | OpenAPI 3.0 schema (`drf-spectacular`). |
| `GET /api/docs/` | `SpectacularSwaggerView` | Public (`AllowAny`) | Interactive Swagger UI. |

## 2. `POST /api/agent/query`
- **Headers:** `Authorization: Token <token>`, optional `Idempotency-Key` (max `128` chars; `>128` returns `400`).
- **Body (`AgentQuerySerializer`):**
  - `message` (`str`, required, `max_length=4000`)
  - `agent` (`str`, optional; validated against `agent_registry`)
  - `context` (`dict`, optional), `constraints` (`dict`, optional)
  - *(Note: `user_id` is never accepted from the body; it is derived strictly from `request.user.id`.)*
- **Responses:**
  - `200 OK`: Sync `document_agent` completed.
  - `202 Accepted`: Async `github_agent` queued (`result.request_id`, `result.status: "queued"`).
  - `400 Bad Request`: Validation error or sanitized `supervisor` failure (no raw `str(exc)` leaked).
  - `401 Unauthorized`: Missing/invalid token.
  - `429 Too Many Requests`: Rate limit exceeded.
  - **Idempotent Replay:** Returns `X-Idempotent-Replay: true` with `202` (`queued`/`processing`/`pending`), `200` (`completed`), or `400` (`failed`).

## 3. `GET /api/agent/requests/<request_id>`
- Scoped by `request_id=request_id, user_id=str(request.user.id)` using `select_related("response")` (`<= 2` SQL queries total).
- Returns `200 OK` JSON: `request_id`, `status`, `output_data`, `error_code`, `error_message`, `metadata`, `created_at` (or `404 Not Found`).
