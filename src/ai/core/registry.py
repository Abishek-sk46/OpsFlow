from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from ai.agents.document_agent import get_document_agent
from ai.agents.github_agent import run_github_agent


@dataclass
class AgentSpec:
    name: str
    description: str
    execution_mode: str  # "sync" | "async"
    handler: Callable

    def __post_init__(self) -> None:
        if self.execution_mode not in {"sync", "async"}:
            raise ValueError(
                f"Invalid execution_mode '{self.execution_mode}'. Must be 'sync' or 'async'."
            )


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: Dict[str, AgentSpec] = {}

    def register(self, spec: AgentSpec) -> None:
        self._agents[spec.name] = spec

    def get(self, name: str) -> Optional[AgentSpec]:
        return self._agents.get(name)

    def list_agents(self) -> List[AgentSpec]:
        return list(self._agents.values())

    def get_routing_descriptions(self) -> str:
        return "\n".join(
            f"- {spec.name}: {spec.description}"
            for spec in self._agents.values()
        )


def get_default_registry() -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(
        AgentSpec(
            name="document_agent",
            description="Manages operational runbooks (search, list, get, create, update, delete).",
            execution_mode="sync",
            handler=get_document_agent,
        )
    )
    registry.register(
        AgentSpec(
            name="github_agent",
            description="Performs GitHub operations such as creating issues in a repository.",
            execution_mode="async",
            handler=run_github_agent,
        )
    )
    return registry


agent_registry = get_default_registry()
