# Design Tradeoffs

This document records the significant design decisions visible in the code, the tradeoff each one makes, and where it shows up. The goal is to make implicit choices explicit so future changes are intentional. Each entry is grounded in source on branch `enhance-flow`.

## 1. LLM supervisor routing vs. deterministic routing

**Decision:** Route requests with an LLM supervisor (`langgraph_supervisor.create_supervisor`) rather than a rule-based intent classifier. — `ai/supervisor/main.py:15`

| Gain | Cost |
|------|------|
| Flexible, natural-language routing; new agents added by prompt | Non-deterministic routing; an OpenAI call on the critical path for *every* request; harder to test; routing prompt only describes 2 of 3 agents (`:25`), so GitHub routing leans on name detection in `_extract_selected_agent` (`:61`) |

**Note:** the cost surfaces directly in latency/spend (see `performance_review.md` P1/P2) and routing reliability.

## 2. Synchronous for documents/movies, asynchronous for GitHub

**Decision:** Documents/movies run inline (return `200`); GitHub is offloaded to Celery (returns `202` + `task_id`). — `ai/supervisor/main.py:119`, `ai/tasks.py`

| Gain | Cost |
|------|------|
| The slowest/most failure-prone external path (GitHub) doesn't hold the web worker | Two execution models to reason about; clients must handle both `200` and `202`; **no endpoint to retrieve the async result**, and the `pending` `Response` is never updated by the worker |

**Tension:** the split is only applied to GitHub; OpenAI and TMDB/Permit calls still block the worker (`scalability_review.md` SC2). And the async layer was added *on top of* synchronous invocation rather than replacing it, producing the double-execution bug (#3).

## 3. Async path layered on top of sync invoke (the double-execution tradeoff)

**Decision:** `supervisor.invoke(...)` runs first; *then* GitHub is detected and dispatched to Celery. — `ai/supervisor/main.py:105` then `:119`

| Intended gain | Actual cost |
|---------------|-------------|
| Minimal change to add async without restructuring routing | GitHub work can execute twice (sync invoke may already run the agent, then the task re-runs it): duplicate OpenAI spend, duplicate GitHub issues |

This is the clearest example of a shortcut tradeoff that should be revisited — route to async *before* invoking.

## 4. Dataclass contracts as the universal interchange

**Decision:** Every layer speaks in `@dataclass` contracts (`RequestContract`, `ToolResultContract`, `AgentResultContract`, `SupervisorResultContract`, `ErrorContract`). — `ai/core/contracts.py`

| Gain | Cost |
|------|------|
| Stable, typed, self-documenting boundaries; uniform error shape; easy to serialize with `asdict` | Tools return `ToolResultContract` objects *to the LLM/ReAct agent*, which expects serializable strings (`ai/tools/movie_discovery.py`, `github_tool.py`) — a structural mismatch worth verifying; extra wrapping boilerplate |

## 5. Centralized error vocabulary + exception mapper

**Decision:** Fixed code list (`error_codes.py`) + `AppError` hierarchy + `map_exception_to_error_contract` collapsing unknowns to `INTERNAL_ERROR`. — `ai/core/{error_codes,exceptions,error_utils}.py`

| Gain | Cost |
|------|------|
| Consistent client-facing errors; stable codes for clients to branch on | Unknown exceptions lose specificity (all become `INTERNAL_ERROR`); GitHub-specific codes produced in the worker never reach the HTTP client (only `task_id` is returned) |

## 6. In-request tracing returned in the response

**Decision:** `TraceContext` accumulates `(layer, event, details)` steps and is merged into `meta` on every response. — `ai/core/tracing.py`, `ai/api/views.py`

| Gain | Cost |
|------|------|
| Excellent per-request debuggability without external tooling; correlation id everywhere | Trace is built in memory and returned to the client (potential info leakage of internal steps); not exported to a real tracing/metrics backend; adds response payload size |

## 7. Build supervisor/agents per request vs. reuse

**Decision:** `get_supervisor()` (and each agent + LLM client) is constructed on every request. — `ai/supervisor/main.py`, `ai/agents/*`, `ai/core/llm.py:5`

| Gain | Cost |
|------|------|
| Simple, stateless, no cache invalidation concerns; safe with per-request `checkpointer`/`config` | Per-request CPU/allocation for graph compilation and client creation (`performance_review.md` P1); `get_document_agent` even ignores an injected `model` (`document_agent.py:7`) |

## 8. Authorization via Permit.io on a self-asserted identity

**Decision:** Document tools enforce `permit.check(user_id, action, "document")`, but `user_id` arrives unauthenticated in the request body. — `ai/tools/documents.py`, `ai/api/serializers.py`

| Gain | Cost |
|------|------|
| Externalized, centrally-managed authorization policy; per-action checks | The check protects against nothing while identity is spoofable (`security_review.md` S1/S5); a PDP network round-trip per tool call adds latency (P6) |

## 9. Permit/HTTP clients as import-time singletons

**Decision:** `permit_client = get_permit_client()` at import; `GitHubClient._client = httpx.AsyncClient(...)` at class definition. — `mypermit/client.py:17`, `ai/tools/clients/github_client.py:11`

| Gain | Cost |
|------|------|
| Connection reuse/pooling; one place to configure | Import fails hard if `PERMIT_API_KEY` is unset (couples importability to config); a single async client created before any loop is unsafe across Celery worker processes/loops (`scalability_review.md` SC5/SC6) |

## 10. Async GitHub client invoked from a sync path

**Decision:** `GitHubClient` is async internally with a sync `create_issue` wrapper that juggles event loops. — `ai/tools/clients/github_client.py:75`

| Gain | Cost |
|------|------|
| Non-blocking HTTP + connection pooling under the hood | Fragile `get_event_loop`/`run_until_complete`/`asyncio.run` logic that can break under concurrency; complexity that a plain sync `httpx.Client` would avoid for this call site |

## 11. Config in code vs. environment

**Decision:** Some config via `python-decouple`/`dotenv` (keys), but DB credentials, Redis URLs, and the LLM model are hardcoded. — `neurocore/settings.py:88,148`, `ai/core/llm.py:5`

| Gain | Cost |
|------|------|
| Fast local startup; fewer required env vars | Not environment-portable; secrets in source; model changes require a code edit (`production_readiness.md`, `security_review.md` S4) |

## 12. Loose dependency pinning

**Decision:** `requirements.txt` uses ranges/unpinned entries. — `requirements.txt`

| Gain | Cost |
|------|------|
| Easy to pick up upstream fixes; low maintenance | Non-reproducible builds; exposure to breaking upstream changes and supply-chain risk (`security_review.md` S10) |

## 13. Audit only the GitHub tool

**Decision:** `ToolExecution` rows are written only by `create_github_issue`; document/movie tools log/trace but don't persist tool-level records. — `ai/tools/github_tool.py` vs. `ai/tools/{documents,movie_discovery}.py`

| Gain | Cost |
|------|------|
| Less write overhead for the common sync paths | Incomplete audit trail; can't reconstruct document/movie tool calls from the DB |

## Cross-cutting theme
Most tradeoffs favor **speed of iteration and structural clarity** (contracts, tracing, layered design) over **production hardening and execution rigor** (auth, idempotency, config externalization, client lifecycle). That is appropriate for the current prototype stage; the items flagged in `security_review.md`, `scalability_review.md`, and `production_readiness.md` are where those deferred costs come due.
