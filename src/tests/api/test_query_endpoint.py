from unittest.mock import patch

import pytest

from ai.core.contracts import SupervisorResultContract


@pytest.mark.django_db
def test_query_endpoint_happy_path(auth_client):
    payload = {
        "message": "list my runbooks",
        "context": {},
        "constraints": {},
    }

    mocked_result = SupervisorResultContract(
        status="success",
        selected_agent="document_agent",
        result={
            "message": "Here are your runbooks."
        },
        error=None,
        meta={},
    )

    with patch("ai.api.views.run_supervisor", return_value=mocked_result) as mock_run_supervisor:
        response = auth_client.post("/api/agent/query", payload, format="json")

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "success"
    assert data["selected_agent"] == "document_agent"
    assert data["result"] == {
        "message": "Here are your runbooks."
    }
    assert data["error"] is None
    assert "meta" in data
    assert "request_id" in data["meta"]
    assert "steps" in data["meta"]

    mock_run_supervisor.assert_called_once()


@pytest.mark.django_db
def test_query_endpoint_returns_400_for_missing_message(auth_client):
    payload = {
        "context": {},
        "constraints": {},
    }

    response = auth_client.post("/api/agent/query", payload, format="json")

    assert response.status_code == 400

    data = response.json()

    assert data["status"] == "failure"
    assert data["selected_agent"] is None
    assert data["result"] is None
    assert data["error"]["code"] == "VALIDATION_ERROR"
    assert data["error"]["message"] == "Invalid request body"
    assert "message" in data["error"]["details"]
    assert "meta" in data
    assert "request_id" in data["meta"]
    assert "steps" in data["meta"]


@pytest.mark.django_db
def test_query_endpoint_returns_400_for_unknown_agent(auth_client):
    payload = {
        "message": "list my runbooks",
        "agent": "nonexistent_agent",
        "context": {},
        "constraints": {},
    }

    response = auth_client.post("/api/agent/query", payload, format="json")

    assert response.status_code == 400

    data = response.json()

    assert data["status"] == "failure"
    assert data["selected_agent"] is None
    assert data["result"] is None
    assert data["error"]["code"] == "VALIDATION_ERROR"
    assert data["error"]["message"] == "Invalid request body"
    assert "agent" in data["error"]["details"]
    assert "meta" in data
    assert "request_id" in data["meta"]
    assert "steps" in data["meta"]


@pytest.mark.django_db
def test_query_endpoint_returns_failure_response_when_supervisor_fails(auth_client):
    payload = {
        "message": "list my runbooks",
        "context": {},
        "constraints": {},
    }

    mocked_result = SupervisorResultContract(
        status="failure",
        selected_agent=None,
        result=None,
        error={
            "code": "INTERNAL_ERROR",
            "message": "Something went wrong",
            "details": {},
        },
        meta={},
    )

    with patch("ai.api.views.run_supervisor", return_value=mocked_result) as mock_run_supervisor:
        response = auth_client.post("/api/agent/query", payload, format="json")

    assert response.status_code == 400

    data = response.json()

    assert data["status"] == "failure"
    assert data["selected_agent"] is None
    assert data["result"] is None
    assert data["error"]["code"] == "INTERNAL_ERROR"
    assert data["error"]["message"] == "Something went wrong"
    assert "meta" in data
    assert "request_id" in data["meta"]
    assert "steps" in data["meta"]

    mock_run_supervisor.assert_called_once()
