# Project Master Document (Authoritative)

This is the single source of truth for **neurocore**, reconciled against repository source only. Where earlier generated docs conflict with this document, **this document wins**. See `docs/final_review.md` for the hostile audit that produced these corrections, and `docs/project_scorecard.md` for scores.

Branch: `enhance-flow`. Every non-trivial claim is tied to a file:line.

---

## 1. What it is (verified)

A Django + DRF backend exposing **one** endpoint, `POST /api/agent/query` (`ai/api/urls.py:7`), that routes a natural-language `message` through a LangGraph supervisor (`langgraph_supervisor.create_supervisor`, `ai/supervisor/main.py:18`) to one of three ReAct agents:

- `document_agent` — document CRUD/search over `documents.Document`, authorized via Permit.io (`ai/tools/documents.py`).
- `movie_agent` — TMDB search/details (`ai/tools/movie_discovery.py`, `tmdb/client.py`).
- `github_agent` — creates GitHub issues (`ai/tools/github_tool.py`, `clients/github_client.py`).

Persistence (`ai/models.py`): `Request`, `Response` (1:1), `ToolExecution` (1:N, GitHub-only writer). Cross-cutting `ai/core/`: contracts, error codes/exceptions/mapper, LLM factory, logger, tracing.

---

## 2. Corrected execution model (supersedes prior docs)

**The async path does not offload latency and double-executes GitHub.** `ai/supervisor/main.py`:

```python
response = supervisor.invoke(...)            # line 105 — runs github_agent SYNCHRONOUSLY (tool fires here)
selected_agent = _extract_selected_agent(response)
if selected_agent == "github_agent":         # line 119
    task = execute_github_issue_task.delay({...})   # line 120 — runs run_github_agent AGAIN
    ...
    return SupervisorResultContract(status="accepted", ...)   # line 149
```

Consequences (all verified, see `final_review.md` §1):
- The web worker blocks for the full LLM + GitHub call during `invoke`; the `202` is returned afterward → **no latency benefit**.
- The GitHub issue is created **twice** (once in `invoke`, once in the Celery task).
- The synchronous GitHub result is **discarded** (`final_message` computed at `:115`, never returned).
- The Celery worker's result is **never written back** to the `pending` `Response`.

**Correct mental model:** Documents/Movies → synchronous, `200`. GitHub → synchronous execution *plus* a redundant async re-execution, returning `202`. The intended "fast sync / offloaded async" split is **not** what the code does.

---

## 3. Request lifecycle (verified)

1. `AgentQueryAPIView.post` generates `request_id` (UUID4, `tracing.py:9`) + `TraceContext`; logs `request_received` (`views.py:16-26`).
2. `AgentQuerySerializer` validates (`message` required; `user_id` optional int) → invalid ⇒ `400 VALIDATION_ERROR` (`views.py:30-56`).
3. `Request.objects.create(status="pending")` (`views.py:61`).
4. `run_supervisor(contract, request_id, trace)` (`views.py:82`).
5. Status → HTTP: `accepted→202`, `failure→400`, else `200` (`views.py:107-113`); trace merged into `meta`.

Envelope: `{status, selected_agent, result, error, meta}`.

---

## 4. Authoritative defect register

| ID | Severity | Defect | Evidence |
|----|----------|--------|----------|
| D1 | Critical | GitHub double-execution; async non-functional | `supervisor/main.py:105,120` |
| D2 | Critical | No authentication; `user_id` self-asserted (DRF default `AllowAny`, no `REST_FRAMEWORK`) | `settings.py`, `serializers.py:5`, `views.py:63` |
| D3 | High | Test suite stale/red; contradicts code; no CI; no `django_db` markers | `tests/integration/test_orchestration_flow.py:73`, `test_github_integration.py:29`, `test_query_endpoint.py:126` |
| D4 | High | Async result never persisted to `Response` | `tasks.py`, `supervisor/main.py:139` |
| D5 | High | Celery task: no retry/backoff, re-raises | `tasks.py:21,49` |
| D6 | High | Unauthenticated destructive tool `delete_document` | `documents.py:151` |
| D7 | High | SSRF/path injection via LLM-controlled `repo` | `github_client.py:28` |
| D8 | Med-High | Error info disclosure (`str(exc)` in client response) | `error_utils.py:18` |
| D9 | Med-High | No timeouts on LLM or TMDB calls | `llm.py:5`, `tmdb/client.py:25,41` |
| D10 | Medium | Supervisor + agents + LLM clients rebuilt per request | `supervisor/main.py:15` |
| D11 | Medium | `CONN_MAX_AGE` unset (connection churn) | `settings.py:88` |
| D12 | Medium | No caching (TMDB/Permit/LLM) | no `CACHES` |
| D13 | Medium | Hardcoded DB creds, Redis URLs, model, `DEBUG=True` default | `settings.py:24,27,88,148`, `llm.py:5` |
| D14 | Med | Import-time singletons (Permit client, shared `AsyncClient`) | `mypermit/client.py:17`, `github_client.py:11` |
| D15 | Med | `GitHubClient.create_issue` event-loop juggling | `github_client.py:75` |
| D16 | Low-Med | `list_documents` Permit check before `user_id` validation | `documents.py:63,67` |
| D17 | Low-Med | Mutable default `config={}` on tools | `documents.py:11`, etc. |
| D18 | Low-Med | `get_document_agent` ignores `model` arg | `document_agent.py:7` |
| D19 | Low-Med | `ToolExecution` written for GitHub only | `documents.py`, `movie_discovery.py` |
| D20 | Low | Dead code `import uuid`; loose dep pinning; no conversation memory (checkpointer unused) | `views.py:2`, `requirements.txt`, `views.py:82` |

---

## 5. TOP_20_IMPROVEMENTS

