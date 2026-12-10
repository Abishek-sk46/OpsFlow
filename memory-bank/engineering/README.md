# Engineering Learning Handbook — NeuroCore AI Orchestration Backend

> A project-specific, evidence-based handbook for learning Software Engineering by studying this codebase.
> Every claim here is traceable to a file in this repository. Where the code contradicts the older `docs/`
> folder, this handbook trusts the **code**, not the prose.

---

## 1. What this handbook is

This is **not** generic textbook documentation. It is a reverse-engineering of the actual implementation of
this project — a Django + LangGraph multi-agent AI backend — through the lens of the major phases of Software
Engineering.

Its goal is that a learner can treat **the project itself as the textbook**: read a phase document, then open
the exact files it cites, and see the concept living in real code.

Every document answers the same nine questions for each concept it covers:

1. What is implemented?
2. Where is it implemented? (file paths, classes, functions)
3. How is it implemented?
4. Why was it implemented this way?
5. What engineering problem does it solve?
6. What are the trade-offs?
7. What could be improved?
8. Should it actually be improved (given this project's scale)?
9. How should someone learn this concept from this project?

---

## 2. The project in one paragraph

**NeuroCore** (Django project name: `neurocore`) is an API-driven, multi-agent AI orchestration backend. A
single HTTP endpoint (`POST /api/agent/query`) accepts a natural-language message. A **LangGraph supervisor**
routes that message to one of three specialised **ReAct agents** — `document_agent` (CRUD over a user's
documents), `movie_agent` (movie discovery via TMDB), and `github_agent` (creates GitHub issues). Agents call
**tools**, tools call **external services** (OpenAI, TMDB, GitHub) or the **database**. Every layer speaks
through typed **contracts** (dataclasses), emits **structured logs and traces**, and maps failures to a
**structured error model**. Requests, responses, and tool executions are **persisted to PostgreSQL**. The
GitHub path runs **asynchronously via Celery + Redis**. Authorization for document operations is enforced
through **Permit.io**.

```mermaid
flowchart LR
    Client([Client]) -->|POST /api/agent/query| API[DRF APIView]
    API -->|RequestContract| SUP[LangGraph Supervisor]
    SUP -->|route| DA[document_agent]
    SUP -->|route| MA[movie_agent]
    SUP -->|route| GA[github_agent]
    DA --> DT[document tools] --> DB[(PostgreSQL)]
    MA --> MT[movie tools] --> TMDB[(TMDB API)]
    GA --> GT[github tools] --> GH[(GitHub API)]
    SUP -.github path.-> CEL[Celery + Redis]
    CEL --> GA
    DT -.authz.-> PERMIT[(Permit.io)]
    DA & MA & GA --> LLM[(OpenAI gpt-4o-mini)]
    API --> DB
```

---

## 3. Folder structure

```text
docs/engineering/
├── README.md                              ← you are here
├── 00-engineering-mindset.md              Requirements, quality attributes, technical debt
├── 01-software-engineering-foundations.md OOP, SOLID, coupling/cohesion, composition
├── 02-backend-engineering.md              Request lifecycle, layering, services, config
├── 03-api-design.md                       REST, contracts, validation, error responses
├── 04-database-design.md                  Schema, relationships, migrations, transactions
├── 05-low-level-design.md                 Object design, design patterns, responsibilities
├── 06-system-design.md                    Orchestration, background jobs, external services
├── 07-production-engineering.md           Logging, tracing, config, deployment readiness
├── 08-security.md                         AuthN/AuthZ, secrets, input validation
├── 09-performance-engineering.md          Async I/O, connection pooling, query efficiency
├── 10-architecture.md                     Module boundaries, dependency flow
└── 11-engineering-case-studies.md         The most instructive real decisions & bugs
```

---

## 4. Reading order

There are two useful paths.

**Path A — Learn the system top-down (recommended for new engineers):**
`README → 00 → 10 (architecture) → 02 (backend) → 03 (API) → 06 (system) → 04 (database) → the rest.`
You build a mental model of the whole, then zoom in.

**Path B — Learn Software Engineering concept-by-concept (recommended for students):**
Read in numeric order `00 → 11`. Each phase builds vocabulary the next one uses.

Regardless of path, **finish with `11-engineering-case-studies.md`** — it revisits the sharpest decisions
(the double-execution GitHub path, the contract boundary, the sync-over-async bridge) once you have the
context to appreciate them.

---

## 5. How documents relate

```mermaid
flowchart TD
    M[00 Mindset] --> F[01 Foundations]
    F --> B[02 Backend]
    B --> A[03 API]
    B --> DB[04 Database]
    F --> LLD[05 Low-Level Design]
    B --> SYS[06 System Design]
    SYS --> PROD[07 Production]
    SYS --> SEC[08 Security]
    SYS --> PERF[09 Performance]
    B & SYS & LLD --> ARCH[10 Architecture]
    ARCH --> CASE[11 Case Studies]
    A & DB & SEC & PERF --> CASE
```

- **02 (Backend)** is the spine — the request lifecycle it describes is referenced by API, System, and Security.
- **05 (Low-Level Design)** and **10 (Architecture)** are the "zoom out" pair: one is about objects, the other about modules.
- **11 (Case Studies)** depends on all of them.

---

## 6. How to use this while learning

1. Read a phase's **Phase Overview** and **Concepts Implemented** table first — it tells you what to look for.
2. Open the cited files **side by side** with the doc. Do not take the doc's word for it — the prompt that
   generated this handbook demanded verification against code, and so should you.
3. Read the **Engineering Reasoning** and **Engineering Evaluation** sections to understand *why*, not just *what*.
4. Use the **Learning Guide** section's file-reading order as a lab exercise.
5. Rehearse the **Interview Perspective** section out loud.

---

## 7. A note on honesty

This project is a **learning-stage / portfolio-stage backend**, not a hardened production system — and that is
exactly why it is valuable to study. It shows *real* engineering trade-offs, and it also contains *real* bugs
and rough edges. This handbook names them plainly (e.g. the GitHub agent can execute twice; the API has no
authentication; secrets are hardcoded in `settings.py`). Naming a weakness is not criticism — it is the core
skill this handbook is trying to teach. Where the current implementation is *appropriate for the project's
scale*, the handbook says so and recommends **against** over-engineering.
