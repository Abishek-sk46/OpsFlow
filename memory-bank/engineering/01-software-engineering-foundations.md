# 01 — Software Engineering Foundations

## 1. Phase Overview

This phase examines the *code-craft* fundamentals: how objects and functions are designed, how responsibilities
are separated, how coupling and cohesion play out, and whether SOLID principles show up in practice. This
codebase is **mostly functional/procedural with a thin layer of OOP** — it favours plain functions and
dataclasses over deep class hierarchies. That is a deliberate and *appropriate* Python style, and it is the
lens we use throughout.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Encapsulation via classes | ✅ | `GitHubClient` (`src/ai/tools/clients/github_client.py`), `TraceContext` |
| Data classes as value objects / DTOs | ✅ | `src/ai/core/contracts.py` (5 `@dataclass`es) |
| Inheritance (shallow, purposeful) | ✅ | `AppError` → `ValidationAppError`, `ToolAppError`, … (`src/ai/core/exceptions.py`) |
| Composition over inheritance | ✅ | Agents *compose* tools; supervisor *composes* agents |
| Single Responsibility Principle | ✅ / ⚠️ | Strong in `core/*`; weaker in `github_tool.create_github_issue` (does 6 jobs) |
| Open/Closed Principle | ✅ | New agent/tool added without editing existing ones (mostly) |
| Liskov Substitution | ✅ | `AppError` subclasses are drop-in for `AppError` in `map_exception_to_error_contract` |
| Interface Segregation | ⚠️ | No formal interfaces/ABCs; duck typing via `@tool` and factory functions |
| Dependency Inversion | ⚠️ | `get_llm()` injected as a param default, but concrete imports are direct |
| High cohesion (module level) | ✅ | `core/` groups cross-cutting concerns cleanly |
| Low coupling via contracts | ✅ | Layers depend on dataclasses, not each other's internals |
| Factory pattern | ✅ | `get_*_agent()`, `get_supervisor()`, `get_llm()`, `get_permit_client()` |
| Abstract base classes / Protocols | ❌ | Not used |

---

## 3. Evidence

**Value objects (DTOs).** `src/ai/core/contracts.py` defines five frozen-in-spirit dataclasses:
`ErrorContract`, `RequestContract`, `ToolResultContract`, `AgentResultContract`, `SupervisorResultContract`.
Each uses `field(default_factory=dict)` for safe mutable defaults — a correct, non-obvious Python idiom.

**Purposeful inheritance.** `src/ai/core/exceptions.py`:
```python
class AppError(Exception):
    def __init__(self, code, message, details=None): ...
class ValidationAppError(AppError):
    def __init__(self, message, details=None):
        super().__init__(VALIDATION_ERROR, message, details)
```
The subclasses exist only to *pre-bind an error code*. This is inheritance used as a small factory — shallow and
justified.

**Composition.** `src/ai/supervisor/main.py:18-23` composes agents into a supervisor:
```python
create_supervisor(agents=[get_document_agent(), get_movie_discovery_agent(), get_github_agent()], ...)
```
Each agent (`src/ai/agents/*.py`) is itself composed from tools via `create_react_agent(tools=...)`. The whole
system is a **composition tree**, not an inheritance tree.

**Factories with dependency injection seams.** Every constructor-like function takes `model=None` /
`checkpointer=None` and falls back to a default: `llm_model = model or get_llm()`
(`src/ai/agents/github_agent.py:9`, `movie_agent.py:9`, `supervisor/main.py:16`). This is the DI seam that
makes tests able to inject a `Mock` supervisor (`src/tests/supervisor/test_main.py:71`).

---

## 4. Implementation Walkthrough

**How SRP plays out across the codebase (module cohesion):**

```mermaid
classDiagram
    class RequestContract
    class SupervisorResultContract
    class AgentResultContract
    class ToolResultContract
    class ErrorContract
    class AppError
    class ValidationAppError
    class ToolAppError
    class AgentAppError
    class InternalAppError
    AppError <|-- ValidationAppError
    AppError <|-- ToolAppError
    AppError <|-- AgentAppError
    AppError <|-- InternalAppError
    ToolResultContract --> ErrorContract
    AgentResultContract --> ErrorContract
    SupervisorResultContract --> ErrorContract
```

- `core/error_codes.py` — **one job**: name the codes (constants).
- `core/exceptions.py` — **one job**: raisable errors that carry a code.
- `core/error_utils.py` — **one job**: translate any exception → `ErrorContract`.
- `core/contracts.py` — **one job**: define the data shapes crossing layers.
- `core/logger.py` / `core/tracing.py` — **one job each**: emit logs / accumulate a trace.

This is high cohesion done well: each `core/` module has a single reason to change.

**Where SRP weakens:** `create_github_issue` (`src/ai/tools/github_tool.py`, ~245 lines) simultaneously:
(1) reads config, (2) loads the DB `Request`, (3) logs, (4) traces, (5) calls the client, (6) maps 7 HTTP status
codes to error codes, (7) writes a `ToolExecution` row. That is *seven* responsibilities in one function — the
most SRP-violating unit in the codebase.

---

## 5. Engineering Reasoning

- **Why functional over OOP?** Python + LangChain/LangGraph are function-and-decorator oriented (`@tool`,
  `@shared_task`). Forcing class hierarchies here would fight the frameworks. The chosen style is idiomatic.
- **Why dataclasses instead of dicts?** They give named fields, defaults, and `asdict()` serialisation
  (`src/ai/api/views.py:88` does `asdict(supervisor_result)`) while staying lightweight. They document the
  contract *in the type*.
