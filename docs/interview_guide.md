# Interview Guide

A complete kit for explaining **neurocore** in interviews — from a one-line resume bullet to a five-minute deep dive — plus 50+ practice questions with guidance. Everything is grounded in the actual implementation (Django + DRF + LangGraph supervisor over document/movie/GitHub agents; Celery/Redis async; PostgreSQL audit trail; Permit.io authorization).

> **Authoritative reference:** On GitHub async behavior and test-suite status, `project_master_doc.md` and `final_review.md` are authoritative. This guide has been corrected to state both honestly.

---

## 1. Resume explanation

**One-line bullet:**
> Built **neurocore**, a multi-agent LLM orchestration backend (Django REST + LangGraph) that routes natural-language requests to specialized agents (documents, movies, GitHub), with per-action authorization (Permit.io), full request/response/tool audit trail in PostgreSQL, structured tracing, and Celery/Redis async execution for slow external operations.

**Condensed (if space is tight):**
> Designed a Django/DRF backend that uses an LLM "supervisor" (LangGraph) to route requests to specialized AI agents, with structured contracts, per-request tracing, a PostgreSQL audit trail, and Celery-based async execution.

**Bullet variants by emphasis:**
- *Architecture:* "Layered agent backend — API → supervisor → agents → tools — with typed dataclass contracts and a centralized error vocabulary."
- *Reliability/governance:* "Persisted every request, response, and tool execution; integrated Permit.io for per-action authorization on agent tools."
- *Async (state honestly):* "Added a Celery/Redis path for GitHub returning 202 + task id — and found a bug: the agent runs synchronously during `invoke` first, so the offload is ineffective and the issue is created twice. I can walk through the fix."

---

## 2. One-minute explanation (~150 words)

> neurocore is a backend that lets you send one natural-language request and have an AI figure out which system should handle it. It's built on Django and Django REST Framework, with LangGraph providing a "supervisor" agent — an LLM that reads the request and routes it to one of three specialized agents: a document agent that does CRUD over a user's documents, a movie agent that queries TMDB, and a GitHub agent that creates issues.
>
> What makes it more than a demo is the production scaffolding: every request, response, and tool call is persisted in PostgreSQL as an audit trail; each step is recorded in a structured trace returned to the caller; errors are mapped to a stable contract; document actions are authorized through Permit.io; and there's a Celery/Redis path that returns a 202 with a task id for GitHub. (In interviews I'm candid that this async path has a known bug — the agent runs synchronously first, so it doesn't actually offload and double-executes — which is itself a good thing to discuss.)

---

## 3. Two-minute explanation (~300 words)

> **The problem:** when you put LLM agents in front of multiple backend capabilities, you need three things prototypes usually lack — routing across capabilities, governance (authz + audit), and a way to handle mixed fast/slow operations. neurocore is a reference architecture for exactly that, built on a conventional, ownable stack.
>
> **The shape:** it's a Django REST backend with one endpoint, `POST /api/agent/query`. A request carries a `message` and a `user_id`. The view validates it, generates a UUID `request_id`, persists a `Request` row, and calls `run_supervisor`. The supervisor is a LangGraph `create_supervisor` graph — an LLM that routes to one of three ReAct agents (documents, movies, GitHub), each built with `create_react_agent` and bound to a set of LangChain tools.
>
> **Execution model:** document and movie requests run inline and return `200` with the answer. GitHub requests are dispatched to a Celery task over Redis, returning `202` with a task id. Important caveat I'd flag: as written, the supervisor's `invoke` already runs the GitHub agent synchronously *before* the task is queued (`main.py:105` then `:120`), so the worker is not actually freed and the issue is created twice — a bug I'd fix by routing to async before invoking.
>
> **Governance:** every outcome is written as a `Response`, and GitHub tool calls as `ToolExecution`, so there's a full audit trail in PostgreSQL. A `TraceContext` accumulates `(layer, event, details)` steps that come back in the response `meta`. Document tools enforce per-action authorization via Permit.io. Errors flow through a single `AppError` → `ErrorContract` mapper with a stable code vocabulary.
>
> **Design philosophy:** typed dataclass contracts at every boundary (`RequestContract`, `AgentResultContract`, `ToolResultContract`, `SupervisorResultContract`), a clear layered design (API → supervisor → agents → tools → core), and structured logging at each layer.
>
> **Honest status:** it's a strong prototype. I can also walk through what it would need for production — authentication, fixing a double-execution bug in the GitHub path, caching, and reusing the compiled graph instead of rebuilding it per request.

