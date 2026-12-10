# 03 — API Design

## 1. Phase Overview

This phase examines the project's HTTP surface: how the API is shaped, how requests are validated, how responses
and errors are structured, and how well the contract is defined. The API is **deliberately minimal** — a single
`POST /api/agent/query` endpoint — but it demonstrates a mature idea: a **stable, structured response envelope**
that is identical for success and failure.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| HTTP endpoint (single, action-style) | ✅ | `src/ai/api/urls.py`, `src/neurocore/urls.py` |
| Request validation | ✅ | `AgentQuerySerializer` (`src/ai/api/serializers.py`) |
| Structured response envelope | ✅ | `SupervisorResultContract` → `asdict` (`src/ai/api/views.py`) |
| Structured error responses | ✅ | `VALIDATION_ERROR` block in `views.py:43-56` |
| Correct-ish HTTP status codes | ✅ | 200 / 202 / 400 (`views.py:107-113`) |
| Async acknowledgement (202 Accepted) | ✅ | GitHub path returns `status="accepted"` |
| Correlation id in every response | ✅ | `meta.request_id` + `meta.steps` |
| RESTful resource modelling | ❌ | It is RPC-over-HTTP, not REST (single verb-y endpoint) |
| Authentication | ❌ | No DRF auth/permission classes configured |
| Pagination / filtering | ❌ | Not applicable (no collection endpoints) |
| Versioning | ❌ | No `/v1/` prefix or version negotiation |
| OpenAPI / schema docs | ❌ | No schema generator installed |
| Content negotiation beyond JSON | ❌ | JSON only |

---

## 3. Evidence

**Routing.** `src/neurocore/urls.py` mounts `api/` → `ai.api.urls`, which defines exactly one route:
```python
path("agent/query", AgentQueryAPIView.as_view(), name="agent-query")
```
So the full path is `POST /api/agent/query`.

**Request contract (input).** `AgentQuerySerializer` (`serializers.py`):
```python
user_id     = IntegerField(required=False, allow_null=True)
message     = CharField(required=True)
context     = DictField(required=False, default=dict)
constraints = DictField(required=False, default=dict)
```

**Response envelope (output).** Every response — success *or* failure — is the shape of
`SupervisorResultContract`, serialised with `asdict`:
```json
{
  "status": "success | failure | accepted",
  "selected_agent": "movie_agent | document_agent | github_agent | null",
  "result": { "message": "..." } ,
  "error": { "code": "...", "message": "...", "details": {} },
  "meta": { "request_id": "...", "steps": [ {"layer","event","details"} , ... ] }
}
```
Evidence: `views.py:88` (`asdict`), `views.py:102-105` (merge trace into `meta`), and the
`SupervisorResultContract` definition in `contracts.py`.

**Status-code mapping** (`views.py:107-113`): `accepted → 202`, `failure → 400`, otherwise `200`.

---

## 4. Implementation Walkthrough

```mermaid
flowchart TD
    A[POST /api/agent/query] --> B{Serializer valid?}
    B -- no --> E[400: status=failure, error.code=VALIDATION_ERROR, error.details=serializer.errors]
    B -- yes --> C[Create Request row, build RequestContract]
    C --> D[run_supervisor]
    D --> F{result.status}
    F -- accepted --> G[202: task_id in result]
    F -- failure --> H[400: error contract]
    F -- success --> I[200: result.message]
    G & H & I --> J[meta = trace.to_dict merged]
```

**The envelope is the design.** Notice that `status`, `selected_agent`, `result`, `error`, and `meta` are
*always present*. A client never has to branch on "did I get an error shape or a success shape?" — it reads
`status` and then `result` or `error`. This is the single strongest API-design decision in the project.

**The trace is part of the contract.** `meta.steps` returns the ordered list of everything the backend did
(`request_received → supervisor_called → agent_selected → response_returned`, plus tool steps). This makes the
API *self-explaining* — invaluable for a non-deterministic AI backend.

---

## 5. Engineering Reasoning

- **Why one endpoint?** The product is "send natural language, get an answer." The routing decision is made by
  the LLM supervisor, not by the URL. A REST resource model (`/documents`, `/movies`) would fight the design —
  the whole point is that the *client doesn't know* which subsystem will handle the request.
- **Why a uniform envelope?** It makes clients trivial and stable. Adding a new agent never changes the
  response shape. It also means errors are first-class data, not HTTP-status-only.
- **Why return the trace?** Debuggability. When an AI backend does something surprising, the client (or a
  developer) can read `meta.steps` and see the exact decision path without server log access.
- **Why 202 for GitHub?** Because that path is dispatched to Celery and the result isn't ready synchronously —
  202 Accepted with a `task_id` is the correct semantic (even though the *implementation* of that path has the
  double-execution flaw discussed in `11`).

---

## 6. Engineering Evaluation

**Strengths**
- **Uniform, stable envelope** — genuinely good API design; the kind of thing senior reviewers look for.
- **Structured errors with codes** (`VALIDATION_ERROR`, `INTERNAL_ERROR`, …) let clients branch on `error.code`
  rather than parsing prose.
- **Correlation id + trace in every response** — excellent for support and debugging.
- **Validation is declarative** and returns field-level detail (`error.details = serializer.errors`).

