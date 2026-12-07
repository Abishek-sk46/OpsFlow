# Multi-Agent AI System - Project Analysis

This document provides a comprehensive technical analysis of the Multi-Agent AI System project, based strictly on the actual codebase implementation.

---

## 1. Project Overview

The project is a Django-based platform that orchestrates multiple specialized AI agents using LangGraph and LangChain. It acts as an intelligent supervisor that routes natural language user requests to the appropriate domain-specific agent (Documents, Movies, or GitHub operations). The system integrates synchronous and asynchronous workflows (via Celery) to provide real-time interaction alongside long-running task processing.

---

## 2. Problem Solved

It solves the problem of consolidating multiple distinct AI capabilities (document management, movie discovery, and GitHub issue creation) into a single, unified conversational interface. Instead of the user having to select which tool or agent to use, the supervisor intelligently interprets the user's intent, routes the request to the correct specialist, handles the execution (synchronously or asynchronously), and returns a coherent response.

---

## 3. Target Users

The target users are individuals or developers who need a unified assistant capable of querying TMDB for movie information, managing internal documents with fine-grained access control, and executing operations like issue creation on remote GitHub repositories directly from a chat interface.

---

## 4. System Flow

1. **Request Intake**: A user submits a query via a POST request to the `AgentQueryAPIView` endpoint.
2. **Request Logging & Tracing**: A unique `request_id` is generated. A `TraceContext` is initialized to track the request lifecycle, and a `Request` record is created in the PostgreSQL database with a status of "pending".
3. **Supervisor Invocation**: The `run_supervisor` function is called, passing the user's message, `user_id`, and constraints.
4. **Agent Routing**: The LangGraph supervisor evaluates the prompt and selects the appropriate agent (`document_agent`, `movie_agent`, or `github_agent`).
5. **Execution**:
    - **Synchronous Execution (Documents & Movies)**: The selected agent runs in the background, invoking necessary tools (e.g., querying TMDB or the local Document model). Once finished, the result is summarized by the LLM and the database `Request` is updated to "success". A `Response` record is also saved.
    - **Asynchronous Execution (GitHub)**: If the `github_agent` is selected, the supervisor defers execution to a Celery worker (`execute_github_issue_task.delay()`). The API returns a 202 Accepted response immediately, providing the user with a `task_id` while the operation runs in the background.
6. **Response Delivery**: The API returns a structured JSON payload containing the selected agent, the result, and execution metadata (traces).

---

## 5. Architecture

- **Web Framework**: Django with Django REST Framework (DRF) for API endpoints.
- **AI Orchestration**: LangGraph (for multi-agent routing/supervisor logic) and LangChain (for tool binding and LLM interaction).
- **Asynchronous Processing**: Celery backed by Redis (broker and result backend).
- **Database**: PostgreSQL for storing Requests, Responses, Tool Executions, and user Documents.
- **Authorization**: Permit.io is used as a PDP (Policy Decision Point) to enforce fine-grained access control on document operations.
- **Observability**: Custom tracing (`TraceContext`) and structured logging (`log_event`) that captures execution paths at the API, Supervisor, Agent, and Tool layers.

---

## 6. Agent Architecture

### Number of agents
There are **three specialized agents** overseen by **one supervisor**.

### Responsibilities of each agent
1. **Document Agent (`document_agent`)**: Responsible for managing internal documents. It can list, search, retrieve, create, update, and delete documents belonging to the user. It enforces permissions via `permit_client`.
2. **Movie Agent (`movie_agent`)**: Responsible for movie discovery. It interfaces with the TMDB API to search for movies and fetch detailed movie information.
3. **GitHub Agent (`github_agent`)**: Responsible for GitHub operations. It is currently capable of creating GitHub issues on repositories given the repository name, title, and body.

### Supervisor role
The supervisor uses a specialized prompt and the `create_supervisor` utility from LangGraph. Its role is to:
- Act as the router, analyzing user intent.
- Route document-related queries to `document_agent`.
- Route movie-related queries to `movie_agent`.
- Route GitHub queries to `github_agent`.
- Summarize the final output returned by the agents into a clean, human-readable format.

### Agent communication flow
The user interacts solely with the Supervisor. The Supervisor analyzes the `messages` array and selects the next node (an agent) to run. The chosen agent executes its internal React-style loop (Reasoning and Acting via Tools) and returns its output back to the Supervisor. The Supervisor then finalizes the response. For GitHub tasks, the communication is handed off to Celery, and the agent runs isolated in a worker process.

---

## 7. LangGraph Workflow

1. The supervisor is compiled as a state graph using `create_supervisor`.
2. The graph nodes consist of the three agents.
3. Upon receiving a message, the supervisor LLM (using `gpt-4o-mini`) generates a decision on which node to route to.
4. The graph execution transitions to the selected agent node.
5. The agent node (created via `create_react_agent`) runs, interacting with bound tools.
6. The state (messages array) is updated with tool outputs and final agent responses.
7. The flow returns to the supervisor to provide the final answer, unless it's an asynchronous task where the graph execution happens entirely inside a Celery worker.

---

## 8. Tool Usage

Tools are bound to specific agents using LangChain's `@tool` decorator. 

**Document Tools (`documents.py`)**:
- `search_query_documents`, `list_documents`, `get_document`, `create_document`, `update_document`, `delete_document`.
- *Note:* Every document tool explicitly checks permissions using `permit.check` before executing.

**Movie Tools (`movie_discovery.py`)**:
- `search_movies` (queries TMDB search).
- `movies_detail` (fetches TMDB movie details).

