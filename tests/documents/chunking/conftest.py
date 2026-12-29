"""Unified documents to chunk, built through the real unifier with a stand-in captioner."""

import re

from raggae.documents.image_extractor.models import ExtractedImage
from raggae.documents.sequencing import ContentSequence, SequenceItem
from raggae.documents.text_reader.models import TextBlock
from raggae.documents.unification import ContentUnifier


class Captioner:
    """Stand-in captioning service with fixed descriptions."""

    def describe_image(self, image, *, caption=None):
        return "A sun lamp standing on a lawn."

    def describe_table(self, table):
        return "Parts of the lamp."

    async def describe_image_async(self, image, *, caption=None):
        return self.describe_image(image)

    async def describe_table_async(self, table):
        return self.describe_table(table)

    def describe_columns(self, summary):
        return "Parts of the lamp.", {}

    async def describe_columns_async(self, summary):
        return self.describe_columns(summary)


def text(words, region, page=0):
    return SequenceItem(kind="text", content=TextBlock(text=words, page_index=page, region_id=region), source="text_reader_test")


def image(region, page=0):
    return SequenceItem(kind="image", source="image_extractor_test", content=ExtractedImage(
        data=b"\x89PNG\r\n\x1a\nphoto", media_type="image/png", width=4, height=3, page_index=page,
        region_id=region, method="original",
    ))


def unified(*items, document_id: str | None = "field_report.pdf"):
    return ContentUnifier(Captioner()).unify(ContentSequence(items=items), document_id=document_id)


LAMP = (
    text("The lamp was installed in March.", "r1"),
    image("r2"),
    text("It has needed one new cable since.", "r3", page=1),
)


def regions(content):
    return [origin.region_id for origin in content.metadata.origins]


class Words:
    """Stand-in tokenizer: every run of non-space characters is one token."""

    def token_starts(self, text):
        return [match.start() for match in re.finditer(r"\S+", text)]

    def count(self, text):
        return len(re.findall(r"\S+", text))


class OneMore(Words):
    """Counts one token more for a text on its own than inside the document."""

    def count(self, text):
        return super().count(text) + 1
