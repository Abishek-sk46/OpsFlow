# API Design

## 1. Surface

neurocore exposes a **single application endpoint** plus the Django admin. All application traffic goes through one route.

| Method | Path | View | Name |
|--------|------|------|------|
| `POST` | `/api/agent/query` | `ai.api.views.AgentQueryAPIView` | `agent-query` |
| `*` | `/admin/` | Django admin | — |

Routing: `neurocore/urls.py` mounts `ai.api.urls` under `/api/`; `ai/api/urls.py` maps `agent/query` to the view. (Note: the path has no trailing slash.)

Framework: Django REST Framework `APIView`. There is **no authentication, permission, or throttle class** configured on the view; identity is supplied in-body via `user_id`.

## 2. `POST /api/agent/query`

The one endpoint: accepts a natural-language message, routes it through the LLM supervisor to an agent, and returns a structured envelope.

### 2.1 Request body

Validated by `AgentQuerySerializer` (`ai/api/serializers.py`):

| Field | Type | Required | Default | Purpose |
|-------|------|----------|---------|---------|
| `message` | string | ✅ yes | — | The natural-language request to route. |
| `user_id` | integer | no | `null` | Identity for ownership scoping + Permit.io authorization. |
| `context` | object | no | `{}` | Carried into `RequestContract` (currently unused downstream). |
| `constraints` | object | no | `{}` | Carried into `RequestContract` (currently unused downstream). |

Example:

```json
{
  "user_id": 1,
  "message": "List my recent documents"
}
```

### 2.2 Response envelope

Every response (success or failure) shares one shape, built from `SupervisorResultContract` plus the merged trace:

```jsonc
{
  "status": "success | failure | accepted",
  "selected_agent": "document_agent | movie_agent | github_agent | null",
  "result": { ... } | null,
  "error": { "code": "...", "message": "...", "details": { ... } } | null,
  "meta": {
    "request_id": "<uuid>",
    "steps": [ { "layer": "...", "event": "...", "details": { ... } }, ... ]
  }
}
```

`meta` always contains the full `TraceContext` (request id + ordered steps across the api/supervisor/tool/celery layers).

### 2.3 Status-code mapping

Implemented in `AgentQueryAPIView.post`:

| HTTP | When | `status` | Body highlights |
|------|------|----------|-----------------|
| `400 Bad Request` | Serializer validation fails | `failure` | `error.code = VALIDATION_ERROR`, `error.details = serializer.errors`, `selected_agent = null`. |
| `202 Accepted` | Supervisor routed to `github_agent` (async) | `accepted` | `result = { task_id, message: "Your request is being processed asynchronously" }`, `meta.async = true`. |
| `400 Bad Request` | Supervisor caught an exception | `failure` | `error` = mapped `ErrorContract`, `result = null`. |
| `200 OK` | Document/movie agent handled it inline | `success` | `result = { message: "<final assistant text>" }`. |

### 2.4 Example responses

**200 — sync success (documents/movies)**
```json
{
  "status": "success",
  "selected_agent": "document_agent",
  "result": { "message": "You have 3 documents: 1. Notes ..." },
  "error": null,
  "meta": { "request_id": "f1a2...", "steps": [ /* ... */ ] }
}
```

**202 — async accepted (GitHub)**
```json
{
  "status": "accepted",
  "selected_agent": "github_agent",
  "result": { "task_id": "9c1e...", "message": "Your request is being processed asynchronously" },
  "error": null,
  "meta": { "async": true, "request_id": "f1a2...", "steps": [ /* ... */ ] }
}
```

**400 — validation failure**
```json
{
  "status": "failure",
  "selected_agent": null,
  "result": null,
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Invalid request body",
    "details": { "message": ["This field is required."] }
  },
  "meta": { "request_id": "f1a2...", "steps": [ /* ... */ ] }
}
```

**400 — execution failure**
```json
{
  "status": "failure",
  "selected_agent": null,
  "result": null,
  "error": {
    "code": "INTERNAL_ERROR",
    "message": "An unexpected internal error occurred",
    "details": { "reason": "<exception text>" }
  },
  "meta": { "request_id": "f1a2...", "steps": [ /* ... */ ] }
}
```

## 3. Error contract & codes

Errors follow `ErrorContract` (`{code, message, details}`). `map_exception_to_error_contract` maps `AppError` subclasses to their code, and any other exception to `INTERNAL_ERROR`.

Code vocabulary (`ai/core/error_codes.py`):

| Code | Meaning / origin |
|------|------------------|
| `VALIDATION_ERROR` | Request body failed serializer validation. |
| `INVALID_REQUEST` | Generic bad request (defined). |
| `ROUTING_ERROR`, `NO_AGENT_MATCH` | Supervisor routing failures. |
| `TOOL_ERROR`, `TOOL_FAILURE` | Tool execution problems. |
| `NOT_FOUND` | No results (e.g. no movies/documents). |
| `PERMISSION_DENIED` | Authorization denied. |
| `EXTERNAL_API_ERROR`, `TIMEOUT` | Upstream API issues. |
| `AGENT_ERROR`, `AGENT_EXECUTION_FAILED` | Agent-level failure (e.g. `run_github_agent`). |
| `INTERNAL_ERROR`, `UNEXPECTED_ERROR` | Catch-all internal failures. |
| `CONFIG_ERROR` | Missing config (e.g. absent `GITHUB_TOKEN`). |
| GitHub-specific (tool) | `GITHUB_AUTH_ERROR` (401), `GITHUB_PERMISSION_DENIED` (403), `GITHUB_NOT_FOUND` (404), `GITHUB_VALIDATION_ERROR` (422), `GITHUB_RATE_LIMIT` (429), `GITHUB_SERVER_ERROR` (5xx), `GITHUB_UNKNOWN_ERROR`. |

> These GitHub tool error codes are produced wherever `create_github_issue` runs — which, per the current implementation, is **both** during the synchronous `supervisor.invoke(...)` (`ai/supervisor/main.py:105`) **and** again inside the Celery worker (`:120`) — and are stored in `ToolExecution` / the Celery result. They are **not** returned in the `202` HTTP response (which only carries the `task_id`). (On the async execution model, `project_master_doc.md` is authoritative.)

## 4. Async result retrieval

The `202` response returns a Celery `task_id`, but there is **no endpoint to poll task status or fetch the GitHub result**. Currently the outcome is observable only via:
- the Celery result backend (Redis db 1),
- the `ToolExecution` row written by the GitHub tool,
- structured logs (`task_started`/`task_completed`/`task_failed`).

This is a notable gap for any client expecting eventual consistency on async work.

## 5. Conventions

- **Single envelope** for all outcomes (`status`/`selected_agent`/`result`/`error`/`meta`) — clients branch on `status` and HTTP code.
- **Request correlation** via `meta.request_id` (UUID4), present on every response and in every log line.
- **Traceability** via `meta.steps` — an ordered, layer-tagged event list for debugging a single request.
- **Server-controlled routing** — the client never names an agent; the supervisor decides.

## 6. Design observations

1. **No auth/permissions/throttling** on the endpoint; `user_id` is self-asserted in the body.
2. **Path has no trailing slash** (`agent/query`) — clients must match exactly; Django `APPEND_SLASH` won't help a `POST`.
3. **`context`/`constraints` accepted but unused** — reserved/unfinished inputs.
4. **No status/result endpoint** for async GitHub tasks (see §4).
5. **Validation is shallow** — only `message` is required; `repo`/`title` for GitHub or `movie_id` for TMDB are extracted by the LLM, not validated at the API boundary, so malformed downstream calls surface as agent/tool errors rather than `400`s.
