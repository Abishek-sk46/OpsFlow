# 10 — Architecture

## 1. Phase Overview

This phase steps all the way back to the **whole system's structure**: its modules, their boundaries, the
direction of dependencies, and how the pieces are organised into a coherent shape. Where `05` looked at objects
and `06` at runtime processes, this document is about **static structure** — the package layout and the
dependency graph — and whether that structure is sound.

The architecture is a **layered, contract-mediated modular monolith** built as a Django project (`neurocore`)
with a dedicated `ai` app that houses the entire orchestration engine.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Layered architecture | ✅ | `api → supervisor → agents → tools → clients` |
| Modular monolith (Django apps) | ✅ | `ai`, `documents`, `neurocore`, plus `tmdb`, `mypermit` modules |
| Cross-cutting core module | ✅ | `ai/core/` (contracts, errors, logging, tracing, llm) |
| Contract-mediated boundaries | ✅ | `ai/core/contracts.py` used across all layers |
| Separation of domain vs infrastructure | ✅ | `documents` (domain) vs `ai` (engine) vs `neurocore` (config) |
| Dependency inversion at edges | ⚠️ | DI seams exist; concrete imports still present |
| Clear ownership of external services | ✅ | `tmdb/`, `mypermit/`, `tools/clients/` isolate externals |
| Explicit module dependency rules (enforced) | ❌ | No import-linter / boundary enforcement |
| Bounded contexts / service split | ❌ | Single deployable (appropriate at this scale) |

---

## 3. Evidence — the module map

```text
src/
├── neurocore/            ← project config (settings, urls, wsgi/asgi, celery)
├── ai/                   ← the orchestration engine (the heart)
│   ├── api/              ← HTTP boundary (views, serializers, urls)
│   ├── supervisor/       ← routing/orchestration (run_supervisor)
│   ├── agents/           ← ReAct agents (document, movie, github)
│   ├── tools/            ← capabilities (documents, movie_discovery, github_tool)
│   │   └── clients/      ← raw external I/O (github_client)
│   ├── core/             ← cross-cutting: contracts, errors, logging, tracing, llm
│   ├── tasks.py          ← Celery task(s)
│   └── models.py         ← audit persistence (Request/Response/ToolExecution)
├── documents/            ← domain app: Document model + admin
├── tmdb/                 ← TMDB API client module
└── mypermit/             ← Permit.io client module
```

---

## 4. Implementation Walkthrough — the dependency graph

```mermaid
flowchart TD
    subgraph neurocore[neurocore: config]
      SET[settings] --> URLS[urls]
      CEL[celery.py]
    end
    API[ai.api] --> SUP[ai.supervisor]
    API --> CORE[ai.core]
    API --> MODELS[ai.models]
    SUP --> AGENTS[ai.agents]
    SUP --> CORE
    SUP --> MODELS
    SUP --> TASKS[ai.tasks]
    AGENTS --> TOOLS[ai.tools]
    AGENTS --> CORE
    TOOLS --> CLIENTS[ai.tools.clients]
    TOOLS --> CORE
    TOOLS --> MODELS
    TOOLS --> DOCS[documents.models]
    TOOLS --> PERMIT[mypermit]
    TOOLS --> TMDB[tmdb]
    TASKS --> AGENTS
    CLIENTS --> HTTPX[httpx]
    CORE --> LLMEXT[langchain_openai]
```

**Dependency direction (the important property):** dependencies flow **downward and inward** —
`api → supervisor → agents → tools → clients` — and *everything* depends on `core` (the shared kernel). `core`
depends on nothing internal except within itself. This is a healthy layered shape: the stable, abstract module
(`core`) is depended upon; the volatile, concrete modules (agents/tools/clients) do the depending.

**Key boundaries that hold:**
- `documents` (domain) knows *nothing* about `ai` — the AI engine reaches into `documents.models`, not the
  reverse. Domain is independent of engine. Good.
