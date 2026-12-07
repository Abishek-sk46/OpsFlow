# Security Review

Scope: source as of branch `enhance-flow`. Every finding below is tied to a concrete file/line. Severity is the reviewer's judgment for a system exposed beyond a single trusted developer.

## Summary

| # | Finding | Severity | Location |
|---|---------|----------|----------|
| S1 | No authentication/authorization on the API endpoint; `user_id` is self-asserted | **Critical** | `ai/api/views.py`, `ai/api/serializers.py` |
| S2 | `DEBUG=True` by default | **High** | `neurocore/settings.py:27` |
| S3 | Hardcoded insecure `SECRET_KEY` fallback | **High** | `neurocore/settings.py:24` |
| S4 | Hardcoded database credentials | **High** | `neurocore/settings.py:88-97` |
| S5 | Document authorization depends on a client-supplied `user_id` | **High** | `ai/tools/documents.py` |
| S6 | No transport/security middleware hardening (HTTPS, HSTS, cookies) | **Medium** | `neurocore/settings.py` |
| S7 | `ALLOWED_HOSTS = []` blocks non-DEBUG serving / misconfig risk | **Medium** | `neurocore/settings.py:33` |
| S8 | Secrets and request content written to logs | **Medium** | `ai/core/logger.py`, callers |
| S9 | Prompt-injection / unconstrained tool surface via LLM routing | **Medium** | `ai/supervisor/main.py`, tools |
| S10 | Loosely pinned dependencies (supply-chain) | **Low/Medium** | `requirements.txt` |
| S11 | GitHub token read from process env, broad scope assumed | **Low/Medium** | `ai/tools/github_tool.py:65`, `clients/github_client.py` |
| S12 | No rate limiting / throttling (abuse + cost amplification) | **Medium** | `neurocore/settings.py`, `ai/api/views.py` |
| S13 | SSRF / path injection via LLM-controlled `repo` | **High** | `ai/tools/clients/github_client.py:28`, `ai/tools/github_tool.py` |
| S14 | Internal exception text disclosed to clients | **Medium** | `ai/core/error_utils.py:18` |

> **Positive:** `.env`, `venv/`, and `db.sqlite3` are correctly listed in `.gitignore` and are **not** tracked by git — no committed secrets were found.

## Findings

### S1 — No authentication or authorization on the endpoint (Critical)
`AgentQueryAPIView(APIView)` declares no `authentication_classes` or `permission_classes`, and `settings.py` has no `REST_FRAMEWORK` configuration, so DRF defaults apply with no enforced auth. Identity comes only from a body field:

```python
# ai/api/serializers.py
user_id = serializers.IntegerField(required=False, allow_null=True)
```

Any caller can submit any `user_id`. Combined with S5, this means any unauthenticated client can act as any user against their documents. **Impact:** full horizontal privilege escalation / data exposure.
**Recommend:** require authentication (token/JWT/session), derive `user_id` from the authenticated principal, never from the request body.

### S2 — `DEBUG=True` by default (High)
```python
DEBUG = config('DEBUG', default=True, cast=bool)   # settings.py:27
```
If deployed without an explicit `DEBUG=False`, Django serves detailed tracebacks (stack frames, settings, local variables, SQL) on errors. **Recommend:** default to `False`; require explicit opt-in for debug.

### S3 — Hardcoded insecure `SECRET_KEY` fallback (High)
```python
SECRET_KEY = config('SECRET_KEY', default='django-insecure-...')   # settings.py:24
```
A predictable fallback compromises session/cookie/CSRF signing if the env var is unset. **Recommend:** no default — fail fast if `SECRET_KEY` is absent.

### S4 — Hardcoded database credentials (High)
```python
DATABASES = { 'default': { ... 'USER': 'postgres', 'PASSWORD': 'postgres', 'HOST': 'localhost', 'PORT': '5433' } }  # settings.py:88
```
Credentials live in source rather than environment. **Recommend:** load all DB settings from env (`config(...)` / `dj-database-url`).

### S5 — Document authz keyed on client-supplied identity (High)
Every document tool authorizes via Permit using the `user_id` that originated in the request body:
```python
user_id = configurable.get('user_id')
has_perms = async_to_sync(permit.check)(f"{user_id}", "read", "document")   # ai/tools/documents.py
qs = Document.objects.filter(active=True, owner_id=user_id)
```
The Permit check is real, but it evaluates an *unauthenticated, attacker-controlled* subject (see S1). Authorization is only as trustworthy as the identity it checks. **Recommend:** bind `user_id` to an authenticated principal before any `permit.check`.

