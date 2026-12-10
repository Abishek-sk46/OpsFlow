# 08 — Security

## 1. Phase Overview

This phase evaluates the system's security posture: authentication, authorization, secrets management, input
validation, and exposure. The project has a **genuinely interesting authorization story** (fine-grained,
externalised policy via **Permit.io** on document operations) sitting on top of a **missing authentication
story** (the API has no auth, and identity is client-supplied). Understanding *why that combination is
dangerous* is the central security lesson here.

---

## 2. Concepts Implemented

| Concept | Status | Evidence |
|---|---|---|
| Externalised authorization (PDP) | ✅ | Permit.io `permit.check(user, action, resource)` in every document tool |
| Fine-grained per-action permissions | ✅ | `read`/`create`/`update`/`delete` checks (`tools/documents.py`) |
| Ownership scoping (data isolation) | ✅ | `owner_id=user_id` filter on every document query |
| Input validation | ✅ | `AgentQuerySerializer`; tool-level `limit` caps |
| Secrets via environment | ⚠️ | decouple/`.env`, but insecure defaults hardcoded |
| Secret bearer tokens for externals | ✅ | `GITHUB_TOKEN`, `TMDB_API_KEY`, `OPENAI_API_KEY` from env |
| CSRF/session middleware | ✅ | Django defaults (but irrelevant to the token-less API) |
| **Authentication (API)** | ❌ | No DRF `authentication_classes`; endpoint is open |
| **Trusted identity** | ❌ | `user_id` comes from the request body, unauthenticated |
| Transport security (HTTPS enforcement) | ❌ | No `SECURE_*` settings; `DEBUG=True` |
| Rate limiting / abuse protection | ❌ | None |
| Prompt-injection defenses | ❌ | None (LLM tool-calling is unguarded) |
| Secrets hygiene | ❌ | Real `.env` committed-adjacent; insecure default `SECRET_KEY`, DB creds in code |

---

## 3. Evidence

**Authorization (the strong part).** Every document tool calls Permit before touching data
(`src/ai/tools/documents.py`):
```python
has_perms = async_to_sync(permit.check)(f"{user_id}", "read", "document")
if not has_perms:
    raise Exception("You do not have permission to ... the documents")
```
`read`/`create`/`update`/`delete` each check the matching action. The client is built in
`src/mypermit/client.py` from `PERMIT_API_KEY` + `PERMIT_PDP_ENDPOINT`.

**Ownership scoping.** Every query is constrained to the caller:
`Document.objects.filter(active=True, owner_id=user_id)` — a user can only ever see their own documents
(`documents.py:70-73`, `103`, `167`, `194`).

**Input validation.** `AgentQuerySerializer` requires `message`, types `user_id`; tools clamp `limit` to 25
(`documents.py:20`, `58`; `movie_discovery.py:80`).

**Secrets.** External tokens are read from env: `os.getenv("GITHUB_TOKEN")` (`github_tool.py:65`),
`settings.TMDB_API_KEY`, `settings.OPENAI_API_KEY`.

**The weak part — identity.** The API has **no authentication class**. `user_id` is taken straight from the
request body (`serializers.py`) and passed as the identity to Permit (`views.py` → `RequestContract.user_id` →
`config.configurable.user_id` → `permit.check(user_id, ...)`).

---

## 4. Implementation Walkthrough — the authorization flow (and its flaw)

```mermaid
sequenceDiagram
    participant C as Client (unauthenticated)
    participant API
    participant TOOL as document tool
    participant PDP as Permit.io
    participant DB
    C->>API: POST {message, user_id: 7}
    Note over API: no auth — user_id trusted as-is
    API->>TOOL: config.configurable.user_id = 7
    TOOL->>PDP: check("7", "read", "document")
    PDP-->>TOOL: allow / deny
    alt allow
        TOOL->>DB: filter(owner_id=7, active=True)
        DB-->>TOOL: user 7's documents
    else deny
        TOOL-->>API: raise "no permission"
    end
```

**The vulnerability:** authorization is only as trustworthy as the identity it authorizes. Because `user_id` is
**client-supplied and unauthenticated**, any caller can set `user_id` to *any* value. If Permit grants that id
access, the caller reads/writes another user's documents. The sophisticated PDP check is undermined by the
missing authentication layer beneath it. **AuthZ without AuthN is a locked door with the key taped to it.**

