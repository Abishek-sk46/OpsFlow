import os
from typing import Optional

from ai.tools.clients.github_client import GitHubClient
from ai.tools.providers.base import TicketProvider


class GitHubProvider(TicketProvider):
    def __init__(
        self,
        token: Optional[str] = None,
        timeout: int = 5,
        client: Optional[GitHubClient] = None,
    ) -> None:
        if client is not None:
            self.client = client
        else:
            resolved_token = token or os.getenv("GITHUB_TOKEN") or ""
            self.client = GitHubClient(token=resolved_token, timeout=timeout)

    def create_ticket(self, target: str, title: str, body: str) -> dict:
        return self.client.create_issue(repo=target, title=title, body=body)
