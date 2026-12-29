"""LayoutReader (LayoutLMv3), run locally through Transformers."""

import asyncio
from collections import defaultdict
from importlib import import_module
from pathlib import Path


class LayoutReaderService:
    """Rank boxes with a locally installed LayoutReader model.

    raggae ships no weights. Download a LayoutReader checkpoint yourself (for
    example hantian/layoutreader, licensed CC-BY-NC-SA-4.0: non-commercial)
    and pass its local directory; nothing is downloaded at run time. The model
    reads box positions only, not text, at most 510 boxes at a time, and was
    trained on left-to-right documents.
    """

    max_boxes = 510
    # LayoutReader's input: a start token, one unknown-word token per box, an end token.
    _START, _BOX, _END = 0, 3, 2

    def __init__(self, *, model_path: str | Path, device: str = "cpu") -> None:
        path = Path(model_path).resolve(strict=True)
        if not path.is_dir():
            raise ValueError("model_path must be a local model directory")
        try:
            transformers = import_module("transformers")
        except ImportError as error:
            raise ImportError(
                "LayoutReader requires: pip install 'raggae[layout-layoutreader]'"
            ) from error
        self._model = transformers.LayoutLMv3ForTokenClassification.from_pretrained(
            str(path), local_files_only=True, trust_remote_code=False
        )
        self._model.to(device).eval()
        self._device = device

    async def rank_async(
        self, boxes: tuple[tuple[int, int, int, int], ...]
    ) -> tuple[int, ...]:
        """``rank``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.rank, boxes)

    def rank(self, boxes: tuple[tuple[int, int, int, int], ...]) -> tuple[int, ...]:
        if not boxes:
            return ()
        if len(boxes) > self.max_boxes:
            raise ValueError(f"LayoutReader reads at most {self.max_boxes} boxes")
        torch = import_module("torch")
        count = len(boxes)
        inputs = {
            "input_ids": torch.tensor(
                [[self._START] + [self._BOX] * count + [self._END]], device=self._device
            ),
            "bbox": torch.tensor(
                [[[0, 0, 0, 0], *(list(box) for box in boxes), [0, 0, 0, 0]]],
                device=self._device,
            ),
            "attention_mask": torch.ones(
                (1, count + 2), dtype=torch.long, device=self._device
            ),
        }
        with torch.inference_mode():
            scores = self._model(**inputs).logits[0].tolist()
        return self._positions(scores, count)

    @staticmethod
    def _positions(scores: list[list[float]], count: int) -> tuple[int, ...]:
        """Turn LayoutReader's scores into each box's reading position.

        Row i+1 scores box i at each position. Every box takes its best position;
        when boxes clash, the one scoring that position highest keeps it and the
        others move to their next best. A position once taken stays taken, so this
        always ends with each box in its own position.
        """
        rows = [row[:count] for row in scores[1 : count + 1]]
        candidates = [sorted(range(count), key=row.__getitem__) for row in rows]
        chosen = [candidate.pop() for candidate in candidates]
        while True:
            holders: dict[int, list[int]] = defaultdict(list)
            for box, position in enumerate(chosen):
                holders[position].append(box)
            clashes = {
                position: boxes for position, boxes in holders.items() if len(boxes) > 1
            }
            if not clashes:
                return tuple(chosen)
            for position, boxes in clashes.items():
                ranked = sorted(
                    boxes, key=lambda box: rows[box][position], reverse=True
                )
                for box in ranked[1:]:
                    chosen[box] = candidates[box].pop()
