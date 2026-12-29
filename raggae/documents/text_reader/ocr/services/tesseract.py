"""Local Tesseract OCR through pytesseract; never downloads language data."""

import asyncio
import re
import shutil
from math import isfinite
from pathlib import Path
from typing import cast
from PIL import Image, ImageFilter
from .base import CellGrid


class TesseractOcrService:
    """Recognize text with the locally installed Tesseract engine.

    ``language`` is required (for example ``"eng"`` or ``"deu+eng"``); each
    language's data must already be installed, which is checked at
    construction. ``timeout`` (seconds) limits one recognition; the default
    ``None`` imposes no limit. ``executable`` selects a Tesseract binary;
    otherwise ``tesseract`` is looked up on ``PATH``.

    ``recognize_table`` reads a whole table in one run, for ``Img2TableExtractor``. A cell
    with a word Tesseract is unsure of is left unread, since a wrong number is worse
    than a missing one.
    """

    # Tesseract's own certainty, from 0 to 100, below which a table's word is not used.
    _CERTAIN = 75
    # Pixels left out along a cell's edges, where its lines are, and around the whole table.
    _LINE = 5
    _BORDER = 40
    # The difference between the lightest and darkest pixel of a cell with writing.
    _CONTRAST = 100

    _LANGUAGE = re.compile(r"[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*")

    def __init__(
        self,
        *,
        language: str,
        timeout: float | None = None,
        executable: Path | str | None = None,
    ) -> None:
        if not isinstance(language, str):
            raise TypeError("language must be a string such as 'eng' or 'deu+eng'")
        if not self._LANGUAGE.fullmatch(language):
            raise ValueError("language must look like 'eng' or 'deu+eng'")
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout must be a positive number of seconds or None")
        if executable is not None and not isinstance(executable, (Path, str)):
            raise TypeError("executable must be a path or None")
        try:
            import pytesseract
        except ImportError as error:
            raise ImportError(
                "Tesseract OCR requires: pip install 'raggae[text-tesseract]' "
                "and the Tesseract engine (for example: brew install tesseract)"
            ) from error
        command = (
            str(executable) if executable is not None else shutil.which("tesseract")
        )
        if command is None or shutil.which(command) is None:
            raise FileNotFoundError(
                "The Tesseract engine was not found; install it or pass executable=..."
            )
        self._command = command
        try:
            installed = set(self._call(pytesseract.get_languages))
        except (pytesseract.TesseractError, OSError, RuntimeError) as error:
            raise RuntimeError("The Tesseract engine could not be run.") from error
        missing = [code for code in language.split("+") if code not in installed]
        if missing:
            raise ValueError(
                f"Tesseract language data {', '.join(repr(code) for code in missing)} "
                "is not installed; install it locally (it is never downloaded)."
            )
        self._language = language
        self._timeout = timeout

    @property
    def language(self) -> str:
        return self._language

    async def recognize_async(self, image: Image.Image) -> str:
        """``recognize``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.recognize, image)

    def recognize(self, image: Image.Image) -> str:
        import pytesseract

        return self._call(
            pytesseract.image_to_string,
            image,
            lang=self._language,
            timeout=self._timeout or 0,
        )

    async def recognize_table_async(
        self, image: Image.Image, cells: CellGrid
    ) -> list[list[str | None]]:
        """``recognize_table``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.recognize_table, image, cells)

    def recognize_table(
        self, image: Image.Image, cells: CellGrid
    ) -> list[list[str | None]]:
        """Each cell's text, from one run over the table without its lines; None where it is not certain."""
        import pytesseract

        # The first position of each cell; a merged one stands at several.
        places: dict[tuple[int, int, int, int], tuple[int, int]] = {}
        for row, boxes in enumerate(cells):
            for column, box in enumerate(boxes):
                places.setdefault(box, (row, column))
        texts: list[list[str | None]] = [["" for _ in boxes] for boxes in cells]
        size = (image.width + 2 * self._BORDER, image.height + 2 * self._BORDER)
        written: set[tuple[int, int]] = set()
        # Lines are often read as letters, so only the insides of the cells are read.
        with Image.new("RGB", size, "white") as sheet:
            for (left, top, right, bottom), place in places.items():
                inner = (
                    left + self._LINE,
                    top + self._LINE,
                    right - self._LINE,
                    bottom - self._LINE,
                )
                if inner[2] <= inner[0] or inner[3] <= inner[1]:
                    continue
                with image.crop(inner) as cell:
                    sheet.paste(
                        cell, (inner[0] + self._BORDER, inner[1] + self._BORDER)
                    )
                    # The filter removes a scan's dust.
                    grey = cell.convert("L").filter(ImageFilter.MedianFilter(5))
                    darkest, lightest = cast(tuple[int, int], grey.getextrema())
                    if lightest - darkest >= self._CONTRAST:
                        written.add(place)
            data = self._call(
                pytesseract.image_to_data,
                sheet,
                lang=self._language,
                config="--psm 6",  # One block of text, read line by line.
                timeout=self._timeout or 0,
                output_type=pytesseract.Output.DICT,
            )
        words: dict[tuple[int, int], list[str]] = {}
        unsure: set[tuple[int, int]] = set()
        for word, certainty, left, top, width, height in zip(
            *(data[key] for key in ("text", "conf", "left", "top", "width", "height"))
        ):
            x, y = left + width / 2 - self._BORDER, top + height / 2 - self._BORDER
            place = next(
                (
                    at
                    for box, at in places.items()
                    if box[0] <= x < box[2] and box[1] <= y < box[3]
                ),
                None,
            )
            if word.strip() and place in written:
                words.setdefault(place, []).append(word.strip())
                if float(certainty) < self._CERTAIN:
                    unsure.add(place)
        for row, column in written:
            place = (row, column)
            certain = place in words and place not in unsure
            texts[row][column] = " ".join(words[place]) if certain else None
        return texts

    def _call(self, function, *args, **kwargs):
        """Run pytesseract against this service's binary, then restore its default."""
        import pytesseract

        module = pytesseract.pytesseract
        previous = module.tesseract_cmd
        module.tesseract_cmd = self._command
        try:
            return function(*args, **kwargs)
        finally:
            module.tesseract_cmd = previous
