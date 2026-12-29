"""Chunks of JSON cut along its structure: a value stays whole when it fits, else it is cut between its members."""

import asyncio
import json
from collections.abc import Iterator, Sequence
from typing import Any
from .models import ChunkingFinding, ChunkingFindingCode, ChunkingResult
from .recursive import RecursiveCharacterChunker
from .utils import check_split_assets, check_window, chunks
from ..shared.content import Asset, Content, ContentOrigin, plain_contents

# What leads to a value from the top of the JSON: a key for each object, None for each list.
type _Path = tuple[str | None, ...]


class _Number(str):
    """A number as the source writes it, so 1.0 stays 1.0."""


class _Object(list[tuple[str, Any]]):
    """An object's keys and values in order, repeated keys included."""


class JsonChunker:
    """Cut JSON into chunks of at most ``size`` characters, along its structure.

    Each text is one JSON value. A value that fits in ``size`` is one chunk. A
    longer object or list is cut between its members: neighbouring members are
    packed into one chunk while they fit, and a member longer than ``size`` is cut
    the same way, one level down. A string longer than ``size`` is cut at natural
    breaks, as ``RecursiveCharacterChunker`` cuts text.

    Every chunk is valid JSON on its own and repeats the keys above it, so it says
    where it belongs: ``{"paths": {"/users": {"get": {...}}}}``. It is written on one
    line, without the source's indentation; numbers stay as the source writes them.
    A list's items do not say their position in it. Only keys that leave too little
    room on their own, or a single long number, make a chunk longer than ``size``.

    Chunks do not overlap, and texts are never packed together. A text that is not
    JSON, or is nested too deeply, is cut by a ``RecursiveCharacterChunker`` of the
    same ``size``, with a ``chunking.not_json`` finding.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a tag longer than ``size`` is one chunk,
    over the limit. Origins, IDs and neighbours are set as by the other chunkers.
    """

    def __init__(self, size: int = 2000, *, split_assets: bool = False) -> None:
        check_window(size, 0)
        check_split_assets(split_assets)
        self._size = size
        self._split_assets = split_assets
        # The least a long string is cut to when its keys leave little or no room.
        self._least = max(size // 8, 1)

    @property
    def name(self) -> str:
        return "chunking_json"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        drafts: list[tuple[str, tuple[ContentOrigin, ...], tuple[Asset, ...]]] = []
        findings: list[ChunkingFinding] = []
        for content in plain_contents(texts):
            try:
                tree = _parse(content.text)
                pieces = list(self._cut(tree, (), _lengths(tree)))
            except (json.JSONDecodeError, RecursionError):
                pieces = self._cut_text(content.text, self._size)
                findings.append(self._not_json(content))
            origins = content.metadata.origins
            drafts.extend((piece, origins, ()) for piece in pieces)
        return ChunkingResult(
            chunker=self.name, contents=chunks(drafts, None), findings=tuple(findings)
        )

    def _cut(self, node: Any, path: _Path, lengths: dict[int, int]) -> Iterator[str]:
        """The chunks of the value ``path`` leads to, each written inside the keys above it."""
        outside = len(_inside(path, ""))
        if outside + _length(node, lengths) <= self._size:
            yield _inside(path, _write(node))
        elif isinstance(node, list) and node:
            yield from self._cut_members(node, path, outside, lengths)
        elif isinstance(node, str) and not isinstance(node, _Number) and node.strip():
            yield from self._cut_string(node, path, self._size - outside - 2)
        else:
            # Nothing to cut: a number, true, null, or something empty.
            yield _inside(path, _write(node))

    def _cut_members(
        self, node: list[Any], path: _Path, outside: int, lengths: dict[int, int]
    ) -> Iterator[str]:
        """An object or a list cut between its members, packing neighbours that fit together."""
        named = isinstance(node, _Object)
        group = type(node)()
        used = outside
        for member in node:
            key, value = member if named else (None, member)
            # Its own characters, and the two of the brackets or of the comma before it.
            length = _length(value, lengths) + 2
            if key is not None:
                length += len(_string(key)) + 2
            fits = outside + length <= self._size
            if group and (not fits or used + length > self._size):
                yield _inside(path, _write(group))
                group = type(node)()
                used = outside
            if fits:
                group.append(member)
                used += length
            else:
                yield from self._cut(value, (*path, key), lengths)
        if group:
            yield _inside(path, _write(group))

    def _cut_string(self, text: str, path: _Path, room: int) -> Iterator[str]:
        """A long string cut into strings under the same keys, each about ``room`` characters."""
        room = max(room, self._least)
        # Half of a surrogate pair is legal in JSON, as an escape, but it is not text.
        for part in self._cut_text(text.encode(errors="replace").decode(), room):
            written = _inside(path, _string(part))
            if len(written) <= self._size or room == self._least:
                yield written
            else:
                # Escapes, such as \n and \", made it longer than its text.
                yield from self._cut_string(part, path, room * 3 // 4)

    def _cut_text(self, text: str, size: int) -> list[str]:
        chunker = RecursiveCharacterChunker(size, 0, split_assets=self._split_assets)
        return [chunk.text for chunk in chunker.chunk(text).contents]

    @staticmethod
    def _not_json(content: Content) -> ChunkingFinding:
        origin = content.metadata.origins[0]
        return ChunkingFinding(
            code=ChunkingFindingCode.NOT_JSON,
            message="This text is not JSON, or is nested too deeply; it was cut as plain text.",
            page_index=origin.page_index,
            region_id=origin.region_id,
        )


def _parse(text: str) -> Any:
    """The JSON value of ``text``: objects as ``_Object``, numbers as ``_Number``."""
    return json.loads(
        text,
        object_pairs_hook=_Object,
        parse_int=_Number,
        parse_float=_Number,
        parse_constant=_Number,
    )


def _string(value: str) -> str:
    """The string as JSON, readable: only what must be escaped is."""
    written = json.dumps(value, ensure_ascii=False)
    if written.isascii():
        return written
    try:
        written.encode()
    except UnicodeEncodeError:
        # Half of a surrogate pair can only be written as an escape.
        return json.dumps(value)
    return written


def _write(node: Any) -> str:
    """The value as JSON on one line."""
    if isinstance(node, _Number):
        return str(node)
    if isinstance(node, _Object):
        members = (f"{_string(key)}: {_write(value)}" for key, value in node)
        return "{" + ", ".join(members) + "}"
    if isinstance(node, list):
        return "[" + ", ".join(_write(item) for item in node) + "]"
    if isinstance(node, str):
        return _string(node)
    return json.dumps(node)


def _inside(path: _Path, text: str) -> str:
    """``text`` inside the keys and lists that lead to it."""
    before = "".join("[" if key is None else f"{{{_string(key)}: " for key in path)
    after = "".join("]" if key is None else "}" for key in reversed(path))
    return before + text + after


def _lengths(tree: Any) -> dict[int, int]:
    """How long each object and list is when written, by its ``id``, measured once."""
    lengths: dict[int, int] = {}

    def measure(node: Any) -> int:
        if not isinstance(node, list):
            return len(_write(node))
        if isinstance(node, _Object):
            members = sum(len(_string(key)) + 2 + measure(value) for key, value in node)
        else:
            members = sum(measure(item) for item in node)
        # The brackets, and ", " between two members.
        length = lengths[id(node)] = members + 2 * max(len(node), 1)
        return length

    measure(tree)
    return lengths


def _length(node: Any, lengths: dict[int, int]) -> int:
    return lengths[id(node)] if isinstance(node, list) else len(_write(node))
