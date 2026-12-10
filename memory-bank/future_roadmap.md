# Future Roadmap

A phased plan to take **neurocore** from working prototype to a production-grade, extensible agent-orchestration backend. Every item references the current implementation so the gap is concrete. Phases are ordered by dependency and risk: fix correctness/security first, then operability, then capability and scale.

Cross-references: `docs/production_readiness.md`, `docs/security_review.md`, `docs/scalability_review.md`, `docs/performance_review.md`.

---

## Phase 0 — Correctness & trust (blocking)

The system must do the right thing once before it does anything more.

| Item | Why | Source |
|------|-----|--------|
| **Fix GitHub double-execution** | The supervisor `invoke` may run `github_agent`, then a Celery task runs it again — duplicate issues + double LLM/API cost | `ai/supervisor/main.py:105,119` |
| **Add idempotency keys** for side-effecting tools (issue creation) | Prevent duplicate external effects on retries | `ai/tools/github_tool.py`, `ai/tasks.py` |
| **Persist async outcomes** back to `Response` | Today the worker result lives only in Redis; the `pending` `Response` is never updated | `ai/tasks.py`, `ai/models.py` |
| **Add a task status/result endpoint** | `202` returns a `task_id` with no way to fetch the result | new route in `ai/api/` |
| **Make GitHub routing reliable** | Routing prompt omits `github_agent`; selection leans on name detection | `ai/supervisor/main.py:25,61` |
| **Return tool outputs the agent can consume** | Tools return dataclass contracts to a ReAct agent expecting serializable strings | `ai/tools/movie_discovery.py`, `github_tool.py` |

**Exit criteria:** a GitHub request creates exactly one issue, the result is retrievable via API, and routing is deterministic for clear intents.

---

## Phase 1 — Security & access control (blocking for any exposure)

| Item | Why | Source |
|------|-----|--------|
| **Authentication** (token/JWT/session) | Endpoint is unauthenticated | `ai/api/views.py` |
| **Derive `user_id` from the principal**, never the body | Authz currently checks a spoofable identity | `ai/api/serializers.py`, `ai/tools/documents.py` |
| **Production settings**: `DEBUG=False` default, mandatory `SECRET_KEY`, env-driven DB/Redis/`ALLOWED_HOSTS`, `SECURE_*` headers | Dev defaults today | `neurocore/settings.py` |
| **Rate limiting / quotas** | Unbounded LLM cost + abuse | `ai/api/`, settings |
| **Pin dependencies + lockfile** | Non-reproducible builds | `requirements.txt` |
| **Log redaction** | User content/secrets reach logs | `ai/core/logger.py`, callers |

**Exit criteria:** passes `python manage.py check --deploy`; no unauthenticated access; secrets fully externalized.

---

## Phase 2 — Operability & observability

| Item | Why | Source |
|------|-----|--------|
| **`LOGGING` config** (JSON handlers, levels, redaction) | `log_event` emits a raw dict; no handlers configured | `ai/core/logger.py` |
| **Error tracking** (e.g., Sentry) | No external error capture | app-wide |
| **Metrics** (request rate, latency, agent selection, tool success, LLM cost/tokens) | No metrics today | new instrumentation |
| **Export the trace** to OpenTelemetry | `TraceContext` is in-memory only | `ai/core/tracing.py` |
| **Health/readiness endpoints** | None exist | new route |
| **Celery hardening**: retries w/ backoff, dead-letter, dedicated queues, env-driven URLs | Single queue, no retry policy, hardcoded Redis | `ai/tasks.py`, `neurocore/celery.py`, settings |
| **CI pipeline**: lint, tests, migration check, `check --deploy` | No CI config in repo | new |

**Exit criteria:** every request is observable end-to-end (logs+trace+metrics) and the worker survives transient failures.

---

## Phase 3 — Performance & scale