Each scored 1–5 on four axes. **Impact** = effect on correctness/users if fixed. **Difficulty** = effort (5 = hard). **Business Value** = effect on sellability/trust. **Interview Value** = how well discussing it demonstrates judgment. "Priority" weights Impact + Business + Interview, discounted by Difficulty.

| # | Improvement | Defect | Impact | Difficulty | Business | Interview | Priority |
|---|-------------|--------|:------:|:----------:|:--------:|:---------:|:--------:|
| 1 | **Route GitHub to async BEFORE `invoke`; run the agent once** | D1 | 5 | 2 | 5 | 5 | **★★★★★** |
| 2 | **Add authentication; derive `user_id` from the principal** | D2,D6 | 5 | 3 | 5 | 5 | **★★★★★** |
| 3 | **Add idempotency keys for issue creation** | D1 | 4 | 2 | 4 | 5 | **★★★★★** |
| 4 | **Fix/refresh the test suite + add CI gate** | D3 | 5 | 3 | 4 | 5 | **★★★★★** |
| 5 | **Persist async outcome back to `Response`; add task-status endpoint** | D4 | 4 | 3 | 4 | 4 | **★★★★☆** |
| 6 | **Add timeouts to LLM + TMDB (+ retries w/ backoff)** | D9,D5 | 4 | 2 | 3 | 4 | **★★★★☆** |
| 7 | **Production settings: `DEBUG=False`, env secrets, `ALLOWED_HOSTS`, security headers** | D13 | 4 | 2 | 5 | 4 | **★★★★☆** |
| 8 | **Rate limiting / cost guards** | SX6 | 4 | 2 | 5 | 4 | **★★★★☆** |
| 9 | **Stop leaking `str(exc)` to clients** | D8 | 3 | 1 | 3 | 4 | **★★★★☆** |
| 10 | **Validate/allowlist `repo` (close SSRF)** | D7 | 3 | 2 | 3 | 4 | **★★★★☆** |
| 11 | **Cache the compiled supervisor + LLM client (build once)** | D10 | 4 | 2 | 3 | 4 | **★★★★☆** |
| 12 | **Celery hardening: retries, dead-letter, env-driven URLs, queues** | D5,D13 | 3 | 3 | 4 | 4 | **★★★☆☆** |
| 13 | **Set `CONN_MAX_AGE` / add PgBouncer** | D11 | 3 | 1 | 3 | 3 | **★★★☆☆** |
| 14 | **Add caching for TMDB + Permit decisions** | D12 | 3 | 2 | 3 | 3 | **★★★☆☆** |
| 15 | **`LOGGING` config (JSON + redaction) + error tracking** | D5,SX5 | 3 | 2 | 4 | 3 | **★★★☆☆** |
| 16 | **Human-in-the-loop confirmation for destructive tools** | D6 | 3 | 3 | 3 | 4 | **★★★☆☆** |
| 17 | **Lazy per-worker clients (Permit, httpx); sync `httpx.Client` for GitHub** | D14,D15 | 3 | 3 | 2 | 4 | **★★★☆☆** |
| 18 | **Make model/provider configurable; add provider abstraction** | D13 | 2 | 2 | 3 | 3 | **★★★☆☆** |
| 19 | **Pin dependencies + lockfile; remove dead code; fix mutable defaults** | D17,D20 | 2 | 1 | 2 | 2 | **★★☆☆☆** |
| 20 | **Write `ToolExecution` for all tools; add conversation memory (checkpointer)** | D19,D20 | 3 | 3 | 3 | 3 | **★★★☆☆** |

**The "first PR" set (highest priority, lowest difficulty):** #1, #3, #9, #6, #11 — these are small, high-leverage, and individually demo-able.
**The "credibility" set (business/trust):** #2, #4, #7, #8.

---

## 6. Reference data (verified, condensed)

**Endpoint:** `POST /api/agent/query` — body `{message(req), user_id?, context?, constraints?}`; codes `200/202/400`. No auth.

**Models:** `Request(request_id unique, user_id CharField, input_text, status, created_at)`; `Response(OneToOne, output_data JSON, status, error_code, error_message, metadata, created_at)`; `ToolExecution(FK, tool_name, input_data, output_data, status, error_code, error_message, started_at, finished_at)`; `Document(owner FK→User, title, content, active, created_at, updated_at)`.

**Integrations:** OpenAI `gpt-4o-mini` (`llm.py`), GitHub (`httpx`, 5s timeout), TMDB (`requests`, no timeout), Permit.io (`async_to_sync(check)`), Redis (Celery broker db0/result db1), PostgreSQL `:5433`.

**Async:** one task `execute_github_issue_task` (`tasks.py`), no schedule, no retry.

**Tests:** `api`, `contracts`, `supervisor`, `reliability`, `integration`, `test_smoke`. Verified-passing: contracts, error-mapping, `_extract_*` helpers. Verified-broken/contradictory: GitHub integration (×3), failure-flow status code (×2), ORM tests lacking `django_db`.

**Config:** `.env`/`venv`/`db.sqlite3` correctly gitignored (no committed secrets — verified). Hardcoded: DB creds, Redis URLs, model, `DEBUG` default, `SECRET_KEY` fallback.

---

## 7. One-paragraph honest summary

neurocore is a well-structured prototype that demonstrates real competence in layered design, typed contracts, and governance scaffolding (audit tables + per-action authz), but it is undermined by a critical execution flaw — its "async" GitHub path runs the agent synchronously and then again in Celery, creating duplicate issues and delivering none of the promised latency benefit — and by an unauthenticated API plus a test suite that no longer matches the code. The bones are good; the wiring, security, and verification are unfinished. With the TOP_20 #1–#4 addressed, it becomes a genuinely credible governed-agent backend.
