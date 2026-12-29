"""What the chunkers share: joining contents into one text and building chunks back, splitting
at natural breaks, counting characters or tokens, and grouping sentences.

A chunker joins the contents with ``join``, decides where its pieces start and end
in the joined text (with ``split``, ``windows``, the sentence or token helpers),
removes whitespace at their edges with ``tidy``, and hands the ranges to
``build``, which makes the chunks: their text, origins, assets, IDs and neighbours.

The stream's ``tags`` are the asset tags to keep whole. Every helper that finds a
place to cut (``around``, ``counting``, ``fit``) takes them, and never cuts inside one.
"""

from bisect import bisect_left, bisect_right
from collections import Counter, deque
from collections.abc import Callable, Sequence
from uuid import NAMESPACE_URL, uuid5
from .models import Stream
from .sentence_splitter import SentenceSplitter
from ..shared.content import (
    ASSET_TAG,
    Asset,
    Content,
    ContentMetadata,
    ContentOrigin,
)
from ...llm.tokenizer import Tokenizer

# Contents are joined with a blank line, so paragraphs stay apart in the text.
SEPARATOR = "\n\n"

# Chunk IDs are UUIDs in this namespace, apart from unification's content IDs.
_NAMESPACE = uuid5(NAMESPACE_URL, "raggae.chunking")


def check_separators(separators: Sequence[str]) -> tuple[str, ...]:
    """The separators as a tuple; raise unless they are a tuple or list of non-empty strings."""
    if isinstance(separators, str) or not isinstance(separators, tuple | list):
        raise TypeError("separators must be a tuple or list of strings")
    for separator in separators:
        if not isinstance(separator, str):
            raise TypeError("separators must be strings")
        if not separator:
            raise ValueError(
                "separators must not be empty strings; cutting by count is always the last resort"
            )
    return tuple(separators)


# One level of splitting: the pieces of [start, end), or None when the level has no
# break inside it (a separator that does not occur, a single sentence).
type Level = Callable[[str, int, int], list[tuple[int, int]] | None]


def separator_level(separator: str) -> Level:
    """Split after each occurrence of ``separator``, which stays with the piece before it."""

    def level(text: str, start: int, end: int) -> list[tuple[int, int]] | None:
        if text.find(separator, start, end) == -1:
            return None
        return _pieces(text, start, end, separator)

    return level


def split(
    text: str,
    start: int,
    end: int,
    levels: tuple[Level, ...],
    *,
    size: int,
    overlap: int,
    measure: Callable[[int, int], int],
    cut: Callable[[int, int], list[tuple[int, int]]],
) -> list[tuple[int, int]]:
    """The chunk ranges of [start, end), split recursively at the first level that applies.

    ``measure`` gives the length of a range (characters, tokens); ``cut`` cuts a
    range no level can split into ranges of at most ``size``. A piece longer
    than ``size`` is split again with the following levels. Shared by the
    recursive character, token and sentence chunkers.
    """
    for index, level in enumerate(levels):
        pieces = level(text, start, end)
        if pieces is not None:
            break
    else:
        return cut(start, end)
    chunks: list[tuple[int, int]] = []
    fitting: list[tuple[int, int]] = []
    for piece in pieces:
        if measure(*piece) <= size:
            fitting.append(piece)
            continue
        chunks.extend(_merge(fitting, size, overlap, measure))
        fitting = []
        chunks.extend(
            split(
                text,
                piece[0],
                piece[1],
                levels[index + 1 :],
                size=size,
                overlap=overlap,
                measure=measure,
                cut=cut,
            )
        )
    chunks.extend(_merge(fitting, size, overlap, measure))
    return chunks


def _merge(
    pieces: list[tuple[int, int]],
    size: int,
    overlap: int,
    measure: Callable[[int, int], int],
) -> list[tuple[int, int]]:
    """Pack neighbouring pieces into chunks of at most ``size``, sharing whole pieces."""
    chunks: list[tuple[int, int]] = []
    current: deque[tuple[tuple[int, int], int]] = deque()
    total = 0
    for piece in pieces:
        length = measure(*piece)
        if current and total + length > size:
            chunks.append((current[0][0][0], current[-1][0][1]))
            # Keep the last pieces, at most `overlap` long, with room for this one.
            while current and (total > overlap or total + length > size):
                total -= current.popleft()[1]
        current.append((piece, length))
        total += length
    if current:
        chunks.append((current[0][0][0], current[-1][0][1]))
    return chunks


