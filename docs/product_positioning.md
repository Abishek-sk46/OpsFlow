# Product Positioning

A market/strategy lens on **neurocore** — what it is, who it serves, where it fits, and what would have to be true for it to win. Grounded in the actual implementation (Django + DRF + LangGraph supervisor over three agents: documents, movies, GitHub; Celery/Redis async; PostgreSQL audit trail).

> **Notes:** (1) On GitHub async behavior, `project_master_doc.md` is authoritative — the Celery offload is currently ineffective (see Problem #3). (2) Competitor capabilities cited below are general industry knowledge, **not verified from this repository**.

## Elevator statement

> **neurocore is a backend orchestration layer that turns a single natural-language request into the right action across multiple systems** — your documents, a movie catalog, GitHub — using an LLM "supervisor" to route to specialized agents, while persisting a full audit trail and structured trace of every step.

It is **infrastructure**, not an end-user app: a pattern and codebase for building governed, multi-agent AI backends on a conventional Django stack.

## Problem solved

Teams adopting LLM agents hit three recurring problems that neurocore directly addresses:

1. **Routing & orchestration.** A single chat surface needs to reach many backend capabilities. neurocore centralizes this with an LLM supervisor that selects the appropriate specialized agent (`ai/supervisor/main.py`), instead of hardwiring intent rules per capability.
2. **Governance & traceability.** "What did the agent do, for whom, and did it work?" is usually unanswerable in prototype agent stacks. neurocore persists every `Request`/`Response`/`ToolExecution` and returns an ordered step trace (`ai/models.py`, `ai/core/tracing.py`).
3. **Mixed latency profiles.** Some actions are fast (read a document); some are slow/external (open a GitHub issue). neurocore runs fast paths inline and *intends* to offload slow ones to Celery (returning `202` + a task id). **Caveat (verified `ai/supervisor/main.py:105,120`):** the offload is currently ineffective — the GitHub agent runs synchronously during `invoke` first and is then re-run by the task, so there is no latency benefit today and the issue is created twice. The *design intent* is sound; the implementation is unfinished (see `project_master_doc.md` §2).

The deeper problem: **making agent systems auditable, authorized, and operationally legible on a stack enterprises already run (Django/Postgres/Redis/Celery)** — rather than a bespoke AI framework.

## Target users

| Segment | Who | Why they'd care |
|---------|-----|-----------------|
| **Primary: backend/platform engineers** | Teams adding an "AI action layer" to an existing Django app | A reference architecture: supervisor + ReAct agents + tools + contracts + audit, all on familiar infra |
| **AI/ML application engineers** | Builders wiring LangGraph/LangChain into production | Shows how to wrap agents in typed contracts, structured errors, tracing, and async execution |
| **Internal tooling / platform teams** | Companies building internal "do-this-for-me" assistants | The documents/GitHub agents model exactly the internal-automation use case (CRUD + ticket creation) |
| **Secondary: technical evaluators / interviewers** | Reviewing the author's systems-design ability | Demonstrates layered design, governance, and async orchestration |

It is **not** positioned at end consumers — there's no UI; the surface is one JSON API.

## Competitive landscape

| Category | Examples | How neurocore differs |
|----------|----------|----------------------|
| **Agent frameworks** | LangGraph, LangChain, CrewAI, AutoGen, LlamaIndex | neurocore *uses* LangGraph but adds the production scaffolding around it: Django persistence, DRF API, authz, audit, async. It's an opinionated assembly, not a framework. |
| **Managed agent platforms** | OpenAI Assistants/Agents, Microsoft Copilot Studio, Amazon Bedrock Agents, Google Vertex Agent Builder | Those are hosted/closed; neurocore is self-hosted, runs on your own Django/Postgres, and keeps the audit trail in *your* database. Appeals to data-residency/control needs. |
| **Workflow/automation tools** | Zapier, n8n, Make, Temporal (for durable workflows) | Those are deterministic/visual; neurocore is LLM-routed and natural-language-first. Temporal is the closest on durability — and a direction neurocore could borrow from. |
| **Authorization-for-AI** | Permit.io (already integrated), OPA, Oso | neurocore is a *consumer* of Permit.io, demonstrating per-action authz on agent tools — a differentiator vs. agent stacks that ignore authz entirely. |

**Honest read:** neurocore competes less as a product and more as an *architecture pattern*. Its closest "product" analog is a self-hosted, governance-first alternative to managed agent platforms.

## Differentiators

1. **Governance-first.** Per-request audit (`Request`/`Response`/`ToolExecution`) + per-action authorization (Permit.io) are built in, not bolted on.
2. **Conventional, ownable stack.** Django/DRF/Postgres/Celery/Redis — easy to hire for, self-host, and integrate with existing systems; no proprietary runtime.
3. **Typed contracts end-to-end.** `RequestContract` → `AgentResultContract`/`ToolResultContract` → `SupervisorResultContract` with a stable error vocabulary make boundaries explicit and testable.
4. **Mixed sync/async execution model** with a uniform response envelope and correlation id.
5. **Pluggable agents/tools.** Adding a capability = add a tool + register an agent in the supervisor.

## Adoption barriers

| Barrier | Detail | Mitigation |
|---------|--------|-----------|
| **Not yet production-hardened** | No auth on the endpoint; `DEBUG`/secrets defaults; hardcoded DB/Redis (see `production_readiness.md`) | Ship the readiness checklist before pitching to teams |
| **Correctness gaps** | GitHub double-execution; async result not retrievable | Fix routing/idempotency first — these erode trust fastest |
| **Demo-flavored capabilities** | "Movies" (TMDB) is a sample domain, not a business capability | Reframe around real connectors (Jira, Slack, internal DBs) |
| **LLM cost/latency** | An OpenAI call on every request; no caching | Add caching + budget guards |
| **Framework churn** | LangGraph/LangChain move fast; unpinned deps | Pin versions; isolate the agent layer behind contracts (already partly done) |
| **"Why not a managed platform?"** | Bedrock/Assistants reduce ops burden | Lean into control/data-residency/self-host narrative |

## Enterprise readiness

**Current: low.** Strong *bones* (audit trail, authz integration, structured errors, layered design) but blocking gaps for enterprise:

- ❌ Authentication/SSO, multi-tenancy isolation
- ❌ Secrets/config management, environment separation
- ❌ Observability export (metrics, tracing backend, error tracking)
- ❌ Rate limiting / cost controls
- ⚠️ Compliance posture (logs may contain PII; retention undefined)

What enterprises would *like*: self-hosting, per-action authorization, and a database-resident audit trail are genuinely enterprise-aligned. The architecture anticipates governance needs; the operational layer is unfinished. (See `docs/production_readiness.md` for the full matrix.)

## Startup potential

**As a standalone product: limited.** It overlaps a crowded agent-framework + managed-platform space, and its current capabilities are illustrative.

**As a wedge, more interesting.** A credible startup thesis: *"self-hosted, audit-first agent orchestration for regulated/data-sensitive enterprises that can't send everything to a managed platform."* The differentiators (governance-first, ownable stack, per-action authz) map to a real buyer (regulated industries, internal platform teams).

| Path | Viability | Notes |
|------|-----------|-------|
| Open-source reference architecture / starter kit | **High** | Strong educational + bootstrapping value; community-led adoption |
| Self-hosted "governed agent gateway" product | **Medium** | Needs the enterprise-readiness work + real connectors + a UI/console |
| Managed SaaS competing with Bedrock/Assistants | **Low** | Crowded, capital-intensive, weak current moat |

**Bottom line:** the strongest near-term positioning is an **open, governance-first reference architecture** for building agent backends on conventional infrastructure — with a credible upgrade path toward a self-hosted enterprise product if the readiness and connector gaps are closed.