- External services are quarantined: `tmdb/`, `mypermit/`, and `tools/clients/` are the *only* places raw
  external I/O happens. Swapping GitHub for GitLab means touching `clients/` + `github_tool.py`, nothing else.
- `core/contracts.py` is the lingua franca — no layer passes another layer's native objects.

**Boundaries that leak or blur:**
- `tools` depends on **both** `documents.models` *and* `ai.models` *and* `mypermit` *and* `tmdb` — the tools
  layer is the busiest hub and the most coupled. This is where a boundary-enforcement rule would help.
- `supervisor` imports `tasks` (Celery), and `tasks` imports back into `agents` — a small cycle-ish coupling
  between orchestration and the worker layer that reflects the double-execution design (see `11`).

---

## 5. Engineering Reasoning

- **Why a modular monolith, not microservices?** At this scale — one team, one product, modest traffic — a
  single deployable with clean internal modules gives 90% of the benefit (separation, testability) with none of
  the distributed-systems cost. This is the correct architecture for the project's size.
- **Why a dedicated `ai` app with sub-packages?** The orchestration engine has real internal structure
  (API/orchestration/agents/tools/clients). Packaging it as one Django app with sub-packages keeps that
  structure explicit without fragmenting it across apps prematurely.
- **Why isolate `tmdb`/`mypermit` as top-level modules?** They are *integrations*, not domain — keeping them
  separate signals "this is a seam to an external system" and makes them independently replaceable/mockable.
- **Why the `core` kernel?** Cross-cutting concerns (contracts, errors, logging, tracing, LLM construction) are
  needed by every layer; centralising them prevents duplication and creates the shared vocabulary that keeps the
  layers decoupled.

---

## 6. Engineering Evaluation

**Strengths**
- **The dependency direction is correct** — inward toward a stable `core`, with domain (`documents`)
  independent of the engine (`ai`). This is the single most important architectural property, and it holds.
- **External integrations are well quarantined** — a model example of "keep the outside world at the edges."
- **The layering is legible** — a newcomer can guess where code lives from the package names, which is a strong
  signal of good architecture.
- **Right-sized** — a modular monolith is the appropriate choice; there is no premature microservice sprawl.

**Weaknesses / risks**
- **The `tools` layer is a coupling hub.** It reaches into four different modules (two model layers, Permit,
  TMDB). It works, but it's the most fragile boundary and the natural candidate for the tool-instrumentation
  decorator + a thin data-access seam (cross-ref `05`).
- **`supervisor ↔ tasks ↔ agents` coupling** encodes the double-execution design into the *architecture*, not
  just the code. The worker re-entering the agent layer is an architectural smell, not only a bug.
- **No enforced boundaries.** Nothing stops a future contributor from importing `ai.supervisor` inside a tool,
  inverting the layering. An import-linter rule (or even a documented rule) would protect the structure.
- **Config module concerns bleed** (`settings.py` reads keys twice, mixes decouple + `load_dotenv`) — a minor
  architectural untidiness at the config edge.
- **`documents` app is thin/asymmetric** — it owns the `Document` model but its `views.py`/`tests.py` are empty
  stubs; all document logic lives in `ai/tools`. That's a deliberate choice (AI-driven access) but means the
  domain app is a model-only module, which is worth noting.

**Verdict:** The macro-architecture is genuinely good and appropriately sized. The weak spots are all at the
`tools` hub and the `supervisor/tasks` coupling — localised, fixable, and already flagged in earlier phases.

---

## 7. Missing Concepts

