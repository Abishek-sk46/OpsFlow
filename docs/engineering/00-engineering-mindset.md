# 00 — Engineering Mindset

## 1. Phase Overview

Before any code, engineering is about **judgment under constraints**: what to build, what quality attributes
matter, what debt to accept on purpose, and how to keep a system changeable. This phase looks at the *thinking*
visible in this codebase — the requirements it implicitly encodes, the quality attributes it optimises for, and
the technical debt it knowingly (and unknowingly) carries.

This project is a **learning/portfolio-stage backend built incrementally in phases** (visible in the git
history: "phase 1 ended", "phase 2 ended", "Error Model + Logging/Tracing phase done", "Tests + reliability",
"real github external integration", "chnage sqlite to postgres phase :Persistence Hardening", "background
workers celery + redis"). The mindset is therefore **iterative capability-building**, not shipping a fixed
product.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Clear requirement encoded as a single job ("route a message to the right agent") | ✅ | `src/ai/supervisor/main.py` |
| Quality attribute: **observability** (structured logs + traces) | ✅ | `src/ai/core/logger.py`, `src/ai/core/tracing.py` |
| Quality attribute: **reliability** (structured errors, try/except at every layer) | ✅ | `src/ai/core/error_utils.py`, `src/ai/tools/github_tool.py` |
| Quality attribute: **changeability** (typed contracts as seams) | ✅ | `src/ai/core/contracts.py` |
| Quality attribute: **testability** (layers mockable at boundaries) | ✅ | `src/tests/**` |
| Incremental delivery / phased roadmap | ✅ | git commit history |
| Deliberate technical debt (dev secrets, `DEBUG=True`) | ⚠️ | `src/neurocore/settings.py` |
| Explicit non-functional requirement: **scalability of slow work** (async GitHub) | ✅ | `src/ai/tasks.py`, `src/ai/supervisor/main.py:118` |
| Requirements traceability document | ❌ | not implemented (no spec/ADR files under `src/`) |
| Defined SLAs / quality gates in CI | ❌ | no CI config present |

---

## 3. Evidence

- **The system's core requirement** is expressed in the supervisor prompt at `src/ai/supervisor/main.py:25-38`:
  route documents → `document_agent`, movies → `movie_agent`, and always summarise results in plain language.
- **Observability as a first-class concern**: `log_event(...)` is called at *every* state transition
  (`request_received`, `supervisor_called`, `agent_selected`, `tool_started`, `tool_succeeded`,
  `tool_failed`, `supervisor_failed`, `task_dispatched`, `task_started`, `task_completed`). See
  `src/ai/api/views.py`, `src/ai/supervisor/main.py`, `src/ai/tools/github_tool.py`, `src/ai/tasks.py`.
- **Reliability as a concern**: every tool and the supervisor wrap execution in `try/except` and convert
  failures into an `ErrorContract` rather than leaking a stack trace (`src/ai/core/error_utils.py`).
- **Deliberate debt**: `src/neurocore/settings.py:24` ships an insecure default `SECRET_KEY`; line 27 defaults
  `DEBUG=True`; lines 88-97 hardcode `postgres/postgres` DB credentials. This is *acceptable* for a local
  learning project and *unacceptable* for production — the mindset trade-off is explicit in the comments
  ("SECURITY WARNING: ...").

---

## 4. Implementation Walkthrough (how the mindset shows up in flow)

Trace a single request and notice how many *non-feature* concerns the code chooses to handle:

1. `AgentQueryAPIView.post` (`src/ai/api/views.py`) generates a `request_id`, opens a `TraceContext`, and logs
   `request_received` **before** doing any work. → *Observability-first mindset.*
2. It validates input with a serializer and returns a **structured** 400 (not a raw Django error). →
   *Contract-stability mindset.*
3. It persists a `Request` row *before* calling the supervisor. → *Auditability mindset — every request is
   recorded even if processing later fails.*
4. `run_supervisor` wraps the whole orchestration in `try/except` and always returns a
   `SupervisorResultContract`, never raises to the caller. → *"The boundary never leaks" mindset.*

The engineering signal: roughly **half the code in the hot path is not about answering the user** — it is about
knowing what happened, recording it, and failing predictably. That ratio is the mindset.

---

## 5. Engineering Reasoning

Why invest so heavily in observability and contracts for a small project?

- **AI systems are non-deterministic.** An LLM router may pick the wrong agent; a tool may get malformed
  arguments. You cannot debug a non-deterministic system without a trace of what it decided and why. The
  `TraceContext` (returned in every API response under `meta.steps`) is the reasoning: *make the black box
  narrate itself.*
- **Contracts create seams for change.** Because every layer returns a dataclass (`RequestContract`,
  `SupervisorResultContract`, `AgentResultContract`, `ToolResultContract`), any layer can be swapped or tested
  in isolation. This is the changeability bet.
- **Phased delivery** keeps each commit shippable and reviewable — the roadmap (persistence → errors → tests →
  external integration → async) is a classic "walking skeleton, then harden" strategy.

---

## 6. Engineering Evaluation

**Strengths**
- Observability and error handling are *disproportionately mature* for the project size — a genuinely good
  habit to learn from.
- Contracts give the codebase a clear "spine" that a newcomer can follow.
- Incremental git history is a textbook example of building capability in reviewable slices.

**Weaknesses / risks**
- **Debt is real, not just cosmetic.** `DEBUG=True` by default + no `ALLOWED_HOSTS` + hardcoded secrets means
  the "mindset" tolerates security debt that would block any production deploy (see `08-security.md`).
- **No quality gates.** There is no CI, no coverage threshold, no lint config in the repo. The reliability
  mindset is enforced by discipline, not automation — fragile as the team grows.
- **Inconsistency reveals gaps in the mindset.** Document tools persist *no* `ToolExecution` audit row, while
  the GitHub tool persists one — the auditability principle is applied unevenly (`src/ai/tools/documents.py`
  vs `src/ai/tools/github_tool.py`). A mature mindset would apply the principle uniformly or consciously
  decide not to.

**Trade-off verdict:** For a learning project, the balance is *good*. The observability investment pays off
every time you debug an agent-routing mistake. The security debt is acceptable **only** because this is not
deployed publicly.

---

## 7. Missing Concepts

- Architecture Decision Records (ADRs) — no record of *why* Postgres replaced SQLite, or why Celery was added.
- Requirements/spec document co-located with code.
- Defined non-functional targets (latency budget, throughput, error-rate SLO).
- A "definition of done" / quality gate (CI pipeline).

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| ADRs | **Yes (Low effort, High value)** | The git history *already* narrates phases; formalising 4–5 ADRs (why Postgres, why Celery, why contracts, why Permit) would make the "why" durable and is nearly free. |
| CI with tests + lint | **Yes (Medium)** | The reliability mindset is undermined by manual test runs. A single GitHub Actions workflow running `pytest` would protect the existing 20+ tests. High leverage. |
| Formal SLOs | **No (for now)** | There are no real users and no latency budget to defend. Defining SLOs now would be ceremony without signal. Revisit when the system is deployed. |
| Requirements doc | **Partially** | The supervisor prompt *is* the living spec for routing. A short `REQUIREMENTS.md` would help, but do not duplicate what the prompt already states. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Priority |
|---|---|---|---|---|
| 1 | Debt implicit in comments | Add a top-level `docs/engineering/` ADR log (this handbook is a start) | Makes the "why" survive turnover | High |
| 2 | No CI | Add `.github/workflows/test.yml` running `pytest` on push | Automates the reliability mindset | High |
| 3 | Uneven auditability (`ToolExecution` only for GitHub) | Decide: audit all tools or none, and document the choice | Consistency is a mindset signal | Medium |
| 4 | `DEBUG=True` default | Default to `False`, opt into debug via env | Aligns default with safe posture | Medium (High if ever deployed) |

---

## 10. Learning Guide

Study the mindset in this order:

1. **`git log --oneline`** — read the commit history as a roadmap. Notice each commit is a *capability*, not a
   file dump. This is the delivery mindset.
2. **`src/ai/api/views.py`** — count how many lines are logging/tracing/persistence vs. business logic. That
   ratio *is* the observability mindset.
3. **`src/ai/core/contracts.py`** — five tiny dataclasses. Ask: "why would someone add these instead of passing
   dicts?" The answer is the changeability mindset.
4. **`src/neurocore/settings.py`** — read the `SECURITY WARNING` comments. This is the *deliberate debt* mindset:
   knowing a shortcut is a shortcut.
5. **`src/TESTING.md`** — read its "Purpose" section: "verify confidence and correctness in the current backend,
   not to add new features." That sentence is the reliability mindset in one line.

---

## 11. Interview Perspective

**Q: "How did you decide what quality attributes to prioritise?"**
> "It's an AI orchestration backend, so the two riskiest attributes are *observability* and *reliability* — LLM
> routing is non-deterministic, so I made every layer emit a structured `log_event` and accumulate a
> `TraceContext` that's returned to the client in `meta.steps`. I paired that with a structured error model
> (`ErrorContract` + `map_exception_to_error_contract`) so no layer ever leaks a stack trace. I consciously
> deferred security hardening (secrets, `DEBUG`) because it's not deployed — that's documented debt, not an
> oversight."

**Q: "Where did you take on technical debt on purpose?"**
> Point at `settings.py` — dev secret key, `DEBUG=True`, hardcoded DB creds — and explain it's a local learning
> system. Then show maturity by naming the *uneven* debt you'd fix first: `ToolExecution` auditing exists only
> for GitHub, so observability is inconsistent.

**Talking points:** phased delivery (git history), observability ratio, contracts as changeability seams,
debt-as-decision.

---

## 12. Future Evolution

```text
Current:   Discipline-enforced quality. Mindset lives in the author's head + commit messages.
   ↓
Growth:    ADRs + CI quality gates encode the mindset so new contributors inherit it.
   ↓
Enterprise: SLOs, error budgets, on-call runbooks, and architecture review boards make the
            mindset an organisational process, not an individual habit.
```

**When it becomes necessary:** the moment a *second* engineer joins, undocumented "why" becomes the top source
of friction — that is when ADRs and CI stop being optional. SLOs become necessary only when there is a real
user whose experience you are contractually defending.
