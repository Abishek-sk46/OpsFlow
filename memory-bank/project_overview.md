# Project Overview

> **Authoritative reference:** On GitHub async behavior, `project_master_doc.md` supersedes this document (see the Sync + async caveat below).

## What this is

**neurocore** (repo: `AI-AGENT`) is a Django + Django REST Framework backend that puts a **multi-agent LLM orchestration system** behind a single HTTP endpoint. A user sends one natural-language message; a **supervisor LLM** decides which specialized agent should handle it, the agent runs (calling tools as needed), and the system persists, traces, and returns a structured result.

It is a backend/API service only — there is no front-end, no templates, and no browser UI beyond the Django admin.

## Core idea

```
User message ──▶ DRF endpoint ──▶ Supervisor (LLM router) ──▶ one of:
                                     • document_agent  (your documents, CRUD/search)
                                     • movie_agent     (TMDB search/details)
                                     • github_agent    (create GitHub issue, async)
                                  ──▶ structured response + persisted audit trail
```

The orchestration is built on **LangGraph** and `langgraph-supervisor`. Each agent is a LangGraph **ReAct agent** wired to a set of LangChain tools. The supervisor is itself an LLM that routes to agents by prompt policy.

## Capabilities

| Domain | Agent | What it does | External system |
|--------|-------|--------------|-----------------|
| Documents | `document_agent` | search, list, get, create, update, delete documents (owner-scoped) | Django ORM + Permit.io authz |
| Movies | `movie_agent` | search movies, fetch movie details | TMDB REST API |
| GitHub | `github_agent` | create an issue in `owner/repo` | GitHub REST API (via Celery worker) |

## Key characteristics

- **Single entrypoint** — `POST /api/agent/query` is the only application API.
- **LLM-driven routing** — no hardcoded intent classifier; the supervisor model chooses the agent.
- **Sync + async execution** — document/movie requests run inline and return `200`; GitHub requests return `202 Accepted` with a `task_id`. **Caveat (verified `ai/supervisor/main.py:105,120`):** the GitHub agent is *not* actually offloaded — it runs synchronously during `supervisor.invoke(...)` first, then a Celery task runs it again. This yields no latency benefit and creates the issue twice. Authoritative detail: `project_master_doc.md` §2.
- **Full persistence** — every request (`Request`), its outcome (`Response`), and individual tool calls (`ToolExecution`) are stored in **PostgreSQL**.
- **Observability** — a `TraceContext` records ordered `(layer, event, details)` steps returned in the response `meta`; `log_event(...)` emits structured logs at every layer.
- **Structured errors** — exceptions are mapped to a stable `{code, message, details}` contract.
- **Authorization** — document tools gate every action through Permit.io (`check(user, action, "document")`).

## Technology stack

| Layer | Technology |
|-------|-----------|
| Web framework | Django 5.x, Django REST Framework |
| Orchestration | LangGraph, `langgraph-supervisor` |
| LLM | OpenAI `gpt-4o-mini` via `langchain-openai` (`ChatOpenAI`, `temperature=0`) |
| Async jobs | Celery ≥5.3 + Redis ≥5.0 |
| Database | PostgreSQL (`psycopg2-binary`) |
| Authorization | Permit.io (`permit` SDK) |
| External APIs | GitHub REST (httpx), TMDB v3 (requests) |
| Config | `python-decouple` + `python-dotenv` (⚠️ `python-dotenv` is imported in `settings.py:37` but **not declared** in `requirements.txt`) |
| Tests | pytest (+ `pytest-django` settings via `pytest.ini`) |
| Prototyping | Jupyter notebooks (`notebook/`) |

## Repository layout (top level)

```text
AI-AGENT/
├── src/                  # Django project root (run manage.py from here)
│   ├── neurocore/        # project config: settings, urls, celery, asgi/wsgi
│   ├── ai/               # orchestration app (api, agents, supervisor, tools, core, tasks, models)
│   ├── documents/        # Document model + admin
│   ├── mypermit/         # Permit.io client wrapper
│   ├── tmdb/             # TMDB REST client
│   ├── tests/            # pytest suite
│   ├── manage.py
│   └── pytest.ini
├── notebook/             # exploratory Jupyter notebooks
├── test_concurrency.py   # standalone threaded load script
├── requirements.txt
└── docs/                 # project documentation (this directory)
```

## How it runs

| Process | Command (from `src/`) | Purpose |
|---------|----------------------|---------|
| Web (dev) | `python manage.py runserver` | Serves the DRF API (WSGI; ASGI also available). |
| Worker | `celery -A neurocore worker -l info` | Executes `execute_github_issue_task`. |
| Broker/backend | Redis on `localhost:6379` (db 0 broker, db 1 results) | Celery transport + results. |
| Database | PostgreSQL `ai_orchestration_db` @ `localhost:5433` | Persistence. |

Required environment variables (`.env`): `SECRET_KEY`, `DEBUG`, `OPENAI_API_KEY`, `TMDB_API_KEY`, `PERMIT_API_KEY`, `PERMIT_PDP_ENDPOINT`, `GITHUB_TOKEN` (`GOOGLE_API_KEY` is declared but unused).

> **Dependency note (verified):** `requirements.txt` does **not** declare `python-dotenv`, yet `neurocore/settings.py:37` runs `from dotenv import load_dotenv`. A clean `pip install -r requirements.txt` is not guaranteed to provide `dotenv`. Also, `jupyter` is listed as a runtime dependency (belongs in a dev extra), and there is **no Google package** for the declared `GOOGLE_API_KEY`.

## Request in one breath

1. `POST /api/agent/query` with `{ "message": "...", "user_id": 1 }`.
2. A UUID `request_id` and a trace are created; the body is validated; a `Request` row is saved (`pending`).
3. `run_supervisor` builds the LangGraph supervisor, invokes it, and determines the selected agent.
4. GitHub → dispatch Celery task, return `202` + `task_id`. Documents/Movies → run inline, persist `Response`, return `200`.
5. Failures map to an error contract and return `400`. The full trace is always attached to `meta`.

## Status & maturity

The codebase is an actively evolving prototype (branch `enhance-flow`). It is **not production-hardened**: `DEBUG` defaults on, the `SECRET_KEY` has an insecure fallback, and database/Redis credentials are hardcoded in settings. See `docs/architecture.md` and `docs/repository_truth.md` for the detailed risk list.
