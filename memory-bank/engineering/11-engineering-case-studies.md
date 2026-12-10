# 11 — Engineering Case Studies

## 1. Phase Overview

This is the capstone. It revisits the **most instructive real decisions and defects** in the codebase — the
ones worth studying not because they are perfect, but because they teach a durable engineering lesson. Each case
study is anchored in specific files and lines, states the decision, evaluates it honestly, and extracts the
lesson. Read this document *after* the others; it assumes their vocabulary.

The six case studies:

1. The GitHub path that executes twice (a distributed-systems correctness bug)
2. Contracts as boundaries (a decision that paid off)
3. The sync-over-async bridge (right intent, fragile execution)
4. Advanced authorization on top of no authentication (a security anti-pattern)
5. The schema-hardening migration (evolving a design in production-safe steps)
6. The uniform response envelope (a small API decision with large payoff)

---

## 2. Case Study 1 — The GitHub Agent That Runs Twice

**The decision.** The GitHub path should be asynchronous: return `202 Accepted` fast, do the slow issue
creation in a Celery worker.

**What the code actually does** (`src/ai/supervisor/main.py`):
```python
response = supervisor.invoke({"messages": [("user", request.message)]}, config={...})  # (A) runs the FULL graph
final_message   = _extract_final_message(response)
selected_agent  = _extract_selected_agent(response)

if selected_agent == "github_agent":                     # (B) detected AFTER the graph already ran
    task = execute_github_issue_task.delay({...})        # (C) dispatch Celery → run_github_agent → create_issue AGAIN
    return SupervisorResultContract(status="accepted", ...)
```

The subtlety: the supervisor graph **contains `github_agent`** (`get_supervisor(agents=[..., get_github_agent()])`).
So at step **(A)**, if the LLM routes to GitHub, the ReAct agent *already calls `create_github_issue`* and
creates the issue. Only *afterwards*, at **(B)**, does the code notice `selected_agent == "github_agent"` and, at
**(C)**, dispatch a Celery task that runs `run_github_agent` — which calls `create_issue` **a second time**
(`tasks.py:35` → `github_agent.py:39`).

```mermaid
sequenceDiagram
    participant SUP as Supervisor.invoke (A)
    participant GA as github_agent (in graph)
    participant GH as GitHub API
    participant CEL as Celery task (C)
    participant GA2 as github_agent (worker)
    SUP->>GA: route to github_agent
    GA->>GH: create_issue  ✅ issue #1 created
    SUP->>SUP: selected_agent == github_agent (B)
    SUP->>CEL: delay(payload)
    CEL->>GA2: run_github_agent
    GA2->>GH: create_issue  ⚠️ issue #2 created (duplicate)
```

**Evaluation.** This is a classic **"detect-after-the-fact"** async bug. The async dispatch happens *after* the
synchronous work it was meant to replace has already occurred. Consequences:
- **Duplicate side effects** (two GitHub issues) — the worst kind of bug because it's a *write*, not a read.
- **Double cost** (two full agent runs: 2× LLM tokens, 2× API calls) — a performance regression hidden in a
  correctness bug (cross-ref `09`).
- It only *sometimes* manifests: the LLM might not always call the tool, and the sync run's result is discarded,
  so the duplication is easy to miss in casual testing — which is exactly why it survived.

**The fix (three options, in order of cleanliness):**
1. **Route before invoke.** Detect GitHub intent *before* running the graph and dispatch to Celery instead of
   invoking — so the agent runs *only* in the worker.
2. **Exclude `github_agent` from the synchronous graph.** Keep it worker-only; the supervisor routes to it by
   dispatching, never by invoking.
3. **Add an idempotency key** (e.g. hash of repo+title+request_id) so a duplicate `create_issue` is a no-op.
   This is defense-in-depth even after (1) or (2).

**The lesson.** *Asynchronous offloading must intercept work before it happens, not after.* If your "make it
async" code runs after the synchronous version already executed, you haven't moved the work — you've duplicated
it. Always ask: "at the moment I dispatch to the worker, has the thing I'm dispatching already run?"

---

## 3. Case Study 2 — Contracts as Boundaries (A Decision That Paid Off)

**The decision.** Define five dataclasses (`src/ai/core/contracts.py`) and make *every* layer speak only in
them: `RequestContract` in, `SupervisorResultContract` out, `ToolResultContract`/`AgentResultContract`/`ErrorContract`
between.

