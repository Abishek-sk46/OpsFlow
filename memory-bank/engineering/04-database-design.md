# 04 — Database Design

## 1. Phase Overview

This phase examines the persistent data model: the tables, their relationships, keys, constraints, indexes, and
how migrations evolved. The database serves two purposes here: (1) the **domain data** (`Document`), and (2) the
**audit/observability trail** (`Request`, `Response`, `ToolExecution`). The backing store was migrated from
SQLite to **PostgreSQL** (commit `b6c39d2 fix : chnage sqlite to postgres phase :Persistence Hardening`).

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Relational schema | ✅ | `src/ai/models.py`, `src/documents/models.py` |
| Primary keys (BigAutoField) | ✅ | `DEFAULT_AUTO_FIELD` + all models |
| Foreign keys | ✅ | `Response.request` (1:1), `ToolExecution.request` (N:1), `Document.owner` |
| One-to-One relationship | ✅ | `Response = OneToOneField(Request)` |
| One-to-Many relationship | ✅ | `ToolExecution → Request` (`ForeignKey`) |
| `on_delete` cascade rules | ✅ | All FKs use `CASCADE` |
| Unique constraint | ✅ | `Request.request_id = CharField(unique=True)` |
| JSON columns (semi-structured) | ✅ | `output_data`, `metadata`, `input_data` are `JSONField` |
| Migrations (evolution) | ✅ | `ai/migrations/0001`, `0002` (rename/add fields) |
| PostgreSQL engine | ✅ | `settings.py:88-97` |
| Explicit indexes (beyond PK/unique) | ❌ | No `db_index`, no `Meta.indexes` |
| DB-level constraints (CHECK, enum) | ❌ | `status` is a free-text `CharField`, not constrained |
| Soft delete | ⚠️ | `Document.active` exists, but `delete_document` does a **hard** delete |
| Transactions | ❌ | No `transaction.atomic` anywhere |

---

## 3. Evidence — the schema

```mermaid
erDiagram
    USER ||--o{ DOCUMENT : owns
    REQUEST ||--|| RESPONSE : has
    REQUEST ||--o{ TOOLEXECUTION : logs

    DOCUMENT {
        bigint id PK
        int owner_id FK
        varchar(255) title
        text content
        bool active
        datetime created_at
        datetime updated_at
    }
    REQUEST {
        bigint id PK
        varchar(100) request_id UK
        varchar(100) user_id
        text input_text
        varchar(20) status
        datetime created_at
    }
    RESPONSE {
        bigint id PK
        bigint request_id FK "OneToOne"
        json output_data
        varchar(20) status
        varchar(100) error_code
        text error_message
        json metadata
        datetime created_at
    }
    TOOLEXECUTION {
        bigint id PK
        bigint request_id FK
        varchar(100) tool_name
        json input_data
        json output_data
        varchar(20) status
        varchar(100) error_code
        text error_message
        datetime started_at
        datetime finished_at
    }
```

- **`Document`** (`src/documents/models.py`): `owner` FK → `settings.AUTH_USER_MODEL` (Django `User`), plus
  `title`, `content`, `active` (soft-delete flag), and `created_at`/`updated_at` timestamps.
- **`Request`** (`src/ai/models.py:4-16`): the audit anchor. `request_id` is a unique UUID string; `status`
  transitions `pending → success/failure`.
- **`Response`** (`src/ai/models.py:19-35`): `OneToOneField(Request, related_name="response")`. Stores
  structured `output_data` (JSON) and a structured error (`error_code` + `error_message`) that mirrors
  `ErrorContract`.
- **`ToolExecution`** (`src/ai/models.py:38-55`): `ForeignKey(Request, related_name="tool_executions")` — one
  request can invoke many tools. Records `input_data`, `output_data`, `status`, structured error, and
  `started_at`/`finished_at` for latency.

---

## 4. Implementation Walkthrough — how data is written

```mermaid
flowchart LR
    V[views.py] -->|create, status=pending| REQ[(Request)]
    SUP[supervisor/main.py] -->|update status; create| RESP[(Response)]
    GT[github_tool.py] -->|create per tool call| TE[(ToolExecution)]
```