| Item | Why | Source |
|------|-----|--------|
| **Reuse the compiled supervisor + LLM client** | Rebuilt every request | `ai/supervisor/main.py:15`, `ai/core/llm.py:5` |
| **Honor injected `model` in agent factories** | `get_document_agent` ignores it | `ai/agents/document_agent.py:7` |
| **Explicit timeouts on all external calls** | TMDB has none; LLM has none | `tmdb/client.py`, `llm.py` |
| **Caching** (TMDB results, Permit decisions, optionally routing) | Recomputed every time; Redis already present | tools, settings |
| **DB connection reuse** (`CONN_MAX_AGE`/PgBouncer) | New connection per request | `neurocore/settings.py` |
| **Text index for document search** | `icontains` full scans | `ai/tools/documents.py:36` |
| **Lazy per-worker clients** | Import-time Permit + shared `httpx.AsyncClient` are unsafe across workers | `mypermit/client.py:17`, `ai/tools/clients/github_client.py:11,75` |

**Exit criteria:** flat per-request overhead under load; bounded tail latency; safe multi-worker operation.

---

## Phase 4 — Capability & extensibility

Turn the demo capabilities into a real platform.

| Item | Why | Source |
|------|-----|--------|
| **Real connectors** (Jira, Slack, email, internal DBs) replacing "movies" demo | TMDB is illustrative | new tools/agents |
| **Configurable model + provider** (Claude, others) via config | Model hardcoded `gpt-4o-mini` | `ai/core/llm.py:5` |
| **Conversation memory / checkpointing** | Factories accept `checkpointer` but it's unused in production | `ai/agents/*`, `ai/supervisor/main.py` |
| **Consume `context`/`constraints`** (currently accepted but ignored) | Dead inputs today | `ai/core/contracts.py`, `ai/api/serializers.py` |
| **Human-in-the-loop confirmation** for destructive tools (`delete_document`) | No guardrail | `ai/tools/documents.py` |
| **Tool/agent registry** to add capabilities without editing the supervisor | Manual registration today | `ai/supervisor/main.py:15` |
| **Streaming responses** for long agent turns | Single blocking response | `ai/api/views.py` |

**Exit criteria:** new capabilities added without touching core routing; at least one real business connector live.

---

## Phase 5 — Enterprise & multi-tenancy

| Item | Why |
|------|-----|
| **Multi-tenancy isolation** (per-tenant data + authz scoping) | Required for SaaS/enterprise |
| **SSO / RBAC** beyond Permit document checks | Enterprise identity |
| **Audit retention & export** policy for `Request`/`Response`/`ToolExecution` | Compliance |
| **Cost governance** (per-tenant LLM budgets, quotas) | Predictable spend |
| **Admin/console UI** over the audit trail | Operability for non-engineers |
| **Durable workflow option** (e.g., Temporal) for complex multi-step actions | Reliability beyond single Celery tasks |

**Exit criteria:** a tenant's data/actions/costs are isolated, governed, and reportable.

---

## Sequencing summary

```text
Phase 0 (correctness) ──▶ Phase 1 (security) ──▶ Phase 2 (operability)
                                                      │
                                                      ▼
                                   Phase 3 (perf/scale) ──▶ Phase 4 (capability) ──▶ Phase 5 (enterprise)
```

**Do not skip ahead.** Adding connectors (Phase 4) or scale work (Phase 3) before fixing double-execution (Phase 0) and auth (Phase 1) would scale a system that does the wrong thing for the wrong user. The architecture (typed contracts, layered design, audit trail) is a solid foundation; the roadmap is mostly about finishing the operational and correctness layers around it.

## Quick-win shortlist (first sprint)
1. Fix GitHub double-execution + idempotency (Phase 0).
2. Add authentication + derive `user_id` from principal (Phase 1).
3. `DEBUG=False`/secrets/`ALLOWED_HOSTS` from env (Phase 1).
4. Reuse the compiled supervisor + add timeouts (Phase 3).
5. `LOGGING` config + a `/health` endpoint (Phase 2).
