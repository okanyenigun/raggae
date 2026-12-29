"""Turn a reading-order sequence into the pipeline's unified contents."""

import asyncio
from collections.abc import Mapping, Sequence
from functools import partial
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid4, uuid5
from .captioning import CaptioningService
from .models import (
    Draft,
    UnificationFinding,
    UnificationFindingCode,
    UnificationResult,
)
from .tables import TablePart, heading, table_html, table_parts, with_pictures
from ..image_extractor.models import ExtractedImage
from ..sequencing import ContentSequence, SequenceItem
from ..shared.content import (
    Asset,
    Content,
    ContentMetadata,
    ContentOrigin,
    ImageAsset,
    TableAsset,
    asset_tag,
)
from ..table_extractor.models import ExtractedTable, LazyCells
from ..text_reader.models import TextBlock

# Content and asset IDs derived from a document name are UUIDs in this namespace.
_NAMESPACE = uuid5(NAMESPACE_URL, "raggae.unification")

# What is described once: a picture by its bytes and caption, a table's part by its place in the sequence.
type _Key = tuple[str, tuple[bytes, str | None] | int, int]
# What the service is asked to describe: a picture's bytes and caption, a short table as HTML, or a long one's columns.
type _Request = tuple[bytes, str | None] | str | TablePart
# Its description, for columns also what each one holds; the RuntimeError the service
# raised instead; or None without a service.
type _Outcome = str | tuple[str, Mapping[str, str]] | RuntimeError | None
# What to ask about each item, by its place in the sequence.
type _Plan = dict[int, list[tuple[_Key, _Request]]]