**Why it paid off.** Trace the payoffs across the codebase:
- **Testability.** `test_query_endpoint.py` mocks `run_supervisor` to return a `SupervisorResultContract` and
  asserts the HTTP mapping — *without any LLM, DB, or network*. The contract is the mock boundary.
  `test_main.py` injects a `Mock` supervisor the same way. This is only possible because the seams are typed
  objects, not ad-hoc dicts.
- **Serialisation for free.** `views.py:88` does `asdict(supervisor_result)` — the contract *is* the API
  envelope. One definition serves the domain and the wire.
- **Changeability.** Swapping the LLM model (commit "changed llm model") or adding the async branch didn't
  change the contract, so the API stayed stable.
- **Error uniformity.** `ErrorContract` is reused by tools, agents, the supervisor, *and* the DB
  (`Response.error_code`/`error_message` mirror it) — one error shape, everywhere.

**Evaluation.** For a system this size, plain dicts would have "worked." But the contracts turned implicit,
undocumented shapes into explicit, testable, serialisable ones at trivial cost (five tiny dataclasses). This is
the highest return-on-effort decision in the project.

**The one weakness.** The contract convention is applied *unevenly* at the tool layer — document tools return
raw dicts while movie/GitHub tools return `ToolResultContract` (cross-ref `05`). The lesson's corollary: *a
boundary convention is only valuable if it's applied consistently.*

**The lesson.** *Cheap, explicit contracts at layer boundaries buy you testability, serialisation, and
changeability all at once.* The seam is the unit of decoupling — invest in it.

---

## 4. Case Study 3 — The Sync-Over-Async Bridge

**The decision.** Give `GitHubClient` a shared, pooled `httpx.AsyncClient` for non-blocking, connection-reused
I/O — but expose a **synchronous** `create_issue` because the callers (LangChain tools, Celery task) are sync.

**The code** (`src/ai/tools/clients/github_client.py`):
```python
_client = httpx.AsyncClient(timeout=5)   # class-level: shared across all instances & calls

def create_issue(self, repo, title, body):
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    if loop.is_running():
        return asyncio.run(self._create_issue_async(repo, title, body))   # fallback
    else:
        return loop.run_until_complete(self._create_issue_async(...))
```

