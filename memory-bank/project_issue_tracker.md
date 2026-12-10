# Project Issue Tracker

> **Evidence policy.** This inventory trusts only repository artifacts: source code, configuration, Django models, migrations, tests, infrastructure files, and dependency definitions. README and generated markdown were ignored. Every issue cites a `file:line` or is marked **NOT VERIFIED IN CODEBASE**. Branch audited: `enhance-flow`.
>
> **Severity scale:** Critical · High · Medium · Low. **Priority** (roadmap): P0 immediate, P1 high, P2 medium, P3 low.
>
> IDs are stable (`ISSUE-NNN`). An issue is listed once under its primary category; cross-category relevance is noted inline.

---

## 1. Critical Issues

### ISSUE-001 — GitHub agent executes twice; "async" offload is non-functional
- **Description:** `run_supervisor` invokes the LangGraph supervisor, which runs `github_agent` (and its `create_github_issue` tool) **synchronously**, and *then* dispatches a Celery task that runs `run_github_agent` **again**.
- **Impact:** Duplicate GitHub issues per request; ~2× OpenAI + GitHub cost for GitHub requests; the `202` provides **no** latency relief (worker already blocked); the synchronous result is discarded.
- **Severity:** Critical
- **Evidence:** `ai/supervisor/main.py:105` (`supervisor.invoke(...)`), `:115` (final message extracted then unused), `:120` (`execute_github_issue_task.delay(...)`), `ai/tasks.py:35` (`run_github_agent`). Corroborated by `tests/integration/test_github_integration.py:10-31` mocking `create_issue` and exercising it via a plain `run_supervisor`.
- **Recommended Fix:** Detect GitHub intent and route to the async task **before** calling `supervisor.invoke`; never run the agent on the request thread. Add idempotency (ISSUE-040).

### ISSUE-002 — API endpoint is completely unauthenticated; identity is self-asserted
- **Description:** No DRF auth/permission configuration exists; the endpoint accepts `user_id` from the request body and uses it for ownership scoping and authorization.
- **Impact:** Any unauthenticated caller can impersonate any user, read/modify/delete their documents, and create GitHub issues. Full horizontal privilege escalation.
- **Severity:** Critical
- **Evidence:** `neurocore/settings.py` (no `REST_FRAMEWORK` block → DRF default `AllowAny`); `ai/api/views.py:16` (`AgentQueryAPIView(APIView)` declares no `authentication_classes`/`permission_classes`); `ai/api/serializers.py:5` (`user_id` from body); `ai/api/views.py:63` (persisted as-is).
- **Recommended Fix:** Require authentication (token/JWT/session); derive `user_id` from the authenticated principal; never trust the body.

---

## 2. Security Issues

### ISSUE-003 — SSRF / path injection via LLM-controlled `repo`
- **Description:** The GitHub request URL is built by interpolating a model-extracted `repo` value with no validation.
- **Impact:** Crafted `repo` (path traversal / extra segments) can manipulate the request path within `api.github.com`; combined with ISSUE-002, drives issue creation against arbitrary reachable repos.
- **Severity:** High
- **Evidence:** `ai/tools/clients/github_client.py:28` (`url = f"{self.BASE_URL}/repos/{repo}/issues"`); `repo` originates from free text via `ai/tools/github_tool.py`.
- **Recommended Fix:** Validate `repo` against `^[\w.-]+/[\w.-]+$`, enforce an allowlist, URL-encode path segments.

### ISSUE-004 — Internal exception text disclosed to clients
- **Description:** The generic exception mapper returns the raw `str(exc)` in the error response body.
- **Impact:** Leaks internal/library error text (and possibly identifiers) to unauthenticated clients; aids attackers.
- **Severity:** Medium
- **Evidence:** `ai/core/error_utils.py:16-19` (`details={"reason": str(exc)}`), serialized via `ai/api/views.py`.
- **Recommended Fix:** Log details server-side; return a generic message to clients (especially with `DEBUG=False`).

### ISSUE-005 — `DEBUG=True` by default
- **Description:** `DEBUG` defaults to `True` when the env var is unset.
- **Impact:** Detailed tracebacks (settings, locals, SQL) exposed on error if deployed without explicit `DEBUG=False`.
- **Severity:** High
- **Evidence:** `neurocore/settings.py:27`.
- **Recommended Fix:** Default to `False`; require explicit opt-in.

### ISSUE-006 — Insecure `SECRET_KEY` fallback
- **Description:** Hardcoded `django-insecure-...` default used when env var absent.
- **Impact:** Predictable signing key compromises sessions/CSRF/cookies.
- **Severity:** High
- **Evidence:** `neurocore/settings.py:24`.
- **Recommended Fix:** No default; fail fast if unset.

