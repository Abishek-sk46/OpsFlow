# 07 — Production Engineering

## 1. Phase Overview

This phase asks: **how ready is this system to run in production, and how observable is it?** It covers logging,
tracing, configuration management, error handling as an operational concern, and deployment readiness. The
project is **strong on in-application observability** (structured events + per-request traces) but **weak on
deployment hardening** (dev settings, no server config, no CI/CD, no metrics/alerting). That contrast is the
main lesson.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Structured event logging | ✅ | `log_event` (`core/logger.py`) called across all layers |
| Per-request distributed trace | ✅ | `TraceContext` returned in every response `meta.steps` |
| Correlation id | ✅ | `generate_request_id()` (UUID4) threaded everywhere |
| Config via environment | ✅ | `python-decouple` + `.env` (`settings.py`) |
| Async work isolation | ✅ | Celery worker separate from web process |
| Persistent audit trail | ✅ | `Request`/`Response`/`ToolExecution` tables |
| Error mapping (no leaked stack traces) | ✅ | `map_exception_to_error_contract` |
| Log configuration (handlers/levels/format) | ❌ | No `LOGGING` dict in `settings.py` |
| Metrics (Prometheus/StatsD) | ❌ | None |
| Health/readiness endpoints | ❌ | None |
| CI/CD pipeline | ❌ | No workflow files |
| Containerisation (Dockerfile) | ❌ | None present |
| Production WSGI/ASGI server config | ❌ | Only Django defaults; `DEBUG=True` |
| Secrets management | ⚠️ | `.env` + decouple, but insecure defaults hardcoded |

---

## 3. Evidence

**Structured logging.** `core/logger.py` defines one function:
```python
logger = logging.getLogger("ai")
def log_event(event, layer, request_id, **kwargs):
    logger.info({"event": event, "layer": layer, "request_id": request_id, **kwargs})
```
Called at every transition — e.g. `request_received`, `supervisor_started`, `agent_selected`, `tool_started`,
`tool_succeeded`, `tool_failed`, `task_dispatched`, `task_started`, `task_completed`, `task_failed`,
`supervisor_failed` (across `views.py`, `supervisor/main.py`, `tools/*.py`, `tasks.py`).

**Tracing.** `core/tracing.py` — `TraceContext.add_step(layer, event, **details)` accumulates an ordered list;
`to_dict()` renders it into the API response `meta`. Every layer that has the `trace` object appends to it.

**Config.** `settings.py` uses `config('NAME', default=...)` for `SECRET_KEY`, `DEBUG`, `OPENAI_API_KEY`,
`TMDB_API_KEY`, `PERMIT_API_KEY`, `PERMIT_PDP_ENDPOINT`. `.env` exists at repo root.

---

## 4. Implementation Walkthrough — observability in action

```mermaid
flowchart LR
    subgraph OneRequest[Single request, one request_id]
      A[log request_received + trace.add_step] --> B[log supervisor_called]
      B --> C[log supervisor_started]
      C --> D[log agent_selected]
      D --> E[log tool_started/succeeded/failed]
      E --> F[log response_returned]
    end
    F --> META[meta.steps returned to client]
    A -. logger 'ai' .-> STDOUT[(stdout / log stream)]
```

**Two observability channels, one correlation id:**
1. **Logs** (`log_event`) go to the `ai` logger → console/stream. Machine-parseable dict payloads.
2. **Trace** (`TraceContext`) is returned *in the HTTP response* under `meta.steps`, so the caller sees the
   decision path without log access.

Both are keyed by the same `request_id`, so a support engineer can pivot from a client-reported trace to the
server logs for the same request. That correlation is the production-engineering win.

**Failure handling as an operational concern:** on any exception, `run_supervisor` logs `supervisor_failed`
with `error_code`/`error_message`, persists a failure `Response`, and returns a structured `ErrorContract` — the
client never receives a raw traceback (`supervisor/main.py:212-252`).

---

## 5. Engineering Reasoning

- **Why dual logs + in-response trace?** AI routing is non-deterministic; the fastest way to explain "why did it
  do that?" is to hand the decision trace back with the response. Logs cover server-side forensics; the trace
  covers client-side transparency.
- **Why a single `log_event` helper?** Uniform structure. Every log line has the same top-level keys
  (`event`, `layer`, `request_id`), which is what makes logs queryable later (e.g. in a log aggregator).
- **Why config via decouple/env?** Twelve-factor style — keep config out of code so the same image runs in dev
  and prod with different env. The *intent* is right; the *defaults* undermine it (below).

---

## 6. Engineering Evaluation

**Strengths**
- **Observability is the project's standout production strength.** Structured events + a returned trace +
  a persistent audit trail is more than many small production systems have.
- **Consistent correlation id** across logs, trace, and DB rows.
- **No leaked stack traces** — failures are always structured.
- **Worker isolation** — background work is already in a separate process.

**Weaknesses / risks**
- **`log_event` logs a Python `dict`, not JSON.** `logger.info({...})` emits the dict's `str()` repr, which is
  *not* valid JSON (single quotes, `None`/`True`). A log aggregator can't parse it cleanly. The structure is
  there but not machine-consumable — a one-line fix (`json.dumps`) away.
- **No `LOGGING` config.** There is no handler/formatter/level configuration in `settings.py`, so logging
  behaviour is Django's default. In production you'd want JSON formatting, level control, and routing to stdout.
