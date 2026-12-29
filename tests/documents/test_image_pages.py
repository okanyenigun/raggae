"""An image file with several pages: each page is read as it is, with nothing of another page."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image, ImageCms, TiffImagePlugin

from raggae.documents.image_extractor import PillowImageExtractor
from raggae.documents.layout_analysis import LayoutDetection, VisualLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.shared.image_pages import seek_page
from raggae.documents.text_reader import OcrTextReader

ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
RED, GREEN, BLUE = (200, 30, 30), (30, 160, 30), (30, 30, 200)


def tiff(*pages):
    """A TIFF file of pages given as (mode, colour, save options)."""
    output = BytesIO()
    with TiffImagePlugin.AppendingTiffWriter(output) as writer:
        for mode, color, options in pages:
            image = Image.new("RGB", (40, 30), color).convert(mode, palette=Image.Palette.ADAPTIVE)
            image.save(writer, format="TIFF", **options)
            writer.newFrame()
    return output.getvalue()


# A page with a palette, a colour profile and a resolution, between two pages without any.
MIXED = tiff(("RGB", RED, {}), ("P", GREEN, {"dpi": (300, 300), "icc_profile": ICC}), ("RGB", BLUE, {}))


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 0, 1)])
@pytest.mark.parametrize("counted", [False, True])
def test_a_page_has_only_its_own_palette_profile_and_resolution(order, counted):
    with Image.open(BytesIO(MIXED)) as image:
        assert not counted or image.n_frames == 3
        for index in order:
            seek_page(image, index)
            image.load()
            assert image.convert("RGB").getpixel((5, 5)) == (RED, GREEN, BLUE)[index]
            assert ("dpi" in image.info, "icc_profile" in image.info) == (index == 1, index == 1)


def test_a_resolution_without_a_unit_is_not_dots_per_inch():
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[282], tags[283], tags[296] = 2.0, 1.0, 1
    data = tiff(("RGB", RED, {"dpi": (300, 300)}), ("RGB", BLUE, {"tiffinfo": tags}))
    with Image.open(BytesIO(data)) as image:
        seek_page(image, 1)
        assert "dpi" not in image.info


def test_a_frame_of_an_animation_is_reached_too():
    frames = [Image.new("RGB", (40, 30), color) for color in (RED, GREEN)]
    with BytesIO() as output:
        frames[0].save(output, "GIF", save_all=True, append_images=frames[1:], duration=50)
        with Image.open(BytesIO(output.getvalue())) as image:
            seek_page(image, 1)
            assert image.info["duration"] == 50 and image.convert("RGB").getpixel((5, 5))[1] > 100


class Service:
    """Stand-in OCR service and layout model: names the page's colour, and finds one picture on each page."""

    def recognize(self, image):
        return {RED: "red", GREEN: "green", BLUE: "blue"}[image.convert("RGB").getpixel((5, 5))]

    async def recognize_async(self, image):
        return self.recognize(image)

    def detect(self, image):
        return (LayoutDetection(kind="image", bbox=(0, 0, image.width, image.height)),)

    async def detect_async(self, image):
        return self.detect(image)


def test_every_stage_reads_each_page():
    pictures = PillowImageExtractor().extract(MIXED)
    assert pictures.outcome == "success" and [image.page_index for image in pictures.images] == [0, 1, 2]
    for index, picture in enumerate(pictures.images):
        with Image.open(BytesIO(picture.data)) as image:
            assert image.convert("RGB").getpixel((5, 5)) == (RED, GREEN, BLUE)[index]
            assert ("icc_profile" in image.info) == (index == 1)
    text = OcrTextReader(service=Service()).read(MIXED)
    assert [block.text for block in text.blocks] == ["red", "green", "blue"]
    layout = VisualLayoutAnalyzer(service=Service()).analyze(MIXED)
    assert layout.outcome == "success" and len(layout.surfaces) == len(layout.regions) == 3
    assert len(PillowImageExtractor().extract(MIXED, layout=layout).images) == 3


@pytest.mark.parametrize("asynchronous", [False, True])
def test_the_pipeline_takes_every_page_of_a_tiff(tmp_path, asynchronous):
    path = tmp_path / "pages.tiff"
    path.write_bytes(MIXED)
    pipeline = DocumentPipeline()
    result = asyncio.run(pipeline.run_async(path)) if asynchronous else pipeline.run(path)
    assert result.normalization is not None and result.normalization.outcome != "failed"
    assert result.images is not None and [image.page_index for image in result.images.images] == [0, 1, 2]
    assert result.contents
