"""Chunk a document's unified contents with any chunker, keeping where each chunk came from."""

from collections.abc import Callable, Sequence
from functools import partial
from ..base import Chunker
from ..json import JsonChunker
from ..models import ChunkingFinding, ChunkingResult
from ..pages import PageChunker
from ..recursive import RecursiveCharacterChunker
from ..utils import chunks
from ...shared.content import Asset, Content, ContentOrigin, text_index
from ...unification.models import UnificationResult

# A chunk before its identifiers are known: its text, and its contents' origins and assets.
type _Draft = tuple[str, tuple[ContentOrigin, ...], tuple[Asset, ...]]


class DocumentChunker:
    """Cut a ``UnificationResult``'s contents into chunks.

    ``chunker`` cuts documents of every format. Without one, ``source_format``
    chooses the default: ``JsonChunker()`` for json, ``PageChunker(size=8000,
    overlap=800)`` for pptx, so that each slide is a chunk, and
    ``RecursiveCharacterChunker()``, which has the same size, for every other format,
    and when no format is given.

    The chunker works on plain texts: it is given the contents' texts, in
    reading order, with a form feed (``\\f``) where the page changes, so a
    page-aware chunker (``PageChunker``) still sees the pages. Each chunk it
    returns names the texts it took text from (``region_id="text-<index>"``);
    the coordinator gives the chunk those contents' origins and assets, the
    document's ID, and IDs derived from it, so a re-run gives the same IDs. The
    chunker's findings are placed on the page and region of the content they
    name.

    In a workbook, with any chunker, each table has chunks of its own, and the rest
    of each sheet, its text and pictures, is chunked together: no chunk mixes two
    tables or two sheets.

    ``chunk_async`` gives the same result for async callers, awaiting the
    chunker's ``chunk_async``.
    """

    # The formats whose default is not the recursive chunker.
    _DEFAULT_CHUNKERS: dict[str, Callable[[], Chunker]] = {
        "json": JsonChunker,
        "pptx": partial(PageChunker, size=8000, overlap=800),
    }

    def __init__(self, chunker: Chunker | None = None) -> None:
        if chunker is not None and not isinstance(chunker, Chunker):
            raise TypeError(
                "chunker must provide name, chunk(texts) and chunk_async(texts)"
            )
        self._chunker = chunker

    @property
    def name(self) -> str:
        return "chunking_document"

    def chunk(
        self, result: UnificationResult, *, source_format: str | None = None
    ) -> ChunkingResult:
        """Cut the contents; ``source_format`` names the document's format, such as ``"json"``."""
        groups = self._groups(result)
        chunker = self._route(source_format)
        chunked = [chunker.chunk(self._texts(contents)) for contents in groups]
        return self._result(groups, chunked, chunker)

    async def chunk_async(
        self, result: UnificationResult, *, source_format: str | None = None
    ) -> ChunkingResult:
        """``chunk`` for async callers, awaiting the chunker's ``chunk_async``."""
        groups = self._groups(result)
        chunker = self._route(source_format)
        chunked = [
            await chunker.chunk_async(self._texts(contents)) for contents in groups
        ]
        return self._result(groups, chunked, chunker)

    def _route(self, source_format: str | None) -> Chunker:
        """The chunker given, or the default one for the document's format."""
        if source_format is not None and not isinstance(source_format, str):
            raise TypeError("source_format must be a string or None")
        if self._chunker is not None:
            return self._chunker
        return self._DEFAULT_CHUNKERS.get(
            source_format or "", RecursiveCharacterChunker
        )()

    @staticmethod
    def _groups(result: object) -> list[list[Content]]:
        """The contents that may share a chunk: all of them, except in a workbook.

        There, each table is a group of its own, with all its parts when it is
        wide, and so is the rest of each sheet.
        """
        if not isinstance(result, UnificationResult):
            raise TypeError("result must be a UnificationResult")
        groups: dict[tuple[str | None, str | None], list[Content]] = {}
        for content in result.contents:
            origin = content.metadata.origins[0]
            alone = origin.sheet_name is not None and origin.kind == "table"
            table = content.metadata.assets[0].id_ if alone else None
            groups.setdefault((origin.sheet_name, table), []).append(content)
        return list(groups.values()) or [[]]

    @staticmethod
    def _texts(contents: Sequence[Content]) -> list[str]:
        """The contents' texts, a form feed before each one that starts a new page."""
        texts: list[str] = []
        previous: int | None = None
        for index, content in enumerate(contents):
            page = content.metadata.origins[0].page_index
            texts.append(("\f" if index and page != previous else "") + content.text)
            previous = page
        return texts

    def _result(
        self,
        groups: Sequence[Sequence[Content]],
        chunked: Sequence[ChunkingResult],
        chunker: Chunker,
    ) -> ChunkingResult:
        """All the chunks, with the contents' origins and assets, and the chunker's findings placed."""
        drafts: list[_Draft] = []
        findings: list[ChunkingFinding] = []
        for contents, given in zip(groups, chunked):
            if not isinstance(given, ChunkingResult):
                raise TypeError(f"{chunker.name} must return a ChunkingResult")
            drafts += [
                self._draft(chunk, contents, chunker) for chunk in given.contents
            ]
            findings += [self._placed(finding, contents) for finding in given.findings]
        first = next((content for contents in groups for content in contents), None)
        document_id = None if first is None else first.metadata.document_id
        return ChunkingResult(
            chunker=chunker.name,
            contents=chunks(drafts, document_id),
            findings=tuple(findings),
        )

    @staticmethod
    def _draft(chunk: Content, contents: Sequence[Content], chunker: Chunker) -> _Draft:
        """The chunk's text, with the origins and assets of the contents it took text from."""
        indexes = DocumentChunker._indexes(chunk.metadata.origins, contents, chunker)
        touched = [contents[index] for index in indexes]
        assets: dict[str, Asset] = {}
        for content in touched:
            for asset in content.metadata.assets:
                assets.setdefault(asset.id_, asset)
        origins = tuple(
            origin for content in touched for origin in content.metadata.origins
        )
        return chunk.text, origins, tuple(assets.values())

    @staticmethod
    def _indexes(
        origins: Sequence[ContentOrigin], contents: Sequence[Content], chunker: Chunker
    ) -> list[int]:
        """The contents a chunk's origins name, in order, each once."""
        indexes: list[int] = []
        for origin in origins:
            index = text_index(origin.region_id)
            if index is None or index >= len(contents):
                raise ValueError(
                    f"{chunker.name} returned a chunk whose origins do not name the texts it was given"
                )
            if index not in indexes:
                indexes.append(index)
        return indexes

    @staticmethod
    def _placed(
        finding: ChunkingFinding, contents: Sequence[Content]
    ) -> ChunkingFinding:
        """The finding on the page and region of the content it names, when it names one."""
        index = text_index(finding.region_id)
        if index is None or index >= len(contents):
            return finding
        origin = contents[index].metadata.origins[0]
        return finding.model_copy(
            update={"page_index": origin.page_index, "region_id": origin.region_id}
        )
