"""LLMOcrService with a stand-in client, and once through real hiyal without network."""

import asyncio
import json
import subprocess
import sys
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.text_reader import DocumentTextReader, FindingCode, LLMOcrService, OcrService, OcrTextReader
from raggae.llm import hiyal as adapter
from raggae.prompts import PromptHub
from tests.documents.text_reader.test_ocr import codes, picture, png, tiff

PROMPT = PromptHub().get("ocr.transcription", "v1").text


def response(text="Bread 3.20", *, status="completed", refusal=None):
    content = SimpleNamespace(content_type="refusal", text=refusal)
    return SimpleNamespace(text=text, status=status, messages=[SimpleNamespace(content=content)] if refusal else [])


class Client:
    """Stand-in hiyal client: records each request and gives the replies in turn, the last one again."""

    def __init__(self, *replies):
        self.replies, self.requests, self.awaited = list(replies) or [response()], [], 0

    def query(self, *, user_prompt):
        self.requests.append(user_prompt)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    async def query_async(self, *, user_prompt):
        self.awaited += 1
        return self.query(user_prompt=user_prompt)


@pytest.fixture(autouse=True)
def hiyal(request, monkeypatch):
    """Plain records instead of hiyal's prompts, and an LLM that records its settings."""
    if "real_hiyal" in request.node.name:
        return None
    fake = SimpleNamespace(
        UserPrompt=lambda text, images: SimpleNamespace(text=text, images=images),
        Image=lambda data, mime_type: SimpleNamespace(data=data, mime_type=mime_type),
        settings=[],
    )
    fake.LLM = lambda **settings: fake.settings.append(settings) or Client()
    monkeypatch.setattr(adapter, "import_module", lambda name: fake)
    return fake


def test_the_image_is_sent_as_png_with_the_pinned_prompt():
    client = Client(response("  Bread 3.20\nMilk 2.90 \n"))
    service = LLMOcrService(llm=client)
    assert isinstance(service, OcrService) and service.prompt == PROMPT
    assert service.recognize(Image.new("RGB", (40, 30), "orange")) == "Bread 3.20\nMilk 2.90"
    request, = client.requests
    sent, = request.images
    assert request.text == PROMPT and sent.mime_type == "image/png"
    with Image.open(BytesIO(sent.data)) as image:
        assert (image.format, image.size, image.getpixel((0, 0))) == ("PNG", (40, 30), (255, 165, 0))


def test_the_client_is_built_from_the_settings_and_the_prompt_can_be_replaced(hiyal):
    service = LLMOcrService(provider="openai", model="gpt-5-mini", prompt="Read the prices.")
    assert hiyal.settings == [{"provider": "openai", "model": "gpt-5-mini"}]
    assert service.prompt == "Read the prices."


@pytest.mark.parametrize("arguments, error, message", [
    ({}, TypeError, "LLM's settings"),
    ({"llm": Client(), "model": "gpt-5-mini"}, TypeError, "not both"),
    ({"llm": object()}, TypeError, "hiyal client"),
    ({"llm": Client(), "prompt": 3}, TypeError, "prompt"),
    ({"llm": Client(), "prompt": "  "}, ValueError, "blank"),
])
def test_wrong_arguments_are_refused(arguments, error, message):
    with pytest.raises(error, match=message):
        LLMOcrService(**arguments)


@pytest.mark.parametrize("text", ["", "  \n", None])
def test_an_image_without_text_gives_an_empty_text(text):
    assert LLMOcrService(llm=Client(response(text))).recognize(picture("")) == ""
    result = OcrTextReader(service=LLMOcrService(llm=Client(response(text)))).read(png(picture("")))
    assert result.outcome == "success" and not result.blocks
    assert codes(result) == [(FindingCode.EMPTY, None, 0)]


@pytest.mark.parametrize("reply, message", [
    (response(refusal="Not allowed"), "refused to transcribe the image: Not allowed"),
    (response("Bread 3", status="incomplete"), "incomplete"),
])
def test_a_refusal_or_a_cut_answer_raises(reply, message):
    with pytest.raises(RuntimeError, match=message):
        LLMOcrService(llm=Client(reply)).recognize(picture("Bread"))


def test_one_failed_page_does_not_lose_the_others():
    client = Client(response("first"), response("sec", status="incomplete"), response("third"))
    result = OcrTextReader(service=LLMOcrService(llm=client)).read(tiff(*(picture(t) for t in "abc")))
    assert result.outcome == "partial"
    assert [(b.text, b.page_index, b.method) for b in result.blocks] == [("first", 0, "ocr"), ("third", 2, "ocr")]
    assert codes(result) == [(FindingCode.OCR_FAILED, None, 1)]


def test_read_async_awaits_the_client():
    client = Client()
    result = asyncio.run(OcrTextReader(service=LLMOcrService(llm=client)).read_async(png(picture("Bread"))))
    assert [b.text for b in result.blocks] == ["Bread 3.20"] and client.awaited == 1


def test_an_image_gives_its_text_in_the_pipeline(tmp_path):
    path = tmp_path / "receipt.png"
    path.write_bytes(png(picture("Bread 3.20")))
    reader = DocumentTextReader(readers={"image": OcrTextReader(service=LLMOcrService(llm=Client()))})
    content, = DocumentPipeline(text_reader=reader, image_extractor=False).run(path).contents
    assert content.text == "Bread 3.20" and not content.metadata.assets


def test_importing_it_does_not_load_hiyal_or_providers():
    code = (
        "import sys\nfrom raggae.documents.text_reader import LLMOcrService\n"
        "assert not any(n.split('.')[0] in ('hiyal', 'openai', 'anthropic') for n in sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_through_real_hiyal_with_the_openai_http_mocked(asynchronous):
    """The client built by real hiyal and the OpenAI SDK, with only the HTTP layer replaced."""
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("hiyal.models")
    sent, texts = [], ["Bread 3.20", ""]

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": "gpt-5.5",
            "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": texts.pop(0), "annotations": []}]}],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    http = httpx2.AsyncClient if asynchronous else httpx2.Client
    service = LLMOcrService(
        provider="openai", model="gpt-5.5", api_key="test", max_retries=0, asynchronous=asynchronous,
        client_options={"http_client": http(transport=httpx2.MockTransport(answer))},
    )

    async def both():
        return [await service.recognize_async(picture("Bread")), await service.recognize_async(picture(""))]

    found = asyncio.run(both()) if asynchronous else [service.recognize(picture("Bread")), service.recognize(picture(""))]
    assert found == ["Bread 3.20", ""]
    text, image = sent[0]["input"][0]["content"]
    assert text["text"] == PROMPT and image["image_url"].startswith("data:image/png;base64,")
