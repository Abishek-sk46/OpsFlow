# 09 — Performance Engineering

## 1. Phase Overview

This phase examines where time and resources go, and what the code does about it: async/non-blocking I/O,
connection pooling, query efficiency, result limiting, and offloading slow work. The dominant cost in this
system is **external I/O** — LLM calls (OpenAI), TMDB, and GitHub — so the performance story is mostly about
**managing outbound calls**, not CPU. The code shows clear *awareness* of this (pooled async HTTP, Celery
offload, result caps) alongside some real inefficiencies (double-execution, no caching, N+1-prone patterns).

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Async / non-blocking external I/O | ✅ | `httpx.AsyncClient` in `GitHubClient` |
| HTTP connection pooling | ✅ | shared class-level `_client` (`github_client.py:11`) |
| Explicit timeouts on external calls | ✅ | `timeout=5` on the GitHub client |
| Offloading slow work to a worker | ✅ | Celery for the GitHub path |
| Result-set limiting (bounded queries) | ✅ | `limit` capped at 25 in tools; `[:limit]` slicing |
| Query narrowing (filter + order + slice) | ✅ | `Document.objects.filter(...).order_by(...)[:limit]` |
| `temperature=0` (determinism, fewer retries) | ✅ | `core/llm.py` |
| Caching (LLM/API results) | ❌ | None |
| DB indexes for hot queries | ❌ | None (see `04-database-design.md`) |
| Pagination (DB-level) | ❌ | Only in-memory slicing |
| Streaming LLM responses | ❌ | Blocking `invoke` only |
| Bulk DB operations | ❌ | Row-by-row `objects.create` |

---

## 3. Evidence

**Async + pooled + timed HTTP.** `src/ai/tools/clients/github_client.py`:
```python
_client = httpx.AsyncClient(timeout=5)          # shared, pooled
async def _create_issue_async(...):
    response = await self._client.post(url, json=payload, headers=..., timeout=self.timeout)
```
Comments explicitly call out "shared async client (connection pooling)" and "non-blocking I/O." The commit
`f8f0ff6 imporve the performnace for github client and test concurenncy` is a dedicated performance pass, and
`test_concurrency.py` fires 5 concurrent requests to validate it.

**Offload.** The GitHub path is dispatched to Celery (`supervisor/main.py:118-158`), keeping the web thread free.

**Bounded results.** Every list-returning tool caps output: `if limit > 25: limit = 25` and slices `[:limit]`
(`documents.py`, `movie_discovery.py`). This bounds both DB work and tokens sent back to the LLM.

**Deterministic LLM.** `get_llm` sets `temperature=0` (`core/llm.py`) — reduces variance and avoids
re-prompting.

---

## 4. Implementation Walkthrough — where the milliseconds go

```mermaid
flowchart LR
    REQ[Request] --> LLM1[LLM: supervisor routing ~100s ms]
    LLM1 --> LLM2[LLM: agent reasoning + tool calls]
    LLM2 --> EXT[External call: TMDB / GitHub / DB]
    EXT --> LLM3[LLM: summarise result]
    LLM3 --> RESP[Response]
```

**The dominant cost is LLM latency**, not the backend. A single query can involve *multiple* LLM round-trips:
the supervisor routing decision, the agent's ReAct reasoning (possibly several tool-call iterations), and a
final summarisation (the supervisor prompt explicitly instructs "summarize it in plain language"). Each
round-trip is hundreds of milliseconds to seconds.

**What the code optimises well:**
- **External HTTP** is pooled and time-boxed, so the *non-LLM* I/O is efficient and can't hang forever (5s cap).
- **Slow side-effecting work (GitHub)** is pushed off the request thread.
- **Payloads to the LLM are bounded** (≤25 results), limiting token cost and latency of the summarisation step.

**What it doesn't optimise:**
- **No caching.** The same "search action movies" re-hits TMDB and re-pays every LLM round-trip. LLM calls are
  the expensive part, and none are memoised.
- **The double-execution bug is also a performance bug.** Running the GitHub agent twice doubles the LLM +
  GitHub cost of that path (see `11`).
- **Missing indexes** mean document queries seq-scan (see `04`) — cheap now, expensive later.

---

## 5. Engineering Reasoning

- **Why async httpx with a shared client?** TCP + TLS handshakes are expensive per call. A shared
  `AsyncClient` reuses connections, and async lets a call yield instead of blocking a thread — important when
  several concurrent requests each make outbound calls. This is the right instinct for an I/O-bound service.
- **Why a 5-second timeout?** External APIs can hang; a bounded timeout converts a hang into a fast, structured
  failure (the client returns `status_code: 408`), protecting the request thread and the caller's latency.
- **Why cap results at 25?** Two wins: less DB/API work, and — crucially — fewer tokens fed back into the LLM
  for summarisation, which is the real cost driver.
- **Why `temperature=0`?** Deterministic routing/extraction reduces "wrong tool → retry" loops, indirectly
  saving round-trips.

---

## 6. Engineering Evaluation

**Strengths**
- **Correct mental model:** the team optimised *I/O and outbound calls*, which is exactly where an LLM backend
  spends its time — not premature CPU micro-optimisation.
- **Pooling + timeouts + async** on the GitHub client is a solid, deliberate performance pass with a test to
  back it.
- **Bounded payloads** protect the most expensive resource (LLM tokens).
- **Offloading GitHub** keeps the sync path responsive.

**Weaknesses / risks**
- **The async bridge may not deliver its promised concurrency.** `create_issue` (`github_client.py:75-95`)
  wraps the async call in `run_until_complete`/`asyncio.run` from synchronous code. Because the shared
  `_client` is bound to the first loop that used it, running under Celery/threads can raise
  "different loop" errors or serialise calls — the pooling benefit is fragile. The intent outpaces the
  execution (cross-ref `05-low-level-design.md`).
