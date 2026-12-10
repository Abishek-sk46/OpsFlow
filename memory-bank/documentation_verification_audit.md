# Documentation Verification Audit

**Purpose:** Verify every existing document in `docs/` against the actual repository. Trust only source code, configs, models, migrations, tests, infrastructure files, and dependency definitions. README and all generated markdown were treated as potentially incorrect.

**Scope:** 17 pre-existing documents in `docs/` (this audit file is the 18th and is excluded from its own scope). Branch: `enhance-flow`.

**Method:** Each material claim was checked against a `file:line` in the repo. Re-verifications performed for this audit are listed under "Verification log."

---

## Verification log (checks run for this audit)

| Claim under test | Result | Evidence |
|------------------|--------|----------|
| Single API endpoint | **True** | `ai/api/urls.py:7`, `neurocore/urls.py` (admin + api/), `documents/views.py` empty |
| Models = Request/Response/ToolExecution/Document | **True** | `ai/models.py`, `documents/models.py`; migrations consistent |
| GitHub double-execution (sync invoke + async task) | **True (structural)** | `ai/supervisor/main.py:105` invokes agent graph; `:120` re-dispatches `run_github_agent`; `:115` discards sync result |
| No authentication / no `REST_FRAMEWORK` | **True** | `neurocore/settings.py` (no `REST_FRAMEWORK`); `serializers.py:5` (`user_id` from body) |
| TMDB calls have no timeout | **True** | `tmdb/client.py:25,41` — `requests.get(...)` no `timeout` |
| LLM call has no timeout | **True** | `ai/core/llm.py:6` — `ChatOpenAI(model, temperature, api_key)` only |
| GitHub client 5s timeout | **True** | `ai/tools/clients/github_client.py:11,13` |
| `.env`/`venv`/`db.sqlite3` gitignored & untracked | **True** | `git ls-files` returns none; `.gitignore` covers them |
| No infrastructure/CI files | **True** | repo search: only `pytest.ini`; no Dockerfile/compose/`.github` |
| `python-dotenv` imported but undeclared | **True** | `settings.py:37` imports `dotenv`; absent from `requirements.txt` |
| `jupyter` is a runtime dependency | **True** | `requirements.txt` |
| Tests contradict code (status/contract) | **True** | `tests/integration/test_github_integration.py:29` (expects `success`, code returns `accepted` `main.py:149`); `tests/integration/test_orchestration_flow.py:73` & `tests/api/test_query_endpoint.py:126` (expect 200, code returns 400 `views.py:110`) |
| **Celery app wiring** (NEW check) | **Correct — docs neither claimed nor denied** | `neurocore/__init__.py:1` `from .celery import app as celery_app`; `@shared_task` at `tasks.py:21` registers correctly |

---

## 1. Missing documentation

| # | Missing item | Why it matters | Evidence |
|---|--------------|----------------|----------|
| MD1 | **`neurocore/__init__.py` Celery wiring** is undocumented across all docs | This single import is what makes `celery -A neurocore` and `@shared_task` work; omitting it leaves the async story incomplete | `neurocore/__init__.py:1` |
| MD2 | **`python-dotenv` undeclared dependency** absent from the *factual* docs' dependency sections | Build-integrity risk; only `project_evolution_analysis.md` caught it; `repository_truth.md`/`project_overview.md` listed deps without flagging the gap | `settings.py:37` vs `requirements.txt` |
| MD3 | **Notebook async escape hatch** (`DJANGO_ALLOW_ASYNC_UNSAFE="true"`, `nest_asyncio.apply()`) undocumented except indirectly | Signals known async/sync friction relevant to the GitHub-client event-loop findings | `notebook/setup.py:21,33` |
| MD4 | **`run_movie_discovery_agent` orphan** noted only in `project_evolution_analysis.md` | Dead/never-called wrapper; the architecture/features docs imply all agent wrappers are used | `ai/agents/movie_agent.py:22` (no caller) |
| MD5 | **11 Jupyter notebooks** are essentially undocumented | Acceptable as dev artifacts, but the docs never state their status/role | `notebook/*.ipynb` |

> **Net:** The doc *set* is otherwise comprehensive on modules, the endpoint, models, migrations, integrations, jobs, and config. No major feature/module/API/integration is entirely undocumented.

---

## 2. Hallucinations (claims contradicted by repository evidence)

| # | Hallucination | Where | Truth |
|---|---------------|-------|-------|
| H1 | **"Checked-in `venv/`" and "committed `db.sqlite3`"** | `repository_truth.md` (areas-for-inspection) | Both are gitignored and untracked — `git ls-files` returns none. **False.** Later docs corrected this, but the original file still contains it. |
| H2 | **Async GitHub "keeps the slowest external path off the request thread" / latency win** | `architecture.md`, `features.md`, `project_overview.md`, `product_positioning.md`, `interview_guide.md` (2-/5-min) | `supervisor/main.py:105` runs the agent synchronously *before* `:120` dispatches the task. The worker is already blocked; the `202` provides no latency benefit. **False/unsupported.** |

No fabricated files, functions, endpoints, models, or migrations were found in any document.