1. **`Request`** is created in the **view** (`views.py:61-66`) with `status="pending"` at ingress.
2. **`Response`** is created in the **supervisor** (`main.py:139-147` for async pending; `main.py:192-200` for
   success; `main.py:237-244` for failure). The supervisor also flips `Request.status` to
   `pending`/`success`/`failure`.
3. **`ToolExecution`** is created **only inside `create_github_issue`** (`github_tool.py:118-131`,
   `184-197`, `230-243`). Document and movie tools do **not** write `ToolExecution` rows.

**Migration evolution** (a real lesson in schema change): `0002` renames `Response.error → error_message`,
renames `ToolExecution.error → error_message`, removes `Response.output_text`, and adds `output_data` (JSON),
`error_code`, and `status`. This is the schema being *hardened* from plain-text storage to structured,
contract-aligned columns — exactly mirroring the introduction of `ErrorContract`.

---

## 5. Engineering Reasoning

- **Why separate `Request` / `Response` / `ToolExecution`?** They have different cardinalities and lifecycles.
  One request → one response (1:1) but → many tool calls (1:N). Splitting them models reality and keeps each row
  cohesive.
- **Why JSON columns?** `output_data`, `metadata`, and `input_data` hold heterogeneous, evolving structures
  (an issue URL, a list of titles, a movie payload). JSON avoids a rigid column-per-field schema for data whose
  shape depends on which agent/tool ran. Postgres `JSONField` is the right tool for this.
- **Why structured error columns?** `error_code` + `error_message` mirror `ErrorContract`, so a failure is
  queryable ("show all `GITHUB_AUTH_ERROR`s") — not buried in prose.
- **Why Postgres over SQLite?** The commit message says "Persistence Hardening." Postgres gives real
  concurrency (the Celery worker and web process write simultaneously), proper JSON support, and production
  parity — SQLite's single-writer lock would be a problem under the async worker.

---

## 6. Engineering Evaluation

**Strengths**
- The **audit trail design is genuinely good**: request → response → tool executions is a clean, normalised
  observability schema that mirrors the runtime layers.
- **Structured errors in the DB** (`error_code`) make failures analysable.
- **Correct relationship choices** (1:1 vs 1:N) with sensible `CASCADE` semantics.
- The **migration history teaches schema evolution** — `0002` is a textbook "harden the columns" migration.

**Weaknesses / risks**
- **No indexes beyond PK and `request_id`.** Any realistic query — "documents for owner X", "tool executions
  for request Y", "requests by status" — will do a sequential scan. `Document(owner_id, active, created_at)`,
  `ToolExecution.request`, and `Request.status` are all missing indexes. The `owner_id + active` filter in
  every document tool (`documents.py`) is the most obvious missing composite index.
- **`status` is unconstrained free text.** `Request.status` and `Response.status` are `CharField` with no
  `choices` and no DB `CHECK`. A typo (`"succes"`) would be silently stored. `choices=` or a Postgres enum
  would prevent this.
- **Soft-delete is half-implemented.** `Document.active` exists and all reads filter `active=True`, but
  `delete_document` (`documents.py:173`) calls `obj.delete()` — a **hard** delete. So the soft-delete flag is
  never actually used to delete; it's dead as a deletion mechanism.
- **No transactions.** The three writes (Request, Response, ToolExecution) are independent. A crash mid-flow
  leaves a `pending` Request with no Response. Acceptable for an audit log, but worth a conscious decision.
- **`user_id` typing is inconsistent** (see `03-api-design.md`): API validates int, `Request.user_id` is
  `CharField`, `Document.owner` is an FK to `User`. Three representations of "who."

---

## 7. Missing Concepts

