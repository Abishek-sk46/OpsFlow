# 06 — System Design

## 1. Phase Overview

This phase zooms out to the **runtime system**: the processes, external services, and communication paths that
make up the deployed whole. The system is a **multi-agent orchestration backend** with a **synchronous request
path**, an **asynchronous worker path** (Celery + Redis), a **relational store** (PostgreSQL), and **four
external services** (OpenAI, TMDB, GitHub, Permit.io). The defining system-design idea is **an LLM supervisor
that routes to specialised agents**.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Orchestration / routing tier | ✅ | `langgraph_supervisor.create_supervisor` (`supervisor/main.py`) |
| Multi-agent specialisation | ✅ | `document_agent`, `movie_agent`, `github_agent` |
| Tool-augmented agents (ReAct) | ✅ | `create_react_agent` in each agent |
| Background job processing | ✅ | Celery worker + `execute_github_issue_task` (`tasks.py`) |
| Message broker / result backend | ✅ | Redis (`CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`) |
| External service integration | ✅ | OpenAI, TMDB, GitHub, Permit.io |
| Async accept + task id (202) | ✅ | `supervisor/main.py:118-158` |
| Connection pooling (HTTP) | ✅ | shared `httpx.AsyncClient` in `GitHubClient` |
| Distributed tracing (in-request) | ✅ | `TraceContext` returned in `meta` |
| Caching tier | ❌ | No Redis/DB caching of LLM or API results |
| Conversation memory / checkpointer | ❌ | `checkpointer=None` everywhere → stateless |
| Retries / circuit breakers | ❌ | No Celery retry policy, no backoff on external calls |
| Rate limiting / throttling | ❌ | None |
| Result delivery for async path | ⚠️ | Written to DB, but no endpoint/webhook to fetch it |

---

## 3. Evidence — the runtime topology

```mermaid
flowchart TB
    subgraph Client
      CL([HTTP Client])
    end
    subgraph Web[Django Web Process]
      API[AgentQueryAPIView]
      SUP[run_supervisor / LangGraph]
    end
    subgraph Worker[Celery Worker Process]
      TASK[execute_github_issue_task]
      GAW[run_github_agent]
    end
    REDIS[(Redis broker+backend)]
    PG[(PostgreSQL)]
    OPENAI[(OpenAI API)]
    TMDB[(TMDB API)]
    GH[(GitHub API)]
    PERMIT[(Permit.io PDP)]

    CL -->|POST| API --> SUP
    SUP -->|LLM routing| OPENAI
    SUP -->|movie/doc result| PG
    SUP -->|github → delay| REDIS
    REDIS --> TASK --> GAW --> GH
    GAW --> OPENAI
    SUP -->|doc tools| PG
    SUP -->|doc authz| PERMIT
    SUP -->|movie tools| TMDB
    TASK --> PG
```

**Processes:** two long-running processes share the DB and Redis — the **Django web process** (synchronous
request handling + supervisor) and the **Celery worker** (GitHub task). `neurocore/celery.py` wires the app;
`neurocore/__init__.py` exposes `celery_app`; `settings.py:148-149` points broker→`redis://…/0`,
backend→`redis://…/1`.

**External services:** OpenAI via `langchain_openai.ChatOpenAI` (`core/llm.py`); TMDB via `tmdb/client.py`;
GitHub via `GitHubClient`; Permit.io via `mypermit/client.py`.

---

## 4. Implementation Walkthrough

**Synchronous path (documents / movies):**

```mermaid
sequenceDiagram
    participant API
    participant SUP as Supervisor(LLM)
    participant AG as Agent
    participant EXT as TMDB/DB/Permit
    API->>SUP: invoke(messages)
    SUP->>SUP: LLM picks agent
    SUP->>AG: hand off
    AG->>EXT: tool call(s)
    EXT-->>AG: data
    AG-->>SUP: final message
    SUP-->>API: SupervisorResultContract(success) → 200
```

**Asynchronous path (GitHub):**