---

## 4. Five-minute explanation (~700 words, narrated walkthrough)

**Open with the problem (30s).**
> Teams want a single natural-language entry point that can act across many systems, but three things are hard: routing the request to the right capability, governing what the agent does (who's allowed, and what happened), and handling the fact that some actions are instant while others are slow external calls. neurocore is my take on solving those on a conventional Django/Postgres/Redis/Celery stack rather than a proprietary AI runtime.

**Describe the request lifecycle (90s).**
> There's one endpoint: `POST /api/agent/query`. The DRF view (`AgentQueryAPIView`) does five things: generates a UUID `request_id` and a `TraceContext`; validates the body with a serializer (`message` required, optional `user_id`/`context`/`constraints`); persists a `Request` row with status `pending`; builds a `RequestContract`; and calls `run_supervisor`. The response is always the same envelope — `status`, `selected_agent`, `result`, `error`, and `meta` with the full trace — and the HTTP code maps to the outcome: 200 for sync success, 202 for async GitHub, 400 for validation or execution failure.

**Explain the orchestration core (90s).**
> `run_supervisor` builds a LangGraph supervisor via `langgraph_supervisor.create_supervisor`, passing three agents and a routing prompt, then compiles it. Each agent is a `create_react_agent` with its own tools, prompt, and unique name — `document_agent`, `movie_agent`, `github_agent`. I invoke the graph with the user message and a `configurable` carrying `user_id` and `request_id`, then extract the final message and the selected agent from the returned message stream.
>
> The tools are LangChain `@tool` functions. Document tools do CRUD/search over a Django `Document` model and call Permit.io `check(user, action, "document")` before every operation. Movie tools wrap a TMDB REST client. The GitHub tool calls a GitHub API client and maps HTTP status codes — 401, 403, 404, 422, 429, 5xx — to structured error codes.

**Cover the async model and governance (60s).**
> When the supervisor selects `github_agent`, I dispatch a Celery task — `execute_github_issue_task.delay(...)` — over Redis, write a `pending` `Response`, and return 202 with the task id. The worker reconstructs the request and runs the GitHub agent. Meanwhile, governance is continuous: every request and response is persisted, GitHub tool calls are recorded as `ToolExecution` rows, every layer emits a structured `log_event`, and the `TraceContext` gives a step-by-step record returned to the caller. Errors everywhere flow through one mapper that turns exceptions into a typed `ErrorContract` with a stable code.

**Close with design judgment and honesty (60s).**
> The design principles are: typed contracts at every boundary so layers are testable and stable; a single error vocabulary; and clear separation between API, supervisor, agents, tools, and cross-cutting core utilities.
>
> I'm also clear-eyed about what's unfinished. The endpoint has no authentication yet and trusts the `user_id` in the body. There's a bug where the GitHub path can execute twice — the supervisor invoke may already run the agent before the Celery task runs it again — which I'd fix by routing to async before invoking. For performance, I rebuild the whole supervisor graph and LLM clients on every request, which I'd cache; and TMDB calls have no timeout. I've documented all of this in security, scalability, performance, and production-readiness reviews, with a phased roadmap that fixes correctness and security before adding capability or scale.

**If they want to go deeper, offer threads:** the contract design, the trace/audit model, the sync-vs-async decision, or the LLM-routing-vs-deterministic tradeoff.

---

## 5. 50+ interview questions

Organized by theme. Use these to rehearse; each has a short pointer to what a strong answer covers.

### A. Architecture & design (1–10)
1. **Walk me through a request end-to-end.** → view → request_id/trace → validate → persist Request → run_supervisor → agent/tool → Response → envelope.
2. **Why a supervisor pattern instead of one big prompt with all tools?** → separation of concerns, smaller tool sets per agent, clearer routing, independent evolution.
3. **Why LangGraph specifically?** → prebuilt ReAct agents + supervisor composition; you still own persistence/API/authz.
4. **Explain your layering (API/supervisor/agents/tools/core).** → responsibilities + the top-down data flow.
5. **Why dataclass contracts at each boundary?** → typed, testable, serializable (`asdict`), stable client envelope.
6. **How would you add a fourth agent?** → factory in `ai/agents`, register in `get_supervisor`, extend prompt + `_extract_selected_agent`.
7. **Where does cross-cutting logic live and why?** → `ai/core` (contracts, errors, llm, logger, tracing) to avoid duplication.
8. **How is `user_id` propagated to tools?** → API → RequestContract → supervisor `configurable` → tool `RunnableConfig`.
9. **What's the role of `RunnableConfig` in your tools?** → carries `configurable` (`user_id`, `request_id`, `trace`) into tool functions.
10. **What would you change about the architecture if starting over?** → reuse compiled graph; route async before invoke; consume context/constraints; consistent tool return types.

### B. Orchestration & LLM routing (11–18)
11. **How does the supervisor decide which agent handles a request?** → LLM reads message against routing prompt; selection parsed from message stream.
12. **What happens if routing is wrong or ambiguous?** → no fallback today; discuss adding a clarification/NO_AGENT_MATCH path.
13. **Your routing prompt only mentions two of three agents — what's the risk?** → GitHub routing relies on name detection; unreliable; fix the prompt.
14. **How do you extract the final answer and selected agent?** → `_extract_final_message`/`_extract_selected_agent` over `messages`.
15. **What model do you use and why?** → `gpt-4o-mini`, `temperature=0` for deterministic routing; it's hardcoded — I'd make it configurable.
16. **How would you make routing deterministic/testable?** → temperature 0 + eval set; or a hybrid rule+LLM router; cache routing.
17. **How do you prevent prompt injection from triggering destructive tools?** → today nothing; discuss authz backstop, repo allowlists, human-in-the-loop for deletes.
18. **How would you support multi-step plans across agents?** → durable workflow (Temporal) or supervisor loops with checkpointing.

### C. Async, Celery & concurrency (19–27)
19. **Why is GitHub async but documents/movies sync?** → *Intent:* GitHub is the slow/external/failure-prone path, so move it off the web worker. *Reality (be honest):* the offload is ineffective — `invoke` runs the agent synchronously first (`main.py:105`), so the worker isn't freed and the issue is created twice (`:120`). The fix is to route to async before invoking.
20. **Walk through the Celery task flow.** → `.delay` → Redis → worker → `SimpleNamespace` → `run_github_agent` → serialize result.
21. **There's a double-execution bug — explain it.** → `supervisor.invoke` may run the agent, then the task runs it again; duplicate issues + cost.
22. **How would you fix the double execution?** → detect GitHub intent and route to async *before* the synchronous invoke; or remove the redundant path.
23. **How do you make issue creation idempotent?** → idempotency key / dedupe on (request_id, repo, title); check before create.
24. **A client gets a 202 with a task id — how do they get the result?** → today they can't via API; I'd add a status/result endpoint and write outcomes back to Response.
25. **What broker/result backend do you use?** → Redis db 0 (broker), db 1 (results); note they're hardcoded.
26. **What concurrency issues exist in the GitHub client?** → shared `AsyncClient` at import; `get_event_loop`/`asyncio.run` juggling fails under running loops.
27. **How would you handle worker failures/retries?** → `autoretry_for` + backoff + dead-letter; currently it just re-raises.

### D. Data & persistence (28–34)
28. **What does your data model capture?** → Request, Response (1:1), ToolExecution (1:N); Document for domain data.
29. **Why store output as JSON (`output_data`) instead of text?** → structured, queryable, supports both sync and async shapes.
30. **Which tools write ToolExecution?** → only the GitHub tool; document/movie don't — incomplete audit.
31. **What's wrong with `user_id` typing?** → serializer Int, model CharField, FK filter expects int, Permit casts to string.
32. **How would you index for scale?** → composite `Document(owner, active, created_at)`; index `Request.status`; `pg_trgm` for search.
33. **What migration history exists?** → ai 0001/0002 (renamed error→error_message, added output_data/error_code/status), documents 0001.
34. **Is the async outcome persisted?** → no — worker result stays in Redis; the `pending` Response is never updated. I'd fix that.

### E. Security (35–42)
35. **What's the biggest security issue?** → no authentication; `user_id` self-asserted → full horizontal privilege escalation.
36. **You integrated Permit.io — does that make it secure?** → no; it authorizes a spoofable identity until real auth binds `user_id`.
37. **What's risky in your settings defaults?** → `DEBUG=True`, insecure `SECRET_KEY` fallback, hardcoded DB creds, empty `ALLOWED_HOSTS`.
38. **Are any secrets committed?** → no — `.env`, `venv/`, `db.sqlite3` are gitignored; I verified with `git ls-files`.
39. **How do you protect against cost-based abuse?** → not yet; add throttling + per-user budgets; each call is paid LLM inference.
40. **What sensitive data could leak via logs?** → request messages, payloads, repo/title; `log_event` forwards arbitrary kwargs; add redaction.
41. **How would you handle the GitHub token securely?** → least-privilege PAT or GitHub App scoped to specific repos; it's read from env at call time.
42. **CSRF — why does the POST work without a token?** → DRF APIView without SessionAuthentication isn't CSRF-protected; fine for token auth, intentional to note.

### F. Performance & scalability (43–49)
43. **What dominates request latency?** → OpenAI round-trips in `supervisor.invoke`.
44. **What avoidable work happens per request?** → rebuilding the supervisor graph + 3 agents + LLM clients every call; cache them.
45. **Where are timeouts missing?** → TMDB `requests.get` has none; LLM has no explicit timeout → unbounded tail latency.
46. **How does sync blocking I/O limit throughput?** → each request holds a worker for the full multi-second call; bounded by workers×threads.
47. **What would you cache and how?** → TMDB results and Permit decisions (short TTL) in Redis; possibly routing.
48. **What's the DB connection concern?** → `CONN_MAX_AGE` unset → new connection per request; set it or use PgBouncer.
49. **How does this scale horizontally?** → web behind LB (but low per-worker throughput); Celery scales out once client lifecycle is fixed.

### G. Testing, ops & product (50–58)
50. **What's your test coverage like? (be honest)** → pytest across api/contracts/supervisor/reliability/integration, but **part of the suite is currently red/stale**: GitHub integration tests assert `status="success"` while the code now returns `"accepted"`, and two API tests assert HTTP 200 on failure while the view returns 400; some ORM tests also lack `@pytest.mark.django_db`. Contracts and error-mapping unit tests pass. There is no CI. Fixing/greening the suite + adding CI is a top priority.
51. **How would you test LLM-dependent routing deterministically?** → mock the LLM/agents; assert on contracts; eval set for routing quality.
52. **What's missing for production?** → auth, prod settings, observability, rate limiting, health checks, idempotency (see readiness doc).
53. **How would you observe this in production?** → LOGGING config (JSON+redaction), Sentry, metrics, export TraceContext to OpenTelemetry.
54. **Who is this for / what problem does it solve?** → backend/platform teams adding a governed AI action layer on a conventional stack.
55. **Who are the competitors and how do you differ?** → agent frameworks (you assemble on top), managed platforms (you're self-hosted/audit-first).
56. **What's the startup/enterprise potential?** → strongest as an open governance-first reference architecture; enterprise needs the readiness work + real connectors.
57. **If you had one week, what would you fix first?** → double-execution + auth + prod settings; then graph reuse + timeouts.
58. **What did you learn building this?** → orchestration patterns, contract-driven boundaries, the gap between an agent demo and a governed, operable service.

### Curveballs (59–62)
59. **Why not just use OpenAI Assistants / Bedrock Agents?** → control, self-hosting, data residency, DB-resident audit; tradeoff is ops burden.
60. **Why Django instead of FastAPI for an AI service?** → ORM/admin/migrations/auth ecosystem + Celery integration; tradeoff is sync-first model.
61. **Is "movies" a real capability?** → no, it's an illustrative domain; I'd swap in real connectors (Jira/Slack/internal DBs).
62. **What's the single thing you're proudest of, and the single thing that embarrasses you?** → proud: the contract/trace/audit governance layer. Embarrassed: the double-execution bug — but I found, documented, and have a fix for it.

---

## 6. Delivery tips

- **Lead with the problem, not the tech.** "Route + govern + handle mixed latency" lands better than "I used LangGraph."
- **Be honest about gaps.** Naming the double-execution bug and the auth gap *raises* credibility — it shows you can evaluate your own system.
- **Have one diagram in your head:** `API → Supervisor → {doc, movie, github} agents → tools → external systems`, with GitHub branching to Celery.
- **Know your file map** so you can answer "where is that in code?" instantly (`ai/api/views.py`, `ai/supervisor/main.py`, `ai/tools/`, `ai/core/`, `ai/tasks.py`, `ai/models.py`).
- **Scale your answer to the question.** Don't give the 5-minute version when they asked a yes/no.