**Weaknesses / risks**
- **Status-code semantics are inconsistent.** A *supervisor failure* returns **HTTP 200** in one path
  (`test_query_endpoint_returns_failure_response_when_supervisor_fails` asserts 200 with
  `status:"failure"`) but the view *also* maps `status=="failure"` → 400 (`views.py:110-111`). The difference is
  whether `run_supervisor` returns `status="failure"` — which the current supervisor does on exception. So a
  runtime failure is a **400**, which is wrong: a server-side agent crash is a *server* error and should be
  **5xx**, not "bad request." Using 400 for internal failures will mislead clients and monitoring.
- **No authentication.** There are zero DRF `authentication_classes`/`permission_classes`. Anyone who can reach
  the endpoint can invoke agents — and can pass **any `user_id`** they like (see `08-security.md`). The
  document authorization checks (Permit) trust this client-supplied id.
- **Not versioned.** Any change to the envelope is a breaking change with no migration path.
- **`user_id` type mismatch across the system.** The API validates `user_id` as an **integer**
  (`serializers.py`), but the `Request` model stores it as a **CharField** (`models.py:6`) and the document
  model's `owner` is a FK to the auth `User`. The contract is internally inconsistent about what a user id *is*.
- **No schema/OpenAPI** — clients must read the source to learn the contract.

---

## 7. Missing Concepts

- Authentication & authorization at the API edge.
- API versioning (`/api/v1/...`).
- Machine-readable schema (OpenAPI via `drf-spectacular`).
- A status-polling endpoint for the async (202) path — a client gets a `task_id` but there is **no endpoint to
  query it**. The async result is written to `Response`/`ToolExecution` but not exposed over HTTP.
- Rate limiting / throttling.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| Authentication | **Yes (High)** | Even a single API key or DRF `TokenAuthentication` closes the "anyone can act as any `user_id`" hole. This is the highest-value API change. |
| Async status endpoint | **Yes (High, if async path kept)** | The 202 contract *promises* eventual completion but gives no way to observe it. `GET /api/agent/tasks/{task_id}` reading `Response`/`ToolExecution` would complete the contract. |
| Fix failure→status-code mapping | **Yes (Medium)** | Map internal failures to 5xx; reserve 400 for validation. Small change, big correctness win for monitoring. |
| Versioning | **Yes (Low now, High later)** | Add `/v1/` now while there is one client — cheap insurance against future breaking changes. |
| OpenAPI schema | **Medium** | `drf-spectacular` would auto-document the envelope. Worthwhile once there is an external consumer. |
| Rate limiting | **No (for now)** | No public exposure yet; each request costs an LLM call, so add throttling *when* deployed. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | Internal failure → HTTP 400 | Internal failure → HTTP 500/502 | Correct semantics; monitoring can distinguish client vs server faults | Must update tests asserting 400 | High |
| 2 | No auth; `user_id` from body | Add API-key/token auth; derive `user_id` from the authenticated principal | Closes impersonation hole | Requires auth setup + client change | High |
| 3 | 202 with no follow-up endpoint | Add `GET /api/agent/tasks/{task_id}` | Completes the async contract | New view + serializer | High |
| 4 | Unversioned | Prefix `api/v1/` | Enables non-breaking evolution | One-line URL change now | Low |
| 5 | `user_id` int vs CharField vs FK | Pick one representation end-to-end | Removes ambiguity/bugs | Migration + serializer change | Medium |

---

## 10. Learning Guide

1. **`src/ai/api/urls.py`** + **`src/neurocore/urls.py`** — see the entire surface: one route.
2. **`src/ai/api/serializers.py`** — the input contract in 4 fields.
3. **`src/ai/core/contracts.py`** (`SupervisorResultContract`) — the output contract.
4. **`src/ai/api/views.py`** — how input maps to output, including the status-code branching (study
   `views.py:107-113` critically — this is where the 400-for-internal-error smell lives).
5. **`src/tests/api/test_query_endpoint.py`** — the contract asserted as tests. Read all four tests; they *are*
   the API spec. Note the one that asserts 200 for a supervisor failure and reconcile it with the view's 400
   mapping — this contradiction is a great learning exercise.

---

## 11. Interview Perspective

**Q: "Why a single endpoint instead of REST resources?"**
> "The router is an LLM, not the URL. The client sends natural language and the supervisor decides the
> subsystem. A resource model would leak that decision to the client, which defeats the purpose. So it's
> intentionally RPC-style: one `POST /api/agent/query` with a uniform response envelope."

**Q: "How do clients handle errors?"**
> "Every response has the same shape — `status`, `result`, `error`, `meta`. Clients read `status`, then
> `error.code` for machine branching and `error.details` for specifics. Validation errors return field-level
> detail. Every response carries a `request_id` and a full `meta.steps` trace for debugging."

**Q: "What would you fix first?"**
> Auth + the failure-to-400 mapping + a status endpoint for the 202 path. Naming these unprompted signals
> senior judgment.

---

## 12. Future Evolution

```text
Current:    One RPC endpoint, uniform envelope, no auth, no versioning, 202 without a status endpoint.
   ↓
Growth:     Add auth, /v1/ prefix, a task-status endpoint, and correct 5xx mapping. Generate OpenAPI.
   ↓
Enterprise: API gateway (auth, rate limits, quotas), webhooks/streaming for async results, schema
            registry + backwards-compat contract tests, per-client SLAs.
```

**Why/when:** the async status endpoint and correct status codes become necessary the instant a real client
depends on the 202 path. Versioning and OpenAPI become necessary the instant a *second team* consumes the API.