class ContentUnifier:
    """Caption a sequence's images and tables, then make one content per item.

    First every image and table goes to the captioning service, in sequence
    order, as plain values: a picture as its bytes, a table of up to
    ``max_table_rows`` rows (10 by default) as HTML. A longer table is not sent;
    the service gets a summary of each column, computed from every row, and 5
    sample rows. An item's caption goes with it. Identical pictures (same bytes,
    same caption) are described once. A table with pictures in its cells comes last:
    their descriptions are written in its cells, as ``[image: ...]``, for the service
    alone; the pictures stay items of their own. Without a
    captioner, nothing is described: pictures and tables fall back as below, with
    a ``not_described`` finding each. Then each item
    becomes a ``Content``, in the same order:

    - a text block keeps its text, unchanged;
    - an image becomes ``<asset kind="image" id="...">description</asset>``,
      carrying an ``ImageAsset`` with that ``id_``;
    - a table becomes ``<asset kind="table" id="...">description</asset>``,
      carrying a ``TableAsset`` with that ``id_``. The caption of an image or a table
      comes first in its tag. A long table's description ends
      with one line per column: its name, what it holds, and its type and values
      (``- Revenue: Income of the month. (number, 55144 to 498297, average 282611)``).
      A table on a worksheet starts with the sheet's name and the table's title
      (``Sheet: Sales 2026``, ``Table: Returns``), which the service gets too.

    A long table with more than ``max_table_columns`` columns (50 by default) is
    described in parts, each with its own content: columns 1 to 50, 51 to 100, and
    so on. They carry the same asset, under the same ID: the table is not split.

    The text, which is embedded, holds only the caption and the description. The asset holds the
    picture itself, and of a table its row count and columns; a table's cells only
    up to ``max_table_rows`` rows, so a long table does not travel in the metadata.
    Its cells are in the table extractor's result, and in the document. When the
    service raises ``RuntimeError`` (a refusal, an incomplete or empty answer),
    the image falls back to its caption and alt text, or else the tag says that an
    image was there and is not included; the table falls back to its caption and
    its columns, with their names, types and values. The
    asset is kept without a description and a finding
    says so. Any other error (provider, network,
    authentication) stops the run. Empty or whitespace-only text blocks become no
    content, with a finding.

    Contents get ``chunk_index`` 0, 1, 2, … and neighbour IDs. With a
    ``document_id``, content IDs are UUIDs derived from it and the position, and
    asset IDs from the content ID, so a re-run gives the same IDs; without one,
    content IDs are random.

    ``unify_async`` gives the same result for async callers: it awaits the
    service's ``_async`` methods and describes up to ``max_concurrency`` images
    and tables at a time (8 by default), so a document's descriptions take about
    one model round trip instead of one each, or two when a table waits for the
    pictures in its cells. An error that stops the run
    cancels the descriptions still waiting.
    """

    def __init__(
        self,
        captioner: CaptioningService | None = None,
        *,
        max_concurrency: int = 8,
        max_table_rows: int = 10,
        max_table_columns: int = 50,
    ) -> None:
        if captioner is not None and not isinstance(captioner, CaptioningService):
            raise TypeError(
                "captioner must provide describe_image, describe_table, describe_columns and their _async versions, or be None"
            )
        for name, value in (
            ("max_concurrency", max_concurrency),
            ("max_table_rows", max_table_rows),
            ("max_table_columns", max_table_columns),
        ):
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{name} must be an integer")
            if value < 1:
                raise ValueError(f"{name} must be at least 1")
        self._max_table_rows = max_table_rows
        self._max_table_columns = max_table_columns
        self._captioner = captioner
        self._max_concurrency = max_concurrency

    @property
    def name(self) -> str:
        return "unification_content"

    def unify(
        self,
        sequence: ContentSequence,
        *,
        document_id: str | None = None,
    ) -> UnificationResult:
        self._check(sequence, document_id)
        plan: _Plan = {}
        outcomes: dict[_Key, _Outcome] = {}
        for indexes in self._rounds(sequence):
            words = self._descriptions(sequence, plan, outcomes)
            asked = self._plan(sequence, indexes, words)
            plan |= asked
            for key, request in self._jobs(asked).items():
                outcomes[key] = self._attempt(request)
        return self._result(sequence, plan, outcomes, document_id)

    async def unify_async(
        self,
        sequence: ContentSequence,
        *,
        document_id: str | None = None,
    ) -> UnificationResult:
        """``unify`` for async callers: descriptions awaited, up to ``max_concurrency`` at a time."""
        self._check(sequence, document_id)
        plan: _Plan = {}
        outcomes: dict[_Key, _Outcome] = {}
        for indexes in self._rounds(sequence):
            words = self._descriptions(sequence, plan, outcomes)
            asked = await asyncio.to_thread(self._plan, sequence, indexes, words)
            plan |= asked
            outcomes |= await self._attempts(self._jobs(asked))
        return self._result(sequence, plan, outcomes, document_id)

    async def _attempts(self, jobs: dict[_Key, _Request]) -> dict[_Key, _Outcome]:
        """What the service says to each, up to ``max_concurrency`` asked at a time."""
        captioner = self._captioner
        if captioner is None:
            return dict.fromkeys(jobs)
        limit = asyncio.Semaphore(self._max_concurrency)

        async def attempt(request: _Request) -> _Outcome:
            async with limit:
                try:
                    if isinstance(request, tuple):
                        picture, caption = request
                        return await captioner.describe_image_async(
                            picture, caption=caption
                        )
                    if isinstance(request, str):
                        return await captioner.describe_table_async(request)
                    return self._checked(
                        await captioner.describe_columns_async(request.summary)
                    )
                except RuntimeError as error:
                    return error

        # Started in sequence order; each result goes back to its own key.
        tasks = [asyncio.ensure_future(attempt(request)) for request in jobs.values()]
        try:
            described = await asyncio.gather(*tasks)
        except BaseException:
            # Stop the descriptions still waiting, then raise the error as unify would.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return dict(zip(jobs, described))

    @staticmethod
    def _check(sequence: ContentSequence, document_id: str | None) -> None:
        if not isinstance(sequence, ContentSequence):
            raise TypeError("sequence must be a ContentSequence")
        if document_id is not None:
            if not isinstance(document_id, str):
                raise TypeError("document_id must be a string or None")
            if not document_id:
                raise ValueError("document_id must not be empty")

    @staticmethod
    def _rounds(sequence: ContentSequence) -> list[list[int]]:
        """The items' places: first those that can be described right away, then the tables
        with pictures in their cells, which are described first."""
        pictures = {
            item.content.region_id for item in sequence.items if item.kind == "image"
        }
        rounds: tuple[list[int], list[int]] = [], []
        for index, item in enumerate(sequence.items):
            waits = isinstance(item.content, ExtractedTable) and any(
                region in pictures
                for regions in item.content.image_cells().values()
                for region in regions
            )
            rounds[waits].append(index)
        return [indexes for indexes in rounds if indexes]

    @staticmethod
    def _descriptions(
        sequence: ContentSequence, plan: _Plan, outcomes: dict[_Key, _Outcome]
    ) -> dict[str, str]:
        """The descriptions of the pictures so far, by their layout region."""
        words: dict[str, str] = {}
        for index, requests in plan.items():
            content = sequence.items[index].content
            if isinstance(content, ExtractedImage) and content.region_id is not None:
                outcome = outcomes[requests[0][0]]
                if isinstance(outcome, str):
                    before = words.get(content.region_id)
                    words[content.region_id] = (
                        f"{before} {outcome}" if before else outcome
                    )
        return words

    def _plan(
        self, sequence: ContentSequence, indexes: list[int], words: Mapping[str, str]
    ) -> _Plan:
        """What to ask the service about each of these items; ``words`` describe the pictures in cells."""
        return {
            index: self._requests(index, sequence.items[index], words)
            for index in indexes
        }

    def _requests(
        self, index: int, item: SequenceItem, words: Mapping[str, str]
    ) -> list[tuple[_Key, _Request]]:
        """One request for a picture or a short table, one per part for a long table, none for text."""
        content = item.content
        if isinstance(content, ExtractedImage):
            # Identical pictures with one caption share a key, so one description.
            caption = self._caption(item) or None
            key = (sha256(content.data).digest(), caption)
            return [(("image", key, 0), (content.data, caption))]
        if not isinstance(content, ExtractedTable):
            return []
        content = self._captioned(content, item)
        if content.row_count <= self._max_table_rows:
            return [(("table", index, 0), table_html(with_pictures(content, words)))]
        content = with_pictures(content, words, values=True)
        parts = table_parts(content, self._max_table_columns)
        return [(("table", index, number), part) for number, part in enumerate(parts)]

    @staticmethod
    def _caption(item: SequenceItem) -> str:
        """The caption that layout linked to the item, or an empty text."""
        caption = None if item.caption is None else item.caption.content
        return caption.text.strip() if isinstance(caption, TextBlock) else ""

    @classmethod
    def _captioned(cls, table: ExtractedTable, item: SequenceItem) -> ExtractedTable:
        """The table with its linked caption, then the one its file declares, when that says something else."""
        linked = cls._caption(item)
        if not linked:
            return table
        own = (table.caption or "").strip()
        caption = f"{linked}\n{own}" if own and own not in linked else linked
        return table.model_copy(update={"caption": caption})

    @staticmethod
    def _jobs(plan: _Plan) -> dict[_Key, _Request]:
        """What to describe, in sequence order, each picture once."""
        return {key: request for requests in plan.values() for key, request in requests}

    def _attempt(self, request: _Request) -> _Outcome:
        """The service's description, the RuntimeError it raised, or None without a service; other errors propagate."""
        if self._captioner is None:
            return None
        try:
            if isinstance(request, tuple):
                picture, caption = request
                return self._captioner.describe_image(picture, caption=caption)
            if isinstance(request, str):
                return self._captioner.describe_table(request)
            return self._checked(self._captioner.describe_columns(request.summary))
        except RuntimeError as error:
            return error

    @staticmethod
    def _checked(answer: object) -> tuple[str, Mapping[str, str]]:
        """The answer about a long table; an error names a service that breaks its contract."""
        match answer:
            case (str() as description, Mapping() as columns):
                return description, columns
        raise TypeError(
            "describe_columns must return the table's description and a mapping of column names to descriptions"
        )

    def _result(
        self,
        sequence: ContentSequence,
        plan: _Plan,
        outcomes: dict[_Key, _Outcome],
        document_id: str | None,
    ) -> UnificationResult:
        """The contents of each item, in sequence order, from the descriptions."""
        findings: list[UnificationFinding] = []
        drafts: list[Draft] = []
        # For each draft, the first one of its item: a table's parts share its asset.
        firsts: list[int] = []
        words = self._descriptions(sequence, plan, outcomes)
        for index, item in enumerate(sequence.items):
            made = self._drafts(item, plan[index], outcomes, words, findings)
            firsts.extend([len(drafts)] * len(made))
            drafts.extend(made)
        identifiers = [
            str(uuid5(_NAMESPACE, f"{document_id}\x00{index}"))
            if document_id is not None
            else str(uuid4())
            for index in range(len(drafts))
        ]
        contents = tuple(
            Content(
                text=self._text(draft, identifiers[first]),
                metadata=ContentMetadata(
                    id_=identifiers[index],
                    chunk_index=index,
                    previous_id=identifiers[index - 1] if index else None,
                    next_id=identifiers[index + 1] if index + 1 < len(drafts) else None,
                    document_id=document_id,
                    origins=draft.origins,
                    assets=self._assets(draft, identifiers[first]),
                ),
            )
            for index, (draft, first) in enumerate(zip(drafts, firsts))
        )
        return UnificationResult(
            unifier=self.name, contents=contents, findings=tuple(findings)
        )

    def _drafts(
        self,
        item: SequenceItem,
        requests: list[tuple[_Key, _Request]],
        outcomes: dict[_Key, _Outcome],
        words: Mapping[str, str],
        findings: list[UnificationFinding],
    ) -> list[Draft]:
        """The item's contents: one, none for an empty text, or one per part of a wide table."""
        content = item.content
        origins = tuple(
            ContentOrigin(
                kind=part.kind,
                page_index=part.content.page_index,
                region_id=part.content.region_id,
                sheet_name=part.content.sheet_name,
                source=part.source,
            )
            for part in (item, item.caption)
            if part is not None
        )
        described = [outcomes[key] for key, _ in requests]
        if isinstance(content, ExtractedImage):
            (outcome,) = described
            caption = self._caption(item)
            if isinstance(outcome, str):
                asset = partial(ImageAsset, image=content, description=outcome)
                text = f"\n{caption}\n\n{outcome}\n" if caption else outcome
                return [Draft(text, origins, "image", asset)]
            alt_text = (content.alt_text or "").strip()
            if caption and alt_text:
                fallback = "its caption and alt text were used"
            elif caption or alt_text:
                fallback = f"its {'caption' if caption else 'alt text'} was used"
            else:
                fallback = "a note that it was there was used"
            findings.append(
                self._not_described("The image", content, outcome, fallback)
            )
            if caption and alt_text and alt_text != caption:
                text = f"\n{caption}\n\n{alt_text}\n"
            else:
                text = (
                    caption
                    or alt_text
                    or "There was an image here. Its content is not included in this text."
                )
            return [Draft(text, origins, "image", partial(ImageAsset, image=content))]
        if isinstance(content, ExtractedTable):
            content = self._captioned(content, item)
            return self._table_drafts(
                content, origins, requests, described, words, findings
            )
        if not content.text.strip():
            findings.append(
                UnificationFinding(
                    code=UnificationFindingCode.EMPTY_TEXT,
                    message="The text block was empty; it became no content.",
                    page_index=content.page_index,
                    region_id=content.region_id,
                )
            )
            return []
        return [Draft(content.text, origins, "text", None)]

    def _table_drafts(
        self,
        table: ExtractedTable,
        origins: tuple[ContentOrigin, ...],
        requests: list[tuple[_Key, _Request]],
        described: Sequence[_Outcome],
        words: Mapping[str, str],
        findings: list[UnificationFinding],
    ) -> list[Draft]:
        """A short table's description, or the parts of a table told by its columns."""
        parts = [request for _, request in requests if isinstance(request, TablePart)]
        short = not parts
        # A short table's columns are in its asset, and in the text when it has no description.
        parts = parts or table_parts(
            with_pictures(table, words, values=True), self._max_table_columns
        )
        named = heading(table)
        fallback = "its columns' names, types and values were used"
        texts: list[str] = []
        descriptions: list[str] = []
        if short and isinstance(described[0], str):
            descriptions = [described[0]]
            texts = [f"\n{named}\n\n{described[0]}\n" if named else described[0]]
        elif short:
            findings.append(
                self._not_described("The table", table, described[0], fallback)
            )
            texts = [f"\n{part.text()}\n" for part in parts]
        else:
            for number, outcome in enumerate(described):
                if isinstance(outcome, tuple):
                    description, columns = outcome
                    parts[number] = parts[number].described(columns)
                    descriptions.append(description.strip())
                    texts.append(f"\n{parts[number].text(description)}\n")
                    continue
                texts.append(f"\n{parts[number].text()}\n")
                if outcome is None and number:
                    continue  # Without a captioner, the first part's finding speaks for all.
                subject = (
                    f"A part of the table ({parts[number].size})"
                    if outcome is not None and len(parts) > 1
                    else "The table"
                )
                findings.append(self._not_described(subject, table, outcome, fallback))
        if short and isinstance(table.cells, LazyCells):
            # Read now, so that the content does not need the file later.
            table = table.model_copy(update={"cells": tuple(table.cells)})
        asset = partial(
            TableAsset,
            description="\n\n".join(filter(None, descriptions)) or None,
            row_count=parts[0].row_count,
            columns=tuple(column for part in parts for column in part.columns),
            table=table if short else None,
        )
        return [Draft(text, origins, "table", asset) for text in texts]

    @staticmethod
    def _not_described(
        subject: str,
        content: ExtractedImage | ExtractedTable,
        outcome: _Outcome,
        fallback: str,
    ) -> UnificationFinding:
        reason = (
            "no captioner was given"
            if outcome is None
            else f"it could not be described ({outcome})"
        )
        return UnificationFinding(
            code=UnificationFindingCode.NOT_DESCRIBED
            if outcome is None
            else UnificationFindingCode.DESCRIPTION_FAILED,
            message=f"{subject} has no description: {reason}; {fallback} instead.",
            page_index=content.page_index,
            region_id=content.region_id,
        )

    @staticmethod
    def _asset_id(draft: Draft, content_id: str) -> str:
        """The asset's ID, from the ID of the first content that carries it."""
        return str(uuid5(_NAMESPACE, f"{content_id}\x00{draft.kind}"))

    @classmethod
    def _text(cls, draft: Draft, content_id: str) -> str:
        """A text block's text; a picture's or table's words inside a tag that names its asset."""
        if draft.kind == "text":
            return draft.text
        return asset_tag(draft.kind, cls._asset_id(draft, content_id), draft.text)

    @classmethod
    def _assets(cls, draft: Draft, content_id: str) -> tuple[Asset, ...]:
        if draft.asset is None:
            return ()
        return (draft.asset(id_=cls._asset_id(draft, content_id)),)
