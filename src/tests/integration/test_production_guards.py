from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from rest_framework.test import APIClient

from ai.core.contracts import SupervisorResultContract
from ai.models import Request, Response
from ai.tasks import execute_github_issue_task
from ai.tools.documents import list_documents
from ai.tools.github_tool import create_github_issue


# ---------------------------------------------------------------------------
# 1. Auth & IDOR (#8)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_unauthenticated_requests_return_401():
    anon_client = APIClient()

    post_resp = anon_client.post(
        "/api/agent/query",
        {"message": "list my runbooks"},
        format="json",
    )
    assert post_resp.status_code == 401

    get_resp = anon_client.get("/api/agent/requests/some-request-id")
    assert get_resp.status_code == 401


@pytest.mark.django_db
def test_cross_user_polling_returns_404(auth_client, second_auth_client, test_user):
    req = Request.objects.create(
        request_id="req-user-a-only",
        user_id=str(test_user.id),
        input_text="list my runbooks",
        status="completed",
    )
    Response.objects.create(
        request=req,
        output_data={"message": "Secret runbook"},
        status="completed",
    )

    own_resp = auth_client.get(f"/api/agent/requests/{req.request_id}")
    assert own_resp.status_code == 200

    other_resp = second_auth_client.get(f"/api/agent/requests/{req.request_id}")
    assert other_resp.status_code == 404


@pytest.mark.django_db
def test_long_idempotency_key_and_invalid_agent_return_400(auth_client):
    long_key_resp = auth_client.post(
        "/api/agent/query",
        {"message": "list my runbooks"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="x" * 129,
    )
    assert long_key_resp.status_code == 400
    assert long_key_resp.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_agent_resp = auth_client.post(
        "/api/agent/query",
        {"message": "list my runbooks", "agent": "nonexistent_agent"},
        format="json",
    )
    assert bad_agent_resp.status_code == 400
    assert "agent" in bad_agent_resp.json()["error"]["details"]


# ---------------------------------------------------------------------------
# 2. Polling Query Count (#2)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_polling_endpoint_executes_at_most_2_queries(
    auth_client, test_user, django_assert_max_num_queries
):
    req = Request.objects.create(
        request_id="req-query-count",
        user_id=str(test_user.id),
        input_text="list my runbooks",
        status="completed",
    )
    Response.objects.create(
        request=req,
        output_data={"message": "ok"},
        status="completed",
    )

    with django_assert_max_num_queries(2):
        resp = auth_client.get(f"/api/agent/requests/{req.request_id}")

    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"


# ---------------------------------------------------------------------------
# 3. Idempotency Replay (#4)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_idempotency_replay_same_user_and_isolation_across_users(
    auth_client, second_auth_client
):
    payload = {"message": "create a github issue in org/repo"}

    with patch("ai.supervisor.main.execute_github_issue_task.delay") as mock_delay:
        first_resp = auth_client.post(
            "/api/agent/query",
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-key-123",
        )
        replay_resp = auth_client.post(
            "/api/agent/query",
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-key-123",
        )
        other_user_resp = second_auth_client.post(
            "/api/agent/query",
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-key-123",
        )

    assert first_resp.status_code == 202
    assert first_resp.headers.get("X-Idempotent-Replay") is None

    assert replay_resp.status_code == 202
    assert replay_resp.headers.get("X-Idempotent-Replay") == "true"
    assert replay_resp.json()["result"]["request_id"] == first_resp.json()["result"]["request_id"]

    assert other_user_resp.status_code == 202
    assert other_user_resp.headers.get("X-Idempotent-Replay") is None
    assert other_user_resp.json()["result"]["request_id"] != first_resp.json()["result"]["request_id"]

    assert Request.objects.count() == 2
    assert mock_delay.call_count == 2