def _pieces(text: str, start: int, end: int, separator: str) -> list[tuple[int, int]]:
    """[start, end) split after each occurrence of the separator, which stays with its piece."""
    pieces: list[tuple[int, int]] = []
    while start < end:
        found = text.find(separator, start, end)
        stop = end if found == -1 else found + len(separator)
        pieces.append((start, stop))
        start = stop
    return pieces


def tag_at(tags: Sequence[tuple[int, int]], position: int) -> tuple[int, int] | None:
    """The tag a cut at ``position`` would fall inside; its two edges are outside it."""
    index = bisect_left(tags, (position,)) - 1
    if index >= 0 and position < tags[index][1]:
        return tags[index]
    return None


def around(level: Level, tags: Sequence[tuple[int, int]]) -> Level:
    """``level``, without its breaks inside a tag."""
    if not tags:
        return level

    def whole(text: str, start: int, end: int) -> list[tuple[int, int]] | None:
        pieces: list[tuple[int, int]] = []
        for low, high in level(text, start, end) or ():
            if pieces and tag_at(tags, low):
                pieces[-1] = (pieces[-1][0], high)
            else:
                pieces.append((low, high))
        return pieces if len(pieces) > 1 else None

    return whole


def check_split_assets(split_assets: object) -> None:
    if not isinstance(split_assets, bool):
        raise TypeError("split_assets must be True or False")


def join(contents: Sequence[Content], *, split_assets: bool = False) -> Stream:
    """Join the contents' texts with a blank line, remembering each one's range.

    Unless ``split_assets``, the stream's ``tags`` say where the asset tags are,
    for the helpers to keep whole.
    """
    starts: list[int] = []
    ends: list[int] = []
    position = 0
    for content in contents:
        starts.append(position)
        position += len(content.text)
        ends.append(position)
        position += len(SEPARATOR)
    return Stream(
        text=SEPARATOR.join(content.text for content in contents),
        contents=tuple(contents),
        starts=tuple(starts),
        ends=tuple(ends),
        tags=()
        if split_assets
        else tuple(
            (start + match.start(), start + match.end())
            for start, content in zip(starts, contents)
            for match in ASSET_TAG.finditer(content.text)
        ),
    )


def page_ranges(stream: Stream) -> list[tuple[int, int]]:
    """Where each run of consecutive contents on the same page sits in the joined text.

    A content's page is its first origin's ``page_index``. Runs follow reading
    order, so a page the order comes back to starts a new run. The blank line
    between two runs belongs to neither.
    """
    ranges: list[tuple[int, int]] = []
    previous: int | None = None
    for index, content in enumerate(stream.contents):
        page = content.metadata.origins[0].page_index
        if ranges and page == previous:
            ranges[-1] = (ranges[-1][0], stream.ends[index])
        else:
            ranges.append((stream.starts[index], stream.ends[index]))
        previous = page
    return ranges


def check_window(size: int, overlap: int, *, size_name: str = "size") -> None:
    """Raise unless ``size`` and ``overlap`` are integers with 0 <= overlap < size."""
    for name, value in ((size_name, size), ("overlap", overlap)):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"{name} must be an integer")
    if size < 1:
        raise ValueError(f"{size_name} must be at least 1")
    if not 0 <= overlap < size:
        raise ValueError(f"overlap must be at least 0 and smaller than {size_name}")


def windows(start: int, end: int, size: int, overlap: int) -> list[tuple[int, int]]:
    """Ranges of ``size`` characters over [start, end), sharing ``overlap`` with the previous one.

    Each range starts ``size - overlap`` characters after the previous one; the
    last one ends at ``end``.
    """
    ranges: list[tuple[int, int]] = []
    while start < end:
        stop = min(start + size, end)
        ranges.append((start, stop))
        if stop == end:
            break
        start += size - overlap
    return ranges