### ISSUE-007 — Hardcoded database credentials
- **Description:** DB user/password/host/port hardcoded in settings.
- **Impact:** Secrets in source; not environment-portable.
- **Severity:** High
- **Evidence:** `neurocore/settings.py:88-97` (`USER:'postgres'`, `PASSWORD:'postgres'`).
- **Recommended Fix:** Load from env (`config(...)`/`dj-database-url`).

### ISSUE-008 — Authorization checks a spoofable identity
- **Description:** Permit.io `check` runs on the body-supplied `user_id`.
- **Impact:** The authz layer guards nothing while identity is unauthenticated (depends on ISSUE-002).
- **Severity:** High
- **Evidence:** `ai/tools/documents.py:31,63,96,128,161,189` (`async_to_sync(permit.check)(f"{user_id}", ...)`).
- **Recommended Fix:** Bind `user_id` to an authenticated principal before any check.

### ISSUE-009 — Unauthenticated destructive tool (`delete_document`)
- **Description:** Hard-delete reachable purely via natural language + spoofed `user_id`, no confirmation.
- **Impact:** Unauthenticated data destruction.
- **Severity:** High
- **Evidence:** `ai/tools/documents.py:151-176` (`obj.delete()`).
- **Recommended Fix:** Auth (ISSUE-002) + human-in-the-loop confirmation for destructive ops.

### ISSUE-010 — PII / request content written to logs without redaction
- **Description:** Full request payloads and user messages logged; no `LOGGING` config or redaction.
- **Impact:** Sensitive content in logs; compliance exposure.
- **Severity:** Medium
- **Evidence:** `ai/tasks.py:24-29` (`payload=request_data`), `ai/supervisor/main.py:88-94` (`message=request.message`), `ai/core/logger.py:10-18`.
- **Recommended Fix:** Configure `LOGGING` (JSON + redaction); limit logged fields.

### ISSUE-011 — No rate limiting / cost guards
- **Description:** No throttling; each call triggers paid LLM inference.
- **Impact:** Availability + cost-amplification (DoS-by-cost).
- **Severity:** Medium
- **Evidence:** `neurocore/settings.py` (no throttle config), `ai/api/views.py` (no throttle classes).
- **Recommended Fix:** Per-IP/per-user DRF throttling + budget caps.

### ISSUE-012 — No transport/security hardening
- **Description:** None of `SECURE_SSL_REDIRECT`, HSTS, secure cookies, `SECURE_CONTENT_TYPE_NOSNIFF`, `SECURE_PROXY_SSL_HEADER` set.
- **Impact:** Fails production security baseline.
- **Severity:** Medium
- **Evidence:** `neurocore/settings.py` (absent); `ALLOWED_HOSTS = []` at `:33`.
- **Recommended Fix:** Add production security block; run `manage.py check --deploy`.

