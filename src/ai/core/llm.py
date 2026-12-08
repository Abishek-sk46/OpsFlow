from django.conf import settings
from langchain_openai import ChatOpenAI


def get_llm(model="gpt-4o-mini"):
    return ChatOpenAI(
        model=model,
        temperature=0,
        api_key=settings.OPENAI_API_KEY,
        timeout=30,
        max_retries=2,
    )
