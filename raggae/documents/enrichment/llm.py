"""Metadata about plain texts (keywords, tags, summary, or the caller's own fields), extracted by an LLM."""

from collections.abc import Mapping, Sequence
from typing import Any, overload
from pydantic import BaseModel, Field, JsonValue, create_model
from .models import EnrichmentField
from .presets import PRESETS
from ...prompts import PromptHub
from ...llm import hiyal


class LLMEnricher:
    """Extract metadata about texts with an LLM, as plain dictionaries.

    ``enrich`` takes one text and returns its dictionary, or a list of texts and
    returns a list of dictionaries in the same order. For a document's chunks, use
    ``DocumentEnricher``.

    ``fields`` chooses what to extract: names of presets (``keywords``, ``tags``,
    ``summary``, ``questions``, ``entities``, ``language``, ``content_type``), and
    the caller's own ``EnrichmentField``s, in any mix; by default, every preset. A
    name stands for the ready-made field ``PRESETS[name]``. Each dictionary
    has every field, under its name, as a JSON value. They are asked for together,
    in one call per text; with a smaller model, ask for fewer fields per enricher
    and use several.

    The model sees the text only. The general instructions are ``system_prompt``,
    by default the prompt hub's ``enrich.system`` v1; each field adds its own
    prompt. For another wording, type or set of values than a preset's, give a
    field of that name instead:
    ``EnrichmentField(name="tags", prompt="…", type_=list[Literal["safety", "repair"]])``,
    or ``PRESETS["tags"].model_copy(update={"prompt": "…"})``. The presets' types
    tidy their answers (stripped, without empty items and repeats; the language
    lowercased); any other field is returned as validated.

    The LLM is reached through hiyal (``pip install 'raggae[llm-hiyal]'``): every
    keyword the enricher does not use goes to hiyal's ``LLM``, or pass a hiyal
    client as ``llm=``. The chosen fields are the provider's structured output
    schema, each field described by its prompt, so the model must support
    structured output, and a field's type must have named fields all the way
    down (no ``dict`` or ``Any``). A list's calls go out together, up to
    ``max_concurrency`` at a time (8 by default).

    An answer that cannot be read (a refusal, cut off, a field missing or of the
    wrong type) is None in the list; for one text alone, it raises
    ``ValueError`` with the reason. A blank text is not sent: None in a list,
    ``ValueError`` alone. A provider error is raised, once the list's other
    calls are done.

    ``enrich_async`` gives the same result for async callers. A hiyal client is
    either synchronous or asynchronous: use ``enrich`` with a synchronous one
    (the default) and ``enrich_async`` with one built with ``asynchronous=True``.
    """

    PRESETS: Mapping[str, EnrichmentField] = PRESETS

    def __init__(
        self,
        *,
        fields: Sequence[str | EnrichmentField] | None = None,
        system_prompt: str | None = None,
        llm: Any = None,
        max_concurrency: int = 8,
        **settings: Any,
    ) -> None:
        if not isinstance(max_concurrency, int) or isinstance(max_concurrency, bool):
            raise TypeError("max_concurrency must be an integer")
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        if fields is None:
            fields = tuple(self.PRESETS)
        if isinstance(fields, str) or not isinstance(fields, tuple | list):
            raise TypeError(
                "fields must be a tuple or list of preset names and EnrichmentFields"
            )
        if not fields:
            raise ValueError(
                f"fields must name at least one preset ({', '.join(self.PRESETS)}) or EnrichmentField"
            )
        for field in fields:
            if isinstance(field, str) and field not in self.PRESETS:
                raise ValueError(
                    f"unknown preset {field!r}; choose from {', '.join(self.PRESETS)}, or define an EnrichmentField"
                )
            if not isinstance(field, str | EnrichmentField):
                raise TypeError("fields must be preset names or EnrichmentFields")
        chosen = tuple(
            self.PRESETS[field] if isinstance(field, str) else field for field in fields
        )
        if len({field.name for field in chosen}) != len(chosen):
            raise ValueError("field names must not repeat")
        if system_prompt is not None:
            if not isinstance(system_prompt, str):
                raise TypeError("system_prompt must be a string or None")
            if not system_prompt.strip():
                raise ValueError("system_prompt must not be blank")
        self._system = system_prompt or PromptHub().get("enrich.system", "v1").text
        self._schema = self._answer_schema(chosen)
        self._llm = hiyal.client(llm, settings)
        self._extraction = hiyal.hiyal("hiyal.utility").Extraction
        models = hiyal.hiyal("hiyal.models")
        self._many_error = models.QueryManyError
        self._unreadable_error = models.StructuredOutputError
        # Refuses a free-form field now, rather than at the first call.
        hiyal.hiyal("hiyal.models.bases").OutputSchema(self._schema)
        self._max_concurrency = max_concurrency

    @property
    def name(self) -> str:
        return "enrichment_llm"

    @overload
    def enrich(self, texts: str) -> dict[str, JsonValue]: ...
    @overload
    def enrich(
        self, texts: list[str] | tuple[str, ...]
    ) -> list[dict[str, JsonValue] | None]: ...
    def enrich(
        self, texts: str | list[str] | tuple[str, ...]
    ) -> dict[str, JsonValue] | list[dict[str, JsonValue] | None]:
        """The fields of one text, or of each text of a list, in order (None where there is no readable answer)."""
        if isinstance(texts, str):
            return self._values(
                self._extraction.extract(self._llm, self._system, texts, self._schema)
            )
        written = self._written(texts)
        try:
            answers = self._extraction.extract_many(
                self._llm,
                self._system,
                list(written.values()),
                self._schema,
                max_concurrency=self._max_concurrency,
            )
        except self._many_error as error:
            answers = self._readable(error)
        return self._in_place(len(texts), written, answers)

    @overload
    async def enrich_async(self, texts: str) -> dict[str, JsonValue]: ...
    @overload
    async def enrich_async(
        self, texts: list[str] | tuple[str, ...]
    ) -> list[dict[str, JsonValue] | None]: ...
    async def enrich_async(
        self, texts: str | list[str] | tuple[str, ...]
    ) -> dict[str, JsonValue] | list[dict[str, JsonValue] | None]:
        """``enrich`` for async callers: the calls are awaited, up to ``max_concurrency`` at a time."""
        if isinstance(texts, str):
            return self._values(
                await self._extraction.extract_async(
                    self._llm, self._system, texts, self._schema
                )
            )
        written = self._written(texts)
        try:
            answers = await self._extraction.extract_many_async(
                self._llm,
                self._system,
                list(written.values()),
                self._schema,
                max_concurrency=self._max_concurrency,
            )
        except self._many_error as error:
            answers = self._readable(error)
        return self._in_place(len(texts), written, answers)

    @staticmethod
    def _written(texts: object) -> dict[int, str]:
        """The texts to send, by their place in the list: hiyal refuses the whole list for a blank one."""
        if not isinstance(texts, list | tuple) or not all(
            isinstance(text, str) for text in texts
        ):
            raise TypeError("texts must be a string, or a list or tuple of strings")
        return {index: text for index, text in enumerate(texts) if text.strip()}

    def _readable(self, error: Any) -> list[BaseModel | None]:
        """The answers that could be read, None for the others; an error that is not about an answer is raised."""
        for _, cause in sorted(error.errors.items()):
            if not isinstance(cause, self._unreadable_error):
                raise cause
        return [
            None if response is None else response.parsed
            for response in error.responses
        ]

    def _in_place(
        self,
        count: int,
        written: Mapping[int, str],
        answers: Sequence[BaseModel | None],
    ) -> list[dict[str, JsonValue] | None]:
        """One dictionary or None for each of the ``count`` texts, the answers back in their texts' places."""
        values: list[dict[str, JsonValue] | None] = [None] * count
        for index, answer in zip(written, answers):
            if answer is not None:
                values[index] = self._values(answer)
        return values

    @staticmethod
    def _values(answer: BaseModel) -> dict[str, JsonValue]:
        """The answer as a dictionary by field name."""
        return answer.model_dump(mode="json", by_alias=True)

    @staticmethod
    def _answer_schema(fields: tuple[EnrichmentField, ...]) -> type[BaseModel]:
        """The Pydantic model of the answer: one field per chosen field, keyed by its name, described by its prompt.

        Attributes are numbered and the names are aliases, so a name such as
        ``copy`` or ``schema`` cannot clash with Pydantic's own attributes.
        """
        definitions: dict[str, Any] = {
            f"field_{index}": (
                field.type_,
                Field(alias=field.name, description=field.prompt),
            )
            for index, field in enumerate(fields)
        }
        return create_model("ChunkMetadata", **definitions)
