from abc import ABC, abstractmethod


class TicketProvider(ABC):
    @abstractmethod
    def create_ticket(self, target: str, title: str, body: str) -> dict:
        """Create a ticket/issue in the target project or repository."""
        raise NotImplementedError
