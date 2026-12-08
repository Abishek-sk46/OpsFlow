from langgraph.prebuilt import create_react_agent
from ai.tools import documents_tools
from ai.core.llm import get_llm


def get_document_agent(model=None, checkpointer=None):
    llm_model = model or get_llm()

    agent = create_react_agent(
        model=llm_model,
        tools=documents_tools,
        prompt="You are a helpful assistant for managing a user's operational runbooks within OpsFlow.",
        name="document_agent",
        checkpointer=checkpointer,
    )

    return agent