### ISSUE-013 — GitHub PAT scope assumed broad
- **Description:** Token read from env at call time and used as Bearer; no scoping.
- **Impact:** A leaked/over-scoped token affects all reachable repos.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/github_tool.py:65` (`os.getenv("GITHUB_TOKEN")`), `ai/tools/clients/github_client.py:18`.
- **Recommended Fix:** Least-privilege token / GitHub App scoped to specific repos.

---

## 3. Scalability Issues

### ISSUE-014 — Async offload is illusory (capacity-planning trap)
- **Description:** Because `invoke` runs the GitHub agent before `.delay()`, the worker is held for the full LLM + GitHub call regardless of Celery.
- **Impact:** GitHub requests get **zero** throughput relief and double the work; capacity must assume synchronous + duplicated execution.
- **Severity:** High
- **Evidence:** `ai/supervisor/main.py:105,120`. (Root cause shared with ISSUE-001.)
- **Recommended Fix:** Route to async before `invoke` (see ISSUE-001).

### ISSUE-015 — Supervisor graph + agents + LLM clients rebuilt every request
- **Description:** `get_supervisor()` compiles a new graph and builds 3 agents + 3 `ChatOpenAI` clients per request.
- **Impact:** Per-request CPU/allocation; no warm reuse; latency floor.
- **Severity:** High
- **Evidence:** `ai/supervisor/main.py:15,103`; `ai/agents/document_agent.py:7` (`get_llm()` each build); `ai/core/llm.py:5`.
- **Recommended Fix:** Build once at process start / cache (e.g., `lru_cache`); reuse.

### ISSUE-016 — Blocking synchronous I/O holds web workers
- **Description:** LLM, TMDB, and Permit calls run synchronously on the request thread.
- **Impact:** Throughput bounded by `workers × threads`; bursts saturate the pool.
- **Severity:** High
- **Evidence:** `ai/supervisor/main.py:105` (LLM), `tmdb/client.py:25,41` (`requests.get`), `ai/tools/documents.py` (`async_to_sync(permit.check)`).
- **Recommended Fix:** ASGI + async tool I/O, or push more to Celery; enforce timeouts.

### ISSUE-017 — No DB connection reuse (`CONN_MAX_AGE` unset)
- **Description:** Default `CONN_MAX_AGE=0` → new PG connection per request.
- **Impact:** Connection churn; can exhaust Postgres `max_connections` under load.
- **Severity:** Medium
- **Evidence:** `neurocore/settings.py:88` (no `CONN_MAX_AGE`).
- **Recommended Fix:** Set `CONN_MAX_AGE` or front with PgBouncer.

### ISSUE-018 — Import-time singletons unsafe across workers
- **Description:** Permit client built at import; `httpx.AsyncClient` created at class-definition time.
- **Impact:** Import fails without `PERMIT_API_KEY`; a single async client shared before any loop is unsafe across forked/multi-process Celery workers.
- **Severity:** Medium
- **Evidence:** `mypermit/client.py:17` (`permit_client = get_permit_client()`), `ai/tools/clients/github_client.py:11` (`_client = httpx.AsyncClient(timeout=5)`).
- **Recommended Fix:** Lazily construct per worker (Celery worker-init hooks).

### ISSUE-019 — Fragile event-loop handling in GitHub client
- **Description:** `create_issue` mixes `get_event_loop`/`run_until_complete`/`asyncio.run`.
- **Impact:** `asyncio.run` inside a running loop raises; breaks under concurrency/async contexts.
- **Severity:** Medium
- **Evidence:** `ai/tools/clients/github_client.py:75-95`.
- **Recommended Fix:** Use a synchronous `httpx.Client` for this sync call site, or one consistent async strategy.

### ISSUE-020 — No caching layer
- **Description:** TMDB lookups, Permit decisions, and prompts recomputed every time.
- **Impact:** Repeated upstream cost/latency.
- **Severity:** Medium
- **Evidence:** `neurocore/settings.py` (no `CACHES`); Redis is available (broker) but unused for caching.
- **Recommended Fix:** Short-TTL cache for TMDB + Permit decisions in Redis.

### ISSUE-021 — No pagination on list/search tools
- **Description:** Tools cap `limit` at 25 but offer no offset/pagination.
- **Impact:** Limited result access; combined with ISSUE-022, degrades at volume.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/documents.py:20,58` (cap 25), `ai/tools/movie_discovery.py:80`.
- **Recommended Fix:** Add pagination/offset.

### ISSUE-022 — No DB indexes for hot query paths
- **Description:** Only `request_id` unique + FK indexes exist.
- **Impact:** Sequential scans for `Document(owner, active, created_at)` ordering and `Request.status` filters at scale.
- **Severity:** Low/Medium
- **Evidence:** `ai/models.py`, `documents/models.py` (no `Meta.indexes`).
- **Recommended Fix:** Composite indexes (e.g., `Document(owner, active, created_at)`).

### ISSUE-023 — Single Celery queue, no routing/priority/autoscale
- **Description:** One task on the default queue; no prefetch/acks tuning.
- **Impact:** Bottleneck as async workload grows.
- **Severity:** Low/Medium
- **Evidence:** `ai/tasks.py`, `neurocore/celery.py` (no routing config).
- **Recommended Fix:** Dedicated queues, prefetch/concurrency tuning, autoscale policy.

---

## 4. Performance Issues

### ISSUE-024 — No timeout on LLM calls
- **Description:** `ChatOpenAI` created with only `model`/`temperature`/`api_key`.
- **Impact:** A hung OpenAI call pins a worker indefinitely (unbounded tail latency).
- **Severity:** High
- **Evidence:** `ai/core/llm.py:5-10`.
- **Recommended Fix:** Set request timeout + retries with backoff.

### ISSUE-025 — No timeout on TMDB calls
- **Description:** `requests.get` called without `timeout`.
- **Impact:** Indefinite hang → worker starvation.
- **Severity:** High
- **Evidence:** `tmdb/client.py:25,41`.
- **Recommended Fix:** Explicit timeout + retries.