- **No caching at all.** For a system dominated by repeatable external lookups and LLM calls, this is the
  biggest missed performance/cost win. Even a short-TTL cache on TMDB search and on identical agent queries
  would cut latency and token spend materially.
- **Double execution doubles cost** on the GitHub path (LLM + API) — a performance regression hiding inside a
  correctness bug.
- **No DB indexes** on the hot document filter (`owner_id, active, created_at`) — fine now, a cliff later.
- **Blocking `invoke`, no streaming** — the user waits for the full multi-round LLM sequence with no
  incremental output; perceived latency is high.
- **Row-by-row DB writes** (`Request`, `Response`, `ToolExecution`) — negligible now, but not batched.

**Verdict:** Good instincts, correctly targeted at I/O. The highest-value *unrealised* performance work is
**caching** and **fixing the double-execution**; the highest-value *robustness* work is making the async bridge
actually deliver concurrency.

---

## 7. Missing Concepts

- Caching (Redis/DB) for TMDB results and/or identical agent queries.
- DB indexes for hot queries.
- Streaming LLM responses for better perceived latency.
- Robust async execution (async-native path, or `asyncio.run` per call).
- Load/latency benchmarking beyond the crude `test_concurrency.py`.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| Cache TMDB search (short TTL) | **Yes (Medium)** | Repeated searches are common and TMDB data is slow-changing; a Redis cache with a few-minute TTL cuts latency and external calls cheaply. |
| Fix double-execution | **Yes (High)** | It's a 2× cost multiplier on the GitHub path *and* a correctness bug. Highest combined value. |
| DB indexes | **Yes (High, when data grows)** | Trivial migration; prevents a future seq-scan cliff. |
| Streaming responses | **Depends** | Big UX win *if* there's an interactive UI; irrelevant for a batch/API consumer. |
| LLM response caching | **Medium** | Valuable for deterministic (`temperature=0`) repeated prompts, but cache-key design is subtle. |
| Circuit breakers/load shedding | **No (for now)** | Premature at current volume; timeouts + retries suffice first. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | GitHub agent runs twice | Route to Celery pre-invoke; run once | Halves LLM+API cost on that path; fixes correctness | Routing refactor | High |
| 2 | No caching | Redis cache for TMDB `search_movie` (TTL) | Cuts latency + external calls for repeats | Staleness window, invalidation | Medium |
| 3 | Fragile sync-over-async bridge | `asyncio.run` per call, or make the tool path async end-to-end | Reliable concurrency under Celery | Rethink pooling model | High |
| 4 | Seq-scan document queries | Composite index `(owner_id, active, -created_at)` | Index scan on hottest query | Slower writes | Medium |
| 5 | Blocking `invoke` | Stream tokens to client (if UI) | Better perceived latency | Client + view changes | Low (product-dependent) |

---

## 10. Learning Guide

1. **`src/ai/tools/clients/github_client.py`** — the performance centrepiece. Study the shared `AsyncClient`
   (pooling), `await ... post` (non-blocking), and `timeout=5` (bounded). Then critique `create_issue`'s
   event-loop handling — a real lesson in "the abstraction is only as good as its execution."
2. **`test_concurrency.py`** — see the exact concurrency scenario the author stress-tested (5 parallel POSTs).
3. **`src/ai/tools/movie_discovery.py`** / **`documents.py`** — find the `limit > 25` caps and the `[:limit]`
   slices; understand why bounding LLM-bound payloads is a performance decision, not just a UX one.
4. **`src/ai/core/llm.py`** — `temperature=0` as an indirect performance lever (fewer retries).
5. **`src/ai/supervisor/main.py`** — count the LLM round-trips implied by routing + agent + summarisation; this
   is where the real latency lives, and where caching would pay off.

---

## 11. Interview Perspective

**Q: "Where does this system spend its time, and how did you optimise it?"**
> "It's I/O-bound, dominated by LLM round-trips — routing, agent reasoning, and a final summarisation — plus
> external API calls. So I optimised outbound I/O: a shared, pooled `httpx.AsyncClient` with a 5s timeout for
> GitHub, Celery offload for the slow side-effecting path, and result caps (≤25) to bound the tokens fed back to
> the LLM. I set `temperature=0` to reduce retry loops. I deliberately didn't micro-optimise CPU because that's
> not where the time goes."

**Q: "What's the biggest performance win you haven't done yet?"**
> "Caching TMDB and identical agent queries, and fixing the GitHub double-execution — which currently doubles
> the LLM and API cost of that path. After that, composite indexes on the document filter before the data
> grows."

**Q: "Does your async client actually help?"**
> Honest: "The intent is pooling + non-blocking I/O, but `create_issue` bridges async to sync with manual
> event-loop handling, and the shared client is loop-bound — under Celery that can serialise or error. I'd move
> to `asyncio.run` per call or an async-native path to actually realise the concurrency."

---

## 12. Future Evolution

```text
Current:    Pooled+timed async HTTP, Celery offload, bounded payloads, temperature=0. No caching, no
            indexes, fragile async bridge, double-executing GitHub path.
   ↓
Growth:     Add caching (TMDB, repeated queries); fix double-execution and the async bridge; add hot-path
            indexes; benchmark real latency.
   ↓
Enterprise: Semantic/response caching for LLM calls; streaming responses; async-native execution engine;
            read replicas + query optimisation; autoscaling workers; load shedding + adaptive concurrency.
```

**Why/when:** caching and the double-execution fix pay off as soon as there's repeat traffic. Indexes matter as
data grows. Streaming and semantic caching matter when there's an interactive product and LLM spend becomes a
budget line.
