# Performance Review

Scope: latency, throughput, and resource cost of a single request and steady-state operation. Verified against source on branch `enhance-flow`.

## Request latency breakdown (`POST /api/agent/query`)

For a document/movie request (synchronous path), the web worker is held for the sum of:

```text
serializer validation        (negligible)
+ DB write: Request           (1 INSERT)
+ get_supervisor()            (build 3 agents + 3 ChatOpenAI clients + compile LangGraph)   ← per request
+ supervisor.invoke()         (≥1 OpenAI call to route + ≥1 OpenAI call per agent turn)     ← dominant
+ tool execution             (TMDB HTTP, or Permit PDP HTTP + ORM queries)
+ DB writes: Request update + Response INSERT
```

The OpenAI round-trips dominate (seconds); everything else is sub-100ms except cold construction (below).

## Summary

| # | Finding | Cost dimension | Location |
|---|---------|----------------|----------|
| P1 | Supervisor graph + agents + LLM clients rebuilt every request | Latency + CPU | `ai/supervisor/main.py:15`, `ai/agents/*`, `ai/core/llm.py:5` |
| P2 | GitHub path runs LLM+API work twice | Cost + latency | `ai/supervisor/main.py:105,119` |
| P3 | Blocking synchronous I/O holds the worker for the whole call | Throughput | `ai/tools/*`, `tmdb/client.py`, `main.py:105` |
| P4 | No caching of LLM/TMDB/Permit results | Cost + latency | `CACHES` unset |
| P5 | New DB connection per request (`CONN_MAX_AGE=0`) | Latency + DB load | `neurocore/settings.py:88` |
| P6 | Permit PDP network check on every document tool call | Latency | `ai/tools/documents.py` |
| P7 | `requests`/`httpx` timeouts uneven; web LLM call has no explicit timeout | Tail latency | `tmdb/client.py`, `github_client.py:11`, `llm.py` |
| P8 | `icontains` document search without text index | Latency at volume | `ai/tools/documents.py:36` |
| P9 | Per-agent duplicate LLM instantiation within one build | Minor CPU | `ai/agents/document_agent.py:7` |

## Findings

### P1 — Cold construction on every request (Latency + CPU)
`run_supervisor` → `get_supervisor()` → `create_supervisor([get_document_agent(), get_movie_discovery_agent(), get_github_agent()]).compile()`. Each factory instantiates a `ChatOpenAI` and builds a ReAct graph; the supervisor then compiles a new graph. None of this is cached:

```python
# ai/core/llm.py
def get_llm(model="gpt-4o-mini"):
    return ChatOpenAI(model=model, temperature=0, api_key=settings.OPENAI_API_KEY)  # new per call
```
This adds avoidable per-request CPU and object allocation. **Fix:** memoize the compiled supervisor and shared LLM client at module scope (or via `functools.lru_cache`), rebuilding only on config change.

### P2 — GitHub work executed twice (Cost + latency)
`supervisor.invoke(...)` may already execute `github_agent` (one or more OpenAI calls, possibly a GitHub call), then `execute_github_issue_task.delay(...)` re-runs `run_github_agent` (more OpenAI + a GitHub call). For GitHub requests this roughly **doubles OpenAI spend and latency** and risks duplicate issues. **Fix:** decide routing before the synchronous invoke; don't run the agent twice.

### P3 — Worker occupancy from blocking I/O (Throughput)
Under WSGI, the synchronous `supervisor.invoke` plus blocking `requests`/`async_to_sync(permit.check)` keep a worker thread busy for the entire multi-second call. Effective concurrency = `workers × threads`; throughput collapses under load before CPU is saturated. **Fix:** async tool I/O on ASGI, or push more to Celery; always set timeouts so a slow upstream can't pin a worker indefinitely.

### P4 — No result caching (Cost + latency)
`CACHES` is unset, so repeated TMDB searches, repeated Permit decisions for the same `(user, action)`, and similar prompts re-incur full upstream latency and cost. **Fix:** add a cache (Redis is already a dependency); short-TTL cache TMDB and Permit results; consider caching deterministic LLM routing where acceptable.

### P5 — Connection churn (Latency + DB load)
With `CONN_MAX_AGE` unset (default 0), every request opens and tears down a Postgres connection — added latency per request and load on Postgres. **Fix:** set `CONN_MAX_AGE` or front Postgres with PgBouncer.

### P6 — Authorization round-trip per tool call (Latency)
Each document tool performs `async_to_sync(permit.check)(...)` — a network call to the Permit PDP — before the ORM query. A single user request that triggers multiple tool calls multiplies PDP latency. **Fix:** cache decisions per `(user, action, resource)` for a short TTL; batch where possible.

### P7 — Inconsistent/missing timeouts (Tail latency)
- TMDB `requests.get` has **no timeout** (`tmdb/client.py:25,41`) — can hang indefinitely.
- GitHub client sets 5s (`github_client.py:11,13`).
- The OpenAI call via `supervisor.invoke` has no explicit timeout configured on `ChatOpenAI`.
Missing timeouts create unbounded tail latency and worker starvation. **Fix:** set explicit, uniform timeouts (and retries with backoff) on every external call.

### P8 — Search scan cost (Latency at volume)
`search_query_documents` filters with `Q(title__icontains) | Q(content__icontains)`, which generates `ILIKE '%term%'` — non-sargable, full scan as the table grows. **Fix:** Postgres `pg_trgm` GIN index or full-text search.

### P9 — Redundant LLM build inside an agent factory (Minor CPU)
`get_document_agent(model=...)` ignores the passed `model` and always calls `get_llm()`, so callers that already hold an LLM still trigger a new instantiation. Minor, but compounds P1. **Fix:** honor the injected `model`.

## Quick wins (highest ROI first)
1. **Cache/reuse the compiled supervisor + LLM client** (P1, P9) — removes per-request build cost.
2. **Eliminate the double GitHub execution** (P2) — halves cost/latency for that path.
3. **Add explicit timeouts everywhere, especially TMDB and the LLM** (P7) — bounds tail latency.
4. **Set `CONN_MAX_AGE`** (P5) and **cache TMDB/Permit** (P4, P6) — cheap latency reductions.
5. **Index document search** (P8) — needed before document volume grows.

## What's already reasonable
- A Celery/Redis path exists for GitHub (the *intent* to offload is right). **Correction:** as implemented it does **not** keep the slow path off the request thread — `supervisor.invoke` runs the agent synchronously first (`main.py:105`) and the task re-runs it (`:120`), so there is no latency benefit and the work is double-executed. Fixing this (route to async before `invoke`) is improvement P2 above.
- The GitHub client uses a shared async client for connection pooling (intent is right; see scalability SC5/SC6 for the caveats).
- `limit` caps (25) prevent unbounded result fetches from tools.