### ISSUE-026 — Non-sargable document search (`icontains`)
- **Description:** Search uses `Q(title__icontains) | Q(content__icontains)` → `ILIKE '%term%'`.
- **Impact:** Full scans as the table grows.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/documents.py:36-39`.
- **Recommended Fix:** Postgres `pg_trgm` GIN index or full-text search.

### ISSUE-027 — Permit PDP round-trip on every document tool call
- **Description:** A network call to the Permit PDP precedes each ORM operation.
- **Impact:** Multiplies latency for multi-tool requests.
- **Severity:** Medium
- **Evidence:** `ai/tools/documents.py:31,63,96,128,161,189`.
- **Recommended Fix:** Short-TTL decision cache (ties to ISSUE-020).

---

## 5. Reliability Issues

### ISSUE-028 — Async outcome never persisted back to `Response`
- **Description:** The Celery worker computes a result but writes nothing to the DB; the `pending` `Response` stays stale forever.
- **Impact:** No durable record of the actual GitHub outcome; clients can't learn success/failure.
- **Severity:** High
- **Evidence:** `ai/tasks.py` (no DB write), `ai/supervisor/main.py:139-147` (creates `pending` Response only).
- **Recommended Fix:** Worker updates `Response`/`ToolExecution` on completion; add a status endpoint (ISSUE-041).

### ISSUE-029 — Celery task has no retry/backoff and re-raises
- **Description:** `@shared_task(bind=True)` with `raise e`; no `autoretry_for`/backoff/dead-letter.
- **Impact:** Transient GitHub/network failures are lost; no recovery.
- **Severity:** High
- **Evidence:** `ai/tasks.py:21,46-49`.
- **Recommended Fix:** `autoretry_for` + exponential backoff + dead-letter queue.

### ISSUE-030 — Possible `AttributeError` when `config` is empty
- **Description:** `config.get('configurable') or config.get('metadata')` can be `None`, then `.get('user_id')` is called on `None`.
- **Impact:** Unhandled crash when a tool is called with the default empty config.
- **Severity:** Medium
- **Evidence:** `ai/tools/documents.py:22-23` (and similar in other tools); default arg `config: RunnableConfig = {}`.
- **Recommended Fix:** Default to `{}` and guard for missing keys.

### ISSUE-031 — `list_documents` runs Permit check before validating `user_id`
- **Description:** `permit.check` is called (possibly with `user_id=None` → `"None"`) before the `if not user_id` guard.
- **Impact:** Wasted/incorrect authz call; logic-order bug.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/documents.py:63` (check) precedes `:67` (`if not user_id`).
- **Recommended Fix:** Validate `user_id` first, then authorize.

### ISSUE-032 — Mutable default arguments on tools
- **Description:** `config: RunnableConfig = {}` shared mutable default across calls.
- **Impact:** Latent state-bleed/correctness anti-pattern.
- **Severity:** Low
- **Evidence:** `ai/tools/documents.py:11,48,180`, `movie_discovery.py:10,142`, `github_tool.py:19`.
- **Recommended Fix:** Use `None` default + internal `{}`.

---

## 6. Architecture Issues

### ISSUE-033 — Async path layered on top of synchronous routing
- **Description:** The async design was bolted on after the supervisor already executes agents synchronously (root of ISSUE-001/014).
- **Impact:** Structural cause of double-execution and illusory offload.
- **Severity:** Critical (shared with ISSUE-001)
- **Evidence:** `ai/supervisor/main.py:105` then `:119-158`.
- **Recommended Fix:** Make routing decide sync-vs-async *before* invocation.

### ISSUE-034 — Supervisor routing prompt omits `github_agent`
- **Description:** The routing prompt describes only `document_agent` and `movie_agent`, though `github_agent` is registered.
- **Impact:** Unreliable GitHub routing; selection leans on name detection.
- **Severity:** Medium
- **Evidence:** `ai/supervisor/main.py:25-38` (prompt), `:61-77` (`_extract_selected_agent`).
- **Recommended Fix:** Add `github_agent` to the routing prompt with explicit rules.

### ISSUE-035 — Tools return dataclass contracts to the ReAct agent
- **Description:** Movie/GitHub tools return `ToolResultContract` objects; ReAct agents expect serializable (string) tool output.
- **Impact:** Potential serialization/reasoning issues; structural mismatch.
- **Severity:** Medium
- **Evidence:** `ai/tools/movie_discovery.py:100-109`, `ai/tools/github_tool.py:88-97`.
- **Recommended Fix:** Return strings/JSON to the agent; keep contracts for internal layers.

