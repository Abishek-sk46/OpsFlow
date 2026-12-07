# 02 — Backend Engineering

## 1. Phase Overview

This is the **spine** of the handbook. It traces the full request lifecycle through the backend's layers —
from the DRF view, through the supervisor, into an agent, down to a tool and an external service, and back — and
shows how configuration, validation, and persistence are wired. Understand this document and the rest of the
system becomes readable.

The backend follows a **layered architecture**: `API → Orchestration (Supervisor) → Agent → Tool → Client/DB`,
with **contracts** as the interface between layers and `core/` as cross-cutting infrastructure.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Layered architecture | ✅ | `api/` → `supervisor/` → `agents/` → `tools/` → `tools/clients/` |
| Controller (thin) | ✅ | `AgentQueryAPIView` (`src/ai/api/views.py`) |
| Orchestration/service layer | ✅ | `run_supervisor` (`src/ai/supervisor/main.py`) |
| Request validation | ✅ | `AgentQuerySerializer` (`src/ai/api/serializers.py`) |
| DTO / boundary contracts | ✅ | `src/ai/core/contracts.py` |
| Configuration management | ✅ | `python-decouple` + `.env` (`src/neurocore/settings.py`) |
| Persistence layer (ORM) | ✅ | `src/ai/models.py`, `src/documents/models.py` |
| Background job dispatch | ✅ | `src/ai/tasks.py` + `src/ai/supervisor/main.py:118` |
| Dependency injection seams | ✅ | `model=None`, `checkpointer=None`, `request_id`, `trace` params |
| Repository pattern (explicit) | ❌ | Uses Django ORM directly in tools; no repository classes |
| Service-layer transactions | ❌ | No `transaction.atomic` blocks anywhere |
| Middleware (custom) | ❌ | Only Django defaults in `MIDDLEWARE` |

---

## 3. Evidence — the layers

| Layer | Directory / file | Responsibility |
|---|---|---|
| Controller | `src/ai/api/views.py` | HTTP in/out, validation, persist `Request`, shape response |
| Serializer | `src/ai/api/serializers.py` | Validate & coerce input |
| Orchestration | `src/ai/supervisor/main.py` | Route to agent, persist `Response`, dispatch async |
| Agent | `src/ai/agents/*.py` | LLM + tool loop (ReAct) |
| Tool | `src/ai/tools/*.py` | One capability (search, create, etc.) |
| Client | `src/ai/tools/clients/github_client.py`, `src/tmdb/client.py` | Raw external I/O |
| Cross-cutting | `src/ai/core/*` | Contracts, errors, logging, tracing, LLM factory |
| Persistence | `src/ai/models.py`, `src/documents/models.py` | ORM models |

---

## 4. Implementation Walkthrough — the request lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant V as AgentQueryAPIView
    participant S as AgentQuerySerializer
    participant DB as PostgreSQL
    participant R as run_supervisor
    participant G as LangGraph Supervisor
    participant A as Agent (ReAct)
    participant T as Tool
    participant X as External API

    C->>V: POST /api/agent/query {message,user_id,...}
    V->>V: generate_request_id(), TraceContext()
    V->>V: log_event(request_received)
    V->>S: validate(request.data)
    alt invalid
        S-->>V: errors
        V-->>C: 400 {status:failure, error:VALIDATION_ERROR, meta:trace}
    end
    V->>DB: Request.objects.create(status="pending")
    V->>R: run_supervisor(RequestContract, request_id, trace)
    R->>G: supervisor.invoke({messages:[("user",msg)]}, config{user_id,request_id})
    G->>A: route to selected agent
    A->>T: call tool with args
    T->>X: HTTP / DB call
    X-->>T: raw result
    T-->>A: dict / ToolResultContract
    A-->>G: messages
    G-->>R: response dict
    R->>R: _extract_final_message / _extract_selected_agent
    alt selected_agent == github_agent
        R->>DB: Response(status="pending"); Request.status="pending"
        R-->>V: SupervisorResultContract(status="accepted", async)
        V-->>C: 202 Accepted {task_id}
    else
        R->>DB: Request.status="success"; Response.objects.create(...)
        R-->>V: SupervisorResultContract(status="success", result{message})
        V->>V: asdict(); merge trace into meta
        V-->>C: 200 OK
    end
