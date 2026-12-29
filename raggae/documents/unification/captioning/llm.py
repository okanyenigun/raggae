"""Image and table descriptions by an LLM, reached through hiyal's provider-agnostic client."""

from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any
from PIL import Image as PillowImage
from pydantic import BaseModel, Field
from ..tables import TablePart, table_html, table_parts
from ...image_extractor.models import ExtractedImage
from ...table_extractor.models import ExtractedTable, TableCell
from ....llm import hiyal
from ....prompts import PromptHub


# What describe_image takes: an extracted image, or an image file's path, its bytes, or a PIL image.
type ImageInput = ExtractedImage | Path | str | bytes | PillowImage.Image
# What describe_table takes: an extracted table, its rows, or text (HTML, Markdown, CSV) sent as written.
type TableInput = ExtractedTable | str | Sequence[Sequence[Any]]

# Image types vision APIs accept directly; anything else is converted to PNG first.
_SENDABLE = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class _Column(BaseModel):
    name: str = Field(description="The column's name, exactly as it is given.")
    description: str = Field(description="One sentence on what the column holds.")


class _Columns(BaseModel):
    """What the model answers about a long table."""

    table: str = Field(
        description="What the table is about, what one row stands for, and which questions it can answer."
    )
    columns: list[_Column] = Field(description="Every column, in the order given.")


