"""PaddleOcrService: local PP-OCR detection + recognition, never downloading."""

import builtins

import pytest

from raggae.documents.text_reader import PaddleOcrService


def fake_model(folder):
    folder.mkdir(parents=True)
    (folder / "inference.yml").write_text("Global: {}\n")
    return folder


# Configuration ----------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs,error",
    [
        ({"detection_model_dir": None}, TypeError),
        ({"detection_model_dir": "/no/such/folder"}, ValueError),
        ({"recognition_model_dir": 3}, TypeError),
        ({"detection_model_name": ""}, ValueError),
        ({"recognition_model_name": None}, ValueError),
        ({"device": " "}, ValueError),
    ],
)
def test_configuration_is_validated(tmp_path, kwargs, error):
    base = {
        "detection_model_dir": fake_model(tmp_path / "det"),
        "recognition_model_dir": fake_model(tmp_path / "rec"),
    }
    with pytest.raises(error):
        PaddleOcrService(**{**base, **kwargs})


def test_a_folder_without_inference_yml_is_not_a_model(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="inference.yml"):
        PaddleOcrService(detection_model_dir=empty, recognition_model_dir=empty)


def test_model_folders_are_required():
    with pytest.raises(TypeError):
        PaddleOcrService()  # type: ignore[call-arg]


def test_unusable_model_folders_are_a_configuration_error(tmp_path):
    pytest.importorskip("paddleocr", reason="Install raggae[text-paddle]")
    with pytest.raises(ValueError, match="not a usable PaddleOCR"):
        PaddleOcrService(
            detection_model_dir=fake_model(tmp_path / "det"),
            recognition_model_dir=fake_model(tmp_path / "rec"),
        )


def test_missing_backend_has_an_install_hint(tmp_path, monkeypatch):
    real_import = builtins.__import__

    def without_paddle(name, *args, **kwargs):
        if name == "paddleocr" or name.startswith("paddleocr."):
            raise ImportError("no paddleocr")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_paddle)
    with pytest.raises(ImportError, match=r"raggae\[text-paddle\]"):
        PaddleOcrService(
            detection_model_dir=fake_model(tmp_path / "det"),
            recognition_model_dir=fake_model(tmp_path / "rec"),
        )


# Line assembly (no model needed) -----------------------------------------------


@pytest.mark.parametrize(
    "texts,boxes,expected",
    [
        (
            ["Purchase", "report"],
            [(1, 1, 244, 51), (259, 4, 414, 54)],
            "Purchase report",
        ),
        (
            ["Shipping", "labels", "Cost: 90", "USD"],
            [
                (2, 0, 199, 52),
                (204, 1, 335, 44),
                (2, 53, 194, 103),
                (197, 56, 304, 101),
            ],
            "Shipping labels\nCost: 90 USD",
        ),
        # Boxes arrive out of order and a line is slightly skewed.
        (
            ["world", "Hello", "Second"],
            [(120, 8, 200, 40), (0, 0, 100, 34), (0, 60, 150, 95)],
            "Hello world\nSecond",
        ),
        # Two columns side by side share each band and are read across.
        (
            ["Left one", "Right one", "Left two", "Right two"],
            [(0, 0, 100, 30), (300, 2, 420, 31), (0, 40, 100, 70), (300, 41, 420, 71)],
            "Left one Right one\nLeft two Right two",
        ),
        # Empty recognitions are dropped; nothing recognized gives "".
        (
            ["", "  ", "Kept"],
            [(0, 0, 10, 10), (0, 20, 10, 30), (0, 40, 50, 60)],
            "Kept",
        ),
        ([], [], ""),
    ],
)
def test_boxes_are_rebuilt_into_lines(texts, boxes, expected):
    assert PaddleOcrService._lines(texts, boxes) == expected