```

**Step-by-step (data flow):**

1. **Ingress** (`views.py:17-26`): `request_id = generate_request_id()` (a UUID4), a `TraceContext` is opened,
   and `request_received` is logged.
2. **Validation** (`views.py:28-56`): `AgentQuerySerializer` enforces `message` required, `user_id` optional
   integer, `context`/`constraints` optional dicts. Failure → structured 400 with `VALIDATION_ERROR` and the
   full trace in `meta`.
3. **Persist request** (`views.py:61-66`): a `Request` row is created with `status="pending"` *before*
   orchestration — so every accepted request is auditable even if it later crashes.
4. **Adapt to contract** (`views.py:68-73`): validated data → `RequestContract`. The HTTP shape is now gone; the
   inner layers never see DRF objects.
5. **Orchestrate** (`supervisor/main.py:80-113`): `run_supervisor` looks up the `Request` row, logs
   `supervisor_started`, builds the supervisor graph, and calls `supervisor.invoke(...)` passing `user_id` and
   `request_id` in `config.configurable` — this is how tools later read the caller's identity.
6. **Extract outcome** (`main.py:115-116`): `_extract_final_message` pulls the last message's content;
   `_extract_selected_agent` figures out which agent answered (from a top-level field or by scanning message
   `name`s).
7. **Branch** (`main.py:119-210`): GitHub → async accept path (202); everything else → persist `Response` and
   return `success` (200).
8. **Egress** (`views.py:88-113`): `asdict(supervisor_result)`, merge the trace into `meta`, map status →
   HTTP code (`accepted→202`, `failure→400`, else `200`).

---

## 5. Engineering Reasoning

- **Why a thin controller?** The view does only HTTP concerns (validate, persist, shape). All decision-making
  lives in `run_supervisor`. This keeps the web framework replaceable and the logic testable without HTTP
  (`test_main.py` tests `run_supervisor` directly).
- **Why persist the `Request` before running?** Auditability and the async path both need a durable row to
  attach a `Response`/`ToolExecution` to. Creating it first means nothing is lost on crash.
- **Why pass `user_id`/`request_id` through `config.configurable`?** LangGraph tools cannot take arbitrary
  Python arguments from the graph — they receive a `RunnableConfig`. Threading identity through `configurable`
  is the framework-sanctioned way to give tools request context (see any tool: `config.get('configurable')`).
- **Why the contract adapter step?** It decouples the transport (DRF) from the domain (supervisor). The
  supervisor could be driven by a CLI or a queue consumer without change.

---

## 6. Engineering Evaluation

**Strengths**
- **Clean, honest layering.** Each layer has a clear job and talks to the next via a contract. This is the
  single best structural property of the codebase.
- **The controller is genuinely thin** — a good model to imitate.
- **Identity propagation is correct** — passing `user_id` via `config.configurable` is exactly how LangGraph
  intends it.

**Weaknesses / risks**
- **No transactions.** `Request.objects.create` (view), then `Response.objects.create` (supervisor), then
  `ToolExecution.objects.create` (tool) are *independent* writes with no `transaction.atomic`. A crash between
  them leaves partial state (e.g. a `Request` with no `Response`). For an audit trail this is usually
  acceptable, but it is worth naming.
- **ORM used directly in tools.** There is no repository layer; `Document.objects.filter(...)` lives inside the
  tool functions (`src/ai/tools/documents.py`). Fine at this scale, but it couples business logic to Django's
  ORM and makes those tools hard to unit-test without a DB.
- **The GitHub async branch is architecturally suspect.** `supervisor.invoke` *already runs the whole graph* —
  including `github_agent`, which calls `create_github_issue`. Then, *after* the graph finished, the code
  dispatches a Celery task that runs the GitHub agent **again** (`main.py:119-158` → `tasks.py:35`
  `run_github_agent`). This risks **creating the issue twice**. See `11-engineering-case-studies.md` for the
  full analysis — this is the most important architectural finding in the project.
- **Config module has side effects and duplication.** `settings.py` reads `OPENAI_API_KEY` twice (lines 31 and
  140) and calls `load_dotenv()` in addition to `python-decouple`. `mypermit/client.py` instantiates
  `permit_client` at import time, so importing that module fails hard if `PERMIT_API_KEY` is unset.

---

## 7. Missing Concepts

- Explicit **service/repository** separation (data access abstracted from tools).
- **Transaction boundaries** around multi-write operations.
- **Custom middleware** (e.g. request-id injection, structured request logging at the edge).
- **Pagination/filtering** infrastructure (only a manual `limit` cap exists).
- **Idempotency** handling for the async path.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| Repository layer | **No (for now)** | Only ~6 document queries exist, all simple. A repository would add indirection without reducing real complexity. Revisit if data-access logic grows or a second storage backend appears. |
| `transaction.atomic` on writes | **Partially (Medium)** | Wrap the *supervisor's* `Request.status` update + `Response.create` together so status and response never diverge. The cross-layer tool write can stay separate. |
| Request-id middleware | **Yes (Low)** | Currently each view generates its own id. A middleware that injects `request_id` would let *all* endpoints (future ones) inherit tracing for free. |
| Pagination | **No** | The only list endpoints are LLM tools that already cap at 25 results. HTTP pagination has no caller yet. |
| Idempotency keys (async) | **Yes (High, if async path kept)** | The double-execution risk makes idempotency genuinely valuable here. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | Supervisor runs graph *then* re-dispatches GitHub to Celery | Route GitHub to Celery **before** invoking the graph, or exclude `github_agent` from the synchronous graph | Eliminates double issue creation | Requires restructuring routing | **High** |
| 2 | Status update + response create are separate writes | Wrap in `transaction.atomic()` | Prevents divergent state | Slightly longer transaction | Medium |
| 3 | `OPENAI_API_KEY` read twice; `load_dotenv()` + decouple | Single config source, read once | Removes ambiguity about which value wins | Touch settings carefully | Low |
| 4 | `permit_client` built at import | Lazy singleton (build on first `permit.check`) | Importing document tools won't crash without Permit configured | Slight lazy-init complexity | Medium |

---

## 10. Learning Guide

Read the backend in *execution order* — this is the best lab in the repo:

1. **`src/ai/api/views.py`** top to bottom. This is the whole lifecycle in ~110 lines.
2. **`src/ai/api/serializers.py`** — see exactly what "valid input" means.
3. **`src/ai/core/contracts.py`** — the shapes that cross each boundary.
4. **`src/ai/supervisor/main.py`** — the orchestration brain. Read `run_supervisor`, then the two `_extract_*`
   helpers, then the GitHub branch. Ask "why is there a branch here?"
5. **`src/ai/agents/movie_agent.py`** then **`src/ai/tools/movie_discovery.py`** — one clean agent→tool pair.
6. **`src/tmdb/client.py`** — the raw external call at the bottom of the stack.
7. **`src/ai/models.py`** — where the audit trail lands.
8. Finally **`src/tests/api/test_query_endpoint.py`** — see the lifecycle asserted end-to-end (with the
   supervisor mocked).

---

## 11. Interview Perspective

**Q: "Walk me through what happens when a request hits your backend."**
> Use the sequence diagram above. Emphasise the four responsibilities of the controller (validate, persist,
> delegate, shape) and that all logic lives in `run_supervisor`. Mention identity flows through
> `config.configurable`.

**Q: "How do your layers stay decoupled?"**
> "Contracts. The view converts DRF input into a `RequestContract`; the supervisor returns a
> `SupervisorResultContract`; tools return `ToolResultContract`. No layer imports another's internals — they
> depend on dataclasses in `core/contracts.py`."

**Q: "What's the biggest structural risk in this backend?"**
> The GitHub double-execution path — a strong, self-aware answer. Explain the fix (route before invoke, or add
> idempotency).

**Talking points:** thin controller, contract seams, audit-before-execute, config-via-RunnableConfig.

---

## 12. Future Evolution

```text
Current:    API → run_supervisor → agent → tool → client. Direct ORM. No transactions.
   ↓
Growth:     Add request-id middleware; wrap multi-writes in transactions; add idempotency to the
            async path; introduce a thin data-access module for documents.
   ↓
Enterprise: Split orchestration into its own service; agents behind a message bus; outbox pattern
            for reliable async; repository layer with a swappable persistence backend.
```

**Why/when:** transactions and idempotency matter the moment the async path handles real, non-repeatable
side effects (creating issues, charging money). The service split matters only when orchestration needs to
scale independently of the web tier.
