"""The fields raggae defines ready-made, each a complete ``EnrichmentField``: its prompt, its type, and how its answer is tidied."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Any, Literal
from pydantic import AfterValidator
from .models import EnrichmentField, Entity
from ...prompts import PromptHub


def _unique(items: list[str]) -> list[str]:
    """The items stripped, without empty ones and repeats, in order."""
    return list(dict.fromkeys(text for item in items if (text := item.strip())))


def _unique_entities(entities: list[Entity]) -> list[Entity]:
    """The entities with their names stripped, without nameless ones and repeats, in order."""
    named = {
        (text, entity.kind): Entity(text=text, kind=entity.kind)
        for entity in entities
        if (text := entity.text.strip())
    }
    return list(named.values())


def _stripped(text: str) -> str:
    return text.strip()


def _lowercased(text: str) -> str:
    return text.strip().lower()


def _presets() -> Mapping[str, EnrichmentField]:
    """Each preset by its name, with the prompt hub's ``enrich.<name>`` v1."""
    texts = Annotated[list[str], AfterValidator(_unique)]
    types: dict[str, Any] = {
        "keywords": texts,
        "tags": texts,
        "summary": Annotated[str, AfterValidator(_stripped)],
        "questions": texts,
        "entities": Annotated[list[Entity], AfterValidator(_unique_entities)],
        "language": Annotated[str, AfterValidator(_lowercased)],
        "content_type": Literal[
            "narrative", "procedure", "definition", "list", "table", "figure", "other"
        ],
    }
    hub = PromptHub()
    return MappingProxyType(
        {
            name: EnrichmentField(
                name=name, prompt=hub.get(f"enrich.{name}", "v1").text, type_=type_
            )
            for name, type_ in types.items()
        }
    )


PRESETS = _presets()
