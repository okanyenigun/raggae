"""Token counts: a small protocol, and adapters for tiktoken and Hugging Face.

Generic model access, not tied to documents; the token-counting chunkers are its users.
"""

from pathlib import Path
from typing import Protocol, runtime_checkable
from .utils import require_library


@runtime_checkable
class Tokenizer(Protocol):
    """Split text into the tokens an embedding model sees, without special tokens."""

    def token_starts(self, text: str) -> list[int]:
        """Where each token of the text starts, as character offsets in ascending order.

        Several tokens can start at the same character, when one character is
        split into several byte tokens.
        """
        ...

    def count(self, text: str) -> int:
        """How many tokens the text has on its own."""
        ...


class TiktokenTokenizer:
    """OpenAI's tokenizers, through tiktoken (``pip install 'raggae[chunk-tiktoken]'``).

    ``name`` is an encoding, such as ``"cl100k_base"`` or ``"o200k_base"``, or
    a model whose encoding tiktoken knows, such as ``"text-embedding-3-small"``.
    tiktoken downloads an encoding's file the first time it is used and caches
    it. Text that looks like a special token (``<|endoftext|>``) is counted as
    ordinary text.
    """

    def __init__(self, name: str) -> None:
        if not isinstance(name, str):
            raise TypeError("name must be a string")
        if not name:
            raise ValueError("name must not be empty")
        tiktoken = require_library("tiktoken", "chunk-tiktoken", "This tokenizer")
        try:
            self._encoding = tiktoken.get_encoding(name)
        except ValueError:
            try:
                self._encoding = tiktoken.encoding_for_model(name)
            except KeyError as error:
                raise ValueError(
                    f"tiktoken knows no encoding or model named {name!r}"
                ) from error

    def token_starts(self, text: str) -> list[int]:
        tokens = self._encoding.encode(text, disallowed_special=())
        return list(self._encoding.decode_with_offsets(tokens)[1])

    def count(self, text: str) -> int:
        return len(self._encoding.encode(text, disallowed_special=()))


class HuggingFaceTokenizer:
    """An open model's tokenizer, through Hugging Face ``tokenizers``
    (``pip install 'raggae[chunk-huggingface]'``).

    ``source`` is a ``tokenizer.json`` file, a folder holding one, or a model
    name on the Hugging Face Hub, such as ``"BAAI/bge-small-en-v1.5"``, whose
    ``tokenizer.json`` is downloaded and cached. Truncation and padding set in
    the file are turned off, so a long text is counted whole.
    """

    def __init__(self, source: str | Path) -> None:
        if not isinstance(source, str | Path):
            raise TypeError("source must be a path or a model name")
        if not str(source):
            raise ValueError("source must not be empty")
        tokenizers = require_library(
            "tokenizers", "chunk-huggingface", "This tokenizer"
        )
        path = Path(source)
        if path.is_dir():
            path = path / "tokenizer.json"
            if not path.is_file():
                raise FileNotFoundError(f"no tokenizer.json in {source}")
        if path.is_file():
            tokenizer = tokenizers.Tokenizer.from_file(str(path))
        else:
            tokenizer = tokenizers.Tokenizer.from_pretrained(str(source))
        tokenizer.no_truncation()
        tokenizer.no_padding()
        self._tokenizer = tokenizer

    def token_starts(self, text: str) -> list[int]:
        encoding = self._tokenizer.encode(text, add_special_tokens=False)
        return sorted(start for start, _ in encoding.offsets)

    def count(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)