---

## 3. Unsupported claims

| # | Claim | Where | Assessment |
|---|-------|-------|-----------|
| U1 | Async offload improves throughput/latency | 5 docs (see H2) | Unsupported by source (same root as H2) |
| U2 | Test suite "protects critical surfaces" / implied passing | `interview_guide.md`, and `TESTING.md` (source-tree doc) | Contradicted: multiple tests are red/contradict code (see §4, verification log). `production_readiness.md` partially hedged ("coverage unverified") and is closer to correct. |
| U3 | Competitor capabilities (Bedrock/Assistants/Zapier specifics) stated as fact | `product_positioning.md`, `interview_guide.md` | Inherently **NOT VERIFIABLE from repo**. `project_evolution_analysis.md` correctly hedges these; the earlier product docs assert them without a hedge. Acceptable as positioning, but should be labeled as external/industry knowledge. |
| U4 | Numeric scores (e.g., composite ≈4.6) | `project_scorecard.md` | Subjective by nature; justifications are evidence-linked, but the numbers themselves are judgment, not repo facts. Acceptable if read as assessment. |

---

## 4. Contradictions between documents

| # | Contradiction | Documents involved | Resolution (per source) |
|---|---------------|--------------------|--------------------------|
| C1 | **Async = latency benefit** vs **async = non-functional + double-run** | (benefit) `architecture.md`, `features.md`, `project_overview.md`, `product_positioning.md`, `interview_guide.md` ⟷ (non-functional) `final_review.md`, `project_master_doc.md`, `project_evolution_analysis.md` | Source supports the **non-functional** view (`main.py:105,120`). The benefit claim is wrong and must be corrected/retracted in the older tier. |
| C2 | **`venv`/`db.sqlite3` committed** vs **gitignored & untracked** | `repository_truth.md` ⟷ `security_review.md`, `project_master_doc.md`, `project_evolution_analysis.md` | Source supports **gitignored** (verified). `repository_truth.md` is wrong. |
| C3 | **Test suite protective/passing** vs **stale/red** | `interview_guide.md` / `TESTING.md` ⟷ `final_review.md`, `project_master_doc.md`, `project_evolution_analysis.md` | Source supports **stale/red** (verification log). |
| C4 | **GitHub error codes "produced inside the Celery worker"** vs tool also runs during sync `invoke` | `api_design.md` ⟷ `final_review.md` | Source: the tool runs in **both** paths; `api_design.md`'s phrasing is imprecise. |

**Pattern:** contradictions are *generational* — an older "optimistic" tier (overview/architecture/features/positioning/interview) versus a newer "audited" tier (final_review/master_doc/scorecard/evolution). The newer tier aligns with source; the older tier carries the errors. `project_master_doc.md` explicitly declares itself authoritative, which partially mitigates this — but the older files were not edited to match.

---

## 5. Documentation gaps (topic coverage vs. accuracy)

- **Security:** Strong overall. `security_review.md` covers auth/secrets/logging/abuse accurately; **SSRF via LLM-controlled `repo`** (`github_client.py:28`) and **error info-disclosure** (`error_utils.py:18`) appear only in `final_review.md`/`project_evolution_analysis.md`. Gap in the dedicated security doc.
- **Scalability:** `scalability_review.md` is accurate on rebuild/timeouts/pooling but **missed that the async offload is illusory** (the most important scalability fact) — corrected later in `final_review.md`.
- **Performance:** `performance_review.md` accurate (timeouts, per-request build, caching). Consistent with source.
- **Production-readiness:** `production_readiness.md` accurate and appropriately hedged; only gap is it predates the no-infra/no-CI and undeclared-dep findings (now in `project_evolution_analysis.md`).
- **Product:** `product_positioning.md` accurate about *what exists*; competitor specifics unverifiable (U3).
- **Interview:** `interview_guide.md` largely accurate and honest about gaps, but repeats H2/U2.

---

## 6. Accuracy assessment

| Document | Accuracy | Notes |
|----------|----------|-------|
| `repository_truth.md` | **Medium** | Accurate on structure/models/API; contains H1 (venv/sqlite3) and the dependency gap (MD2) |
| `project_overview.md` | **Medium-High** | Accurate except H2 async framing |
| `architecture.md` | **Medium-High** | Accurate layering; H2 async framing |
| `database_design.md` | **High** | Matches models + migrations; confirm-list valid |
| `api_design.md` | **High** | Endpoint/codes correct; minor imprecision C4 |
| `features.md` | **Medium-High** | Feature list correct; H2 async framing |
| `scalability_review.md` | **Medium-High** | Accurate but missed illusory-async (gap) |
| `performance_review.md` | **High** | Verified accurate |
| `security_review.md` | **Medium-High** | Accurate; missing SSRF + info-disclosure |
| `production_readiness.md` | **High** | Accurate + hedged |
| `tradeoffs.md` | **High** | Evidence-linked, balanced |
| `product_positioning.md` | **Medium** | Accurate on repo; unhedged competitor claims |
| `future_roadmap.md` | **High** | Source-anchored phases |
| `interview_guide.md` | **Medium** | Strong + honest, but repeats H2/U2 |
| `final_review.md` | **High** | Hostile audit; matches source |
| `project_master_doc.md` | **High** | Authoritative; matches source |
| `project_scorecard.md` | **High** | Judgments justified with evidence |
| `project_evolution_analysis.md` | **High** | Most rigorous; new verified findings (no-infra, undeclared dep) |

