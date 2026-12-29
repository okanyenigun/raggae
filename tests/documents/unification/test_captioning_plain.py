"""LLMCaptioner also describes plain inputs: an image's path, bytes or PIL image; a table's rows or text."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image

from raggae.documents.unification import LLMCaptioner
from raggae.prompts import PromptHub
from tests.documents.unification.test_captioning import Client, hiyal, picture  # noqa: F401

pytestmark = pytest.mark.usefixtures("hiyal")
TABLE_PROMPT = PromptHub().get("caption.table", "v1").text


def encoded(format_):
    with BytesIO() as output:
        Image.new("RGB", (4, 3), "orange").save(output, format=format_)
        return output.getvalue()


def sent_image(client):
    (image,) = client.requests[-1]["user_prompt"]["images"]
    return image


@pytest.mark.parametrize("form", ["path", "str", "bytes", "pil"])
def test_an_image_can_be_given_as_a_path_bytes_or_a_pil_image(tmp_path, form):
    data = encoded("JPEG")
    path = tmp_path / "photo.jpg"
    path.write_bytes(data)
    image = {"path": path, "str": str(path), "bytes": data, "pil": Image.open(BytesIO(data))}[form]
    client = Client()
    assert LLMCaptioner(llm=client).describe_image(image) == "A description."
    sent = sent_image(client)
    if form == "pil":
        assert sent["mime_type"] == "image/png" and sent["data"].startswith(b"\x89PNG")
    else:
        assert (sent["mime_type"], sent["data"]) == ("image/jpeg", data)


def test_an_image_the_model_cannot_take_is_sent_as_png_and_matches_an_extracted_one():
    tiff = encoded("TIFF")
    client = Client()
    LLMCaptioner(llm=client).describe_image(tiff)
    assert sent_image(client)["mime_type"] == "image/png"
    extracted = Client()
    LLMCaptioner(llm=extracted).describe_image(picture())
    plain = Client()
    LLMCaptioner(llm=plain).describe_image(picture().data)
    assert plain.requests == extracted.requests


def test_rows_become_a_table_with_the_first_row_as_its_header():
    client = Client()
    captioner = LLMCaptioner(llm=client)
    captioner.describe_table([["Part", "Price"], ["Pump", 92], ["Filter", None]])
    prompt = client.requests[-1]["user_prompt"]
    assert prompt.startswith(TABLE_PROMPT)
    assert "<th>Part</th><th>Price</th>" in prompt and "<td>Pump</td><td>92</td>" in prompt
    captioner.describe_table([["Part", "Price"], ["Pump", 92]], header=False)
    assert "<th>" not in client.requests[-1]["user_prompt"]


def test_table_text_is_sent_as_written():
    client = Client()
    markdown = "| Part | Price |\n|---|---|\n| Pump | 92 |"
    LLMCaptioner(llm=client).describe_table(markdown)
    assert client.requests[-1]["user_prompt"] == f"{TABLE_PROMPT}\n\n{markdown}"


def test_the_async_methods_take_the_same_plain_inputs():
    client = Client()
    captioner = LLMCaptioner(llm=client)
    assert asyncio.run(captioner.describe_image_async(encoded("PNG"))) == "A description."
    assert asyncio.run(captioner.describe_table_async([["Part"], ["Pump"]])) == "A description."
    assert [request[0] for request in client.requests] == ["async", "async"]


@pytest.mark.parametrize("call,error", [
    (lambda c: c.describe_image(42), TypeError),
    (lambda c: c.describe_table(42), TypeError),
    (lambda c: c.describe_table(["Part", "Price"]), TypeError),
    (lambda c: c.describe_table("  "), ValueError),
    (lambda c: c.describe_table([[], []]), ValueError),
])
def test_bad_plain_inputs_are_caller_errors(call, error):
    with pytest.raises(error):
        call(LLMCaptioner(llm=Client()))


def test_a_pictures_caption_is_sent_with_it():
    prompt = PromptHub().get("caption.image", "v1").text
    client = Client()
    captioner = LLMCaptioner(llm=client)
    captioner.describe_image(picture(), caption=" Figure 1:\n A lamp ")
    captioner.describe_image(picture(), caption="  ")
    asyncio.run(captioner.describe_image_async(picture(), caption="Figure 1: A lamp"))
    asked = [(request[1] if isinstance(request, tuple) else request)["user_prompt"]["text"] for request in client.requests]
    assert asked == [with_it := f"{prompt}\n\nThe image's caption in the document: Figure 1: A lamp", prompt, with_it]
    with pytest.raises(TypeError, match="caption"):
        captioner.describe_image(picture(), caption=1)