```mermaid
sequenceDiagram
    participant API
    participant SUP as Supervisor
    participant REDIS as Redis
    participant W as Celery Worker
    participant GH as GitHub
    API->>SUP: invoke(messages)
    Note over SUP: graph runs github_agent synchronously (may already create the issue!)
    SUP->>SUP: selected_agent == github_agent
    SUP->>REDIS: execute_github_issue_task.delay(payload)
    SUP-->>API: 202 accepted {task_id}
    REDIS->>W: deliver task
    W->>GH: run_github_agent → create_issue (again)
    W->>W: write Response/ToolExecution
```

The routing decision is made by the **LLM** inside the supervisor graph, using the prompt at
`supervisor/main.py:25-38`. `_extract_selected_agent` then determines which agent responded (by top-level field
or by scanning message `name`s for `document_agent`/`movie_agent`/`github_agent`).

---

## 5. Engineering Reasoning

- **Why a supervisor + specialised agents?** Separation of concerns at the *AI* level. Each agent has a narrow
  prompt and a small toolset, which makes each more reliable than one mega-agent with every tool. The supervisor
  is a router; agents are workers. This is the multi-agent design bet.
- **Why offload GitHub to Celery?** External writes (creating an issue) are slower and side-effecting; moving
  them off the request thread keeps the API responsive and returns 202 immediately. The *intent* is sound
  (async for slow, side-effecting work) even though the *implementation* double-executes (see `11`).
- **Why Redis for broker + backend?** It is the default, low-friction Celery pairing and was already a natural
  addition in the "background workers" phase.
- **Why no caching/memory yet?** The system is stateless by design at this stage — every request is
  independent. `checkpointer=None` means no conversation memory, which is a conscious simplification.

---

## 6. Engineering Evaluation

**Strengths**
- **Clear tier separation** (web vs worker vs store vs externals) — the topology is easy to reason about.
- **The supervisor/agent decomposition is the right shape** for a multi-capability assistant and scales to more
  agents cheaply (conceptually).
- **202 + task id** is the correct *contract* for async work.
- **Connection pooling** in `GitHubClient` shows awareness of external-call cost.

**Weaknesses / risks**
- **The async GitHub path is broken by design (double execution).** Because the supervisor graph *contains*
  `github_agent` and runs it synchronously during `invoke`, the issue is likely created once there; then the
  Celery task runs the agent again. The system does slow, side-effecting work **twice**. This is the headline
  system-design defect (full analysis in `11`).
- **No retries or resilience.** `@shared_task(bind=True)` has no `max_retries`/`autoretry_for`; external calls
  have no backoff. A transient GitHub/TMDB blip becomes a hard failure. For a system whose whole job is calling
  flaky external services, this is a notable gap.
- **Async result is unreachable.** The worker writes `Response`/`ToolExecution`, but there is **no HTTP endpoint
  or webhook** to fetch the outcome by `task_id`. The 202 contract is only half-delivered.
- **Stateless — no memory.** `checkpointer=None` means multi-turn conversations are impossible; each call starts
  fresh. Fine for one-shot queries, limiting for an "assistant."
- **No caching.** Identical movie searches re-hit TMDB and re-pay LLM tokens.
- **Single points of failure.** Redis and Postgres are unreplicated; no health checks defined.

---

## 7. Missing Concepts

