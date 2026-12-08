import os
from typing import Optional

import httpx
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from ai.core.contracts import ErrorContract, ToolResultContract
from ai.core.logger import log_event
from ai.tools.clients.github_client import TransientGitHubError
from ai.tools.providers.github_provider import GitHubProvider


@tool
def create_github_issue(
    repo: str,
    title: str,
    body: str,
    config: Optional[RunnableConfig] = None,
):
    """
    Create a GitHub issue.

    arguments:
    repo: repository in format "owner/repo"
    title: issue title
    body: issue description
    """
    cfg = config or {}
    configurable = cfg.get("configurable") or cfg.get("metadata") or {}
    user_id = configurable.get("user_id")
    request_id = configurable.get("request_id")
    trace = configurable.get("trace")

    try:
        log_event(
            event="tool_started",
            layer="tool",
            request_id=request_id or "unknown",
            tool_name="create_github_issue",
            user_id=user_id,
            repo=repo,
            title=title,
        )

        if trace:
            trace.add_step(
                layer="tool",
                event="tool_started",
                tool_name="create_github_issue",
                user_id=user_id,
                repo=repo,
                title=title,
            )

        token = os.getenv("GITHUB_TOKEN")
        if not token:
            return ToolResultContract(
                status="failure",
                data=None,
                error=ErrorContract(
                    code="CONFIG_ERROR",
                    message="Missing GITHUB_TOKEN",
                    details={},
                ),
                meta={},
            )

        provider = GitHubProvider(token=token)
        response = provider.create_ticket(target=repo, title=title, body=body)

        status_code = response.get("status_code")
        data = response.get("data", {})

        if status_code == 201:
            result = ToolResultContract(
                status="success",
                data={
                    "issue_url": data.get("html_url"),
                    "issue_number": data.get("number"),
                    "title": data.get("title"),
                },
                error=None,
                meta={"repo": repo},
            )

            log_event(
                event="tool_succeeded",
                layer="tool",
                request_id=request_id or "unknown",
                tool_name="create_github_issue",
                repo=repo,
                issue_number=data.get("number"),
            )

            if trace:
                trace.add_step(
                    layer="tool",
                    event="tool_succeeded",
                    tool_name="create_github_issue",
                    repo=repo,
                    issue_number=data.get("number"),
                )

            return result

        if status_code == 401:
            error_code = "GITHUB_AUTH_ERROR"
            message = "Invalid or missing GitHub token"
        elif status_code == 403:
            error_code = "GITHUB_PERMISSION_DENIED"
            message = "Permission denied to access repository"
        elif status_code == 404:
            error_code = "GITHUB_NOT_FOUND"
            message = "Repository not found"
        elif status_code == 422:
            error_code = "GITHUB_VALIDATION_ERROR"
            message = "Invalid issue data"
        else:
            error_code = "GITHUB_UNKNOWN_ERROR"
            message = "Unexpected GitHub API error"

        log_event(
            event="tool_failed",
            layer="tool",
            request_id=request_id or "unknown",
            tool_name="create_github_issue",
            error_code=error_code,
            repo=repo,
            response=data,
        )

        if trace:
            trace.add_step(
                layer="tool",
                event="tool_failed",
                tool_name="create_github_issue",
                error_code=error_code,
                repo=repo,
            )

        return ToolResultContract(
            status="failure",
            data=None,
            error=ErrorContract(
                code=error_code,
                message=message,
                details=data,
            ),
            meta={"repo": repo},
        )

    except (httpx.TimeoutException, httpx.RequestError, TransientGitHubError) as exc:
        log_event(
            event="tool_transient_failure",
            layer="tool",
            request_id=request_id or "unknown",
            tool_name="create_github_issue",
            error_message=str(exc),
        )
        raise

    except Exception as exc:
        log_event(
            event="tool_failed",
            layer="tool",
            request_id=request_id or "unknown",
            tool_name="create_github_issue",
            error_code="TOOL_FAILURE",
            error_message=str(exc),
        )

        if trace:
            trace.add_step(
                layer="tool",
                event="tool_failed",
                tool_name="create_github_issue",
                error_code="TOOL_FAILURE",
                error_message=str(exc),
            )

        return ToolResultContract(
            status="failure",
            data=None,
            error=ErrorContract(
                code="TOOL_FAILURE",
                message="GitHub issue creation failed",
                details={"reason": str(exc), "repo": repo},
            ),
            meta={},
        )


github_tools = [
    create_github_issue,
]