### ISSUE-036 — Conversation memory scaffolded but never wired
- **Description:** Factories accept `checkpointer`, but `run_supervisor` is always called without one → stateless.
- **Impact:** No multi-turn capability; "assistant" framing unsupported.
- **Severity:** Medium
- **Evidence:** `ai/agents/*` (param), `ai/supervisor/main.py:15`, `ai/api/views.py:82` (no checkpointer).
- **Recommended Fix:** Wire a persistent checkpointer with session ids.

### ISSUE-037 — `context`/`constraints` accepted but never used
- **Description:** Both flow into `RequestContract` and are never read downstream.
- **Impact:** Dead inputs; misleading API surface.
- **Severity:** Low
- **Evidence:** `ai/core/contracts.py:13-17`, `ai/api/serializers.py:7-8`.
- **Recommended Fix:** Consume them or remove from the contract/serializer.

### ISSUE-038 — Hardcoded single LLM model/provider
- **Description:** Model fixed to `gpt-4o-mini`; no provider abstraction.
- **Impact:** Model/provider changes require code edits; no flexibility.
- **Severity:** Low/Medium
- **Evidence:** `ai/core/llm.py:5`.
- **Recommended Fix:** Make model/provider configurable.

---

## 7. Code Quality Issues

### ISSUE-039 — Dead code
- **Description:** Unused import and an unused module constant; an orphan wrapper never called.
- **Impact:** Confusion/noise; signals weak hygiene.
- **Severity:** Low
- **Evidence:** `ai/api/views.py:2` (`import uuid` unused), `tmdb/client.py:5` (`url` constant unused), `ai/agents/movie_agent.py:22` (`run_movie_discovery_agent` has no caller).
- **Recommended Fix:** Remove.

### ISSUE-040 — No idempotency on side-effecting tools
- **Description:** `create_github_issue` has no dedupe/idempotency key.
- **Impact:** Retries (or ISSUE-001) create duplicate issues.
- **Severity:** Medium (reliability-adjacent)
- **Evidence:** `ai/tools/github_tool.py` (no idempotency), `ai/tasks.py`.
- **Recommended Fix:** Idempotency key on `(request_id, repo, title)`; check-before-create.

### ISSUE-042 — Duplicated boilerplate across tools
- **Description:** `configurable = config.get('configurable') or config.get('metadata')` and the log/trace try/except scaffolding are copy-pasted in every tool.
- **Impact:** Cross-cutting changes must be repeated; higher defect risk.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/documents.py:22,61,90,126,155,184`, `ai/tools/movie_discovery.py`, `ai/tools/github_tool.py`.
- **Recommended Fix:** Extract a config-accessor + a logging/trace decorator.

### ISSUE-043 — Inconsistent agent factories
- **Description:** `get_document_agent` ignores its `model` arg (always `get_llm()`), unlike the movie/github factories.
- **Impact:** Breaks model injection/testing for documents; inconsistency.
- **Severity:** Low
- **Evidence:** `ai/agents/document_agent.py:7` vs `ai/agents/movie_agent.py:9`, `ai/agents/github_agent.py:9`.
- **Recommended Fix:** Honor the injected `model`.

### ISSUE-044 — Redundant/duplicate config plumbing in settings
- **Description:** `OPENAI_API_KEY` read twice; both `decouple.config` and `dotenv.load_dotenv()` used.
- **Impact:** Confusing config story; drift risk.
- **Severity:** Low
- **Evidence:** `neurocore/settings.py:31,140` (duplicate), `:14,37` (decouple + dotenv).
- **Recommended Fix:** Single config mechanism; declare each key once.

---

## 8. Technical Debt

### ISSUE-045 — No infrastructure or CI/CD
- **Description:** No Dockerfile, compose, Procfile, or `.github` workflows; only `pytest.ini`.
- **Impact:** Manual local setup (Postgres+Redis); no automated tests/lint/deploy gate; onboarding friction.
- **Severity:** High
- **Evidence:** Repo-wide search (excluding `venv/`) found only `src/pytest.ini`.
- **Recommended Fix:** Add Dockerfile + `docker-compose` (web/worker/Postgres/Redis) + a CI workflow.

### ISSUE-046 — `python-dotenv` imported but not declared
- **Description:** `settings.py` imports `dotenv`, absent from `requirements.txt`.
- **Impact:** Fresh `pip install -r requirements.txt` may not provide `dotenv` → `ModuleNotFoundError` at startup.
- **Severity:** High
- **Evidence:** `neurocore/settings.py:37` (`from dotenv import load_dotenv`) vs `requirements.txt` (only `python-decouple`).
- **Recommended Fix:** Add `python-dotenv` (or drop the import and use decouple only).

### ISSUE-047 — `jupyter` declared as a runtime dependency
- **Description:** Heavy dev tool in the only requirements file.
- **Impact:** Bloated production installs/images.
- **Severity:** Low/Medium
- **Evidence:** `requirements.txt` (`jupyter`).
- **Recommended Fix:** Move to a dev extra / separate requirements.

### ISSUE-048 — Unpinned dependencies, no lockfile
- **Description:** Ranges/none for all packages; `langgraph`, `langgraph-supervisor`, `permit`, DRF, etc. unpinned.
- **Impact:** Non-reproducible builds; exposure to breaking upstream changes / supply-chain risk.
- **Severity:** Medium
- **Evidence:** `requirements.txt`.
- **Recommended Fix:** Pin exact versions + lockfile.

### ISSUE-049 — Dead config: `GOOGLE_API_KEY`
- **Description:** Declared in settings; no Google package in deps and no usage in `src/`.
- **Impact:** Misleading config; implies unbuilt capability.
- **Severity:** Low
- **Evidence:** `neurocore/settings.py:30`; no `google-*` in `requirements.txt`; no usage in `src/`.
- **Recommended Fix:** Remove or implement.

### ISSUE-050 — Hardcoded Redis broker/backend URLs
- **Description:** Celery broker/result URLs hardcoded to localhost.
- **Impact:** Not environment-portable.
- **Severity:** Medium
- **Evidence:** `neurocore/settings.py:148-149`.
- **Recommended Fix:** Drive from env.

### ISSUE-051 — `ToolExecution` written only by the GitHub tool
- **Description:** Document/movie tools don't persist tool-level audit rows.
- **Impact:** Incomplete audit trail for 2 of 3 domains.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/github_tool.py:118-130` (writes) vs `ai/tools/documents.py`, `ai/tools/movie_discovery.py` (no writes).
- **Recommended Fix:** Record `ToolExecution` for all tools (via the proposed decorator, ISSUE-042).

