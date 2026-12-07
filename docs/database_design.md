# Database Design

## 1. Engine & connection

Configured in `src/neurocore/settings.py` (`DATABASES["default"]`):

| Setting | Value |
|---------|-------|
| ENGINE | `django.db.backends.postgresql` |
| NAME | `ai_orchestration_db` |
| USER / PASSWORD | `postgres` / `postgres` (hardcoded) |
| HOST / PORT | `localhost` / `5433` |

`DEFAULT_AUTO_FIELD = django.db.models.BigAutoField`, so every table has a `BigAutoField` primary key `id`. `USE_TZ = True` — all `DateTimeField`s are timezone-aware (UTC).

> A legacy `src/db.sqlite3` file exists on disk but is **gitignored and untracked** (not committed — verified via `git ls-files`) and is **not** used by the active settings.

## 2. Models overview

Two Django apps own tables:

- **`ai`** — orchestration audit trail: `Request`, `Response`, `ToolExecution`.
- **`documents`** — domain data: `Document`.

```text
 documents.Document ──(owner FK)──▶ auth.User
                                       │
 ai.Request ◀──(OneToOne)── ai.Response
     ▲
     └──────(FK)────── ai.ToolExecution
```

`Request` is the hub of the audit model: one `Response` per request (1:1) and many `ToolExecution`s per request (1:N).

## 3. Table definitions

### 3.1 `ai.Request` (`ai/models.py`)
One row per inbound API call.

| Column | Type | Constraints | Notes |
|--------|------|-------------|-------|
| `id` | BigAutoField | PK | |
| `request_id` | CharField(100) | **unique** | UUID4 string from `generate_request_id()`. |
| `user_id` | CharField(100) | null, blank | Stored as text even though the API accepts an integer. |
| `input_text` | TextField | not null | The user's message. |
| `status` | CharField(20) | default `pending` | `pending` → `success` / `failure`. |
| `created_at` | DateTimeField | auto_now_add | |

`__str__` returns `request_id`.

### 3.2 `ai.Response` (`ai/models.py`)
Exactly one row per `Request`, written by the supervisor after execution.

| Column | Type | Constraints | Notes |
|--------|------|-------------|-------|
| `id` | BigAutoField | PK | |
| `request` | OneToOneField → `Request` | CASCADE, `related_name="response"` | |
| `output_data` | JSONField | null, blank | Sync: `{message, agent}`. Async: `{task_id, status}`. |
| `status` | CharField(20) | not null | `success` / `failure` / `pending`. |
| `error_code` | CharField(100) | null, blank | Mirrors `ErrorContract.code`. |
| `error_message` | TextField | null, blank | Mirrors `ErrorContract.message`. |
| `metadata` | JSONField | null, blank | e.g. `{task_id}` for async dispatch. |
| `created_at` | DateTimeField | auto_now_add | |

### 3.3 `ai.ToolExecution` (`ai/models.py`)
One row per tool invocation — **currently written only by the GitHub tool** (`create_github_issue`).

| Column | Type | Constraints | Notes |
|--------|------|-------------|-------|
| `id` | BigAutoField | PK | |
| `request` | ForeignKey → `Request` | CASCADE, `related_name="tool_executions"` | |
| `tool_name` | CharField(100) | not null | e.g. `create_github_issue`. |
| `input_data` | JSONField | not null | Tool arguments (`repo`, `title`, `body`). |
| `output_data` | JSONField | null, blank | Success payload. |
| `status` | CharField(20) | not null | `success` / `failure`. |
| `error_code` | CharField(100) | null, blank | |
| `error_message` | TextField | null, blank | |
| `started_at` | DateTimeField | auto_now_add | |
| `finished_at` | DateTimeField | null, blank | Set explicitly to `timezone.now()`. |

### 3.4 `documents.Document` (`documents/models.py`)
Domain data manipulated by the document agent's tools.

