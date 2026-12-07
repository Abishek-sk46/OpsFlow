# Production Readiness Review

Scope: an operational checklist for running neurocore in production, verified against source on branch `enhance-flow`. Status legend: ✅ ready · ⚠️ partial / needs work · ❌ missing/blocking.

## Verdict

**Not production-ready.** The system is a working prototype with sound structure (layered design, contracts, tracing, persistence, async offload) but has blocking gaps in **authentication, secrets/config management, deployment configuration, and operational tooling**. Address the ❌/⚠️ items below before any external exposure.

## Readiness matrix

| Area | Status | Notes |
|------|--------|-------|
| Authentication / authorization | ❌ | No auth on the endpoint; `user_id` self-asserted. See security S1/S5. |
| Secrets management | ⚠️ | `.env` correctly gitignored (no committed secrets), but `SECRET_KEY` has insecure fallback and DB/Redis creds are hardcoded in `settings.py`. |
| `DEBUG` / environment separation | ❌ | `DEBUG` defaults `True`; no settings split (dev/prod). |
| `ALLOWED_HOSTS` | ❌ | Empty `[]` — blocks serving when `DEBUG=False`. |
| HTTPS / security headers | ❌ | No `SECURE_*`, HSTS, or secure-cookie settings. |
| Database config | ⚠️ | Postgres in use, but credentials hardcoded; no `CONN_MAX_AGE`/pooling. |
| Migrations | ✅ | `ai` (0001, 0002) and `documents` (0001) present and consistent with models. |
| Async workers (Celery) | ⚠️ | Working, but hardcoded Redis URLs, no retry/backoff, no result-writeback, single queue. |
| Health checks | ❌ | No `/health` or readiness/liveness endpoint. |
| Logging | ⚠️ | Structured `log_event` exists, but no `LOGGING` config/handlers; logs a raw dict; may include PII/secrets. |
| Monitoring / metrics / alerting | ❌ | None (no metrics export, no error tracker like Sentry). |
| Tracing | ⚠️ | In-app `TraceContext` returned in responses, but not exported to a tracing backend. |
| Rate limiting / quotas | ❌ | None; LLM cost is unbounded by abuse. |
| Error handling | ✅ | Centralized exception→`ErrorContract` mapping; supervisor try/except. |
| Dependency pinning | ⚠️ | Ranges/unpinned in `requirements.txt`; no lockfile → non-reproducible builds. |
| Tests | ⚠️ | pytest suite across layers exists; coverage of async/double-execution paths unverified; no CI config in repo. |
| CI/CD | ❌ | No pipeline config found. |
| Static files / WSGI-ASGI serving | ⚠️ | `STATIC_URL` set; no `STATIC_ROOT`/`collectstatic` story; no production server (gunicorn/uvicorn) config. |
| Backups / data retention | ❌ | No documented backup or retention policy for Postgres audit tables. |
| Async result delivery | ❌ | `202` returns a `task_id` but no status/result endpoint; `pending` `Response` never updated by the worker. |
| Idempotency / duplicate protection | ❌ | GitHub path can double-execute (create duplicate issues). |

## Blocking issues (must fix before production)

1. **Authentication & authorization (❌).** Add real auth; derive `user_id` from the authenticated principal. (security S1/S5)
2. **Production settings (❌).** `DEBUG=False` by default, mandatory `SECRET_KEY`, env-driven DB/Redis/`ALLOWED_HOSTS`, security middleware/headers. (security S2/S3/S4/S6/S7)
3. **Double GitHub execution (❌).** Fix `run_supervisor` so GitHub work runs once. (`ai/supervisor/main.py:105,119`)
4. **Async result lifecycle (❌).** Provide a task-status/result endpoint and write the worker's outcome back to `Response`. (`ai/tasks.py`, `ai/models.py`)
5. **Rate limiting (❌).** Throttle to cap abuse and LLM cost. (security S12)

## Important (fix soon)

6. **Operational visibility (❌/⚠️).** Add `LOGGING` config (JSON, redaction), an error tracker, a health endpoint, and basic metrics.
7. **Celery hardening (⚠️).** Env-driven broker/backend URLs, task retries with backoff, idempotency keys, dedicated queues; configure `acks_late`/prefetch.
8. **Dependency pinning + lockfile (⚠️).** Pin exact versions for reproducible builds. (security S10)
9. **DB connection reuse (⚠️).** Set `CONN_MAX_AGE` or add PgBouncer. (scalability SC4)
10. **Import-time singletons (⚠️).** Lazily construct the Permit client and the GitHub `AsyncClient` per worker. (scalability SC5/SC6)

## Nice to have

11. CI pipeline (lint, tests, `manage.py check --deploy`, migration check).
12. Caching for TMDB/Permit/LLM (Redis already present).
13. `STATIC_ROOT` + `collectstatic`; documented gunicorn/uvicorn deployment.
14. Backup/retention policy for `Request`/`Response`/`ToolExecution`.
15. Configurable LLM model (currently hardcoded `gpt-4o-mini` in `ai/core/llm.py:5`).

## What's already in good shape
- Clean layered architecture with typed dataclass contracts (`ai/core/contracts.py`).
- Centralized, stable error vocabulary and mapping (`ai/core/error_codes.py`, `error_utils.py`).
- Per-request correlation id + step trace returned to clients (`ai/core/tracing.py`).
- Persistence/audit of requests, responses, and GitHub tool executions (`ai/models.py`).
- Async offload pattern already established for the slowest external path (Celery + Redis).
- Secrets and local artifacts (`.env`, `venv/`, `db.sqlite3`) correctly excluded from git.

## Pre-launch checklist (condensed)
- [ ] Auth enforced; `user_id` from principal
- [ ] `DEBUG=False`, real `SECRET_KEY`, env-driven DB/Redis/hosts, security headers
- [ ] GitHub single-execution + idempotency
- [ ] Task status/result endpoint; `Response` updated on completion
- [ ] Throttling enabled
- [ ] `LOGGING` config + error tracking + `/health` + metrics
- [ ] Celery retries/queues; env-driven URLs
- [ ] Pinned deps + lockfile; CI running tests and `check --deploy`
- [ ] `CONN_MAX_AGE`/pooling; lazy per-worker clients
- [ ] Backups + retention defined