**GitHub Tools (`github_tool.py`)**:
- `create_github_issue` (utilizes a custom `GitHubClient` to make POST requests to the GitHub API, handling rate limits and HTTP errors).

Every tool explicitly implements `log_event` and `TraceContext` steps for precise observability, returning standardized `ToolResultContract` objects.

---

## 9. Database Design

The database relies on PostgreSQL and uses standard Django ORM models:

- **Request**: Tracks incoming queries (`request_id`, `user_id`, `input_text`, `status`, `created_at`).
- **Response**: A one-to-one mapping to a Request, storing structured output (`output_data`), status, and `error_code`/`error_message` if a failure occurred.
- **ToolExecution**: Tracks granular tool usage, logging `tool_name`, `input_data`, `output_data`, `error_code`, and execution timestamps (`started_at`, `finished_at`), linked via a foreign key to the Request.
- **Document**: Stores user-generated content (`owner` [User FK], `title`, `content`, `active`, `created_at`).

---

## 10. Features

- **Intelligent Routing**: Dynamic selection of specialized agents based on natural language intent.
- **Asynchronous Task Handoff**: Heavy or external tasks (like GitHub operations) are automatically offloaded to Celery, ensuring the API remains responsive.
- **Fine-Grained Authorization**: Integration with Permit.io ensures users can only access or modify documents they are permitted to.
- **Extensive Observability**: Database logging of requests/responses, plus a comprehensive event tracing system (`TraceContext`) that captures metadata across all layers (API, Supervisor, Agent, Tool).
- **Structured Error Handling**: Exception mapping into a standardized `ErrorContract`, ensuring the API always returns predictable JSON even during failures.

---

## 11. Challenges

*Based on architectural decisions in the codebase:*
1. **Handling External API Latency**: Communicating with GitHub could delay the API response. This was solved by introducing Celery and Redis to decouple the GitHub agent execution from the HTTP request-response cycle.
2. **Access Control in AI**: LLMs can easily hallucinate data or request resources outside of a user's scope. This was mitigated by strictly enforcing access policies using Permit.io inside the actual Python Tool definitions, overriding the LLM's autonomy.
3. **Debugging Multi-Agent State**: When an agent fails, tracing the root cause is difficult. This was solved by implementing explicit `ToolExecution` database tracking and a robust custom logger/tracer passing `request_id` through the entire execution stack.

---

## 12. Learnings

- **Hybrid Orchestration**: LangGraph can be effectively integrated within a traditional web framework (Django) and combined with task queues (Celery) to create both sync and async AI workflows.
- **Tool-Level Security**: Security and authorization (Permit.io) must be enforced at the Tool execution level, not the Agent prompt level, as prompts can be bypassed.
- **Structured Contracts**: Utilizing data contracts (`RequestContract`, `AgentResultContract`, `ToolResultContract`, `ErrorContract`) ensures that dynamic LLM outputs are safely marshaled into rigid backend data structures.

---

## 13. Future Improvements

- **Database-Backed Checkpointing**: Currently, checkpointers are passed down but not explicitly tied to a durable database table in the main flow. Implementing a persistent Postgres checkpointer for LangGraph would enable long-running, multi-turn conversations.
- **Polling/WebSocket for Async Tasks**: Since GitHub tasks run asynchronously, a WebSocket connection or polling endpoint needs to be exposed so the frontend can receive the final result of the Celery task.
- **Expanding GitHub Capabilities**: Adding tools for `read_repository`, `create_pull_request`, or `review_code`.
- **User Authentication**: Replacing basic user string identifiers with a proper authentication middleware (e.g., JWT).

---

## 14. Resume Insights

### Top Resume-Worthy Contributions
1. Architected a multi-agent orchestration system using LangGraph and Django, capable of dynamically routing user requests to specialized domain agents (Documents, Movies, GitHub).
2. Engineered a hybrid execution model leveraging Celery and Redis to seamlessly decouple long-running LLM tasks from synchronous API endpoints, improving system responsiveness.
3. Implemented secure AI tool execution by integrating Permit.io (Policy Decision Point) to enforce fine-grained access control directly at the tool invocation layer.
4. Designed a comprehensive telemetry and observability pipeline that tracks LLM request lifecycles, tool inputs/outputs, and error contracts in a structured PostgreSQL database.

---

## 15. Interview Preparation

### Possible Interview Questions
1. **"Why did you choose LangGraph for this project instead of just using standard LangChain agents?"**
   *Answer focus: LangGraph allows for stateful, cyclic graphs and explicit routing logic (Supervisor pattern), which is much more reliable and controllable than a single zero-shot agent trying to figure out which of 10+ tools to use.*
2. **"How do you handle the situation where the GitHub API takes 30 seconds to respond, causing the user's HTTP request to timeout?"**
   *Answer focus: Explain the Celery architecture. When the supervisor detects a GitHub intent, it dispatches the LangGraph execution to a Celery worker and immediately returns a 202 Accepted with a task ID.*
3. **"How do you ensure the AI doesn't access or delete another user's documents?"**
   *Answer focus: Do not trust the LLM. Explain how Permit.io checks are explicitly written inside the `documents.py` tool definitions. Even if the LLM tries to pass another user's document ID, the async Permit check will throw an exception.*
4. **"How do you debug an issue when the LLM hallucinates an incorrect tool input?"**
   *Answer focus: Highlight the custom observability layer. Explain how the `TraceContext` and the `ToolExecution` PostgreSQL model capture the exact `input_data` and error code for every tool invocation.*
