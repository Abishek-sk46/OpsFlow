from typing import Optional

from asgiref.sync import async_to_sync
from django.db.models import Q
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from ai.core.logger import log_event
from documents.models import Document
from mypermit.client import get_permit_client


def _check_runbook_permission(user_id, action: str, request_id: Optional[str] = None) -> bool:
    """Fail-closed Permit.io check for document/runbook RBAC."""
    try:
        permit = get_permit_client()
        return bool(async_to_sync(permit.check)(f"{user_id}", action, "document"))
    except Exception as exc:
        log_event(
            event="permit_check_failed",
            layer="tool",
            request_id=request_id or "unknown",
            user_id=user_id,
            action=action,
            resource="document",
            error_message=str(exc),
        )
        return False


def _extract_config(config: Optional[RunnableConfig]) -> tuple[Optional[object], Optional[str]]:
    cfg = config or {}
    configurable = cfg.get("configurable") or cfg.get("metadata") or {}
    return configurable.get("user_id"), configurable.get("request_id")


@tool
def search_query_documents(
    query: str,
    limit: int = 5,
    config: Optional[RunnableConfig] = None,
):
    """
    Search the most recent runbooks for the current user.

    arguments:
    query: string or lookup search across title or content of a runbook
    limit: number of results
    """
    if limit > 25:
        limit = 25

    user_id, request_id = _extract_config(config)
    if not user_id:
        raise Exception("Invalid request: user_id not provided.")

    if not _check_runbook_permission(user_id, "read", request_id=request_id):
        raise Exception("You do not have permission to search runbooks")

    qs = (
        Document.objects.filter(owner_id=user_id, active=True)
        .filter(Q(title__icontains=query) | Q(content__icontains=query))
        .order_by("-created_at")
    )

    return [{"id": obj.id, "title": obj.title} for obj in qs[:limit]]


@tool
def list_documents(
    limit: int = 5,
    config: Optional[RunnableConfig] = None,
):
    """
    List the most recent active runbooks for the current user.
    Use this tool whenever the user asks what runbooks they have,
    requests to see available runbooks, or asks for runbook titles.

    Arguments:
    - limit: maximum number of runbooks to return (default 5)
    """
    if limit > 25:
        limit = 25

    user_id, request_id = _extract_config(config)
    if not user_id:
        raise Exception("Invalid request: user_id not provided.")

    if not _check_runbook_permission(user_id, "read", request_id=request_id):
        raise Exception("You do not have permission to list runbooks")

    qs = Document.objects.filter(active=True, owner_id=user_id).order_by("-created_at")[:limit]

    if not qs.exists():
        return {"message": "No active runbooks found for this user."}

    titles = [obj.title for obj in qs]
    return {
        "count": len(titles),
        "titles": titles,
    }


@tool
def get_document(
    document_id: int,
    config: Optional[RunnableConfig] = None,
):
    """
    Get a runbook by its ID for the current user.
    """
    user_id, request_id = _extract_config(config)
    if user_id is None:
        raise Exception("Invalid request for user")

    if not _check_runbook_permission(user_id, "read", request_id=request_id):
        raise Exception("You do not have permission to get runbooks")

    try:
        obj = Document.objects.get(id=document_id, owner_id=user_id, active=True)
    except Document.DoesNotExist:
        raise Exception("Runbook not found, try again")
    except Exception:
        raise Exception("Invalid request for runbook detail, try again")

    return {
        "id": obj.id,
        "title": obj.title,
        "content": obj.content,
        "created_at": obj.created_at,
    }


@tool
def create_document(
    title: str,
    content: str,
    config: Optional[RunnableConfig] = None,
):
    """
    Create a new runbook to store for the user.

    Arguments:
    - title: string, max 120 characters
    - content: long form text
    """
    user_id, request_id = _extract_config(config)
    if user_id is None:
        raise Exception("Invalid request for user")

    if not _check_runbook_permission(user_id, "create", request_id=request_id):
        raise Exception("You do not have permission to create runbooks")

    obj = Document.objects.create(
        title=title,
        content=content,
        owner_id=user_id,
        active=True,
    )

    return {
        "id": obj.id,
        "title": obj.title,
        "content": obj.content,
        "created_at": obj.created_at,
    }


@tool
def delete_document(
    document_id: int,
    config: Optional[RunnableConfig] = None,
):
    """
    Delete a runbook for the current user.
    """
    user_id, request_id = _extract_config(config)
    if user_id is None:
        raise Exception("Invalid request for user")

    if not _check_runbook_permission(user_id, "delete", request_id=request_id):
        raise Exception("You do not have permission to delete runbooks")

    try:
        obj = Document.objects.get(id=document_id, owner_id=user_id, active=True)
    except Document.DoesNotExist:
        raise Exception("Runbook not found, try again")
    except Exception:
        raise Exception("Invalid request for runbook detail, try again")

    obj.delete()
    return {
        "message": "Successfully deleted runbook",
    }


@tool
def update_document(
    document_id: int,
    title: Optional[str] = None,
    content: Optional[str] = None,
    config: Optional[RunnableConfig] = None,
):
    """
    Update an existing runbook for the current user.
    """
    user_id, request_id = _extract_config(config)
    if user_id is None:
        raise Exception("Invalid request for user")

    if not _check_runbook_permission(user_id, "update", request_id=request_id):
        raise Exception("You do not have permission to update runbooks")

    try:
        obj = Document.objects.get(id=document_id, owner_id=user_id, active=True)
    except Document.DoesNotExist:
        raise Exception("Runbook not found, try again")
    except Exception:
        raise Exception("Invalid request for runbook detail, try again")

    if title is not None:
        obj.title = title
    if content is not None:
        obj.content = content

    if title is not None or content is not None:
        obj.save()

    return {
        "id": obj.id,
        "title": obj.title,
        "content": obj.content,
        "created_at": obj.created_at,
    }


documents_tools = [
    search_query_documents,
    list_documents,
    get_document,
    create_document,
    update_document,
    delete_document,
]