- **Why factories everywhere?** LLM-backed objects are expensive and configurable. Factories centralise
  construction and provide the DI seam for testing and for swapping models (the commit "changed llm model"
  shows this seam being used).

---

## 6. Engineering Evaluation

**Strengths**
- `core/` is a model of high cohesion and low coupling — study it as the "good example."
- The `AppError` hierarchy is a clean, minimal use of inheritance (LSP holds: any subclass works in
  `map_exception_to_error_contract`).
- DI seams (`model=None`) are consistently present and *actually used by tests*.

**Weaknesses**
- **`create_github_issue` violates SRP hard.** It mixes I/O, mapping, persistence, and logging. It is testable
  only through heavy mocking. Compare with the *movie* tools, which are cleaner because persistence is absent.
- **Inconsistent OCP.** Adding an agent requires editing the `agents=[...]` list *and* the supervisor prompt
  *and* the `_extract_selected_agent` name-set (`src/ai/supervisor/main.py:71,74`). That is three edit sites —
  the system is not fully open/closed for "add an agent."
- **`document_agent` breaks the DI pattern.** `get_document_agent(model=None, ...)` ignores its `model`
  argument and calls `get_llm()` directly (`src/ai/agents/document_agent.py:7`), unlike its siblings which do
  `model or get_llm()`. A latent inconsistency / mild bug.
- **No Protocols/ABCs.** Duck typing is fine at this scale, but there is no explicit "Tool" or "Agent"
  interface to program against.

**Verdict:** Foundations are solid for the scale. The one unit that genuinely needs refactoring is
`create_github_issue`.

---

## 7. Missing Concepts

- Formal interfaces (`typing.Protocol` / ABCs) for tools and agents.
- Immutability (`@dataclass(frozen=True)`) for the contracts, which are conceptually value objects.
- A shared decorator/helper to remove the massive logging+persistence duplication across tools.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| `Protocol` for tools/agents | **No (for now)** | LangChain's `@tool` already defines the de-facto interface. Adding ABCs would duplicate framework structure. Revisit only if you build a second tool framework. |
| `frozen=True` contracts | **Yes (Low)** | Contracts are value objects and are never mutated after creation; freezing them documents intent and prevents accidental mutation. Cheap, safe. |
| Shared tool decorator (extract logging/persistence) | **Yes (Medium)** | Would fix the SRP violation in `create_github_issue` *and* the inconsistency where document tools skip auditing. High duplication reduction. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | `create_github_issue` does 7 jobs | Extract a `@instrumented_tool` decorator handling log/trace/`ToolExecution`, leaving the function to only call the client + map status | Restores SRP, de-duplicates ~150 lines across tools | Adds one abstraction to learn | High |
| 2 | `get_document_agent` ignores `model` | Change line 7 to `llm_model = model or get_llm()` | Fixes the broken DI seam; makes agent testable with a mock model | None | Medium |
| 3 | Contracts are mutable | `@dataclass(frozen=True)` | Enforces value-object semantics | `frozen` blocks the rare in-place mutation (none exists today) | Low |
| 4 | Adding an agent = 3 edit sites | Central `AGENT_REGISTRY` (name → factory) consumed by supervisor, prompt builder, and extractor | True OCP for agents | Slight indirection | Medium |

---

## 10. Learning Guide

1. Start with **`src/ai/core/contracts.py`** — the simplest, purest file. Learn what a DTO/value object is.
2. Then **`src/ai/core/exceptions.py`** + **`error_codes.py`** + **`error_utils.py`** together — a 3-file lesson
   in cohesion and LSP. Trace how a subclass flows through `map_exception_to_error_contract`.
3. Then **`src/ai/agents/movie_agent.py`** — the cleanest factory + wrapper. See composition (agent = model +
   tools) and the DI seam (`model or get_llm()`).
4. Then compare **`src/ai/agents/document_agent.py`** — spot the *missing* `model or` and reason about why it's
   a bug.
5. Finally **`src/ai/tools/github_tool.py`** — the anti-example. List every responsibility the function has;
   this teaches SRP by contrast far better than a clean file would.

---

## 11. Interview Perspective

**Q: "Do you use OOP or functional style, and why?"**
> "Mostly functional with targeted OOP. Tools are functions (LangChain's `@tool` decorator), agents and the
> supervisor are built by factory functions, and I only reach for classes where they earn their keep:
> `GitHubClient` encapsulates a connection-pooled HTTP client, `TraceContext` accumulates state, and `AppError`
> is a tiny inheritance hierarchy that pre-binds error codes. The dataclasses in `core/contracts.py` are value
> objects. I let the frameworks' idioms lead rather than imposing class hierarchies."

**Q: "Point to a SOLID violation in your own code and how you'd fix it."**
> Show `create_github_issue`: seven responsibilities. Fix: extract an `@instrumented_tool` decorator so the
> function only calls the client and maps status codes. This is a strong answer because it's self-critical and
> concrete.

**Talking points:** composition tree vs inheritance tree; DI seams via `model=None`; cohesion of `core/`.

---

## 12. Future Evolution

```text
Current:    Functions + dataclasses + factories. Duck-typed tools/agents.
   ↓
Growth:     Extract a tool-instrumentation decorator; introduce an AGENT_REGISTRY for true OCP;
            freeze contracts.
   ↓
Enterprise: Formal Protocols for Tool/Agent; a plugin system where agents are discovered, not
            hardcoded; contract versioning with schema evolution.
```

**Why/when:** the 3-edit-sites-to-add-an-agent problem is invisible with 3 agents and painful with 30. The
registry refactor becomes worthwhile precisely when agents are contributed by different people.
