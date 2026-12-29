"""Services that read a whole table at once: LLMOcrService and TesseractOcrService."""

import asyncio
import json
import shutil

import pytest
from PIL import Image, ImageDraw, ImageFont

from raggae.documents.text_reader import LLMOcrService, TableOcrService, TesseractOcrService

ROWS = [["Item", "Count"], ["Boats", "12"], ["Rafts", "345"]]
# Two columns of 300 and three rows of 80 pixels.
CELLS = [[(c * 300, r * 80, (c + 1) * 300, (r + 1) * 80) for c in range(2)] for r in range(3)]


def table(rows=ROWS):
    image = Image.new("RGB", (601, 241), "white")
    pen = ImageDraw.Draw(image)
    for boxes, texts in zip(CELLS, rows):
        for box, words in zip(boxes, texts):
            pen.rectangle(box, outline="black", width=3)
            pen.text((box[0] + 20, box[1] + 18), words, fill="black", font=ImageFont.load_default(28))
    return image


# LLM ------------------------------------------------------------------------


def llm(asynchronous, content, sent, status="completed"):
    """A service built by real hiyal and the OpenAI SDK, with only the HTTP layer replaced."""
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("hiyal.models")

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 0, "status": status, "model": "gpt-5.5",
            "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant", "content": [content]}],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    http = httpx2.AsyncClient if asynchronous else httpx2.Client
    return LLMOcrService(
        provider="openai", model="gpt-5.5", api_key="test", max_retries=0, asynchronous=asynchronous,
        prompt="Only for texts.", client_options={"http_client": http(transport=httpx2.MockTransport(answer))},
    )


def read(service, asynchronous):
    if asynchronous:
        return asyncio.run(service.recognize_table_async(table(), CELLS))
    return service.recognize_table(table(), CELLS)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_table_is_one_call_with_its_size_and_a_strict_answer(asynchronous):
    sent = []
    service = llm(asynchronous, {"type": "output_text", "text": json.dumps({"rows": ROWS}), "annotations": []}, sent)
    assert isinstance(service, TableOcrService)
    assert read(service, asynchronous) == ROWS
    (request,) = sent
    body = json.dumps(request)
    assert "one table with 3 rows and 2 columns" in body and "Only for texts." not in body
    assert "data:image/png;base64," in body
    form = request["text"]["format"]
    assert form["type"] == "json_schema" and form["strict"] is True
    assert list(form["schema"]["properties"]) == ["rows"]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "content, status",
    [
        ({"type": "refusal", "refusal": "I cannot read this."}, "completed"),
        ({"type": "output_text", "text": '{"rows": [["Item", "Co', "annotations": []}, "incomplete"),
        ({"type": "output_text", "text": "Item, Count", "annotations": []}, "completed"),
    ],
)
def test_an_answer_that_is_no_table_raises(asynchronous, content, status):
    with pytest.raises((RuntimeError, ValueError)):
        read(llm(asynchronous, content, [], status), asynchronous)


# Tesseract ------------------------------------------------------------------


needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")


@needs_tesseract
@pytest.mark.parametrize("asynchronous", [False, True])
def test_tesseract_reads_a_table_in_one_run(asynchronous):
    pytest.importorskip("pytesseract")
    service = TesseractOcrService(language="eng")
    assert isinstance(service, TableOcrService)
    assert read(service, asynchronous) == ROWS


@needs_tesseract
def test_a_cell_tesseract_is_unsure_of_or_misses_is_unread(monkeypatch):
    pytesseract = pytest.importorskip("pytesseract")
    service = TesseractOcrService(language="eng")
    sheets = []

    def words(sheet, **settings):
        sheets.append(sheet.copy())
        # (word, certainty, column, row, how far right in the cell); lines without a word have certainty -1.
        found = [("", -1, 0, 0, 0), ("Item", 95, 0, 0, 20), ("Two", 90, 0, 1, 20), ("boats", 91, 0, 1, 120), ("Z", 74, 1, 1, 20), ("345", 75, 1, 2, 20)]
        return {
            "text": [w[0] for w in found], "conf": [w[1] for w in found],
            "left": [40 + w[2] * 300 + w[4] for w in found], "top": [40 + w[3] * 80 + 20 for w in found],
            "width": [60] * len(found), "height": [30] * len(found),
        }

    monkeypatch.setattr(pytesseract, "image_to_data", words)
    rows = [["Item", "Count"], ["Two boats", "2"], ["", "345"]]
    # "Count" is written but not found, "Z" is not certain, and the cell below "Two boats" is empty.
    assert service.recognize_table(table(rows), CELLS) == [["Item", None], ["Two boats", None], ["", "345"]]
    # The table's lines are not on the picture Tesseract gets.
    assert [sheets[0].getpixel((x, 60)) for x in (40, 340, 341)] == [(255, 255, 255)] * 3


@needs_tesseract
def test_a_merged_cell_is_written_at_its_first_place():
    pytest.importorskip("pytesseract")
    wide = (0, 0, 600, 80)
    image = table([["", ""], *ROWS[1:]])
    pen = ImageDraw.Draw(image)
    pen.rectangle((5, 5, 595, 75), fill="white")
    pen.text((200, 18), "Equipment", fill="black", font=ImageFont.load_default(28))
    read_ = TesseractOcrService(language="eng").recognize_table(image, [[wide, wide], *CELLS[1:]])
    assert read_ == [["Equipment", ""], *ROWS[1:]]
