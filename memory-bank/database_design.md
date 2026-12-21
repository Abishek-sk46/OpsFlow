# Database Design — OpsFlow (`v3.0.0`)

## 1. Engine & Connection

Configured in [src/neurocore/settings.py](file:///c:/Projects/AI-AGENT/src/neurocore/settings.py) via `python-decouple` environment variables:

| Setting | Env Var | Default |
| --- | --- | --- |
| `ENGINE` | — | `django.db.backends.postgresql` |
| `NAME` | `DB_NAME` | `ai_orchestration_db` |
| `USER` | `DB_USER` | `postgres` |
| `PASSWORD` | `DB_PASSWORD` | `postgres` |
| `HOST` | `DB_HOST` | `localhost` (`db` in Docker Compose) |
| `PORT` | `DB_PORT` | `5433` (`5432` in Docker Compose) |

- `DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"` (`id` primary key on every table) and `USE_TZ = True` (UTC `DateTimeField`s).
- **Test runs:** [src/conftest.py](file:///c:/Projects/AI-AGENT/src/conftest.py) overrides `DATABASES["default"]` to SQLite `:memory:` when `USE_SQLITE_FOR_TESTS=1` (default) so `pytest` runs without a live PostgreSQL server.

---

## 2. Models Overview

Two Django apps own domain and orchestration tables:
- **`ai`** ([src/ai/models.py](file:///c:/Projects/AI-AGENT/src/ai/models.py)): `Request`, `Response`, `ToolExecution`.
- **`documents`** ([src/documents/models.py](file:///c:/Projects/AI-AGENT/src/documents/models.py)): `Document`.

```text
auth.User ◀──(owner FK)── documents.Document

ai.Request ◀──(OneToOneField)── ai.Response
    ▲
    └────────(ForeignKey)────── ai.ToolExecution
```

---

## 3. Table Definitions & Constraints

### 3.1 `ai.Request` (`src/ai/models.py`)
One row per unique inbound API request.

| Column | Type | Constraints / Indexes | Notes |
| --- | --- | --- | --- |
| `id` | `BigAutoField` | PK | |
| `request_id` | `CharField(100)` | `unique=True` | UUID4 string from `generate_request_id()`. |
| `user_id` | `CharField(100)` | `null=True, blank=True` | Stored as `str(request.user.id)` (derived from DRF Token Auth). |
| `idempotency_key` | `CharField(128)` | `null=True, blank=True, db_index=True` | Optional `Idempotency-Key` header (max 128 chars). |
| `input_text` | `TextField` | not null | Validated `message` (max 4000 chars). |
| `status` | `CharField(20)` | `default="pending"`, indexed | `pending` → `queued` → `processing` → `completed` / `failed`. |
| `created_at` | `DateTimeField` | `auto_now_add=True` | |

- **Constraints & Indexes (`Request.Meta`):**
  - Partial `UniqueConstraint(fields=["user_id", "idempotency_key"], condition=Q(idempotency_key__isnull=False), name="unique_user_idempotency_key")` — enforces atomic user-scoped idempotency at the database layer.
  - `Index(fields=["user_id", "created_at"])`
  - `Index(fields=["status"])`

### 3.2 `ai.Response` (`src/ai/models.py`)
One row per `Request`, created or updated via `Response.objects.update_or_create(request=request_obj, defaults={...})`.

| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `id` | `BigAutoField` | PK | |
| `request` | `OneToOneField -> Request` | `on_delete=CASCADE`, `related_name="response"` | |
| `output_data` | `JSONField` | `null=True, blank=True` | Queued: `{"message": "Request queued"}`; Completed: `{"message": ..., "agent": ...}`. |
| `status` | `CharField(20)` | not null | `queued` / `completed` / `failed`. |
| `error_code` | `CharField(100)` | `null=True, blank=True` | e.g., `INTERNAL_ERROR`, `TIMEOUT`, `AGENT_EXECUTION_FAILED`. |
| `error_message` | `TextField` | `null=True, blank=True` | Sanitized error message. |
| `metadata` | `JSONField` | `null=True, blank=True` | `{"async": True}` when queued; `trace.to_dict()` upon Celery completion/failure. |
| `created_at` | `DateTimeField` | `auto_now_add=True` | |

### 3.3 `ai.ToolExecution` (`src/ai/models.py`)
Execution audit record created once per async GitHub task run in `execute_github_issue_task` (`src/ai/tasks.py`).

| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `id` | `BigAutoField` | PK | |
| `request` | `ForeignKey -> Request` | `on_delete=CASCADE`, `related_name="tool_executions"` | |
| `tool_name` | `CharField(100)` | not null | `"github_create_issue"`. |
| `input_data` | `JSONField` | not null | Task `request_data` payload. |
| `output_data` | `JSONField` | `null=True, blank=True` | `{"message": ..., "agent": "github_agent"}` on success. |
| `status` | `CharField(20)` | not null | `success` / `failure`. |
| `error_code` | `CharField(100)` | `null=True, blank=True` | |
| `error_message` | `TextField` | `null=True, blank=True` | |
| `started_at` | `DateTimeField` | `default=timezone.now` | Explicit pre-execution timestamp (not `auto_now_add`). |
| `finished_at` | `DateTimeField` | `null=True, blank=True` | Explicit post-execution `timezone.now()`. |

### 3.4 `documents.Document` (`src/documents/models.py`)
User-owned operational runbooks manipulated by `document_agent` tools.

| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `id` | `BigAutoField` | PK | |
| `owner` | `ForeignKey -> AUTH_USER_MODEL` | `on_delete=CASCADE` | Tools filter `owner_id=user_id`. |
| `title` | `CharField(255)` | `default="Title"` | |
| `content` | `TextField` | `blank=True, null=True` | |
| `active` | `BooleanField` | `default=True` | Tools filter `active=True`. |
| `created_at` | `DateTimeField` | `auto_now_add=True` | |
| `updated_at` | `DateTimeField` | `auto_now=True` | |

---

## 4. Lifecycle Write Patterns

1. **Ingress (`AgentQueryAPIView.post`):** Creates `Request(status="pending", user_id=str(request.user.id), idempotency_key=...)` inside `transaction.atomic()`. On `IntegrityError`, replays the existing `Request`/`Response` with `X-Idempotent-Replay: true`.
2. **Sync (`run_supervisor` → `document_agent`):** Updates `Request.status` to `"completed"` (or `"failed"`) and upserts `Response` via `update_or_create`.
3. **Async Dispatch (`run_supervisor` → `github_agent`):** Inside `transaction.atomic()`, updates `Request.status = "queued"`, upserts `Response(status="queued")`, and registers `transaction.on_commit(lambda: execute_github_issue_task.delay(payload))`.
4. **Celery Worker (`execute_github_issue_task`):** Skips if `request_obj.status == "completed"`; otherwise sets `"processing"`, records `started_at`/`finished_at` around `run_github_agent()`, writes one `ToolExecution` row, and updates `Request` + `Response` via `update_or_create` to `"completed"` or `"failed"`.
5. **Polling (`AgentRequestStatusAPIView.get`):** Reads `Request.objects.select_related("response").get(request_id=request_id, user_id=str(request.user.id))` in `<= 2` SQL queries.

---

## 5. Migrations

| App | Migration | Contents |
| --- | --- | --- |
| `documents` | `0001_initial` | Creates `Document`. |
| `ai` | `0001_initial` | Creates `Request`, `Response`, `ToolExecution`. |
| `ai` | `0002_rename_error_response_error_message_and_more` | Aligns `Response` and `ToolExecution` error/output fields. |
| `ai` | `0003_request_idempotency_key_and_more` | Adds `Request.idempotency_key`, `unique_user_idempotency_key`, and `(user_id, created_at)` / `status` indexes. |
| `ai` | `0004_alter_toolexecution_started_at` | Changes `ToolExecution.started_at` from `auto_now_add=True` to `default=timezone.now`. |