| Column | Type | Constraints | Notes |
|--------|------|-------------|-------|
| `id` | BigAutoField | PK | |
| `owner` | ForeignKey → `settings.AUTH_USER_MODEL` | CASCADE | Tools filter `owner_id=user_id`. |
| `title` | CharField(255) | default `'Title'` | |
| `content` | TextField | blank, null | |
| `active` | BooleanField | default `True` | Soft flag; tools filter `active=True`. |
| `created_at` | DateTimeField | auto_now_add | |
| `updated_at` | DateTimeField | auto_now | |

Plus Django's built-in tables: `auth_user`, `auth_*`, `django_admin_log`, `django_session`, `django_content_type`, `django_migrations`.

## 4. Relationships & cascade behavior

| From | To | Type | on_delete | Reverse accessor |
|------|----|------|-----------|------------------|
| `Response.request` | `Request` | 1:1 | CASCADE | `request.response` |
| `ToolExecution.request` | `Request` | N:1 | CASCADE | `request.tool_executions` |
| `Document.owner` | `auth.User` | N:1 | CASCADE | `user.document_set` |

Deleting a `Request` removes its `Response` and all `ToolExecution`s. Deleting a user removes all their `Document`s.

## 5. Write patterns (who writes what, when)

| Event | Table | Written by |
|-------|-------|-----------|
| Request received & validated | `Request` (`pending`) | `AgentQueryAPIView.post` |
| Sync agent success | `Request`→`success`, new `Response` (`success`, `{message, agent}`) | `run_supervisor` |
| GitHub routed (async) | `Request`→`pending`, new `Response` (`pending`, `{task_id}`) | `run_supervisor` |
| Any exception | `Request`→`failure`, new `Response` (`failure`, `error_code`/`error_message`) | `run_supervisor` |
| GitHub tool runs | `ToolExecution` (success or failure) | `create_github_issue` tool |

> Note: when GitHub is routed, the synchronous path writes a `pending` `Response`; the async worker that ultimately creates the issue does **not** update that `Response` — the final issue outcome lives only in the Celery result backend (Redis db 1). This is a gap worth confirming (see §8).

## 6. JSON field shapes

```jsonc
// Response.output_data — sync success
{ "message": "<final assistant text>", "agent": "document_agent" }

// Response.output_data — async dispatch
{ "task_id": "<celery-uuid>", "status": "pending" }

// Response.metadata — async dispatch
{ "task_id": "<celery-uuid>" }

// ToolExecution.input_data — github
{ "repo": "owner/repo", "title": "...", "body": "..." }

// ToolExecution.output_data — github success
{ "issue_url": "https://github.com/...", "issue_number": 12, "title": "..." }
```

## 7. Migrations

| App | Migration | Contents |
|-----|-----------|----------|
| `documents` | `0001_initial` | Creates `Document`. |
| `ai` | `0001_initial` | Creates `Request`, `Response`, `ToolExecution` (original schema with `output_text`/`error`). |
| `ai` | `0002_rename_error_response_error_message_and_more` | Renames `error`→`error_message` (Response, ToolExecution); drops `Response.output_text`; adds `Response.output_data`/`error_code`/`status`, `ToolExecution.error_code`; sets `Request.status` default `pending`. |

The current `models.py` reflects the post-`0002` schema.

## 8. Observations / areas to confirm

1. **`user_id` type drift.** API serializer accepts `IntegerField`; `Request.user_id` is `CharField(100)`; document tools filter `Document.owner_id=user_id` (an integer FK) while Permit checks cast to `f"{user_id}"`. Confirm the intended identity type end-to-end.
2. **Async outcome not persisted to `Response`.** The GitHub worker's final result is not written back to the `pending` `Response`; only `ToolExecution` (inside the tool) and the Celery result backend hold it.
3. **`ToolExecution` only for GitHub.** Document and movie tool calls create no `ToolExecution` rows, so tool-level audit is incomplete for two of three domains.
4. **Hardcoded credentials.** DB user/password/host/port live in `settings.py` rather than environment variables.
5. **No explicit indexes** beyond the `request_id` unique constraint and FK indexes; high-volume queries on `Request.status`/`created_at` or `Document.owner`+`active` would benefit from composite indexes.
6. **`Document.owner` vs `owner_id`.** Tools never validate that the `user_id` corresponds to a real `auth.User`; an invalid id simply yields empty querysets.
