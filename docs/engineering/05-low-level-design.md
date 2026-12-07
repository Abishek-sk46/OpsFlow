# 05 — Low-Level Design (Object & Class Design)

## 1. Phase Overview

Where `01` covered principles (SOLID, cohesion) and `10` covers modules, this phase sits in between: the
**object-level design** — the concrete classes, functions, their responsibilities and collaborations, and the
**design patterns** actually present. The dominant patterns here are **Factory**, **Adapter**, **Strategy (via
DI)**, and **Data Transfer Object** — with one notable **Facade** (`GitHubClient`).

---

## 2. Concepts Implemented

| Pattern / concept | Status | Evidence |
|---|---|---|
| Factory Method | ✅ | `get_llm`, `get_supervisor`, `get_*_agent`, `get_permit_client` |
| Data Transfer Object (DTO) | ✅ | 5 dataclasses in `core/contracts.py` |
| Adapter | ✅ | `RequestContract` adapts DRF input → domain; `serialize_result` adapts contract → JSON (`tasks.py`) |
| Facade | ✅ | `GitHubClient` hides async httpx + event-loop handling behind `create_issue` |
| Strategy via dependency injection | ✅ | `model` / `checkpointer` params select behaviour |
| Template-ish orchestration | ✅ | `run_supervisor` = fixed skeleton (log→invoke→extract→persist→return) |
| Registry | ❌ | Agents are a hardcoded list, not a registry |
| Chain of Responsibility | ⚠️ | The ReAct loop is a framework-provided variant; not hand-built |
| Decorator (custom) | ❌ | Only framework decorators (`@tool`, `@shared_task`) used, none authored |
| Singleton | ⚠️ | `permit_client` (module-level) and `GitHubClient._client` (class-level) are de-facto singletons |

---

## 3. Evidence

**Factory Method** — construction is always funnelled through a function:
```python
def get_llm(model="gpt-4o-mini"): return ChatOpenAI(model=model, temperature=0, api_key=...)   # core/llm.py
def get_movie_discovery_agent(model=None, checkpointer=None):                                    # agents/movie_agent.py
    llm_model = model or get_llm()
    return create_react_agent(model=llm_model, tools=movie_discovery_tools, ...)
```

**DTO** — `core/contracts.py`: `RequestContract`, `ToolResultContract`, `AgentResultContract`,
`SupervisorResultContract`, `ErrorContract`.

**Adapter** — two clear adapters:
- `views.py:68-73` adapts validated DRF data → `RequestContract` (transport → domain).
- `tasks.py:8-18` `serialize_result` adapts `AgentResultContract` → JSON-safe dict (domain → transport/Celery).

**Facade** — `GitHubClient` (`tools/clients/github_client.py`): callers use `create_issue(repo, title, body)`
and never see `httpx.AsyncClient`, event loops, timeouts, or exception→status-code translation.

**Strategy via DI** — every factory takes `model=None`/`checkpointer=None`; tests inject a `Mock` (
`test_main.py`), and the "changed llm model" commit swaps strategy via `get_llm`'s default.

---

## 4. Implementation Walkthrough — collaboration of objects

```mermaid
classDiagram
    class run_supervisor {
        +run_supervisor(request, model, checkpointer, request_id, trace)
    }
    class get_supervisor {
        +compile(checkpointer) Graph
    }
    class Agent~ReAct~ {
        +invoke(state, config)
    }
    class Tool {
        +__call__(args, config)
    }
    class GitHubClient {
        -AsyncClient _client
        +create_issue(repo,title,body)
        -_create_issue_async()
    }
    class SupervisorResultContract
    class ToolResultContract
    class TraceContext {
        +add_step(layer,event,**details)
        +to_dict()
    }
    run_supervisor --> get_supervisor : builds
    get_supervisor --> Agent : composes
    Agent --> Tool : calls
    Tool --> GitHubClient : uses
    run_supervisor --> SupervisorResultContract : returns
    Tool --> ToolResultContract : returns
    run_supervisor --> TraceContext : records
```

