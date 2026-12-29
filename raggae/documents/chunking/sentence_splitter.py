"""Where sentences start: a small protocol, and built-in rules that need no dependency."""

import re
from typing import Protocol, runtime_checkable


@runtime_checkable
class SentenceSplitter(Protocol):
    """Find where the sentences of a text start."""

    def sentence_starts(self, text: str) -> list[int]:
        """Character offsets where sentences start, in ascending order.

        The first sentence starts at the text's start; the whitespace after a
        sentence belongs to it, so the next one starts at its first character.
        """
        ...


class RuleSentenceSplitter:
    """Find sentences by punctuation rules, with no dependency and no download.

    A sentence ends at ``.``, ``!``, ``?`` or ``…``, with any closing quotes or
    brackets, followed by whitespace and a word that does not start with a
    lowercase letter. It also ends right after ``。``, ``！`` or ``？``, with no
    space needed. A full stop does not end a sentence after a known
    abbreviation (``Dr.``, ``Fig.``, ``approx.``, …), a single letter (``J.``),
    letters with dots (``U.S.``, ``e.g.``, ``p.m.``), a number opening a line
    (``1.``, a list item), or a number after a label word opening a line
    (``Figure 1.``, ``Table 2.1.``, ``Section 3.``: a caption or heading). A
    line break alone is not a sentence end.

    Known misses: an abbreviation that really ends a sentence followed by a
    capital is not split, nor is a sentence ending in a labelled number on a
    line of its own ("Figure 1." alone); the abbreviations and labels are
    English; a sentence starting with a lowercase word is joined to the one
    before.
    """

    # Abbreviations whose full stop does not end a sentence (lowercase, without the final dot).
    _ABBREVIATIONS = frozenset(
        {
            "mr",
            "mrs",
            "ms",
            "dr",
            "prof",
            "st",
            "jr",
            "sr",
            "fig",
            "figs",
            "no",
            "nos",
            "vs",
            "etc",
            "cf",
            "al",
            "inc",
            "ltd",
            "co",
            "corp",
            "approx",
            "dept",
            "est",
            "vol",
            "p",
            "pp",
            "eq",
            "ref",
            "sec",
            "jan",
            "feb",
            "mar",
            "apr",
            "jun",
            "jul",
            "aug",
            "sep",
            "sept",
            "oct",
            "nov",
            "dec",
        }
    )
    # Terminal punctuation and any closing quotes or brackets: Western marks need whitespace after.
    _END = re.compile(r"[.!?…]+[\"'”’»)\]]*(?=\s)|[。！？]+[」』”’)）]*")
    _CLOSERS = "\"'”’»)]"
    # Words that, opening a line with a number after them, label a caption or heading ("Figure 1.").
    _LABELS = frozenset(
        {
            "figure",
            "fig",
            "table",
            "tab",
            "chart",
            "image",
            "photo",
            "plate",
            "exhibit",
            "listing",
            "box",
            "equation",
            "eq",
            "section",
            "sec",
            "chapter",
            "ch",
            "part",
            "appendix",
            "step",
            "page",
        }
    )
    _NUMBER = re.compile(r"\d+(?:\.\d+)*[a-z]?")
    _OPENERS = "(\"'“‘[«"
    _DOTTED = re.compile(r"(?:[a-z]\.)+[a-z]")

    def sentence_starts(self, text: str) -> list[int]:
        if not text.strip():
            return []
        starts = [0]
        for match in self._END.finditer(text):
            following = match.end()
            while following < len(text) and text[following].isspace():
                following += 1
            if following >= len(text):
                continue
            if match.group()[0] not in "。！？":
                if text[following].islower() or self._abbreviated(text, match):
                    continue
            starts.append(following)
        return starts

    @classmethod
    def _abbreviated(cls, text: str, match: re.Match[str]) -> bool:
        """Whether the full stop ending ``match`` closes an abbreviation, not a sentence."""
        if match.group().rstrip(cls._CLOSERS) != ".":
            return False
        start = match.start()
        while start > 0 and not text[start - 1].isspace():
            start -= 1
        word = text[start : match.start()].lower().lstrip(cls._OPENERS)
        if cls._NUMBER.fullmatch(word):
            return cls._opens_line(text, start) or cls._labelled(text, start)
        return (
            word in cls._ABBREVIATIONS
            or (len(word) == 1 and word.isalpha())
            or cls._DOTTED.fullmatch(word) is not None
        )

    @staticmethod
    def _opens_line(text: str, position: int) -> bool:
        """Whether only spaces or tabs stand between the line's start and ``position``."""
        while position > 0 and text[position - 1] in " \t":
            position -= 1
        return position == 0 or text[position - 1] == "\n"

    @classmethod
    def _labelled(cls, text: str, number: int) -> bool:
        """Whether the number starting at ``number`` follows a label word that opens a line."""
        end = number
        while end > 0 and text[end - 1] in " \t":
            end -= 1
        start = end
        while start > 0 and not text[start - 1].isspace():
            start -= 1
        return (
            start < end
            and text[start:end].lower().rstrip(".") in cls._LABELS
            and cls._opens_line(text, start)
        )
