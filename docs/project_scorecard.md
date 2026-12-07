# Project Scorecard

Scores assigned by hostile audit against repository source only (README and generated docs untrusted). Scale: **0–10**. Each score has a one-line justification tied to evidence. See `docs/final_review.md` and `docs/project_master_doc.md` for the underlying findings (D1–D20).

## Final scores

| Dimension | Score | Justification (evidence) |
|-----------|:-----:|--------------------------|
| **Architecture** | **6.5 / 10** | Clean layering (api/supervisor/agents/tools/core) and consistent typed contracts (`ai/core/contracts.py`), but the headline async design is broken/redundant (D1, `supervisor/main.py:105,120`) and per-request graph rebuild (D10) shows incomplete design follow-through. |
| **Security** | **2 / 10** | No authentication; `user_id` self-asserted (D2); unauthenticated destructive `delete_document` (D6); SSRF via LLM `repo` (D7); error info disclosure (D8); PII in logs (SX5). Permit.io integration is real but guards a spoofable identity. |
| **Scalability** | **3 / 10** | "Async offload" provides no relief — `invoke` blocks the worker before queuing (D1/SC-A); no timeouts (D9), no caching (D12), no connection reuse (D11), per-request rebuild (D10). |
| **Reliability** | **2.5 / 10** | Double-executed side effects (D1), lost async results (D4), no retries (D5), no timeouts (D9), and a test suite that contradicts the code (D3) — so regressions aren't caught. |
| **Maintainability** | **6 / 10** | Good structure, naming, contracts, and centralized error mapping (with passing unit tests); dragged down by stale tests (D3), hardcoded config (D13), dead code/mutable defaults (D17/D20), and factory inconsistency (D18). |
| **Production Readiness** | **1.5 / 10** | Blocking gaps in auth, secrets/config, observability, rate limiting, health checks, idempotency, and CI; `DEBUG=True` default. Not deployable as-is. |
| **Interview Value** | **8.5 / 10** | Rich, honest talking points: supervisor/agent orchestration, contract-driven boundaries, a real concurrency/async bug to dissect, authz-on-spoofed-identity, and a stale-test post-mortem. Self-aware critique impresses. |
| **Resume Value** | **7 / 10** | Modern, in-demand stack (LangGraph, DRF, Celery/Redis, Permit.io, Postgres) with a coherent governance story; credible mid-level systems work. Capped because capabilities are partly demo (movies) and core flaws exist. |
| **Product Potential** | **3.5 / 10** | Crowded agent-framework/managed-platform market; "movies" is filler and there's no conversation memory. The defensible angle (self-hosted, audit-first, per-action authz) is real but unrealized until auth (D2) and async (D1) are fixed. |

**Composite (unweighted mean of the 9): ≈ 4.6 / 10** — a structurally promising prototype with critical correctness/security debt and unreliable verification.

## How to read these

- **Engineering health** (Architecture, Security, Scalability, Reliability, Maintainability, Production Readiness) averages **≈ 3.7/10** — the system is *not* sound for real use today; D1–D9 dominate.
- **Career/market value** (Interview, Resume, Product) averages **≈ 6.3/10** — the project is worth far more as a *talking piece and learning artifact* than as a deployable product. The honesty about its own flaws is itself a selling point in interviews.

## Score sensitivity (what moves the needle)

| If you fix… | Dimensions that rise | New realistic ceiling |
|-------------|----------------------|-----------------------|
| #1 async/double-exec (D1) | Architecture, Reliability, Scalability | Arch 8, Rel 6, Scal 5 |
| #2 authentication (D2) | Security, Production Readiness, Product | Sec 5, Prod 4, Product 5 |
| #4 test suite + CI (D3) | Reliability, Maintainability, Production Readiness | Rel +2, Maint 8, Prod +1.5 |
| #6–#8 timeouts/limits/prod-settings | Scalability, Production Readiness, Security | Prod 6, Scal 6 |

Addressing TOP_20 items **#1, #2, #3, #4** (all Impact 4–5, Difficulty ≤3) would lift the composite from ~4.6 to an estimated **~6.5/10** and make the engineering-health average cross the "credible" threshold.

## Bottom line

> **Strong skeleton, dangerous wiring, untrustworthy verification.** The architecture and governance intent earn real credit; the unauthenticated API, the self-defeating/double-running async path, and a test suite that no longer matches the code are the three things that must be fixed before any other claim about this system can be trusted.