# ---------------------------------------------------------------------------
# 4. Celery Retry Recovery & Redelivery Guard (#3, #9)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_celery_task_retries_on_transient_errors_and_recovers(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    req = Request.objects.create(
        request_id="req-celery-retry",
        user_id="1",
        input_text="create github issue",
        status="queued",
    )

    resp_503 = MagicMock()
    resp_503.status_code = 503
    resp_503.content = b'{"message": "Service Unavailable"}'
    resp_503.json.return_value = {"message": "Service Unavailable"}

    resp_201 = MagicMock()
    resp_201.status_code = 201
    resp_201.content = b'{"html_url": "https://github.com/org/repo/issues/42", "number": 42, "title": "Fix"}'
    resp_201.json.return_value = {
        "html_url": "https://github.com/org/repo/issues/42",
        "number": 42,
        "title": "Fix",
    }

    mock_client_instance = MagicMock()
    mock_client_instance.post.side_effect = [
        resp_503,
        httpx.TimeoutException("timed out"),
        resp_201,
    ]

    def fake_agent_invoke(inputs, config=None):
        tool_res = create_github_issue.invoke(
            {"repo": "org/repo", "title": "Fix", "body": "Body"},
            config=config,
        )
        return {"messages": [{"content": f"Created issue #{tool_res.data['issue_number']}"}]}

    fake_agent = MagicMock()
    fake_agent.invoke.side_effect = fake_agent_invoke

    with (
        patch("ai.agents.github_agent.get_github_agent", return_value=fake_agent),
        patch("ai.tools.clients.github_client.httpx.Client") as mock_httpx_client,
    ):
        mock_httpx_client.return_value.__enter__.return_value = mock_client_instance
        task_result = execute_github_issue_task.apply(
            args=[
                {
                    "request_id": req.request_id,
                    "message": "create github issue",
                    "user_id": 1,
                    "agent": "github_agent",
                }
            ]
        ).get()

    assert task_result["status"] == "success"
    req.refresh_from_db()
    assert req.status == "completed"
    assert mock_client_instance.post.call_count == 3


@pytest.mark.django_db
def test_celery_redelivery_guard_skips_completed_request():
    req = Request.objects.create(
        request_id="req-already-done",
        user_id="1",
        input_text="create github issue",
        status="completed",
    )

    with patch("ai.tasks.run_github_agent") as mock_run_agent:
        result = execute_github_issue_task.apply(
            args=[
                {
                    "request_id": req.request_id,
                    "message": "create github issue",
                    "user_id": 1,
                    "agent": "github_agent",
                }
            ]
        ).get()

    mock_run_agent.assert_not_called()
    assert result["meta"]["redelivery_skipped"] is True


# ---------------------------------------------------------------------------
# 5. Rate Limiting & Fail-Closed Permit.io RBAC (#4, #8)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_rate_limiting_returns_429_after_burst(auth_client):
    mocked_result = SupervisorResultContract(
        status="success",
        selected_agent="document_agent",
        result={"message": "ok"},
        error=None,
        meta={},
    )

    with patch("ai.api.views.run_supervisor", return_value=mocked_result):
        statuses = [
            auth_client.post(
                "/api/agent/query",
                {"message": "list my runbooks"},
                format="json",
            ).status_code
            for _ in range(21)
        ]

    assert all(code == 200 for code in statuses[:20])
    assert statuses[20] == 429


def test_permit_rbac_fails_closed_on_deny_and_exception():
    mock_permit_deny = MagicMock()
    mock_permit_deny.check = AsyncMock(return_value=False)

    with patch("ai.tools.documents.get_permit_client", return_value=mock_permit_deny):
        with pytest.raises(Exception, match="permission"):
            list_documents.invoke(
                {"limit": 5},
                config={"configurable": {"user_id": 1}},
            )

    mock_permit_error = MagicMock()
    mock_permit_error.check = AsyncMock(side_effect=TimeoutError("PDP unreachable"))

    with patch("ai.tools.documents.get_permit_client", return_value=mock_permit_error):
        with pytest.raises(Exception, match="permission"):
            list_documents.invoke(
                {"limit": 5},
                config={"configurable": {"user_id": 1}},
            )