- Enforced module-boundary rules (import-linter / architecture tests).
- A thin data-access layer between tools and the ORM (to reduce the `tools` hub coupling).
- A documented dependency rule ("nothing imports upward").
- Explicit separation of the async worker's agent invocation from the sync orchestration.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| Import-linter boundary rules | **Yes (Low)** | Cheap to add, protects the (currently good) layering from future erosion. High value-per-effort for a growing team. |
| Data-access seam under `tools` | **No (for now)** | Only a handful of simple queries exist; the abstraction wouldn't earn its cost yet. Revisit if data logic grows. |
| Decouple worker from sync agent path | **Yes (High)** | This is the architectural expression of the double-execution fix — the worker should be the *only* place the GitHub agent runs. |
| Documented dependency rule | **Yes (Low)** | This handbook is a start; a one-paragraph rule in the repo README makes it durable. |
| Split into services | **No** | Nothing about the current scale justifies distributed-systems overhead. Firmly not now. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | `supervisor → tasks → agents` re-entry | Make the worker the sole runner of `github_agent`; remove it from the sync graph | Fixes double-execution at the architectural level | Routing restructure | High |
| 2 | No boundary enforcement | Add `import-linter` contract: layers may only import downward + `core` | Preserves the good layering | Config + CI to maintain | Medium |
| 3 | `tools` hub coupling | Extract a small `documents` data-access helper reused by tools | Reduces the hub's fan-out | One indirection | Low–Medium |
| 4 | Config untidiness | Single config source in `settings.py` | Cleaner config edge | Careful settings edit | Low |

---

## 10. Learning Guide

1. **Draw the tree** from `src/` yourself before reading further — predict what each package does from its name.
   Then check against the module map above. The fact that you *can* predict is the architecture working.
2. **`src/ai/core/`** — the kernel everything depends on. Understand why these five concerns are centralised.
3. **`src/ai/api/views.py` → `supervisor/main.py` → `agents/*` → `tools/*` → `tools/clients/*`** — trace one
   import chain downward and confirm nothing imports upward.
4. **`src/documents/`** — see a domain module that the engine depends on but that depends on nothing in `ai`.
   This inversion (engine → domain, never the reverse) is the key architectural lesson.
5. **`src/tmdb/` and `src/mypermit/`** — see how external integrations are quarantined at the edges.
6. Finally, **`ai/tasks.py` + `ai/supervisor/main.py`** together — spot the `supervisor → tasks → agents`
   coupling and understand why it's an architectural smell (leads into `11`).

---

## 11. Interview Perspective

**Q: "Describe your architecture and why you chose it."**
> "A contract-mediated, layered modular monolith. A Django project (`neurocore`) holds config; a dedicated `ai`
> app holds the orchestration engine, structured into api → supervisor → agents → tools → clients, with a `core`
> kernel of cross-cutting concerns. Domain (`documents`) and external integrations (`tmdb`, `mypermit`) are
> separate modules. Dependencies flow inward toward the stable `core`, and the domain never depends on the
> engine. It's a monolith because at this scale that's the right trade-off — clean modules without distributed
> complexity."

**Q: "How do you keep the layers from tangling?"**
> "Contracts as boundaries, a shared `core` kernel, and a strict downward dependency direction. Today it's
> enforced by convention; I'd add an import-linter rule to make it automatic as the team grows."

**Q: "What's the weakest part of the structure?"**
> "The `tools` layer is a coupling hub, and the `supervisor → tasks → agents` re-entry bakes the GitHub
> double-execution into the architecture. I'd make the Celery worker the *only* place the GitHub agent runs,
> which fixes the bug and cleans the boundary simultaneously."

---

## 12. Future Evolution

```text
Current:    Contract-mediated layered modular monolith. Good dependency direction. tools hub coupling;
            supervisor/tasks re-entry.
   ↓
Growth:     Enforce boundaries (import-linter); make the worker the sole GitHub-agent runner; optional
            data-access seam under tools.
   ↓
Enterprise: Extract orchestration and/or high-traffic agents into independently deployable services behind
            an internal API/message bus; per-service data ownership; a shared contracts package published
            and versioned across services.
```

**Why/when:** boundary enforcement matters as soon as multiple contributors touch the code. A service split
matters only when a component needs to scale, deploy, or fail independently of the rest — none do yet, so the
monolith remains the right answer.
