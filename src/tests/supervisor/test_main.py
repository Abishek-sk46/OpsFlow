from unittest.mock import Mock, patch

import pytest

from ai.core.contracts import ErrorContract, RequestContract
from ai.core.registry import AgentRegistry, AgentSpec
from ai.supervisor.main import (
    _extract_final_message,
    _extract_selected_agent,
    run_supervisor,
)


def test_extract_final_message_from_dict_message():
    response = {
        "messages": [
            {"content": "first"},
            {"content": "final answer"},
        ]
    }

    result = _extract_final_message(response)

    assert result == "final answer"


def test_extract_final_message_from_non_dict_response():
    response = "plain text response"

    result = _extract_final_message(response)

    assert result == "plain text response"


def test_extract_selected_agent_from_top_level_field():
    response = {
        "selected_agent": "document_agent",
        "messages": [],
    }

    result = _extract_selected_agent(response)

    assert result == "document_agent"


def test_extract_selected_agent_from_messages():
    response = {
        "messages": [
            {"name": "github_agent", "content": "github response"},
            {"name": "document_agent", "content": "runbook response"},
        ]
    }

    result = _extract_selected_agent(response)

    assert result == "document_agent"


@pytest.mark.django_db
def test_run_supervisor_success():
    request = RequestContract(
        user_id=1,
        message="list my runbooks",
        context={},
        constraints={},
        agent="document_agent",
    )

    mock_agent = Mock()
    mock_agent.invoke.return_value = {
        "messages": [
            {"name": "document_agent", "content": "Here are your runbooks."}
        ]
    }
    mock_handler = Mock(return_value=mock_agent)

    registry = AgentRegistry()
    registry.register(
        AgentSpec(
            name="document_agent",
            description="Manages operational runbooks.",
            execution_mode="sync",
            handler=mock_handler,
        )
    )

    result = run_supervisor(
        request,
        request_id="req-123",
        trace=None,
        registry=registry,
    )

    assert result.status == "success"
    assert result.selected_agent == "document_agent"
    assert result.result == {
        "message": "Here are your runbooks."
    }
    assert result.error is None
    assert result.meta == {}

    mock_agent.invoke.assert_called_once_with(
        {"messages": [("user", "list my runbooks")]},
        config={
            "recursion_limit": 6,
            "configurable": {
                "user_id": 1,
                "request_id": "req-123",
            },
        },
    )


@pytest.mark.django_db
def test_run_supervisor_failure_when_invoke_raises_exception():
    request = RequestContract(
        user_id=1,
        message="list my runbooks",
        context={},
        constraints={},
        agent="document_agent",
    )

    mock_agent = Mock()
    mock_agent.invoke.side_effect = Exception("boom")
    mock_handler = Mock(return_value=mock_agent)

    registry = AgentRegistry()
    registry.register(
        AgentSpec(
            name="document_agent",
            description="Manages operational runbooks.",
            execution_mode="sync",
            handler=mock_handler,
        )
    )

    mapped_error = ErrorContract(
        code="INTERNAL_ERROR",
        message="An unexpected internal error occurred",
        details={},
    )

    with patch("ai.supervisor.main.map_exception_to_error_contract", return_value=mapped_error):
        result = run_supervisor(
            request,
            request_id="req-123",
            trace=None,
            registry=registry,
        )

    assert result.status == "failure"
    assert result.selected_agent is None
    assert result.result is None
    assert result.error.code == "INTERNAL_ERROR"
    assert result.error.message == "An unexpected internal error occurred"
    assert result.meta == {}
