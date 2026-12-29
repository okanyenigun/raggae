"""Image and table descriptions through a captioning service, without network."""

import asyncio
from io import BytesIO
import json
import subprocess
import sys
from types import SimpleNamespace

from PIL import Image
import pytest

from raggae.documents.image_extractor.models import ExtractedImage
from raggae.documents.table_extractor.models import ExtractedTable, TableCell
from raggae.documents.unification import CaptioningService, LLMCaptioner
from raggae.llm import hiyal as adapter
from raggae.prompts import PromptHub


def picture(media_type="image/png", format_="PNG"):
    with BytesIO() as output:
        Image.new("RGB", (4, 3), "orange").save(output, format=format_)
        data = output.getvalue()
    return ExtractedImage(data=data, media_type=media_type, width=4, height=3, page_index=0, method="original")


TABLE = ExtractedTable(
    cells=(TableCell(row=0, column=0, text="Part"), TableCell(row=0, column=1, text="Replaced")),
    row_count=1, column_count=2, page_index=0, method="declared",
)


def response(text="A description.", *, status="completed", refusal=None):
    messages = []
    if refusal is not None:
        messages.append(SimpleNamespace(content=SimpleNamespace(content_type="refusal", text=refusal)))
    return SimpleNamespace(text=text, status=status, messages=messages)


class Client:
    """Stand-in hiyal client: records each request and returns a set response."""

    def __init__(self, reply=None):
        self.reply = reply or response()
        self.requests = []

    def query(self, **request):
        self.requests.append(request)
        return self.reply

    async def query_async(self, **request):
        self.requests.append(("async", request))
        return self.reply


@pytest.fixture
def hiyal(monkeypatch):
    """Stand-in for hiyal: LLM builds a recording client; UserPrompt and Image are plain records."""
    fake = SimpleNamespace(
        UserPrompt=lambda text, images: {"text": text, "images": images},
        Image=lambda data, mime_type: {"data": data, "mime_type": mime_type},
        settings=[], clients=[],
    )

    def build(**settings):
        fake.settings.append(settings)
        fake.clients.append(Client())
        return fake.clients[-1]

    fake.LLM = build
    monkeypatch.setattr(adapter, "import_module", lambda name: fake)
    return fake


def test_service_and_stand_ins_satisfy_the_protocol():
    assert isinstance(LLMCaptioner(llm=Client()), CaptioningService)

    class Fixed:
        def describe_image(self, image, *, caption=None):
            return "a picture"

        def describe_table(self, table):
            return "a table"

        async def describe_image_async(self, image, *, caption=None):
            return "a picture"

        async def describe_table_async(self, table):
            return "a table"

        def describe_columns(self, summary):
            return "a table", {}

        async def describe_columns_async(self, summary):
            return self.describe_columns(summary)

    assert isinstance(Fixed(), CaptioningService)

    class SyncOnly:
        def describe_image(self, image, *, caption=None):
            return "a picture"

        def describe_table(self, table):
            return "a table"

    assert not isinstance(SyncOnly(), CaptioningService)


def test_the_client_is_built_from_the_llm_settings(hiyal):
    captioner = LLMCaptioner(
        provider="openai", model="gpt-5-mini", thinking_effort="low", asynchronous=False,
        table_prompt="Count the rows.",
    )
    assert hiyal.settings == [{"provider": "openai", "model": "gpt-5-mini", "thinking_effort": "low", "asynchronous": False}]
    assert captioner.describe_table(TABLE) == "A description."
    assert hiyal.clients[0].requests == [{"user_prompt": f"Count the rows.\n\n{TABLE.to_html()}"}]


@pytest.mark.parametrize("arguments,message", [
    ({}, "LLM's settings"),
    ({"llm": Client(), "model": "gpt-5-mini"}, "not both; unexpected with llm=: model"),
    ({"llm": object()}, "hiyal client"),
])
def test_the_llm_is_given_once_and_must_be_able_to_query(arguments, message):
    with pytest.raises(TypeError, match=message):
        LLMCaptioner(**arguments)


def test_an_image_is_sent_with_the_pinned_image_prompt(hiyal):
    client = Client(response("  A sun lamp on a lawn.  "))
    image = picture()
    assert LLMCaptioner(llm=client).describe_image(image) == "A sun lamp on a lawn."
    assert client.requests == [{
        "user_prompt": {
            "text": PromptHub().get("caption.image", "v1").text,
            "images": [{"data": image.data, "mime_type": "image/png"}],
        },
    }]