- Idempotency / de-duplication for the async path.
- Retry + backoff + (eventually) circuit breaking on external calls.
- A result-delivery mechanism for async (polling endpoint or webhook).
- Caching (LLM responses, TMDB lookups).
- Conversation memory via LangGraph checkpointer.
- Health/readiness probes and graceful degradation.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| Fix double-execution + idempotency | **Yes (Critical)** | The system currently risks duplicate side effects. This is the #1 system fix. |
| Celery retries with backoff | **Yes (High)** | The system's core job is calling flaky externals; retries convert transient failures into successes cheaply. |
| Async result endpoint | **Yes (High)** | Completes the 202 contract; without it the async path is user-invisible. |
| TMDB / LLM caching | **Medium** | Real cost/latency savings for repeated queries, but only matters under load. Add when traffic justifies it. |
| Conversation memory (checkpointer) | **Depends** | If the product becomes a multi-turn assistant, yes (the plumbing already accepts a `checkpointer`). If it stays one-shot Q&A, no. |
| Circuit breakers | **No (for now)** | Retries suffice at this scale; breakers matter at higher volume with many dependencies. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | GitHub runs sync-in-graph *and* async-in-Celery | Exclude `github_agent` from the sync graph; route to Celery pre-invoke; add an idempotency key | Eliminates duplicate issue creation | Routing refactor | **Critical** |
| 2 | No task retries | `@shared_task(bind=True, max_retries=3, autoretry_for=(RequestError,), retry_backoff=True)` | Resilience to transient failures | Must ensure idempotency first | High |
| 3 | No async result endpoint | `GET /api/agent/tasks/{task_id}` reading `Response` | Completes async contract | New view | High |
| 4 | No caching | Cache TMDB search results in Redis (short TTL) | Cost/latency | Cache invalidation care | Medium |
| 5 | Stateless | Wire a LangGraph checkpointer (Postgres/Redis) when multi-turn is needed | Enables conversations | State storage + cleanup | Medium (product-dependent) |

---

## 10. Learning Guide

1. **`src/neurocore/celery.py`** + **`src/neurocore/__init__.py`** + **`settings.py:148-149`** — how the worker
   tier is wired. Small but essential.
2. **`src/ai/supervisor/main.py`** — the routing brain *and* the async branch. Read the whole file with the two
   sequence diagrams above open. The GitHub branch (`:118-158`) is the crux of the system design.
3. **`src/ai/tasks.py`** — the worker entry point. Note it re-runs `run_github_agent`.
4. **`src/ai/agents/github_agent.py`** — the agent that runs in *both* the sync graph and the async task (the
   root of the double-execution).
5. **`test_concurrency.py`** (repo root) — a crude load test firing 5 concurrent requests; read it to see what
   scenario the author was worried about.

---

## 11. Interview Perspective

**Q: "Describe your system architecture."**
> "Two processes — a Django web tier running an LLM supervisor that routes to three specialised ReAct agents,
> and a Celery worker for the side-effecting GitHub path — sharing PostgreSQL and Redis. Externals are OpenAI,
> TMDB, GitHub, and Permit.io for authorization. The sync path (docs/movies) returns 200; the GitHub path
> returns 202 with a task id."

**Q: "What breaks under load or failure?"**
> Be candid: "Three things. The GitHub path can double-execute because the supervisor graph runs the agent
> synchronously *and* re-dispatches it to Celery — so I'd add idempotency and route before invoke. There are no
> retries on flaky external calls. And the 202 path has no result endpoint yet. Those are my top three fixes."

**Q: "How would you add multi-turn memory?"**
> "The plumbing is ready — every factory accepts a `checkpointer`. I'd back it with Postgres or Redis and thread
> a thread/session id through `config.configurable`."

**Talking points:** supervisor-router pattern, sync vs async paths, the double-execution bug and its fix,
missing resilience.

---

## 12. Future Evolution

```text
Current:    Web + Celery worker, Redis, Postgres, 4 externals. No retries, no cache, no memory, async
            result unreachable, GitHub double-executes.
   ↓
Growth:     Fix idempotency; add retries/backoff; expose async results; add TMDB/LLM caching; optional
            checkpointer for memory.
   ↓
Enterprise: Orchestration as its own service; per-agent autoscaling; outbox + exactly-once semantics;
            circuit breakers + bulkheads per dependency; streaming responses; multi-region stores with
            replication and health-based routing.
```

**Why/when:** idempotency and retries are needed *now* (correctness). Caching and memory are traffic/product
driven. The service split and exactly-once machinery matter only at real scale with multiple teams and SLAs.