- Indexes on foreign keys and common filter columns.
- `choices` / DB-level constraints on status and error-code columns.
- Transactions around multi-row writes.
- A real soft-delete path (set `active=False` instead of hard delete).
- Data retention / archival policy for the ever-growing audit tables.

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| Index on `Document(owner_id, active, created_at)` | **Yes (High)** | *Every* document tool filters exactly on these columns and orders by `created_at`. This is the single highest-value DB change. |
| Index on `ToolExecution.request`, `Request.status` | **Yes (Medium)** | Django auto-indexes FKs on some backends, but declaring `db_index` on `status` speeds audit queries. |
| `status = CharField(choices=...)` | **Yes (Low)** | Cheap correctness guard against typos; also self-documents valid states. |
| Transactions | **Partially (Medium)** | Wrap the supervisor's status-update + response-create. See `02`. |
| Real soft delete | **Depends** | If documents must be recoverable/auditable, switch `delete_document` to `active=False`. If they're disposable, the hard delete is fine — but then remove the misleading `active`-as-soft-delete framing. |
| Retention policy | **No (for now)** | Audit tables are tiny at this scale. Revisit at millions of rows. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | No index on document filter columns | `class Meta: indexes = [Index(fields=["owner","active","-created_at"])]` | Turns seq-scans into index scans on the hottest query | Slightly slower writes, more disk | High |
| 2 | `status` free-text | Add `choices=[("pending",...),("success",...),("failure",...)]` | Prevents invalid states; self-documenting | Must keep choices in sync | Low |
| 3 | `delete_document` hard-deletes | `obj.active = False; obj.save()` | Makes the `active` flag meaningful; enables recovery/audit | Deleted docs still consume rows | Medium |
| 4 | Separate writes | `with transaction.atomic():` around status+response | Consistency on crash | Longer lock | Medium |
| 5 | `user_id` typed 3 ways | Standardise (FK to User, or consistent int) | Removes a class of subtle bugs | Migration required | Medium |

---

## 10. Learning Guide

1. **`src/ai/models.py`** — read all three models. For each field ask "why this type?" Note `JSONField` vs
   `CharField` vs `TextField` choices.
2. **`src/documents/models.py`** — the domain model; note `owner` is a real FK to `User`, unlike `Request.user_id`.
3. **`src/ai/migrations/0001_initial.py`** then **`0002_...py`** — read them *in order*. `0002` is a live
   example of hardening a schema (plain text → structured columns). This is the best migration lesson in the repo.
4. **`src/documents/migrations/0001_initial.py`** — see the FK to `AUTH_USER_MODEL` and `swappable_dependency`.
5. **`src/ai/tools/documents.py`** — see the *queries* (`filter(active=True, owner_id=...)`) and connect them
   back to the *missing index*. This link — query shape → index need — is the core DB-design skill.

---

## 11. Interview Perspective

**Q: "Walk me through your schema."**
> Present the ER diagram. Explain the audit trail: `Request` (1) → `Response` (1:1) and `Request` (1) →
> `ToolExecution` (1:N), plus the `Document`→`User` domain relationship. Explain the JSON columns hold
> agent/tool-specific payloads whose shape varies.

**Q: "Where are your indexes?"**
> Be honest: "Only PK and the unique `request_id`. The highest-value missing index is a composite on
> `Document(owner_id, active, created_at)` because every document tool filters and orders on exactly those.
> I'd add it before any real load." Self-aware > pretending.

**Q: "Why Postgres over SQLite?"**
> Concurrency: the Celery worker and web process write simultaneously; SQLite's single-writer lock would
> serialise them. Plus first-class JSONB and production parity.

**Q: "Any data-integrity risks?"**
> `status` is unconstrained free text; soft-delete is half-implemented (hard delete despite an `active` flag);
> no transactions across the three writes.

---

## 12. Future Evolution

```text
Current:    3 audit tables + Document. Postgres. No indexes, no constraints, no transactions.
   ↓
Growth:     Add composite indexes, status choices/constraints, transactions, real soft delete.
   ↓
Enterprise: Partition/archive the audit tables by time; read replicas for analytics; enum types
            or a lookup table for status/error_code; retention + PII policies on stored payloads.
```

**Why/when:** indexes matter the moment `Document` has more than a few thousand rows per user. Partitioning
and retention matter when the audit tables (which grow with *every* request) reach millions of rows.