def test_a_tiff_is_converted_to_png_before_sending(hiyal):
    client = Client()
    LLMCaptioner(llm=client).describe_image(picture("image/tiff", "TIFF"))
    sent = client.requests[0]["user_prompt"]["images"][0]
    assert sent["mime_type"] == "image/png"
    with Image.open(BytesIO(sent["data"])) as decoded:
        assert decoded.format == "PNG" and decoded.size == (4, 3)


def test_a_table_is_sent_as_html_after_the_pinned_table_prompt():
    client = Client(response("Parts and how often they were replaced."))
    assert LLMCaptioner(llm=client).describe_table(TABLE) == "Parts and how often they were replaced."
    assert client.requests == [{"user_prompt": f"{PromptHub().get('caption.table', 'v1').text}\n\n{TABLE.to_html()}"}]


@pytest.mark.parametrize("limit,error", [(0, ValueError), (True, TypeError), ("10", TypeError)])
def test_a_bad_row_limit_is_a_caller_error(limit, error):
    with pytest.raises(error, match="max_table_rows"):
        LLMCaptioner(llm=Client(), max_table_rows=limit)


def test_custom_prompts_replace_the_hub_prompts(hiyal):
    client = Client()
    service = LLMCaptioner(llm=client, image_prompt="Name the colour.", table_prompt="Count the rows.")
    service.describe_image(picture())
    service.describe_table(TABLE)
    assert client.requests[0]["user_prompt"]["text"] == "Name the colour."
    assert client.requests[1]["user_prompt"].startswith("Count the rows.\n\n<table>")


def test_async_methods_use_the_async_query(hiyal):
    client = Client(response("Async description."))
    service = LLMCaptioner(llm=client)
    assert asyncio.run(service.describe_image_async(picture())) == "Async description."
    assert asyncio.run(service.describe_table_async(TABLE)) == "Async description."
    assert [kind for kind, _ in client.requests] == ["async", "async"]


@pytest.mark.parametrize("reply,message", [
    (response("", refusal="I can't help with that."), "refused to describe the table: I can't help with that."),
    (response("", refusal=""), "refused to describe the table."),
    (response("A sun", status="incomplete"), "incomplete"),
    (response("   "), "no table description"),
    (response(None), "no table description"),
])
def test_failures_raise_instead_of_returning_an_empty_description(reply, message):
    with pytest.raises(RuntimeError, match=message):
        LLMCaptioner(llm=Client(reply)).describe_table(TABLE)


@pytest.mark.parametrize("prompts,error", [
    ({"image_prompt": 1}, TypeError),
    ({"table_prompt": "   "}, ValueError),
])
def test_bad_prompts_are_caller_errors(prompts, error):
    with pytest.raises(error):
        LLMCaptioner(llm=Client(), **prompts)


def test_wrong_content_types_are_caller_errors(hiyal):
    service = LLMCaptioner(llm=Client())
    with pytest.raises(TypeError, match="ExtractedImage"):
        service.describe_image(TABLE)
    with pytest.raises(TypeError, match="ExtractedTable"):
        service.describe_table(picture())


def test_a_missing_hiyal_names_its_extra(monkeypatch):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(adapter, "import_module", missing)
    with pytest.raises(ImportError, match="llm-hiyal"):
        LLMCaptioner(provider="openai", model="gpt-5-mini")
    with pytest.raises(ImportError, match="llm-hiyal"):
        LLMCaptioner(llm=Client()).describe_image(picture())


def test_package_import_does_not_load_hiyal_or_providers():
    code = '''
import sys
from raggae.documents.unification import LLMCaptioner
assert not any(name.split('.')[0] in ('hiyal', 'openai', 'anthropic') for name in sys.modules)
'''
    subprocess.run([sys.executable, "-c", code], check=True)


def test_through_real_hiyal_with_the_openai_http_mocked():
    """The client built by real hiyal and the OpenAI SDK, with only the HTTP layer replaced."""
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("hiyal.models")
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": "gpt-5.5",
            "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": "An orange square.", "annotations": []}]}],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    captioner = LLMCaptioner(
        provider="openai", model="gpt-5.5", api_key="test", max_retries=0,
        client_options={"http_client": httpx2.Client(transport=httpx2.MockTransport(answer))},
    )
    assert captioner.describe_image(picture("image/tiff", "TIFF")) == "An orange square."
    parts = sent[0]["input"][0]["content"]
    assert [part["type"] for part in parts] == ["input_text", "input_image"]
    assert parts[0]["text"] == PromptHub().get("caption.image", "v1").text
    assert parts[1]["image_url"].startswith("data:image/png;base64,")