**Evaluation.** The *intent* is textbook-correct (pool connections, don't block, bound with a timeout), and it
was a deliberate performance pass with a stress test (`test_concurrency.py`). But the *execution* is fragile:
- The shared `_client` is created once and **bound to the event loop that first uses it**. `asyncio.run(...)`
  creates a *new* loop each call; using a client bound to a different loop can raise
  `RuntimeError: ... attached to a different loop`.
- `get_event_loop()` + `run_until_complete` vs `asyncio.run` is chosen at runtime based on `loop.is_running()`,
  which behaves differently under the Django dev server vs Celery vs a thread pool (`test_concurrency.py` spawns
  raw threads).
- The net effect: the promised concurrency may not materialise, and under some execution contexts the call can
  error or serialise — the abstraction over-promises relative to what the bridge reliably delivers.

**The fix.** Either (a) go **async-native** end-to-end (async tool → async agent path), or (b) keep it simple
with `asyncio.run(self._create_issue_async(...))` per call and drop the class-level shared client (create the
client *inside* the coroutine so it binds to that call's loop). Option (b) sacrifices some pooling for
correctness — usually the right trade at this scale.

**The lesson.** *Bridging async and sync is where subtle concurrency bugs live.* A shared async resource
(client, connection, loop) has hidden affinity to the loop that created it. When you can't go async all the way,
prefer the boring, correct bridge (`asyncio.run` per call) over a clever one whose behaviour depends on the
execution context.

---

## 5. Case Study 4 — Advanced Authorization on Top of No Authentication

**The decision.** Enforce fine-grained, externalised authorization on document operations via Permit.io — a
genuinely advanced pattern (`permit.check(user_id, action, "document")` for read/create/update/delete, plus
`owner_id` scoping on every query).

**The flaw.** The API has **no authentication**, and `user_id` is taken from the **request body**
(`serializers.py` → `RequestContract` → `config.configurable` → `permit.check`). So the *identity* being
authorized is chosen by the caller.

```mermaid
flowchart LR
    A[Attacker sends user_id=VICTIM] --> B[No AuthN — trusted as-is]
    B --> C[permit.check VICTIM, read, document]
    C -->|policy allows VICTIM| D[filter owner_id=VICTIM]
    D --> E[Victim's documents returned]
```

**Evaluation.** This is the instructive part: **a strong control built on a broken foundation provides little
security.** The Permit integration is real, well-implemented, and consistently applied — and almost entirely
undermined by the missing authentication layer beneath it (a textbook **broken object-level authorization /
IDOR**). It's a perfect illustration that security is a *chain*: the sophistication of the strongest link
(Permit) is capped by the weakest link (spoofable identity).

Most likely this is **phase ordering** — the roadmap reached "authorization" (Permit) before "authentication"
(edge auth). That's a defensible *learning* order but a dangerous *deployment* state, and the two must not be
confused.

**The fix.** Authenticate the API (even a simple token) and derive `user_id` from the authenticated principal —
never from the payload. Only then does the Permit layer become meaningful. (Full treatment in `08-security.md`.)

**The lesson.** *Authorization without authentication is a locked door with the key taped to it.* Always follow
the identity: if the thing you're authorizing is attacker-controlled, the authorization is theatre. Build (or at
least stub) authentication before, or alongside, authorization — not after.

---

## 6. Case Study 5 — The Schema-Hardening Migration

**The decision.** Migration `0002` (`src/ai/migrations/0002_rename_error_response_error_message_and_more.py`)
evolves the audit schema *after* the tables already existed, to align them with the newly-introduced
`ErrorContract`.

**What it did:**
- Renamed `Response.error → error_message` and `ToolExecution.error → error_message`.
- **Removed** `Response.output_text` (plain text) and **added** `output_data` (`JSONField`).
- Added `error_code` (structured) and `status` to `Response`; added `error_code` to `ToolExecution`.
- Changed `Request.status` default to `pending`.

**Evaluation.** This is a small but excellent teaching artifact: it shows a schema **maturing from plain-text
storage to structured, contract-aligned columns** in a single reviewable migration, in lockstep with the
application-level introduction of the error model. The database and the domain model evolved *together* — the DB
change (`error_code`, `output_data` JSON) is the persistence mirror of the code change (`ErrorContract`,
structured `output_data`).

**The caveat worth naming.** The migration `RemoveField(output_text)` + `AddField(output_data)` is a
**destructive, non-reversible data change** — any existing `output_text` values are dropped, not migrated into
`output_data`. On an empty dev DB that's fine; on a table with real rows it would lose data. A production-grade
version would add the new column, backfill from the old, then remove the old in a later migration.

**The lesson.** *Schema evolves with the code, and migrations are where that evolution is made safe — or
unsafe.* Structured columns (`error_code`, JSON `output_data`) beat catch-all text for anything you'll later
query. And every `RemoveField`/type change is a data-migration decision: on real data, backfill before you drop.

---

## 7. Case Study 6 — The Uniform Response Envelope

**The decision.** Every API response — success, failure, or async-accepted — has the identical shape
(`status`, `selected_agent`, `result`, `error`, `meta`), produced by `asdict(SupervisorResultContract)` plus a
merged trace (`views.py:88-113`).

**Evaluation.** This is a small decision with outsized payoff:
- **Clients are trivial and stable.** Read `status`; then read `result` or `error`. No shape-sniffing.
- **Errors are first-class data** (`error.code`, `error.details`), not just an HTTP status.
- **Every response is self-debugging** via `meta.request_id` + `meta.steps` — invaluable for a
  non-deterministic AI backend.
- **Adding an agent never changes the envelope** — the contract is closed to that kind of change.

**The blemish.** The *status-code* mapping around this otherwise-clean envelope is inconsistent: an internal
supervisor failure returns **HTTP 400** (`views.py:110-111`), which mislabels a server error as a client error
(cross-ref `03`). The envelope is right; the HTTP semantics around it need a fix.

**The lesson.** *A uniform response envelope is one of the cheapest, highest-leverage API decisions you can
make* — but the envelope and the HTTP status code must tell the *same* story. Getting the body right while the
status code lies is a half-win.

---

## 8. Cross-Cutting Lessons (Synthesis)

| Lesson | Where it showed up | Transferable rule |
|---|---|---|
| Offload *before* work happens | Case 1 (double GitHub) | Intercept at dispatch, not after invoke |
| Invest in boundary contracts | Case 2 | The seam is the unit of decoupling |
| Async/sync bridges hide concurrency bugs | Case 3 | Prefer the boring correct bridge |
| Follow the identity | Case 4 | AuthZ is capped by AuthN |
| Schema evolves with code; migrations make it (un)safe | Case 5 | Backfill before you drop |
| Envelope and status code must agree | Case 6 | Body + HTTP semantics tell one story |
| Apply conventions *consistently* | Cases 2 & the `ToolExecution`/return-type inconsistencies | A half-applied convention is a trap |

---

## 9. Learning Guide

Study the cases in this order for maximum payoff:

1. **Case 2 (contracts)** and **Case 6 (envelope)** first — the two "good decisions." They give you the positive
   patterns to recognise.
2. **Case 5 (migration)** — a mostly-good decision with one sharp caveat (destructive change). Teaches nuance.
3. **Case 3 (async bridge)** — right intent, fragile execution. Teaches that intent ≠ correctness.
4. **Case 1 (double execution)** and **Case 4 (authz without authn)** last — the two most serious defects. By
   now you have the context to fully appreciate *why* they're serious and how to fix them.

For each: open the cited file, reproduce the reasoning yourself, then write the fix. The defects are better
teachers than the successes — they show the gap between "works in a demo" and "correct."

---

## 10. Interview Perspective

**Q: "Tell me about a bug you're proud of finding / would fix."**
> Use **Case 1**: "My GitHub path was meant to be async via Celery, but the supervisor graph already contained
> the GitHub agent, so `supervisor.invoke` created the issue synchronously — *then* I dispatched a Celery task
> that created it again. Duplicate writes and double LLM cost. The root cause is dispatching async work *after*
> the sync work already ran. The fix is to route to the worker before invoking, exclude the agent from the sync
> graph, and add an idempotency key as defense in depth." This answer demonstrates distributed-systems
> reasoning and self-critique — exactly what senior interviews probe for.

**Q: "Tell me about a design decision you'd defend."**
> Use **Case 2 (contracts)** or **Case 6 (envelope)**: cheap, explicit, and they bought testability,
> serialisation, and stability simultaneously.

**Q: "Where's your biggest security risk?"**
> Use **Case 4**: advanced authorization undermined by missing authentication — and explain the chain-is-only-
> as-strong-as-its-weakest-link reasoning.

---

## 11. Should These Actually Be Fixed? (Prioritised)

| Case | Fix now? | Priority | Rationale |
|---|---|---|---|
| 1 — Double execution | **Yes** | **Critical** | Duplicate *writes* + double cost. Correctness bug on a side-effecting path. |
| 4 — AuthZ without AuthN | **Yes (before any deploy)** | **Critical** | Broken access control; nullifies the security investment. |
| 3 — Async bridge | **Yes** | High | Real correctness risk under Celery/threads; the fix is simple. |
| 6 — Status-code mapping | **Yes** | Medium | Small change; fixes monitoring/semantics. |
| 5 — Destructive migration | **Pattern noted** | Low | Harmless on current data; adopt backfill-before-drop going forward. |
| 2 — Contract inconsistency | **Yes** | Medium | Standardise tool return types for consistent LLM input. |

Note the discipline: not everything is "fix immediately." Case 5 is a *pattern to remember*, not an emergency,
because on the current (empty/dev) data it's harmless. Prioritising by **blast radius × likelihood**, not by
"how clever the fix is," is itself the senior-engineering lesson of this document.

---

## 12. Future Evolution

```text
Current:    A capable, well-structured learning backend with two critical defects (double-exec, authz-without-
            authn), one fragile concurrency bridge, and several great patterns (contracts, envelope, audit trail).
   ↓
Growth:     Fix the two criticals; harden the async bridge; standardise conventions. The good patterns scale
            as-is.
   ↓
Enterprise: The patterns that survive and grow — contracts (→ versioned shared package), the audit trail
            (→ event sourcing / analytics), the supervisor/agent decomposition (→ independently scaled
            services), the trace (→ OpenTelemetry). The defects, once fixed, become the resilience story:
            idempotency, exactly-once, authenticated identity, and reliable async delivery.
```

**The meta-lesson of the whole handbook:** this codebase is valuable precisely because it contains *both*
exemplary decisions and instructive mistakes. Learn to tell them apart, justify each with evidence from the
code, and prioritise fixes by real risk — and you are doing the actual job of a software engineer.
