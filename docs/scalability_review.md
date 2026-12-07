# Scalability Review

Scope: how the system behaves as concurrent requests, data volume, and traffic grow. Findings verified against source on branch `enhance-flow`.

## Summary

| # | Finding | Impact | Location |
|---|---------|--------|----------|
| SC1 | Supervisor graph + LLM clients rebuilt on every request | High | `ai/supervisor/main.py:15`, `ai/agents/*`, `ai/core/llm.py` |
| SC2 | Synchronous external calls block the web worker (OpenAI, TMDB, Permit) | High | `ai/tools/*`, `tmdb/client.py`, `ai/supervisor/main.py:105` |
| SC3 | **GitHub async offload is illusory** — `invoke` runs the agent synchronously first, so no throughput relief + double execution | High | `ai/supervisor/main.py:105,120` |
| SC4 | No DB connection persistence/pooling (`CONN_MAX_AGE` unset) | Medium | `neurocore/settings.py:88` |
| SC5 | Module-import-time singletons (Permit client, shared httpx client) | Medium | `mypermit/client.py:17`, `ai/tools/clients/github_client.py:11` |
| SC6 | Event-loop juggling in GitHub client under concurrency/workers | Medium | `ai/tools/clients/github_client.py:75` |
| SC7 | No caching layer (LLM, TMDB, Permit decisions all recomputed) | Medium | whole codebase (`CACHES` unset) |
| SC8 | No pagination/limits on list queries beyond a hard cap of 25 | Low/Medium | `ai/tools/documents.py`, `ai/tools/movie_discovery.py` |
| SC9 | Single Celery task type, no routing/priority queues, no autoscaling signal | Low/Medium | `ai/tasks.py`, `neurocore/celery.py` |
| SC10 | Missing DB indexes for likely hot query paths | Low/Medium | `ai/models.py`, `documents/models.py` |

## Findings

### SC1 — Per-request construction of the supervisor and agents (High)
`run_supervisor` calls `get_supervisor()` on every request, which calls `create_supervisor([...]).compile(...)`, and each agent factory builds a fresh `ChatOpenAI` via `get_llm()`:

```python
# ai/supervisor/main.py
supervisor = get_supervisor(model=model, checkpointer=checkpointer)  # builds + compiles graph per call
```
```python
# ai/agents/document_agent.py
def get_document_agent(model=None, checkpointer=None):
    llm_model = get_llm()           # new client every build
    agent = create_react_agent(...)
```
Compiling the LangGraph graph and instantiating three agents + LLM clients on each request adds latency and CPU per call and prevents any warm reuse. **Recommend:** build the supervisor/agents once at process start (module-level or cached factory) and reuse across requests.

### SC2 — Blocking external I/O on the web worker (High)
The request thread performs synchronous network calls:
- `supervisor.invoke(...)` drives OpenAI calls inline (`main.py:105`).
- TMDB tools use blocking `requests.get` (`tmdb/client.py:25,41`).
- Document tools call `async_to_sync(permit.check)(...)` — a blocking PDP round-trip per tool call (`ai/tools/documents.py`).