**Aggregate accuracy: ~85%.** The factual/structural documentation is reliable. The recurring inaccuracy is concentrated in one claim (H2/C1) across five older files, plus one hallucination (H1/C2).

---

## 7. Completeness assessment

- **Coverage breadth: very high (arguably over-documented at 17 files).** Folder structure, modules, features, the API, models, migrations, jobs, integrations, configuration, security, scalability, performance, production-readiness, tradeoffs, product, roadmap, and interview prep are all addressed.
- **Per-document completeness: uneven.** Older single-purpose reviews are individually incomplete (missing SSRF, info-disclosure, illusory-async, no-infra, undeclared-dep), but the **set as a whole** — once the newest tier is included — covers everything verified in this audit.
- **Genuine remaining gaps:** MD1–MD5 (Celery wiring, undeclared dep in factual docs, notebook async flag, orphan wrapper, notebook status).

**Aggregate completeness: ~90% as a set; ~70% for any single older document read in isolation.**

---

## 8. Trustworthiness assessment

- **Conditional.** A reader who starts with the newest tier (`final_review.md`, `project_master_doc.md`, `project_scorecard.md`, `project_evolution_analysis.md`) gets an accurate, evidence-linked picture. A reader who starts with the older tier (`project_overview.md`, `architecture.md`, `features.md`, `product_positioning.md`, `interview_guide.md`) will absorb the false async-latency claim (H2) and possibly the venv/sqlite3 hallucination (H1).
- **Mitigant present:** `project_master_doc.md` declares itself authoritative and lists the corrections; `final_review.md` explicitly names the wrong claims and the files carrying them.
- **Mitigant applied (post-correction):** the older-tier files have now been edited in place — the H2 async claim is corrected, the H1 venv/sqlite3 hallucination is fixed, and each older-tier doc carries a banner pointing to `project_master_doc.md` as authoritative. The cross-document contradictions (C1–C4) no longer persist.

**Trustworthiness (post-correction): High.** Errors removed at source; the set is now internally consistent and aligned with repository evidence regardless of reading order.

---

## Final verdict

# APPROVED

**Status update (corrections applied).** All six required corrections from the prior verdict have been applied to the affected documents; the contradictions C1–C4 are resolved. The documentation set is now consistent with repository evidence.

> **Prior verdict:** APPROVED WITH CORRECTIONS. The two material errors (H2 async-latency claim across five docs; H1 venv/sqlite3 hallucination in `repository_truth.md`) plus the MD2 dependency gap, the SSRF/info-disclosure security gaps, and the illusory-async scalability gap have all been corrected in place. The factual documents on structure, API, models, migrations, integrations, and configuration were already verified correct, and no fabricated code artifacts exist.

### Required corrections — resolution log
| # | Correction | Status | Where applied |
|---|------------|--------|---------------|
| 1 | Retract/fix H2 (async latency claim) | ✅ Done | `architecture.md` §4 + intro; `features.md` §5/§6; `project_overview.md` (Sync+async bullet); `product_positioning.md` (Problem #3); `interview_guide.md` (resume bullet, 1-/2-min, Q19) |
| 2 | Fix H1 (venv/`db.sqlite3` "committed") | ✅ Done | `repository_truth.md` tree entries + inspection items 10 & 14 (now "gitignored & untracked, verified via `git ls-files`") |
| 3 | Add MD2 (`python-dotenv` undeclared) | ✅ Done | `repository_truth.md` (Dependencies + new item 15); `project_overview.md` (config table + dependency note) |
| 4 | Add SSRF + info-disclosure | ✅ Done | `security_review.md` (S13, S14 + priority order) |
| 5 | Add illusory-async point | ✅ Done | `scalability_review.md` (SC3 callout + summary row + SC2 note + scaling posture) |
| 6 | Resolve C1–C4 (older-tier consistency) | ✅ Done | C1 via #1; C2 via #2; C3 (test status) via `interview_guide.md` Q50 + 1-min; C4 (error-code phrasing) via `api_design.md`. Supersede banners added to the five older-tier docs pointing to `project_master_doc.md`. |

### Recommended (non-blocking, not required for APPROVED)
- Document the Celery wiring (MD1 — `neurocore/__init__.py:1`), notebook async flag (MD3), orphan wrapper (MD4), and notebook status (MD5).
- Competitor claims (U3) now labeled as external/industry knowledge in `product_positioning.md`.

**Final status: APPROVED.** The documentation set accurately reflects the codebase; remaining items are non-blocking enhancements.

**Verification confidence:** High for all source-checkable claims (every item in the verification log was confirmed against `file:line`); competitor/market/usage assertions remain inherently unverifiable from the repository and are flagged as such.