---

## 5. Engineering Reasoning

- **Why Permit.io instead of Django permissions?** Externalising policy (a Policy Decision Point) decouples
  *what is allowed* from *the code*. Policies can change without redeploying; permissions become fine-grained
  and centrally auditable. For a system meant to demonstrate real authorization architecture, this is a
  deliberate, advanced choice.
- **Why ownership scoping on every query?** Defense in depth — even if a permission check were misconfigured,
  the `owner_id=user_id` filter still isolates data at the query level. Two layers guarding the same asset.
- **Why is auth missing?** Almost certainly **phase ordering**: the roadmap built capability first (agents,
  persistence, errors, async) and authentication was deferred. The `PERMIT` integration was the "security phase"
  focus; edge authentication simply hasn't been reached. That's a reasonable *learning* sequence but a
  dangerous *deployment* state.

---

## 6. Engineering Evaluation

**Strengths**
- **Externalised, per-action authorization** is a genuinely advanced pattern rarely seen in small projects —
  the best security feature here.
- **Consistent ownership scoping** provides defense in depth for document data.
- **Secrets are read from env** (the mechanism is right), and external tokens are never hardcoded in the tool
  code.
- **Structured input validation** at the API edge.

**Weaknesses / risks (in priority order)**
1. **No API authentication + client-supplied `user_id` = broken access control.** This is a critical,
   textbook **IDOR / broken-object-level-authorization** exposure. It nullifies the Permit investment.
2. **Insecure secrets in source.** `settings.py` ships a real-looking default `SECRET_KEY` (line 24) and
   hardcoded DB creds `postgres/postgres` (lines 88-97). A `.env` sits at repo root. Anyone with the repo can
   sign sessions or reach a default DB.
3. **`DEBUG=True` default + `ALLOWED_HOSTS=[]`.** `DEBUG` leaks stack traces and settings on error; it must be
   `False` in production.
