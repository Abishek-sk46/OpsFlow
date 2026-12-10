# Repository Truth

> Ground-truth reference for the **AI-AGENT / neurocore** project, derived directly from the source as of branch `enhance-flow`.
> This documents what the code *actually does*, not what it is intended to do. Discrepancies are flagged in **[Areas Requiring Deeper Inspection](#areas-requiring-deeper-inspection)**.

## Overview

`neurocore` is a Django + Django REST Framework backend that exposes a single HTTP endpoint to a **multi-agent LLM orchestration system** built on **LangGraph** / `langgraph-supervisor`. A supervisor LLM routes a natural-language request to one of three specialized ReAct agents:

- **document_agent** — CRUD/search over user documents (Django ORM + Permit.io authorization)
- **movie_agent** — movie search/details via TMDB
- **github_agent** — creates GitHub issues (executed asynchronously via Celery + Redis)

Every request is persisted to PostgreSQL (`Request` / `Response` / `ToolExecution`), traced step-by-step, and mapped to a structured error contract on failure.

---

## Folder Structure

```text
AI-AGENT/
├── docs/                         # (this document)
├── notebook/                     # Jupyter notebooks — exploratory/prototyping (1..11 + setup.py)
├── src/                          # Django project root (manage.py lives here)
│   ├── manage.py
│   ├── pytest.ini                # pytest + django settings config
│   ├── TESTING.md                # test-suite intent & run instructions
│   ├── db.sqlite3                # legacy SQLite file present on disk but GITIGNORED & untracked (settings use Postgres)
│   │
│   ├── neurocore/                # Django project package (settings, urls, asgi/wsgi, celery)
│   │   ├── settings.py
│   │   ├── urls.py               # routes: admin/, api/
│   │   ├── celery.py             # Celery app bootstrap
│   │   ├── asgi.py / wsgi.py
│   │
│   ├── ai/                       # Core orchestration app
│   │   ├── api/                  # DRF layer (serializers, urls, views)
│   │   ├── agents/               # LangGraph ReAct agent factories
│   │   ├── core/                 # contracts, llm, logging, tracing, errors
│   │   ├── supervisor/           # supervisor graph + run_supervisor entrypoint
│   │   ├── tools/                # LangChain tools + external clients
│   │   │   └── clients/          # github_client.py (httpx)
│   │   ├── migrations/           # 0001_initial, 0002_rename...
│   │   ├── models.py             # Request, Response, ToolExecution
│   │   └── tasks.py              # Celery tasks
│   │
│   ├── documents/                # Django app: Document model + admin
│   │   ├── models.py
│   │   ├── admin.py
│   │   ├── views.py              # empty (no HTTP views)
│   │   └── migrations/
│   │
│   ├── mypermit/                 # Permit.io client wrapper (authorization)
│   │   └── client.py
│   │
│   ├── tmdb/                     # TMDB REST client (requests)
│   │   └── client.py
│   │
│   └── tests/                    # pytest suite (api/contracts/supervisor/reliability/integration)
│
├── test_concurrency.py           # standalone load script hitting /api/agent/query
├── requirements.txt
├── README.md / PROJECT_ANALYSIS.md / TECHNICAL_DEEP_DIVE.md
└── venv/                         # local virtualenv present on disk but GITIGNORED & untracked
```

---

## Modules

| Module | Path | Responsibility |
|--------|------|----------------|
| **neurocore** | `src/neurocore/` | Django project config, URL root, Celery app, ASGI/WSGI entrypoints. |
| **ai.api** | `src/ai/api/` | DRF request/response surface. `AgentQueryAPIView` validates input, persists `Request`, calls supervisor, formats response. |
| **ai.supervisor** | `src/ai/supervisor/main.py` | Builds the `langgraph-supervisor` graph, invokes it, extracts final message + selected agent, persists results, and async-dispatches GitHub work. |
| **ai.agents** | `src/ai/agents/` | Factories returning LangGraph ReAct agents (`document_agent`, `movie_agent`, `github_agent`) + sync wrappers returning `AgentResultContract`. |
| **ai.tools** | `src/ai/tools/` | LangChain `@tool` functions for documents, movies, GitHub; `clients/github_client.py` is the async httpx GitHub client. |
| **ai.core** | `src/ai/core/` | Cross-cutting primitives: dataclass **contracts**, **error codes**, exception hierarchy + mapper, **LLM** factory, structured **logger**, **tracing**. |
| **documents** | `src/documents/` | `Document` Django model + admin registration (data layer for document tools). |
| **mypermit** | `src/mypermit/` | Permit.io SDK client singleton used for per-action authorization checks. |
| **tmdb** | `src/tmdb/` | Thin TMDB v3 REST client (`search_movie`, `movie_detail`). |

---

## Features

- **Single NL query endpoint** — `POST /api/agent/query` accepts free-text `message` and routes it.
- **LLM supervisor routing** — `langgraph_supervisor.create_supervisor` picks an agent from a prompt-defined policy.
- **Three capability domains**:
  - *Documents*: search, list, get, create, update, delete (all owner-scoped + Permit-authorized).
  - *Movies*: search by query, fetch details by id (TMDB).
  - *GitHub*: create issue in `owner/repo`.
- **Async offloading** — GitHub requests are dispatched to a Celery worker and return `202 Accepted` with a `task_id`.
- **Full persistence** — every request, its response, and individual tool executions are stored in Postgres.
- **Structured tracing** — `TraceContext` records ordered `(layer, event, details)` steps returned in `meta`.
- **Structured error contracts** — exceptions are mapped to `{code, message, details}` with a stable code vocabulary.
- **Structured event logging** — `log_event(event, layer, request_id, **kwargs)` emits dict logs to the `ai` logger.
- **Authorization** — Permit.io `check(user, action, "document")` gates every document tool.
- **Connection pooling** — GitHub client uses a shared `httpx.AsyncClient`.
- **Test suite** — pytest across api/contracts/supervisor/reliability/integration layers.

---

## APIs

### `POST /api/agent/query`
Implemented by `ai.api.views.AgentQueryAPIView`. Route registered in `ai/api/urls.py` (name `agent-query`), mounted under `/api/` in `neurocore/urls.py`.

**Request body** (`AgentQuerySerializer`):

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `message` | string | ✅ yes | The natural-language request. |
| `user_id` | integer | no (nullable) | Used for authorization + ownership scoping. |
| `context` | dict | no | Default `{}`. Passed into `RequestContract` (not currently consumed downstream). |
| `constraints` | dict | no | Default `{}`. Passed into `RequestContract` (not currently consumed downstream). |

**Responses** (envelope shape `{status, selected_agent, result, error, meta}`):

| HTTP | Condition | `status` |
|------|-----------|----------|
| `400` | Serializer validation fails | `failure` (error code `VALIDATION_ERROR`) |
| `202` | GitHub agent selected → async task dispatched | `accepted` (`result.task_id`) |
| `400` | Supervisor caught an exception | `failure` (mapped error contract) |
| `200` | Document/movie agent handled synchronously | `success` (`result.message`) |

`meta` always merges the supervisor meta with the full trace (`request_id` + ordered `steps`).

### Other routes
- `GET/POST admin/` — Django admin (`Document` registered; `Request`/`Response`/`ToolExecution` are **not** registered).
- No DRF routes exist in the `documents` app (`views.py` is empty).

---

## Database Models

Engine: **PostgreSQL** (`ai_orchestration_db` @ `localhost:5433`, user/pass `postgres/postgres`, hardcoded in `settings.py`).

### `ai.Request` (`ai/models.py`)
| Field | Type | Notes |
|-------|------|-------|
| `request_id` | CharField(100), unique | UUID4 string from `generate_request_id()`. |
| `user_id` | CharField(100), nullable | **CharField**, though serializer accepts an integer. |
| `input_text` | TextField | The user message. |
| `status` | CharField(20), default `pending` | `pending` → `success` / `failure`. |
| `created_at` | DateTimeField(auto_now_add) | |

### `ai.Response`
| Field | Type | Notes |
|-------|------|-------|
| `request` | OneToOne → Request (CASCADE, related `response`) | |
| `output_data` | JSONField, nullable | Structured output (`message`/`agent` or `task_id`). |
| `status` | CharField(20) | `success` / `failure` / `pending`. |
| `error_code` | CharField(100), nullable | Aligns with `ErrorContract.code`. |
| `error_message` | TextField, nullable | |
| `metadata` | JSONField, nullable | |
| `created_at` | DateTimeField(auto_now_add) | |

### `ai.ToolExecution`
| Field | Type | Notes |
|-------|------|-------|
| `request` | FK → Request (CASCADE, related `tool_executions`) | |
| `tool_name` | CharField(100) | |
| `input_data` | JSONField | |
| `output_data` | JSONField, nullable | |
| `status` | CharField(20) | `success` / `failure`. |
| `error_code` / `error_message` | nullable | |
| `started_at` / `finished_at` | DateTimeField | Only written by the **GitHub** tool. |

### `documents.Document` (`documents/models.py`)
| Field | Type | Notes |
|-------|------|-------|
| `owner` | FK → `AUTH_USER_MODEL` (CASCADE) | Document tools filter by `owner_id=user_id`. |
| `title` | CharField(255), default `Title` | |
| `content` | TextField, nullable/blank | |
| `active` | BooleanField, default True | Soft-active flag; tools filter `active=True`. |
| `created_at` / `updated_at` | DateTimeField | |

**Migrations**: `ai` has `0001_initial` + `0002` (renamed `error`→`error_message`, dropped `output_text`, added `output_data`/`error_code`/`status`). `documents` has `0001_initial`.

---

## Jobs (Async / Celery)

- **Broker**: `redis://localhost:6379/0` — **Result backend**: `redis://localhost:6379/1` (`settings.py`).
- **App**: `neurocore/celery.py` → `Celery("neurocore")`, config from Django settings (`CELERY` namespace), `autodiscover_tasks()`.

| Task | Location | Trigger | Behavior |
|------|----------|---------|----------|
| `execute_github_issue_task` | `ai/tasks.py` | Dispatched via `.delay()` from `run_supervisor` when `selected_agent == "github_agent"` | Rebuilds a `SimpleNamespace` request, calls `run_github_agent`, serializes the `AgentResultContract` to a JSON-safe dict, logs `task_started/completed/failed`. |

- **No scheduled/periodic jobs** (no Celery beat schedule defined).
- Only GitHub work is offloaded; document and movie agents run synchronously inside the request.

---

## Integrations

| Integration | Client | Auth | Used by |
|-------------|--------|------|---------|
| **OpenAI** | `langchain_openai.ChatOpenAI` (`ai/core/llm.py`) | `OPENAI_API_KEY` | LLM for supervisor + all agents. Model hardcoded `gpt-4o-mini`, `temperature=0`. |
| **GitHub** | `ai/tools/clients/github_client.py` (httpx async) | `GITHUB_TOKEN` (env, read at call time) | `create_github_issue` tool → `POST /repos/{repo}/issues`. Maps 201/401/403/404/422/429/5xx → error codes. 5s timeout. |
| **TMDB** | `src/tmdb/client.py` (`requests`) | `TMDB_API_KEY` (Bearer) | `search_movies`, `movies_detail` tools. |
| **Permit.io** | `src/mypermit/client.py` (`permit` SDK) | `PERMIT_API_KEY`, PDP `PERMIT_PDP_ENDPOINT` | Document tools call `permit.check(user, action, "document")` via `async_to_sync`. Client instantiated at import time. |
| **Redis** | Celery broker/result backend | none configured | Async task transport + results. |
| **PostgreSQL** | Django ORM | `postgres/postgres` | Primary datastore. |

LangGraph stack (`langgraph`, `langgraph-supervisor`) provides the ReAct agents and supervisor graph.

---

## Configurations

**Settings file**: `src/neurocore/settings.py`. Config is read via `python-decouple`'s `config()` and also `python-dotenv`'s `load_dotenv()`.

| Setting | Source / Default | Notes |
|---------|------------------|-------|
| `SECRET_KEY` | env, **hardcoded insecure default** | Falls back to a dev key. |
| `DEBUG` | env, **default `True`** | |
| `ALLOWED_HOSTS` | `[]` | Empty — would block non-debug serving. |
| `INSTALLED_APPS` | incl. `documents`, `rest_framework`, `ai` | |
| `DATABASES` | **hardcoded** Postgres `ai_orchestration_db`@`localhost:5433` | Not env-driven. |
| `OPENAI_API_KEY` | env | Defined twice (lines 31 & 140). |
| `GOOGLE_API_KEY` | env | Declared but unused in code (only TMDB/OpenAI/GitHub/Permit are called). |
| `TMDB_API_KEY` | env | |
| `PERMIT_API_KEY` | env | |
| `PERMIT_PDP_ENDPOINT` | env, default `https://cloudpdp.api.permit.io` | |
| `CELERY_BROKER_URL` | **hardcoded** `redis://localhost:6379/0` | |
| `CELERY_RESULT_BACKEND` | **hardcoded** `redis://localhost:6379/1` | |
| `GITHUB_TOKEN` | env (read directly via `os.getenv` in tool, not in settings) | |
| `TIME_ZONE` / `USE_TZ` | `UTC` / `True` | |

**Test config** (`src/pytest.ini`): `DJANGO_SETTINGS_MODULE=neurocore.settings`, `testpaths=tests`, file patterns `test_*.py`/`*_tests.py`.

**Env vars expected** (from `.env`): `DEBUG`, `SECRET_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `TMDB_API_KEY`, `PERMIT_API_KEY`, `PERMIT_PDP_ENDPOINT`, `GITHUB_TOKEN`.

**Dependencies** (`requirements.txt`): Django 5.x, DRF, langchain-openai, langgraph, langgraph-supervisor, permit, python-decouple, psycopg2-binary, celery≥5.3, redis≥5.0, jupyter. **⚠️ `python-dotenv` is imported (`settings.py:37`) but NOT declared here** (see inspection item 15); `jupyter` is a runtime dependency that belongs in a dev extra; everything is range/unpinned with no lockfile.

---

## Request Lifecycle (end-to-end)

1. `POST /api/agent/query` → `AgentQueryAPIView.post`.
2. Generate `request_id` (UUID4) + `TraceContext`; log `request_received`.
3. Validate body via `AgentQuerySerializer`; on failure → `400` with `VALIDATION_ERROR`.
4. Persist `Request` (status `pending`); build `RequestContract`.
5. `run_supervisor(request_contract, request_id, trace)`:
   - Build & compile supervisor graph (`get_supervisor`), `invoke` with the user message.
   - Extract final message + selected agent from returned `messages`.
   - **If `github_agent`** → dispatch Celery task, write `Response(status=pending)`, return `accepted` (`202`).
   - **Else** → mark `Request`/`Response` `success`, return `success` (`200`).
   - **On exception** → map to `ErrorContract`, mark `failure`, return `failure` (`400`).
6. View merges trace into `meta` and returns the envelope.

---

## Testing

Suite under `src/tests/` (run with `python -m pytest tests -q` from `src/`):

| Area | File | Focus |
|------|------|-------|
| API | `tests/api/test_query_endpoint.py` | Endpoint behavior + validation. |
| Contracts | `tests/contracts/test_contracts.py` | Dataclass contract stability. |
| Supervisor | `tests/supervisor/test_main.py` | Routing/execution flow. |
| Reliability | `tests/reliability/test_error_mapping.py` | Exception → error contract mapping. |
| Integration | `tests/integration/test_orchestration_flow.py`, `test_github_integration.py` | Multi-layer wiring + GitHub path. |
| Smoke | `tests/test_smoke.py` | Single-line smoke marker. |

`test_concurrency.py` (repo root) is a standalone threaded load script (5 concurrent POSTs) against a running server — not part of pytest.

---

## Areas Requiring Deeper Inspection

> Flagged from reading the source. These are correctness/operational risks or ambiguities, ordered roughly by severity.

1. **Possible double execution of the GitHub agent.** In `run_supervisor`, the supervisor graph is `invoke`d (which may already route to and run `github_agent`), *then* the code separately dispatches `execute_github_issue_task` which runs `run_github_agent` **again**. Confirm whether the issue is created twice. — `ai/supervisor/main.py:105`, `:119`.

2. **Tools return dataclass contracts to the LLM.** Movie and GitHub tools return `ToolResultContract`/`ErrorContract` objects, and document tools return dicts/lists. ReAct agents expect string-serializable tool outputs; returning dataclasses may break serialization or model reasoning. Verify how LangGraph handles these. — `ai/tools/movie_discovery.py`, `ai/tools/github_tool.py`.

3. **Supervisor prompt omits `github_agent`.** The routing prompt only describes `document_agent` and `movie_agent`, yet `github_agent` is registered and routing depends on it being selected. GitHub routing may be unreliable. — `ai/supervisor/main.py:25`.

4. **`GitHubClient` event-loop handling + import-time client.** A shared `httpx.AsyncClient` is created at class-definition/import time (no running loop), and `create_issue` mixes `get_event_loop`/`run_until_complete`/`asyncio.run`. Under Celery workers / nested loops this is fragile. Validate behavior in the worker runtime. — `ai/tools/clients/github_client.py:11`, `:75`.

5. **Permit client instantiated at import time.** `permit_client = get_permit_client()` runs on import and raises `ValueError` if `PERMIT_API_KEY` is unset — importing document tools (and anything transitively) fails without the key. — `mypermit/client.py:17`.

6. **`user_id` type mismatch.** Serializer accepts `IntegerField`; `Request.user_id` is `CharField`; Permit checks cast to `f"{user_id}"`; `Document.owner` is an FK to the auth `User` but tools filter `owner_id=user_id` directly. Confirm `user_id` semantics (auth user PK vs arbitrary string) end-to-end. — `ai/api/serializers.py`, `ai/models.py:6`, `documents/models.py:9`.

7. **Security/production hardening.** `DEBUG=True` default, hardcoded insecure `SECRET_KEY` fallback, hardcoded DB credentials, hardcoded Redis URLs, and empty `ALLOWED_HOSTS`. Not production-safe. — `neurocore/settings.py`.

8. **`ToolExecution` only recorded for GitHub.** Document and movie tools never write `ToolExecution` rows, so tool-level audit data is incomplete for two of three domains. — `ai/tools/documents.py`, `ai/tools/movie_discovery.py`.

9. **Agent factories ignore the `model` argument.** `get_document_agent(model=...)` discards `model` and always calls `get_llm()`; GitHub/movie factories respect it. Inconsistent and breaks model injection/testing for documents. — `ai/agents/document_agent.py:7`.

10. **SQLite vs Postgres drift.** `src/db.sqlite3` exists on disk but is **gitignored and untracked** (verified via `git ls-files`); settings target Postgres. Ensure no stale SQLite usage and that migrations are applied to Postgres. — `neurocore/settings.py:88`.

11. **`tmdb/client.py` imports `from neurocore import settings`** (module) rather than `django.conf.settings`. Works but bypasses Django's lazy settings; module-level `url` constant is unused. — `tmdb/client.py:3`.

12. **Async/sync DB access inside tools.** Document tools call `async_to_sync(permit.check)` then synchronous ORM queries within a LangGraph agent that may run in async contexts; verify no `SynchronousOnlyOperation` issues under ASGI. — `ai/tools/documents.py`.

13. **`context`/`constraints` are accepted but unused.** They flow into `RequestContract` but are never read downstream — dead inputs or unfinished feature. — `ai/core/contracts.py`, `ai/supervisor/main.py`.

14. **Local `venv/` on disk.** A full virtualenv exists in the working tree but is **gitignored and untracked** (verified via `git ls-files`) — not committed. `.env` is likewise gitignored, so **no secrets are committed**.

15. **Undeclared dependency: `python-dotenv`.** `neurocore/settings.py:37` runs `from dotenv import load_dotenv`, but `python-dotenv` is **not** listed in `requirements.txt` (only `python-decouple` is). A clean `pip install -r requirements.txt` is not guaranteed to provide `dotenv`. Also: `jupyter` is declared as a runtime dependency (belongs in a dev extra), and `GOOGLE_API_KEY` is declared with no corresponding Google package. — `requirements.txt`.