Under WSGI, each in-flight request holds a worker thread/process for the full LLM+tool duration (seconds). Throughput is bounded by `workers × threads`; a burst saturates the pool. **Recommend:** offload work to Celery *correctly* (see SC3 — GitHub's offload is currently illusory) or move to ASGI with truly async tool I/O; set explicit timeouts everywhere.

> **Correction note:** the phrase "as GitHub already is" overstates reality. GitHub work is **not** effectively offloaded — see SC3.

### SC3 — Double execution amplifies load (High)
When `github_agent` is selected, the synchronous `supervisor.invoke` may already have run the agent, and then a Celery task re-runs `run_github_agent`:

```python
# ai/supervisor/main.py
response = supervisor.invoke(...)              # may already execute github_agent (LLM + API)
if selected_agent == "github_agent":
    task = execute_github_issue_task.delay(...)  # runs run_github_agent AGAIN
```
This doubles OpenAI + GitHub usage for GitHub requests and can create duplicate issues — a correctness *and* scalability/cost problem. **Recommend:** route GitHub to async **before** invoking it synchronously, or remove the redundant path.

> **The async offload is illusory (key scalability finding).** Because `invoke` (line 105) runs `github_agent` to completion *before* `.delay()` (line 120), the web worker is held for the entire LLM + GitHub call **regardless** of the Celery task. The `202` is returned only after that synchronous work finishes. Net: GitHub requests get **zero throughput/latency relief** from the "async" design *and* pay for a duplicate execution. Until routing happens before `invoke`, treat GitHub as a fully synchronous (and double-costed) path for capacity planning.

### SC4 — No DB connection reuse (Medium)
`DATABASES['default']` sets no `CONN_MAX_AGE`, so Django opens/closes a PostgreSQL connection per request (default `CONN_MAX_AGE=0`). At higher concurrency this multiplies connection churn and can exhaust Postgres connection limits. **Recommend:** set `CONN_MAX_AGE` (or a pooler like PgBouncer); size Postgres `max_connections` to worker count.

### SC5 — Import-time singletons (Medium)
```python
# mypermit/client.py
permit_client = get_permit_client()        # built at import
# ai/tools/clients/github_client.py
class GitHubClient:
    _client = httpx.AsyncClient(timeout=5)  # created at class definition, before any loop
```
A single shared async client created at import time is not safe to share across event loops/processes spawned by Celery workers, and the Permit singleton is built once with no re-init. These constrain how the app can be forked/scaled and can fail under multi-process workers. **Recommend:** lazily create clients per worker; use Celery worker init hooks.

### SC6 — Event-loop handling in the GitHub client (Medium)
```python
# ai/tools/clients/github_client.py
def create_issue(...):
    try: loop = asyncio.get_event_loop()
    except RuntimeError: loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    if loop.is_running(): return asyncio.run(...)   # would error if a loop is already running
    else: return loop.run_until_complete(...)
```
Mixing `get_event_loop`/`run_until_complete`/`asyncio.run` is fragile under concurrent workers and async contexts; `asyncio.run` inside a running loop raises. The shared class-level `AsyncClient` further conflicts with per-call loops. **Recommend:** use a synchronous `httpx.Client` for this synchronous call path, or a single consistent async strategy per worker.

### SC7 — No caching (Medium)
`CACHES` is unset. Identical movie searches, repeated Permit decisions, and similar prompts all incur full upstream cost every time. **Recommend:** cache TMDB lookups and Permit decisions (short TTL); consider prompt/result caching where safe.

### SC8 — List query bounds (Low/Medium)
Document/movie tools cap `limit` at 25 but offer no pagination/offset, and `search_query_documents` runs `icontains` across `title`/`content` (sequential scan without a full-text index). For large document tables this degrades. **Recommend:** add pagination + a proper text index (Postgres `GIN`/`pg_trgm`) for search.

### SC9 — Celery topology (Low/Medium)
A single task type on a single default queue, no priority/routing, no `acks_late`/visibility tuning, and no concurrency/autoscale guidance. As async work grows this becomes a bottleneck. **Recommend:** dedicated queues per workload, configure prefetch/concurrency, and an autoscaling policy.

### SC10 — Indexing (Low/Medium)
Hot paths likely include filtering `Document` by `owner_id` + `active` + ordering by `created_at`, and querying `Request` by `status`. Only `request_id` (unique) and FK columns are indexed. **Recommend:** composite indexes, e.g. `Document(owner, active, created_at)`.

## Scaling posture
- **Vertical:** helped most by SC1 (reuse graph/clients) and SC4 (connection reuse).
- **Horizontal (web):** works behind a load balancer, but SC2 makes each worker low-throughput; size workers for long-held requests. **Note:** GitHub requests are *not* relieved by the Celery path (SC3 — illusory offload), so plan capacity as if every GitHub request blocks a worker for a full LLM + API round-trip and incurs a duplicate run.
- **Horizontal (workers):** Celery scales out, but SC5/SC6 must be fixed for safe multi-process operation.
- **Data:** SC8/SC10 govern behavior as `Document`/`Request` tables grow.