class LLMCaptioner:
    """Describe images and tables with an LLM.

    Give the LLM's settings exactly as hiyal's ``LLM`` takes them, for example
    ``LLMCaptioner(provider="openai", model="gpt-5-mini", thinking_effort="low")``,
    and the captioner builds the client (``pip install 'raggae[llm-hiyal]'``).
    Every keyword other than the prompts goes to hiyal unchanged: API key,
    timeout, retries, reasoning effort, ``asynchronous``. Or pass a hiyal client
    built elsewhere as ``llm=``, for example to share it with other steps; then
    give no LLM settings. raggae only adds the prompt and the content.

    A hiyal client is either synchronous or asynchronous: use ``describe_image``
    and ``describe_table`` with a synchronous one (the default), and the
    ``_async`` methods with one built with ``asynchronous=True``.

    The prompts default to the prompt hub's ``caption.image``, ``caption.table``
    and ``caption.columns`` version ``v1``, pinned so that a newer version never
    changes the output silently. A table of up to ``max_table_rows`` rows (10 by
    default, header rows included) is sent whole, as HTML (``to_html()``), which
    keeps merged cells, header cells and the caption. A longer one is not sent:
    ``describe_columns`` gets a summary of each column, computed from every row,
    and 5 sample rows, so a million rows cost no more than twenty. Its description
    then has one line per column, with the column's name, type and values as
    computed, not as the model writes them; this takes a model that supports
    structured output. A TIFF picture is
    converted to PNG first, since vision APIs accept PNG, JPEG, GIF and WebP.

    A refusal, an incomplete answer, or an empty description raises
    ``RuntimeError``: a failure never passes as an empty description. Provider
    errors (authentication, rate limits, timeouts) come from the provider's SDK
    unchanged.
    """

    def __init__(
        self,
        *,
        llm: Any = None,
        image_prompt: str | None = None,
        table_prompt: str | None = None,
        columns_prompt: str | None = None,
        max_table_rows: int = 10,
        **settings: Any,
    ) -> None:
        if not isinstance(max_table_rows, int) or isinstance(max_table_rows, bool):
            raise TypeError("max_table_rows must be an integer")
        if max_table_rows < 1:
            raise ValueError("max_table_rows must be at least 1")
        llm = hiyal.client(llm, settings)
        hub = PromptHub()
        self._llm = llm
        self._image_prompt = self._prompt(image_prompt, hub, "caption.image")
        self._table_prompt = self._prompt(table_prompt, hub, "caption.table")
        self._columns_prompt = self._prompt(columns_prompt, hub, "caption.columns")
        self._max_table_rows = max_table_rows

    def describe_image(self, image: ImageInput, *, caption: str | None = None) -> str:
        """Describe an extracted image, or an image file given by its path, its bytes, or as a PIL image.

        ``caption`` is its caption in the document, sent with it when given.
        """
        request = self._image_request(image, caption)
        return self._description(self._llm.query(user_prompt=request), "image")

    async def describe_image_async(
        self, image: ImageInput, *, caption: str | None = None
    ) -> str:
        request = self._image_request(image, caption)
        response = await self._llm.query_async(user_prompt=request)
        return self._description(response, "image")

    def describe_table(self, table: TableInput, *, header: bool = True) -> str:
        """Describe an extracted table, its rows, or a table written as text.

        Rows are lists of cell values, with the first row as the header unless
        ``header=False``; text (HTML, Markdown, CSV) is sent as written. A table
        longer than ``max_table_rows`` is described by its columns.
        """
        request = self._table_request(table, header)
        if isinstance(request, TablePart):
            description, columns = self.describe_columns(request.summary)
            return request.described(columns).text(description)
        return self._description(self._llm.query(user_prompt=request), "table")

    async def describe_table_async(
        self, table: TableInput, *, header: bool = True
    ) -> str:
        request = self._table_request(table, header)
        if isinstance(request, TablePart):
            description, columns = await self.describe_columns_async(request.summary)
            return request.described(columns).text(description)
        response = await self._llm.query_async(user_prompt=request)
        return self._description(response, "table")

    def describe_columns(self, summary: str) -> tuple[str, dict[str, str]]:
        """What a long table is about, and what each column holds, by its name.

        ``summary`` gives the table's size, each column's name, type and values,
        and a few rows; ``ContentUnifier`` and ``describe_table`` write it.
        """
        extraction, unreadable = self._structured(summary)
        try:
            answer = extraction.extract(
                self._llm, self._columns_prompt, summary, _Columns
            )
        except unreadable as error:
            raise self._unreadable(error) from error
        return self._by_name(answer)

    async def describe_columns_async(self, summary: str) -> tuple[str, dict[str, str]]:
        extraction, unreadable = self._structured(summary)
        try:
            answer = await extraction.extract_async(
                self._llm, self._columns_prompt, summary, _Columns
            )
        except unreadable as error:
            raise self._unreadable(error) from error
        return self._by_name(answer)

    @staticmethod
    def _structured(summary: str) -> tuple[Any, type[Exception]]:
        """hiyal's structured queries, and the error of an answer that cannot be read."""
        if not isinstance(summary, str):
            raise TypeError("summary must be a string")
        if not summary.strip():
            raise ValueError("summary must not be blank")
        return (
            hiyal.hiyal("hiyal.utility").Extraction,
            hiyal.hiyal("hiyal.models").StructuredOutputError,
        )

    @staticmethod
    def _unreadable(error: Exception) -> RuntimeError:
        return RuntimeError(f"The model's answer could not be read: {error}")

    @staticmethod
    def _by_name(answer: _Columns) -> tuple[str, dict[str, str]]:
        if not answer.table.strip():
            raise RuntimeError("The model returned no table description.")
        return answer.table.strip(), {
            column.name: column.description for column in answer.columns
        }

    @staticmethod
    def _prompt(prompt: str | None, hub: PromptHub, name: str) -> str:
        if prompt is None:
            return hub.get(name, "v1").text
        if not isinstance(prompt, str):
            raise TypeError("prompts must be strings or None")
        if not prompt.strip():
            raise ValueError("prompts must not be blank")
        return prompt

    def _image_request(self, image: ImageInput, caption: str | None) -> Any:
        if caption is not None and not isinstance(caption, str):
            raise TypeError("caption must be a string or None")
        words = " ".join((caption or "").split())
        data, media_type = self._image_data(image)
        prompts = hiyal.hiyal("hiyal.prompts")
        if media_type not in _SENDABLE:
            data, media_type = self._as_png(data), "image/png"
        return prompts.UserPrompt(
            text=f"{self._image_prompt}\n\nThe image's caption in the document: {words}"
            if words
            else self._image_prompt,
            images=[prompts.Image(data=data, mime_type=media_type)],
        )

    @staticmethod
    def _image_data(image: ImageInput) -> tuple[bytes, str]:
        """The image file's bytes and media type, whichever form the image came in."""
        if isinstance(image, ExtractedImage):
            return image.data, image.media_type
        if isinstance(image, PillowImage.Image):
            output = BytesIO()
            image.save(output, format="PNG")
            return output.getvalue(), "image/png"
        if isinstance(image, Path | str):
            image = Path(image).read_bytes()
        if not isinstance(image, bytes):
            raise TypeError(
                "image must be an ExtractedImage, a path, bytes, or a PIL image"
            )
        with PillowImage.open(BytesIO(image)) as picture:
            media_type = PillowImage.MIME.get(picture.format or "", "")
        return image, media_type

    def _table_request(self, table: TableInput, header: bool) -> str | TablePart:
        """The prompt with the whole table, or a long table as one part with all its columns."""
        if isinstance(table, str):
            if not table.strip():
                raise ValueError("table text must not be blank")
            return f"{self._table_prompt}\n\n{table}"
        find_header = isinstance(table, ExtractedTable)
        if not isinstance(table, ExtractedTable):
            table = self._from_rows(table, header)
        if table.row_count > self._max_table_rows:
            (part,) = table_parts(table, find_header=find_header)
            return part
        return f"{self._table_prompt}\n\n{table_html(table)}"

    @staticmethod
    def _from_rows(rows: Sequence[Sequence[Any]], header: bool) -> ExtractedTable:
        """A table built from rows of cell values; the first row is the header when ``header``."""
        if (
            isinstance(rows, bytes)
            or not isinstance(rows, Sequence)
            or not all(
                isinstance(row, Sequence) and not isinstance(row, str | bytes)
                for row in rows
            )
        ):
            raise TypeError("table must be an ExtractedTable, a list of rows, or text")
        cells = tuple(
            TableCell(
                row=r,
                column=c,
                text="" if value is None else str(value),
                header=header and r == 0,
            )
            for r, row in enumerate(rows)
            for c, value in enumerate(row)
        )
        return ExtractedTable(
            cells=cells,
            row_count=len(rows),
            column_count=max((len(row) for row in rows), default=0),
            method="declared",
        )

    @staticmethod
    def _as_png(data: bytes) -> bytes:
        with PillowImage.open(BytesIO(data)) as picture:
            picture.seek(0)
            frame = picture.convert("RGBA" if "A" in picture.getbands() else "RGB")
            output = BytesIO()
            frame.save(output, format="PNG")
            return output.getvalue()

    @staticmethod
    def _description(response: Any, subject: str) -> str:
        return hiyal.answer(
            response,
            task=f"describe the {subject}",
            nothing=f"no {subject} description",
        )