4. **No transport security settings** (`SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, HSTS) — irrelevant while
   local, essential when deployed.
5. **Prompt injection is unmitigated.** The document tools execute create/update/delete based on LLM-extracted
   arguments. A crafted `message` could induce the agent to delete or modify documents. The only guardrail is
   the ownership scope + Permit — which, again, trusts a spoofable `user_id`.
6. **Permit client import-time crash / fail-open risk.** `mypermit/client.py` builds the client at import
   (raising if `PERMIT_API_KEY` is unset). And `permit.check` failures are handled by the tool's generic
   `except` → turned into a user-facing "permission" error; a misconfiguration could change behaviour in
   non-obvious ways.
7. **`error.details` / `meta.steps` echo internal data** (reasons, repo names, user ids) back to callers.

**Verdict:** The authorization design is impressive; the surrounding posture is unsafe to deploy. The gap
between them is the lesson.

---

## 7. Missing Concepts

- Authentication (API keys, JWT, or DRF token/session auth).
- Deriving `user_id` from an authenticated principal rather than the request body.
- Secrets hygiene (no defaults in code; `.env` git-ignored; rotation).
- Transport security settings and `DEBUG=False` for prod.
- Rate limiting / abuse controls.
- Prompt-injection mitigation (tool allow-lists, confirmation for destructive actions, argument validation).

---

## 8. Recommendation Analysis

| Missing concept | Implement? | Reasoning |
|---|---|---|
| API authentication + identity from principal | **Yes (Critical)** | Without it, the entire authorization layer is bypassable. This is the single most important change in the whole project. Even a simple DRF `TokenAuthentication` closes it. |
| Remove secrets from source | **Yes (Critical)** | Insecure default `SECRET_KEY` and hardcoded DB creds must go to env with no code defaults; ensure `.env` is git-ignored and rotate anything exposed. |
| `DEBUG=False` + `ALLOWED_HOSTS` + `SECURE_*` | **Yes (High, before deploy)** | Standard Django prod checklist. |
| Confirmation/guardrails for destructive tools | **Yes (Medium)** | `delete_document`/`update_document` act on LLM output; a confirmation or dry-run step mitigates prompt injection. |
| Rate limiting | **Yes (Medium, when deployed)** | Each request costs LLM tokens; throttling prevents cost-based abuse. |
| JWT/OAuth | **Depends** | If integrating with an identity provider, yes; if internal service-to-service, an API key may suffice. Don't add OAuth just because it's popular. |

---

## 9. Improvement Suggestions

| # | Current | Suggested | Reason | Trade-off | Priority |
|---|---|---|---|---|---|
| 1 | No auth; `user_id` from body | Add DRF auth; set `user_id = request.user.id` | Closes IDOR/broken access control | Client must authenticate | **Critical** |
| 2 | `SECRET_KEY`/DB creds in code | Env-only, no defaults; rotate; git-ignore `.env` | Prevents credential exposure | Must provision env everywhere | **Critical** |
| 3 | `DEBUG=True`, `ALLOWED_HOSTS=[]` | `DEBUG=False` default; explicit hosts; `SECURE_*` | Safe prod posture | Requires per-env config | High |
| 4 | Destructive tools act on LLM args unguarded | Require explicit confirmation / validate ids / dry-run | Mitigates prompt-injection data loss | Extra round-trip | Medium |
| 5 | Permit client built at import; broad `except` | Lazy client; distinguish "deny" from "check failed" (fail closed) | Robust, predictable authz | Slightly more code | Medium |

---

## 10. Learning Guide

1. **`src/ai/tools/documents.py`** — read the `permit.check(...)` guard repeated across all five operations.
   This is externalised authorization done consistently. Note the per-action verbs.
2. **`src/mypermit/client.py`** — how the PDP client is constructed; note the import-time instantiation and the
   `raise` if the key is missing.
3. **`src/ai/api/serializers.py`** + **`views.py`** — trace where `user_id` *comes from* (the body) and realise
   it is never authenticated. This is the "aha" moment: follow the identity, find the hole.
4. **`src/neurocore/settings.py`** — audit it as an attacker: default `SECRET_KEY`, DB creds, `DEBUG`,
   `ALLOWED_HOSTS`. Write down each risk.
5. Connect the two halves: strong AuthZ (step 1) + spoofable identity (step 3) = broken access control. That
   synthesis is the security skill this project teaches best.

---

## 11. Interview Perspective

**Q: "Walk me through your authorization model."**
> "Document operations go through Permit.io, a Policy Decision Point. Each tool calls
> `permit.check(user_id, action, 'document')` for the specific action — read/create/update/delete — and every
> query is also ownership-scoped with `owner_id=user_id` as defense in depth. Policy lives outside the code, so
> it can change without a redeploy."

**Q: "What's the biggest security risk in this system?"**
> The senior answer: "Broken object-level authorization. The API has no authentication and `user_id` comes from
> the request body, so a caller can impersonate any user. My sophisticated Permit checks are only as good as the
> identity they authorize — and right now that identity is spoofable. The fix is to authenticate the API and
> derive `user_id` from the authenticated principal, not the payload. Secondarily, I'd pull the default
> `SECRET_KEY` and DB creds out of `settings.py`."

**Q: "How do you handle secrets?"**
> "Via `python-decouple` and `.env` — externalised from code in principle. But I'd flag that `settings.py` still
> has insecure defaults baked in, which I'd remove and rotate before any deploy."

**Talking points:** AuthZ vs AuthN, PDP/externalised policy, defense in depth, IDOR, prompt injection on
destructive tools.

---

## 12. Future Evolution

```text
Current:    Strong externalised AuthZ on documents; NO AuthN; secrets with insecure defaults; DEBUG on.
   ↓
Growth:     Add API authentication and derive identity from the principal; move all secrets to env with no
            defaults; DEBUG=False + SECURE_* + ALLOWED_HOSTS; add throttling and destructive-action guards.
   ↓
Enterprise: SSO/OAuth2/OIDC identity; per-tenant isolation; secret manager (Vault/KMS) with rotation;
            WAF + rate limiting at the edge; prompt-injection defenses (tool sandboxing, human-in-the-loop
            for destructive ops); security audit logging and anomaly detection.
```

**Why/when:** authentication is required *before any non-local deployment* — it is not optional, because it is
what makes the existing authorization meaningful. A secret manager and SSO become necessary when there are real
tenants and compliance requirements.
