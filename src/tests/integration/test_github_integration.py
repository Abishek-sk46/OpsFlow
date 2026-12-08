from unittest.mock import MagicMock, patch

import pytest

from ai.core.contracts import RequestContract
from ai.models import Request, Response
from ai.supervisor.main import run_supervisor
from ai.tools.github_tool import create_github_issue
from ai.tools.providers.github_provider import GitHubProvider


@pytest.mark.django_db(transaction=True)
def test_create_issue_queues_async_task():
    Request.objects.create(
        request_id="req-gh-1",
        user_id="1",
        input_text="create github issue repo=test/repo title=TestIssue body=Hello",
        status="pending",
    )
    request = RequestContract(
        message="create github issue repo=test/repo title=TestIssue body=Hello",
        user_id=1,
    )

    with patch("ai.supervisor.main.execute_github_issue_task.delay") as mock_delay:
        result = run_supervisor(request, request_id="req-gh-1")

    assert result.status == "accepted"
    assert result.selected_agent == "github_agent"
    assert result.result["status"] == "queued"
    mock_delay.assert_called_once()
    assert Request.objects.get(request_id="req-gh-1").status == "queued"
    assert Response.objects.get(request__request_id="req-gh-1").status == "queued"


def test_github_provider_create_ticket_success(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    mock_http_response = MagicMock()
    mock_http_response.status_code = 201
    mock_http_response.content = b'{"html_url": "https://github.com/test/repo/issues/1", "number": 1, "title": "TestIssue"}'
    mock_http_response.json.return_value = {
        "html_url": "https://github.com/test/repo/issues/1",
        "number": 1,
        "title": "TestIssue",
    }

    mock_client_instance = MagicMock()
    mock_client_instance.post.return_value = mock_http_response

    with patch("ai.tools.clients.github_client.httpx.Client") as mock_httpx_client:
        mock_httpx_client.return_value.__enter__.return_value = mock_client_instance
        result = create_github_issue.invoke(
            {"repo": "test/repo", "title": "TestIssue", "body": "Hello"}
        )

    assert result.status == "success"
    assert result.data["issue_number"] == 1
    assert result.data["issue_url"] == "https://github.com/test/repo/issues/1"


def test_github_provider_create_ticket_auth_failure(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "bad-token")

    with patch.object(
        GitHubProvider,
        "create_ticket",
        return_value={"status_code": 401, "data": {"message": "Bad credentials"}},
    ):
        result = create_github_issue.invoke(
            {"repo": "test/repo", "title": "TestIssue", "body": "Hello"}
        )

    assert result.status == "failure"
    assert result.error.code == "GITHUB_AUTH_ERROR"