---

## 9. Test Coverage Issues

### ISSUE-052 — GitHub integration tests contradict the implementation
- **Description:** Tests assert `status="success"` for GitHub, but the code returns `"accepted"`.
- **Impact:** Tests are red/stale; CI (if added) would fail; false signal of correctness.
- **Severity:** High
- **Evidence:** `tests/integration/test_github_integration.py:29,47,63` vs `ai/supervisor/main.py:149` (`status="accepted"`).
- **Recommended Fix:** Update assertions to the async contract; mock the LLM and broker.

### ISSUE-053 — API/orchestration tests assert wrong status code on failure
- **Description:** Tests expect HTTP `200` for `status="failure"`; the view returns `400`.
- **Impact:** Red/stale tests; false confidence.
- **Severity:** High
- **Evidence:** `tests/integration/test_orchestration_flow.py:73`, `tests/api/test_query_endpoint.py:126` vs `ai/api/views.py:110-111`.
- **Recommended Fix:** Align assertions with the implemented mapping.

### ISSUE-054 — ORM-touching tests lack `@pytest.mark.django_db`
- **Description:** No `conftest.py`, no markers, no global DB enablement; function tests that reach the ORM will error.
- **Impact:** Endpoint happy-path/failure tests error under `pytest-django`.
- **Severity:** Medium
- **Evidence:** No `conftest.py` (verified); no `django_db`/`databases` markers (grep returned none); `pytest-django` installed; `ai/api/views.py:61` hits `Request.objects.create`.
- **Recommended Fix:** Add the marker / a `conftest.py` enabling DB; mock where appropriate.

### ISSUE-055 — Integration tests depend on live external services
- **Description:** GitHub integration tests call the real `ChatOpenAI` and `.delay()` (no LLM/broker mock).
- **Impact:** Require `OPENAI_API_KEY` + a running broker; non-deterministic/CI-hostile.
- **Severity:** Medium
- **Evidence:** `tests/integration/test_github_integration.py` (mocks only `create_issue`, not `get_supervisor`/LLM).
- **Recommended Fix:** Mock the supervisor/LLM and Celery; use `CELERY_TASK_ALWAYS_EAGER` in tests.

### ISSUE-056 — No CI; trivial smoke test
- **Description:** No pipeline runs the suite; `test_smoke` asserts `True`.
- **Impact:** Regressions ship silently.
- **Severity:** High
- **Evidence:** no `.github` (verified); `tests/test_smoke.py:1-2`.
- **Recommended Fix:** CI running tests + `manage.py check --deploy` + lint.