### S6 — Missing transport/security hardening (Medium)
`settings.py` sets none of: `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_PROXY_SSL_HEADER`, `SECURE_CONTENT_TYPE_NOSNIFF`. **Recommend:** add a production security block and run `python manage.py check --deploy`.

### S7 — `ALLOWED_HOSTS = []` (Medium)
Empty list means Django rejects all hosts when `DEBUG=False` (operational breakage) and signals the deployment story is unfinished. **Recommend:** drive from env.

### S8 — Sensitive data in logs (Medium)
`log_event` forwards arbitrary kwargs to the logger, and callers pass full payloads/messages:
```python
# ai/tasks.py
log_event(event="task_started", layer="celery", request_id=..., payload=request_data)  # whole request dict
# ai/supervisor/main.py
log_event(event="supervisor_started", ..., message=request.message, user_id=request.user_id)
```
User content (and potentially `repo`/`title`/`body`) lands in logs. Note also `log_event` passes a **dict** to `logger.info`, and no logging handlers/formatters are configured — logging behavior is undefined/inconsistent. **Recommend:** redact/limit logged fields; configure a real `LOGGING` dict with JSON formatting and PII controls.

### S9 — Prompt injection & unconstrained tool surface (Medium)
The endpoint feeds untrusted free text directly to an LLM that can invoke tools performing real side effects: deleting documents (`delete_document`), creating GitHub issues (`create_github_issue`). A crafted message could coax the model into destructive or unintended tool calls. There is no human-in-the-loop confirmation for destructive actions and no allowlist of repos for GitHub. **Recommend:** constrain tools (e.g., repo allowlist), add confirmation for destructive ops, and rely on per-user authz (S5) as the backstop.

### S10 — Loosely pinned dependencies (Low/Medium)
`requirements.txt` pins only ranges/none: `Django>=5.0,<6.0`, `celery>=5.3.0`, `redis>=5.0.0`, and `langchain-openai`, `langgraph`, `langgraph-supervisor`, `permit`, `djangorestframework`, `psycopg2-binary` are unpinned. Builds are non-reproducible and exposed to upstream regressions/compromise. **Recommend:** pin exact versions + a lockfile.

### S11 — GitHub token handling (Low/Medium)
`token = os.getenv("GITHUB_TOKEN")` is read at tool-call time and sent as a Bearer token. Scope of the PAT is assumed broad (issue creation across any `owner/repo` the token can reach). **Recommend:** least-privilege token, scoped to specific repos; consider a GitHub App.

### S12 — No throttling / rate limiting (Medium)
No DRF throttle classes and no gateway-level limiting. Because each call triggers paid LLM inference (OpenAI) and external API usage, this is both an availability and **cost-amplification** risk. **Recommend:** add per-IP/per-user throttling and budget guards.

### S13 — SSRF / path injection via LLM-controlled `repo` (High)
The GitHub client builds the request URL by string-interpolating a model-extracted value:
```python
# ai/tools/clients/github_client.py
url = f"{self.BASE_URL}/repos/{repo}/issues"   # line 28; repo comes from untrusted NL via the LLM
```
`repo` originates from the user's free-text message (extracted by the agent), is never validated, and is interpolated directly into the request path. A crafted value (e.g., path traversal segments or extra path components) can manipulate the target path within `api.github.com`, and combined with the unauthenticated endpoint (S1) lets an attacker drive issue creation against arbitrary reachable repos. **Recommend:** strictly validate `repo` against `^[\w.-]+/[\w.-]+$`, enforce a repo allowlist, and URL-encode path segments.

### S14 — Internal exception text disclosed to clients (Medium)
The generic exception mapper returns the raw exception string to the caller:
```python
# ai/core/error_utils.py:16-19
return ErrorContract(code=INTERNAL_ERROR, message="...", details={"reason": str(exc)})
```
`details.reason` is serialized into the `400` response body via the view, leaking internal error text (stack-adjacent details, library messages, possibly identifiers) to unauthenticated clients. **Recommend:** log the detail server-side; return a generic, non-revealing message to the client (especially with `DEBUG=False`).

## Recommended priority order
1. S1 + S5 (authn/authz) — the dominant risk.
2. S2, S3, S4 (deployment secrets/flags).
3. S12, S9, S13 (abuse, cost, destructive tools, SSRF).
4. S6, S7, S8, S14 (hardening, log hygiene, info disclosure).
5. S10, S11 (supply chain, token scope).