def windows_around(
    start: int,
    end: int,
    tags: Sequence[tuple[int, int]],
    forward: Callable[[int], int],
    back: Callable[[int], int],
) -> list[tuple[int, int]]:
    """[start, end) cut by count, but never inside a tag.

    ``forward`` gives where a window from a position ends, and ``back`` where the
    next one starts to share the overlap. A window that would end inside a tag
    ends before it instead, and the next one that would start inside a tag
    starts after it. A tag longer than a window is a range of its own.
    """
    ranges: list[tuple[int, int]] = []
    while start < end:
        stop = min(max(forward(start), start + 1), end)
        if tag := tag_at(tags, stop):
            stop = tag[0] if tag[0] > start else tag[1]
        ranges.append((start, stop))
        if stop >= end:
            break
        following = min(back(stop), stop)
        if tag := tag_at(tags, following):
            following = tag[1]
        # No overlap when it would start this window, or an earlier one, again.
        start = following if following > start else stop
    return ranges


def tidy(text: str, ranges: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """The ranges without whitespace at their edges, keeping only those that add text.

    A range left empty is dropped, and so is one that ends where the previous
    kept range ended, or earlier: it holds nothing new.
    """
    kept: list[tuple[int, int]] = []
    for start, end in ranges:
        start, end = trim(text, start, end)
        if start < end and (not kept or end > kept[-1][1]):
            kept.append((start, end))
    return kept


def trim(text: str, start: int, end: int) -> tuple[int, int]:
    """The range without whitespace at its edges; empty (start == end) when only whitespace."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def build(stream: Stream, pieces: Sequence[tuple[int, int]]) -> tuple[Content, ...]:
    """One chunk per (start, end) range of the joined text, in order.

    A chunk takes the origins and assets of every content it shares a character
    with, in reading order; an asset cut across chunks goes with each of them.
    Its ID is a UUID of the document ID and its text, plus how many earlier
    chunks had the same text, so repeated text still gets distinct IDs.
    """
    document_id = stream.contents[0].metadata.document_id if stream.contents else None
    drafts = []
    for start, end in pieces:
        text = stream.text[start:end]
        # The contents overlapping [start, end): from the first one ending after start
        # up to the last one starting before end.
        touched: list[Content] = []
        index = bisect_right(stream.ends, start)
        while index < len(stream.contents) and stream.starts[index] < end:
            touched.append(stream.contents[index])
            index += 1
        assets: dict[str, Asset] = {}
        for content in touched:
            for asset in content.metadata.assets:
                assets.setdefault(asset.id_, asset)
        drafts.append(
            (
                text,
                tuple(
                    origin for content in touched for origin in content.metadata.origins
                ),
                tuple(assets.values()),
            )
        )
    return chunks(drafts, document_id)


def chunks(
    drafts: Sequence[tuple[str, tuple[ContentOrigin, ...], tuple[Asset, ...]]],
    document_id: str | None,
) -> tuple[Content, ...]:
    """The chunks, in order, from each one's text, origins and assets: IDs, indexes and neighbours set.

    A chunk's ID is a UUID of the document ID and its text, plus how many earlier
    chunks had the same text, so repeated text still gets distinct IDs.
    """
    seen: Counter[str] = Counter()
    identifiers = []
    for text, _, _ in drafts:
        identifiers.append(
            str(uuid5(_NAMESPACE, f"{document_id or ''}\x00{seen[text]}\x00{text}"))
        )
        seen[text] += 1
    return tuple(
        Content(
            text=text,
            metadata=ContentMetadata(
                id_=identifiers[index],
                chunk_index=index,
                previous_id=identifiers[index - 1] if index else None,
                next_id=identifiers[index + 1] if index + 1 < len(drafts) else None,
                document_id=document_id,
                origins=origins,
                assets=assets,
            ),
        )
        for index, (text, origins, assets) in enumerate(drafts)
    )


def token_measure(starts: list[int]) -> Callable[[int, int], int]:
    """A range's length in tokens: how many of the document's tokens start inside it."""

    def measure(start: int, end: int) -> int:
        return bisect_left(starts, end) - bisect_left(starts, start)

    return measure


def token_windows(
    starts: list[int], start: int, end: int, max_tokens: int, overlap: int
) -> list[tuple[int, int]]:
    """[start, end) cut every ``max_tokens`` tokens, sharing ``overlap`` tokens."""
    first = bisect_left(starts, start)
    count = bisect_left(starts, end) - first
    ranges: list[tuple[int, int]] = []
    index = 0
    while True:
        stop = index + max_tokens
        low = start if index == 0 else starts[first + index]
        high = end if stop >= count else starts[first + stop]
        ranges.append((low, high))
        if stop >= count:
            return ranges
        index += max_tokens - overlap


def fit(
    text: str,
    ranges: list[tuple[int, int]],
    starts: list[int],
    tokenizer: Tokenizer,
    max_tokens: int,
    tags: Sequence[tuple[int, int]] = (),
) -> list[tuple[int, int]]:
    """The ranges, each shortened until its own text has at most ``max_tokens`` tokens.

    What a shortened range leaves out moves into the next range, or becomes a
    range of its own after the last one, so no text is lost. A range is never
    shortened to a place inside a tag, so one tag longer than ``max_tokens``
    stays over. The result is trimmed, and ranges that add nothing new are dropped.
    """

    def fits(start: int, end: int) -> bool:
        start, end = trim(text, start, end)
        return start == end or tokenizer.count(text[start:end]) <= max_tokens

    def shorten(start: int, end: int) -> int:
        """The latest token start or tag edge, else character, before ``end`` where [start, cut) fits."""
        breaks = starts[bisect_right(starts, start) : bisect_left(starts, end)]
        edges = [edge for tag in tags for edge in tag if start < edge < end]
        for cut in reversed(sorted({*breaks, *edges}) if edges else breaks):
            if not tag_at(tags, cut) and fits(start, cut):
                return cut
        for cut in range(end - 1, start, -1):
            if not tag_at(tags, cut) and fits(start, cut):
                return cut
        tag = tag_at(tags, start + 1)
        return start + 1 if tag is None else tag[1]

    pending = list(ranges)
    fitted: list[tuple[int, int]] = []
    index = 0
    while index < len(pending):
        start, end = trim(text, *pending[index])
        if fits(start, end):
            fitted.append((start, end))
        else:
            cut = shorten(start, end)
            fitted.append((start, cut))
            if cut >= end:
                pass  # One tag, longer than the limit: nothing is left over.
            elif index + 1 < len(pending):
                following = pending[index + 1]
                pending[index + 1] = (min(following[0], cut), max(following[1], end))
            else:
                pending.append((cut, end))
        index += 1
    return tidy(text, fitted)


def counting(
    stream: Stream, size: int, overlap: int, tokenizer: Tokenizer | None
) -> tuple[
    list[int], Callable[[int, int], int], Callable[[int, int], list[tuple[int, int]]]
]:
    """How the chunkers that count characters or tokens measure and cut a range.

    Returns the document's token starts (none for characters), the length of a
    range, and how to cut a range no break can split into ranges of at most
    ``size``, sharing ``overlap`` and keeping the stream's tags whole.
    """
    tags = stream.tags

    def holds_tag(start: int, end: int) -> bool:
        index = bisect_right(tags, (start, 0))
        return index < len(tags) and tags[index][0] < end

    if tokenizer is None:

        def cut(start: int, end: int) -> list[tuple[int, int]]:
            if not holds_tag(start, end):
                return windows(start, end, size, overlap)
            return windows_around(
                start,
                end,
                tags,
                lambda position: position + size,
                lambda position: position - overlap,
            )

        return [], lambda start, end: end - start, cut

    starts = sorted(tokenizer.token_starts(stream.text))

    def forward(position: int) -> int:
        index = bisect_left(starts, position) + size
        return starts[index] if index < len(starts) else len(stream.text)

    def back(position: int) -> int:
        index = bisect_left(starts, position) - overlap
        return position if not overlap else starts[max(index, 0)]

    def token_cut(start: int, end: int) -> list[tuple[int, int]]:
        if not holds_tag(start, end):
            return token_windows(starts, start, end, size, overlap)
        return windows_around(start, end, tags, forward, back)

    return starts, token_measure(starts), token_cut


def sentence_level(splitter: SentenceSplitter) -> Level:
    """Split a range where its sentences start; None when it holds one sentence."""

    def level(text: str, start: int, end: int) -> list[tuple[int, int]] | None:
        piece = text[start:end]
        lead = len(piece) - len(piece.lstrip())
        cuts = sorted(
            {
                start + offset
                for offset in splitter.sentence_starts(piece)
                if lead < offset < len(piece)
            }
        )
        if not cuts:
            return None
        bounds = [start, *cuts, end]
        return list(zip(bounds, bounds[1:]))

    return level


def sentence_units(
    stream: Stream,
    splitter: SentenceSplitter,
    size: int,
    measure: Callable[[int, int], int],
    cut: Callable[[int, int], list[tuple[int, int]]],
) -> list[tuple[int, int]]:
    """Each content's sentences, trimmed, in order; a sentence longer than ``size`` cut between words.

    An asset tag is in one sentence, whole, however many its description has.
    """
    text = stream.text
    level = around(sentence_level(splitter), stream.tags)
    units: list[tuple[int, int]] = []
    for start, end in zip(stream.starts, stream.ends):
        for piece in level(text, start, end) or [(start, end)]:
            if measure(*piece) > size:
                pieces = split(
                    text,
                    piece[0],
                    piece[1],
                    (around(separator_level(" "), stream.tags),),
                    size=size,
                    overlap=0,
                    measure=measure,
                    cut=cut,
                )
            else:
                pieces = [piece]
            for low, high in pieces:
                low, high = trim(text, low, high)
                if low < high:
                    units.append((low, high))
    return units


def group_ranges(
    stream: Stream,
    groups: list[list[tuple[int, int]]],
    size: int,
    measure: Callable[[int, int], int],
    starts: list[int],
    tokenizer: Tokenizer | None,
    overlap: int = 0,
) -> list[tuple[int, int]]:
    """The chunk ranges of consecutive groups of sentence units, one group never sharing a chunk with another.

    A group that fits in ``size`` is one chunk; a longer one is packed at its
    units' ends, measured as whole spans. With a tokenizer, the limit is checked
    within each group, so no text crosses from one group into the next. With
    ``overlap``, each chunk but the first then starts with whole units from the
    end of the chunk before it (see ``with_overlap``).
    """
    text = stream.text
    ranges: list[tuple[int, int]] = []
    for group in groups:
        spans: list[tuple[int, int]] = []
        start, end = group[0]
        for low, high in group[1:]:
            if measure(start, high) <= size:
                end = high
            else:
                spans.append((start, end))
                start, end = low, high
        spans.append((start, end))
        pieces = tidy(text, spans)
        if tokenizer is not None:
            pieces = fit(text, pieces, starts, tokenizer, size, stream.tags)
        ranges.extend(pieces)
    units = [unit for group in groups for unit in group]
    return with_overlap(text, ranges, units, size, overlap, measure, tokenizer)


def with_overlap(
    text: str,
    ranges: list[tuple[int, int]],
    units: list[tuple[int, int]],
    size: int,
    overlap: int,
    measure: Callable[[int, int], int],
    tokenizer: Tokenizer | None,
) -> list[tuple[int, int]]:
    """Each chunk but the first, extended back over whole units of the chunk before it.

    Units are taken from the end of the previous chunk while the shared part
    stays within ``overlap`` and the whole chunk within ``size`` (with a
    tokenizer, counted on the chunk's own text); never past the previous
    chunk's start. A chunk that is already full gets less overlap, or none.
    """
    if not overlap or len(ranges) < 2:
        return ranges

    def fits(start: int, end: int) -> bool:
        if measure(start, end) > size:
            return False
        if tokenizer is None:
            return True
        low, high = trim(text, start, end)
        return tokenizer.count(text[low:high]) <= size

    unit_starts = [unit[0] for unit in units]
    extended = [ranges[0]]
    for previous, (start, end) in zip(ranges, ranges[1:]):
        new_start = start
        index = bisect_left(unit_starts, start) - 1
        while index >= 0:
            candidate = unit_starts[index]
            if (
                candidate < previous[0]
                or measure(candidate, start) > overlap
                or not fits(candidate, end)
            ):
                break
            new_start = candidate
            index -= 1
        extended.append((new_start, end))
    return extended
