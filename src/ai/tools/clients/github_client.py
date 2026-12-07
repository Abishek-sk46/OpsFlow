from typing import Any, Dict

import httpx


class TransientGitHubError(Exception):
    """Raised for retryable GitHub API failures (5xx, 429)."""

    def __init__(self, status_code: int, message: str, data: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.data = data


class GitHubClient:
    BASE_URL = "https://api.github.com"

    def __init__(self, token: str, timeout: float = 5.0):
        self.token = token
        self.timeout = timeout

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
        }

    def create_issue(self, repo: str, title: str, body: str) -> Dict[str, Any]:
        url = f"{self.BASE_URL}/repos/{repo}/issues"
        payload = {
            "title": title,
            "body": body,
        }

        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(
                url,
                json=payload,
                headers=self._headers(),
            )

        try:
            data = response.json() if response.content else None
        except Exception:
            data = None

        if response.status_code == 429 or response.status_code >= 500:
            raise TransientGitHubError(
                status_code=response.status_code,
                message=f"Transient GitHub API error: {response.status_code}",
                data=data,
            )

        return {
            "status_code": response.status_code,
            "data": data,
        }