- **Deployment posture is dev-only.** `DEBUG=True` default, `ALLOWED_HOSTS=[]`, insecure `SECRET_KEY` default,
  hardcoded DB creds — none of this is production-safe (cross-ref `08-security.md`).
- **No metrics, no health checks, no CI/CD, no Dockerfile.** There is no `/healthz`, no Prometheus counters, no
  pipeline, and no container definition. "Deployment readiness" is effectively unstarted.
- **`ALLOWED_HOSTS=[]` + `DEBUG=True`** means the app technically serves in dev but would refuse all hosts the
  moment `DEBUG` is turned off — a classic first-deploy trap.
- **Trace/PII in responses.** `meta.steps` echoes `user_id`, messages, repo names, etc. back to the client. Fine
  for a trusted internal caller; a data-exposure concern for a public API.

---

## 7. Missing Concepts

- JSON log formatting + a `LOGGING` config block.
- Metrics/alerting (request rate, error rate, latency, tool failure rate).
- Health/readiness endpoints for orchestrators.
- CI/CD pipeline and containerisation.
- Log/trace sampling & PII redaction policy.
- Graceful shutdown / worker concurrency tuning.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| `json.dumps` in `log_event` + `LOGGING` config | **Yes (High, Low effort)** | The structure already exists; making it valid JSON unlocks every downstream log tool. Best effort-to-value ratio in this phase. |
| Health endpoint (`/healthz`) | **Yes (Low)** | Trivial to add; required by any container orchestrator/load balancer. |
| Production settings split | **Yes (High if deploying)** | `DEBUG=False`, real `ALLOWED_HOSTS`, env-provided secret — non-negotiable before any deploy. |
| Metrics | **Medium** | Valuable once deployed with traffic; premature while local-only. |
| CI/CD + Dockerfile | **Yes (Medium)** | Even a basic Dockerfile + `pytest` workflow massively improves repeatability. |
| PII redaction in trace | **Depends** | Needed if the API becomes external; unnecessary for a trusted internal caller. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | `logger.info({...})` (dict repr) | `logger.info(json.dumps({...}, default=str))` + JSON formatter | Machine-parseable logs | Slightly larger lines | High |
| 2 | No `LOGGING` in settings | Add a `LOGGING` dict (JSON formatter, stdout handler, level from env) | Control + structure | Config to maintain | High |
| 3 | No health check | `GET /healthz` returning 200 (+ DB/Redis ping) | Orchestrator/LB readiness | Tiny | Medium |
| 4 | Dev settings only | `settings/base.py` + `prod.py`; `DEBUG=False`, env secret, real hosts | Safe deploy | Settings refactor | High (if deploying) |
| 5 | No CI/Docker | Add Dockerfile + GitHub Actions running `pytest` | Repeatable builds/tests | Setup time | Medium |

---

## 10. Learning Guide

1. **`src/ai/core/logger.py`** — 12 lines. Understand structured logging *and* spot the "logs a dict, not JSON"
   flaw. Great teaching contrast: right idea, incomplete execution.
2. **`src/ai/core/tracing.py`** — the trace object; then find every `trace.add_step` call to see it accumulate.
3. **`src/ai/api/views.py`** — see log + trace emitted together at the edge, and the trace merged into `meta`.
4. **`src/ai/supervisor/main.py`** — the richest instrumentation: success *and* failure paths both logged and
   persisted. Study `supervisor_failed` handling as "operational error handling."
5. **`src/neurocore/settings.py`** — read it as an ops checklist: which of `DEBUG`, `ALLOWED_HOSTS`,
   `SECRET_KEY`, `LOGGING` are production-safe? (Answer: none yet.)

---

## 11. Interview Perspective

**Q: "How would you debug a request that behaved unexpectedly?"**
> "Every request has a UUID `request_id` that's in every log line and returned to the client in `meta.steps`.
> I take the trace from the client, then query logs for that `request_id` to see each layer's event — API,
> supervisor routing, which agent was selected, each tool start/succeed/fail — plus the persisted
> `Request`/`Response`/`ToolExecution` rows. The decision path is fully reconstructable."

**Q: "Is this production-ready?"**
> Be honest and structured: "Observability, yes — structured events, per-request traces, an audit trail.
> Deployment, no — `DEBUG=True`, empty `ALLOWED_HOSTS`, hardcoded secrets/DB creds, no health checks, no
> metrics, no CI/CD, and the logs are dict-repr rather than JSON. My first four fixes: JSON logs + `LOGGING`
> config, a prod settings split, a health endpoint, and a CI pipeline."

**Talking points:** correlation id, dual observability channels, the dict-vs-JSON log flaw, dev-vs-prod settings.

---

## 12. Future Evolution

```text
Current:    Strong in-app observability (events + trace + audit). Dev-only deployment posture.
   ↓
Growth:     JSON logs + LOGGING config; prod settings split; health endpoint; Dockerfile + CI; basic
            metrics (error rate, latency, tool-failure rate).
   ↓
Enterprise: Centralised log aggregation + dashboards + alerting; OpenTelemetry traces exported to a
            tracing backend; SLO-based alerting and error budgets; blue/green deploys; autoscaled
            workers with graceful shutdown; PII governance on stored traces.
```

**Why/when:** JSON logs and a prod settings split are needed *before the first real deploy*. Metrics and
alerting are needed the moment there are real users whose experience you must watch. OpenTelemetry export
becomes worthwhile when traces must span multiple services.