### ISSUE-057 — No coverage for critical paths
- **Description:** No tests exercise auth, the double-execution path, document/movie tool authz, or async result handling.
- **Impact:** The riskiest behaviors are unguarded.
- **Severity:** Medium
- **Evidence:** `src/tests/` contents (no such tests).
- **Recommended Fix:** Add targeted tests after fixing ISSUE-001/002.

---

## 10. Production Readiness Issues

### ISSUE-058 — No `LOGGING` configuration
- **Description:** `log_event` passes a raw dict to `logging.info`; no handlers/formatters/levels defined.
- **Impact:** Undefined/inconsistent log output; no JSON/aggregation.
- **Severity:** Medium
- **Evidence:** `ai/core/logger.py:7-18`; `neurocore/settings.py` (no `LOGGING`).
- **Recommended Fix:** Add a `LOGGING` dict (JSON formatter, levels, redaction).

### ISSUE-059 — No monitoring / metrics / error tracking
- **Description:** No metrics export or error tracker; `TraceContext` is in-memory only.
- **Impact:** No production visibility/alerting.
- **Severity:** Medium
- **Evidence:** `ai/core/tracing.py` (returned in response only); no integrations in repo.
- **Recommended Fix:** Add metrics + error tracking; export trace to OpenTelemetry.

### ISSUE-060 — No health/readiness endpoint
- **Description:** No `/health` route.
- **Impact:** No liveness/readiness for orchestrators/LBs.
- **Severity:** Medium
- **Evidence:** `neurocore/urls.py`, `ai/api/urls.py` (only admin + agent/query).
- **Recommended Fix:** Add health/readiness endpoints.

### ISSUE-061 — No async result/status endpoint
- **Description:** `202` returns a `task_id` with no way to fetch the outcome.
- **Impact:** Clients can't complete the async round-trip.
- **Severity:** Medium
- **Evidence:** `ai/api/urls.py` (single route), `ai/supervisor/main.py:152`.
- **Recommended Fix:** Add a task-status/result endpoint (pairs with ISSUE-028).

### ISSUE-062 — No backup/recovery or data-retention policy
- **Description:** No scripts/config/infra for backups or retention of audit tables.
- **Impact:** Data-loss and compliance risk.
- **Severity:** Medium
- **Evidence:** **NOT VERIFIED IN CODEBASE** — no infra/scripts exist to confirm any policy.
- **Recommended Fix:** Define managed backups + retention for `Request`/`Response`/`ToolExecution`.

---

## 11. Product Issues

### ISSUE-063 — "Movies" agent is demo filler
- **Description:** TMDB search/details is not a business capability.
- **Impact:** Inflates the "multi-agent" story; weakens product positioning.
- **Severity:** Low/Medium
- **Evidence:** `ai/tools/movie_discovery.py`, `tmdb/client.py`.
- **Recommended Fix:** Replace with a real connector (ticketing/knowledge/DB).

### ISSUE-064 — No conversation memory (product depth)
- **Description:** Stateless requests (see ISSUE-036).
- **Impact:** Cannot function as a multi-turn assistant.
- **Severity:** Medium
- **Evidence:** `ai/api/views.py:82` (no checkpointer).
- **Recommended Fix:** Sessions + persistent checkpointer.

### ISSUE-065 — No UI / audit console
- **Description:** Only a JSON API + Django admin registering `Document`; the audit tables aren't even in admin.
- **Impact:** Non-engineers can't operate or inspect activity; the audit asset is not surfaced.
- **Severity:** Low/Medium
- **Evidence:** `documents/admin.py:6` (only `Document` registered); `Request`/`Response`/`ToolExecution` not registered.
- **Recommended Fix:** Register audit models in admin and/or build a queryable activity console.

### ISSUE-066 — No multi-tenancy
- **Description:** No tenant isolation across data/authz.
- **Impact:** Blocks SaaS/enterprise use.
- **Severity:** Low/Medium
- **Evidence:** `ai/models.py`, `documents/models.py` (no tenant dimension).
- **Recommended Fix:** Introduce tenant scoping for data + authz.

---

## Final Roadmap

### P0 — Immediate (correctness, security, build/test integrity)
- ISSUE-001 / ISSUE-033 — fix GitHub double-execution & illusory async
- ISSUE-002 — add authentication; derive `user_id` from principal
- ISSUE-008 / ISSUE-009 — authz on real identity; guard destructive tool
- ISSUE-046 — declare `python-dotenv` (broken fresh install)
- ISSUE-052 / ISSUE-053 / ISSUE-056 — fix red tests + add CI
- ISSUE-040 — idempotency for issue creation
- ISSUE-005 / ISSUE-006 / ISSUE-007 — `DEBUG=False`, real `SECRET_KEY`, env DB creds

