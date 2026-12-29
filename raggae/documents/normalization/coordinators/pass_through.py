"""The normalizer of a pipeline that skips normalization: it only makes text files plain UTF-8."""

from .normalizer import DocumentNormalizer
from ..base import NormalizationWorker
from ..text_encoding import StrictTextEncodingNormalizer

TEXT_FORMATS = frozenset({"txt", "md", "json", "jsonl", "csv", "html"})


class PassThroughDocumentNormalizer(DocumentNormalizer):
    """Hand the document on as it is, except a text file that is not plain UTF-8.

    ``DocumentPipeline(normalizer=False)`` uses it. The later stages read text
    files as plain UTF-8, so a text file in another encoding, or with a byte
    order mark, is converted by ``StrictTextEncodingNormalizer``. Nothing else
    is changed: scripts, metadata, formulas and image rotation stay, and an
    encrypted PDF stays encrypted.
    """

    def __init__(self) -> None:
        super().__init__()

    @staticmethod
    def _default_workers(
        source_format: str | None, target_encoding: str
    ) -> tuple[NormalizationWorker, ...]:
        if source_format in TEXT_FORMATS:
            return (StrictTextEncodingNormalizer(),)
        return ()
