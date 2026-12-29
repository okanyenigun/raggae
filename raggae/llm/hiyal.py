"""What every hiyal-based worker needs: the import, the client, and checking an answer.

hiyal is imported only when a worker builds a client or a request, so importing
raggae never loads it or any provider SDK.
"""

from importlib import import_module
from types import ModuleType
from typing import Any


def hiyal(name: str) -> ModuleType:
    """Import a hiyal module, naming the extra that installs it when it is missing."""
    try:
        return import_module(name)
    except ImportError as error:
        raise ImportError(
            "Working with an LLM requires: pip install 'raggae[llm-hiyal]'"
        ) from error


def client(llm: Any, settings: dict[str, Any]) -> Any:
    """``llm`` when given, else a client built from hiyal's ``LLM`` settings; never both.

    Raise ``TypeError`` when neither or both are given, or when the client
    cannot ``query``.
    """
    if llm is None:
        if not settings:
            raise TypeError(
                "give the LLM's settings, such as provider='openai', model='gpt-5-mini', "
                "or a hiyal client as llm="
            )
        llm = hiyal("hiyal.models").LLM(**settings)
    elif settings:
        raise TypeError(
            "give either a hiyal client as llm= or the LLM's settings, not both; "
            f"unexpected with llm=: {', '.join(sorted(settings))}"
        )
    if not callable(getattr(llm, "query", None)):
        raise TypeError(
            "llm must be a hiyal client, such as hiyal.models.LLM(provider=..., model=...)"
        )
    return llm


def answer(response: Any, *, task: str, nothing: str | None) -> str:
    """The answer's text, stripped; ``RuntimeError`` for a refusal, an incomplete or an empty answer.

    ``task`` completes "The model refused to …" (``"describe the table"``);
    ``nothing`` completes "The model returned …" (``"no table description"``), or is
    None when an empty answer is a valid one, such as the text of a blank page.
    A failure never passes as an empty answer.
    """
    for message in getattr(response, "messages", None) or ():
        content = getattr(message, "content", None)
        if getattr(content, "content_type", None) == "refusal":
            reason = (getattr(content, "text", None) or "").strip()
            raise RuntimeError(
                f"The model refused to {task}" + (f": {reason}" if reason else ".")
            )
    status = getattr(response, "status", None)
    if status != "completed":
        raise RuntimeError(f"The model's answer was incomplete (status {status!r}).")
    text = (getattr(response, "text", None) or "").strip()
    if not text and nothing is not None:
        raise RuntimeError(f"The model returned {nothing}.")
    return text
