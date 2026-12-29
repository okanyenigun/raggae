"""Transcription by an LLM that reads images, reached through hiyal's provider-agnostic client."""

from io import BytesIO
from typing import Any
from PIL import Image
from pydantic import BaseModel, ConfigDict
from .base import CellGrid
from .....llm import hiyal
from .....prompts import PromptHub


class TranscribedTable(BaseModel):
    """The cells' texts, row by row: the form of the answer about a table."""

    model_config = ConfigDict(extra="forbid")

    rows: list[list[str]]


class LLMOcrService:
    """Ask an LLM that reads images to transcribe them.

    Give the LLM's settings exactly as hiyal's ``LLM`` takes them, for example
    ``LLMOcrService(provider="openai", model="gpt-5-mini")``, and the service
    builds the client (``pip install 'raggae[llm-hiyal]'``). Every keyword other
    than ``prompt`` goes to hiyal unchanged. Or pass a hiyal client built
    elsewhere as ``llm=``, for example to share it with a captioner; then give
    no LLM settings. Each image is sent to that provider, as PNG.

    A hiyal client is either synchronous or asynchronous: use ``recognize`` with
    a synchronous one (the default), and ``recognize_async`` with one built with
    ``asynchronous=True``.

    ``prompt`` is the instruction sent with each image; by default it is the
    prompt hub's ``ocr.transcription`` version ``v1``, pinned so that a newer
    version never changes the output silently.

    ``recognize_table`` reads a whole table in one call, for ``Img2TableExtractor``. It
    sends the prompt hub's ``ocr.table`` version ``v1``, not ``prompt``, and needs a
    model that supports structured output.

    An empty answer means the image has no text. A refusal or an answer cut
    short raises ``RuntimeError``, never giving partial text; provider errors
    come from the provider's SDK unchanged. Unlike an OCR engine, a model can
    write a word or a number that is not in the image, so check the ones that
    matter.
    """

    def __init__(
        self, *, llm: Any = None, prompt: str | None = None, **settings: Any
    ) -> None:
        if prompt is None:
            prompt = PromptHub().get("ocr.transcription", "v1").text
        elif not isinstance(prompt, str):
            raise TypeError("prompt must be a string or None")
        elif not prompt.strip():
            raise ValueError("prompt must not be blank")
        self._prompt = prompt
        self._table_prompt = PromptHub().get("ocr.table", "v1").text
        self._llm = hiyal.client(llm, settings)

    @property
    def prompt(self) -> str:
        return self._prompt

    async def recognize_async(self, image: Image.Image) -> str:
        """``recognize`` with an asynchronous client, awaiting its answer."""
        return self._text(
            await self._llm.query_async(user_prompt=self._request(image, self._prompt))
        )

    def recognize(self, image: Image.Image) -> str:
        return self._text(
            self._llm.query(user_prompt=self._request(image, self._prompt))
        )

    async def recognize_table_async(
        self, image: Image.Image, cells: CellGrid
    ) -> list[list[str | None]]:
        """``recognize_table`` with an asynchronous client, awaiting its answer."""
        return self._rows(
            await self._llm.query_async(
                user_prompt=self._request(image, self._about(cells)),
                output_schema=TranscribedTable,
            )
        )

    def recognize_table(
        self, image: Image.Image, cells: CellGrid
    ) -> list[list[str | None]]:
        """The table's texts, row by row, as the model sees them, from one call."""
        return self._rows(
            self._llm.query(
                user_prompt=self._request(image, self._about(cells)),
                output_schema=TranscribedTable,
            )
        )

    def _about(self, cells: CellGrid) -> str:
        """The instruction for a table, with its size."""
        columns = max(map(len, cells))
        return self._table_prompt.format(rows=len(cells), columns=columns)

    @staticmethod
    def _rows(response: Any) -> list[list[str | None]]:
        # Raises for a refusal or an answer cut short.
        hiyal.answer(response, task="transcribe the table", nothing="no table")
        return [list(row) for row in response.parsed.rows]

    @staticmethod
    def _request(image: Image.Image, prompt: str) -> Any:
        prompts = hiyal.hiyal("hiyal.prompts")
        with BytesIO() as output:
            image.convert("RGB").save(output, "PNG")
            data = output.getvalue()
        return prompts.UserPrompt(
            text=prompt, images=[prompts.Image(data=data, mime_type="image/png")]
        )

    @staticmethod
    def _text(response: Any) -> str:
        return hiyal.answer(response, task="transcribe the image", nothing=None)