**Responsibilities (each object's single job):**

| Object | Responsibility | Collaborators |
|---|---|---|
| `AgentQueryAPIView` | HTTP boundary | serializer, `run_supervisor`, `Request` |
| `run_supervisor` | orchestrate one request | `get_supervisor`, contracts, models, `log_event`, `TraceContext` |
| `get_supervisor` | build the routing graph | `create_supervisor`, agent factories |
| Agent (ReAct) | LLM ↔ tool loop | tools, LLM |
| Tool functions | one capability each | clients, ORM, Permit |
| `GitHubClient` | external GitHub I/O | `httpx` |
| `TraceContext` | accumulate an ordered trace | `TraceStep` |
| Contracts | carry data across seams | — |

**A well-designed collaboration to study:** `TraceContext` (`core/tracing.py`). It is a small stateful object
(`add_step` mutates `steps`; `to_dict` renders). It is created once per request in the view and passed *by
reference* down into the supervisor and tools, each appending its own step. The final `to_dict()` in the view
produces the `meta.steps` array. This is a clean example of an **accumulator object** threaded through a call
graph.

---

## 5. Engineering Reasoning

- **Why factories?** LLM/agent construction is expensive and parameterised. Factories centralise it and expose
  a DI seam (`model`, `checkpointer`) without leaking construction details to callers.
- **Why a `GitHubClient` facade but *not* a `TMDBClient` class?** GitHub needs connection pooling, async I/O,
  timeouts, and event-loop management — enough complexity to justify a class. TMDB is two simple synchronous
  `requests.get` calls (`tmdb/client.py`) — a module of functions is proportionate. This asymmetry is a *good*
  design judgement: abstraction where complexity earns it, plain functions where it doesn't.
- **Why DTOs instead of passing framework objects?** So no inner object depends on DRF or LangGraph types. The
  contract is the only shared vocabulary.
- **Why a class-level shared `_client`?** Connection pooling — reusing one `httpx.AsyncClient` across calls
  avoids TCP/TLS setup per request (see `09-performance-engineering.md`).

---

## 6. Engineering Evaluation

**Strengths**
- **Proportional abstraction.** `GitHubClient` (facade) vs `tmdb/client.py` (functions) shows the designer
  matching abstraction to complexity — a hallmark of good LLD.
- **Clear responsibilities** for most objects; the collaboration graph is easy to draw (a good sign).
- **`TraceContext` is a clean accumulator** — a reusable pattern worth learning.
- **DI seams** are consistent and *exercised by tests*.

**Weaknesses / risks**
- **`create_github_issue` is a God-function** (see `01`): it is the LLD low point — 7 responsibilities, ~245
  lines. It should delegate persistence/logging to helpers.
- **`GitHubClient`'s event-loop handling is fragile.** `create_issue` (`github_client.py:75-95`) mixes
  `asyncio.get_event_loop()`, `new_event_loop()`, `run_until_complete`, and a fallback `asyncio.run`. The
  shared class-level `_client` is bound to whatever loop first used it; under Celery/thread execution this can
  raise "attached to a different loop" errors. The design *intends* pooling but the loop management undermines
  it. (See `test_concurrency.py`, which exists precisely to stress this.)
- **Inconsistent tool return types.** Document tools return **plain dicts/lists** (`documents.py`), while movie
  and GitHub tools return **`ToolResultContract` dataclasses**. Since LangGraph feeds the tool's return value
  back to the LLM as text, returning a dataclass means the model sees a `repr(...)`, not clean JSON — a subtle
  design inconsistency that affects agent behaviour.
- **Dead/duplicated code.** `run_movie_discovery_agent` (`movie_agent.py:22`) is never called — the supervisor
  invokes the compiled graph directly. Only `run_github_agent` is used (by the Celery task). The wrapper
  pattern is applied inconsistently.
- **Hidden singletons.** `permit_client` at import time and `GitHubClient._client` at class-definition time are
  global state created as import side effects — hard to reset in tests, and the Permit one crashes import if
  unconfigured.

---

## 7. Missing Concepts

- A custom **decorator** to remove tool boilerplate (the natural fix for the God-function).
- An **agent registry** object (name → factory) to replace the hardcoded list.
- A consistent **tool result convention** (all dicts *or* all contracts, serialised uniformly).
- A **result-serialisation** strategy shared between sync and async paths (currently only `tasks.py` has
  `serialize_result`).

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| `@instrumented_tool` decorator | **Yes (Medium)** | Directly fixes the God-function and the "docs tools skip auditing" inconsistency. Highest-leverage LLD refactor. |
| Agent registry | **Yes (Medium)** | Removes the 3-edit-sites problem for adding agents (see `01`). |
| Uniform tool return convention | **Yes (Medium)** | Returning consistent JSON to the LLM improves agent reliability; today's mix (dict vs contract repr) is a latent quality bug. |
| Remove dead `run_movie_discovery_agent` | **Yes (Low)** | Dead code misleads readers about the execution path. |
| Robust async-bridge object | **Yes (High)** | The event-loop fragility is a real correctness risk under Celery/threads; encapsulate it properly (`asyncio.run` per call, or an async-native path). |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | God-function `create_github_issue` | Extract `_persist_tool_execution`, `_map_github_status`, wrap in decorator | SRP, testability, de-dup | One new abstraction | High |
| 2 | Fragile loop management in `create_issue` | Use `asyncio.run(...)` per call, or make the tool async end-to-end | Removes cross-loop errors under Celery | Loses some pooling benefit unless redesigned | High |
| 3 | Mixed tool returns (dict vs contract) | Standardise: tools return dicts; a wrapper attaches contract metadata | Consistent, clean text to the LLM | Touch every tool | Medium |
| 4 | Dead `run_movie_discovery_agent` | Delete it | Clarity | None | Low |
| 5 | Import-time singletons | Lazy factories | Testability, safe imports | Minor lazy-init code | Medium |

---

## 10. Learning Guide

1. **`src/ai/core/tracing.py`** — the cleanest object in the repo. Learn the accumulator pattern (`add_step` /
   `to_dict`) and how one object is threaded through a call graph.
2. **`src/ai/core/llm.py`** — the simplest factory. One function, one responsibility.
3. **`src/ai/agents/movie_agent.py`** — factory + wrapper + Strategy-via-DI in ~55 lines.
4. **`src/ai/tools/clients/github_client.py`** — the Facade. Study `create_issue` and then critique the
   event-loop handling. This file teaches *both* good abstraction and a real concurrency pitfall.
5. **`src/tmdb/client.py`** — contrast: why *this* client is (correctly) just functions.
6. **`src/ai/tools/github_tool.py`** — the God-function. List its responsibilities; design the decorator that
   would fix it. Best LLD exercise in the project.

---

## 11. Interview Perspective

**Q: "What design patterns are in your code?"**
> "Factory Method for all expensive construction (`get_llm`, `get_*_agent`, `get_supervisor`); DTOs for the
> cross-layer contracts; two Adapters (DRF→`RequestContract`, `AgentResultContract`→JSON in `serialize_result`);
> a Facade in `GitHubClient`; and Strategy via dependency injection through the `model`/`checkpointer` params."

**Q: "Where did you decide *not* to add abstraction?"**
> "TMDB. GitHub needed a `GitHubClient` class for pooling, async I/O, and timeouts, but TMDB is two simple
> `requests.get` calls, so it's just a module of functions. I match abstraction to complexity."

**Q: "What's the worst-designed object and how would you fix it?"**
> `create_github_issue` — 7 responsibilities. Fix with an `@instrumented_tool` decorator that owns
> logging/tracing/`ToolExecution`, leaving the function to call the client and map status. Naming and fixing it
> unprompted is the senior signal.

---

## 12. Future Evolution

```text
Current:    Factories + DTOs + one Facade. One God-function. Fragile async bridge. Hardcoded agent list.
   ↓
Growth:     Introduce a tool-instrumentation decorator, an agent registry, a robust async client, and a
            uniform tool-result convention.
   ↓
Enterprise: Pluggable tool/agent SPI (discovered, versioned); an async-native execution engine; typed,
            schema-validated tool I/O; observability baked into the framework layer, not each tool.
```

**Why/when:** the decorator and registry pay off as soon as tools/agents multiply. The async-bridge rewrite is
needed the moment the GitHub path runs at real concurrency under Celery — which the existing `test_concurrency.py`
already anticipates.