### P1 — High
- ISSUE-003 / ISSUE-004 — SSRF validation; stop leaking exceptions
- ISSUE-011 — rate limiting / cost guards
- ISSUE-014 / ISSUE-016 — relieve worker blocking (true async)
- ISSUE-015 — reuse compiled supervisor/clients
- ISSUE-024 / ISSUE-025 — LLM + TMDB timeouts
- ISSUE-028 / ISSUE-029 — persist async outcome; Celery retries
- ISSUE-045 — infrastructure (Docker/compose) + CI hardening
- ISSUE-058 — `LOGGING` config + redaction (ties ISSUE-010)
- ISSUE-061 — async status/result endpoint

### P2 — Medium
- ISSUE-012 — security headers / `ALLOWED_HOSTS`
- ISSUE-017 / ISSUE-020 / ISSUE-027 — connection reuse, caching
- ISSUE-018 / ISSUE-019 — per-worker clients; sync GitHub client
- ISSUE-034 / ISSUE-035 — routing prompt; tool return types
- ISSUE-036 / ISSUE-064 — conversation memory
- ISSUE-048 / ISSUE-050 — pin deps; env Redis URLs
- ISSUE-059 / ISSUE-060 — monitoring/metrics; health endpoint
- ISSUE-030 / ISSUE-031 — config-None crash; authz ordering
- ISSUE-051 — full `ToolExecution` audit
- ISSUE-062 — backups/retention (NOT VERIFIED — define policy)

### P3 — Low
- ISSUE-013 — least-privilege GitHub token
- ISSUE-021 / ISSUE-022 / ISSUE-026 — pagination, indexes, search index
- ISSUE-023 — Celery queues/tuning
- ISSUE-037 / ISSUE-038 — consume `context`/`constraints`; configurable model
- ISSUE-039 / ISSUE-042 / ISSUE-043 / ISSUE-044 — dead code, dedupe, factory consistency, settings cleanup
- ISSUE-032 — mutable defaults
- ISSUE-047 / ISSUE-049 — `jupyter` dev extra; remove dead `GOOGLE_API_KEY`
- ISSUE-054 / ISSUE-055 / ISSUE-057 — test infra (db markers, eager Celery, critical-path tests)
- ISSUE-063 / ISSUE-065 / ISSUE-066 — real connector, audit console, multi-tenancy

---

## Summary

> Note: IDs run ISSUE-001…ISSUE-066 with no ISSUE-041 (renumbered during drafting), so the count is by enumerated issues, not max ID.

- **Total Issues Found:** **65**
- **Critical Count:** **2** (ISSUE-001, ISSUE-002; ISSUE-033 is the shared architectural root of ISSUE-001)
- **High Priority Count (Severity = High):** **14** — ISSUE-003, 005, 006, 007, 008, 009, 014, 015, 016, 024, 025, 028, 029, 045, 046, 052, 053, 056 carry High or Critical severity; of these the **P0+P1 high-severity set** is the actionable "high priority" bucket. (Critical = 2; High-severity = 16.)
- **By category:** Critical 2 · Security 11 · Scalability 10 · Performance 4 · Reliability 5 · Architecture 6 · Code Quality 5 · Technical Debt 7 · Test Coverage 6 · Production Readiness 5 · Product 4.

### Overall Project Health Score: **38 / 100 (Poor–Fair)**

**Justification (evidence-based):**
- **Strong skeleton (+):** clean layering, typed contracts (`ai/core/contracts.py`), centralized + unit-tested error mapping (`tests/reliability/test_error_mapping.py`), coherent migrations, secrets correctly gitignored.
- **Critical correctness/security debt (−):** double-execution & illusory async (ISSUE-001), unauthenticated API with destructive tools (ISSUE-002/009), SSRF (ISSUE-003).
- **Untrustworthy verification (−):** red/stale tests + no CI (ISSUE-052/053/056), broken fresh install (ISSUE-046).
- **No operational foundation (−):** no infra, logging, monitoring, health, or async result path (ISSUE-045/058/059/060/061).

**Interpretation:** the architecture earns credit, but the combination of a self-defeating headline feature, an open door on the API, and a test suite that doesn't match the code places the project in the **Poor–Fair** band. Clearing the **P0** set (≈8 issues) would realistically lift this to ~60/100; clearing **P0+P1** would approach ~70/100.

*Scores and severities are reviewer judgment; all underlying facts are tied to repository evidence or explicitly marked **NOT VERIFIED IN CODEBASE**.*
