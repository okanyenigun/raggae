"""Text embeddings: a small protocol, and adapters for OpenAI and sentence-transformers.

Generic model access, not tied to documents; the semantic chunker is one user.
"""

import asyncio
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .utils import require_library


@runtime_checkable
class Embedder(Protocol):
    """Turn texts into vectors whose closeness reflects closeness of meaning."""

    async def embed_async(self, texts: list[str]) -> list[list[float]]:
        """``embed`` for async callers, with the same vectors and failures."""
        ...

    def embed(self, texts: list[str]) -> list[list[float]]:
        """One vector per text, in the same order. Failures raise."""
        ...


class OpenAIEmbedder:
    """OpenAI's embedding models, through the OpenAI SDK (``pip install 'raggae[embed-openai]'``).

    ``model`` is an embedding model, such as ``"text-embedding-3-small"``.
    Every other keyword goes unchanged to ``openai.OpenAI`` (``api_key``,
    ``base_url``, ``timeout``, ``max_retries``, …); without ``api_key`` the SDK
    reads ``OPENAI_API_KEY`` from the environment. Or pass a client built
    elsewhere as ``client=``, with no other settings. Texts are sent
    ``batch_size`` at a time; ``dimensions`` shortens the vectors of models
    that support it. Provider errors come from the SDK unchanged.
    """

    def __init__(
        self,
        model: str,
        *,
        client: Any = None,
        dimensions: int | None = None,
        batch_size: int = 256,
        **settings: Any,
    ) -> None:
        if not isinstance(model, str):
            raise TypeError("model must be a string")
        if not model:
            raise ValueError("model must not be empty")
        _check_count("batch_size", batch_size)
        if dimensions is not None:
            _check_count("dimensions", dimensions)
        if client is None:
            client = require_library("openai", "embed-openai", "This embedder").OpenAI(
                **settings
            )
        elif settings:
            raise TypeError(
                "give either an OpenAI client as client= or its settings, not both; "
                f"unexpected with client=: {', '.join(sorted(settings))}"
            )
        if not callable(getattr(getattr(client, "embeddings", None), "create", None)):
            raise TypeError("client must be an OpenAI client, such as openai.OpenAI()")
        self._client = client
        self._model = model
        self._dimensions = dimensions
        self._batch_size = batch_size

    async def embed_async(self, texts: list[str]) -> list[list[float]]:
        """``embed``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.embed, texts)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            request: dict[str, Any] = {
                "model": self._model,
                "input": list(texts[start : start + self._batch_size]),
            }
            if self._dimensions is not None:
                request["dimensions"] = self._dimensions
            response = self._client.embeddings.create(**request)
            for item in sorted(response.data, key=lambda item: item.index):
                vectors.append(list(item.embedding))
        return vectors


class SentenceTransformerEmbedder:
    """A local embedding model, through sentence-transformers
    (``pip install 'raggae[embed-sentence-transformers]'``, which brings torch).

    ``model`` is a model name on the Hugging Face Hub, such as
    ``"sentence-transformers/all-MiniLM-L6-v2"`` (downloaded and cached the
    first time), or a local folder. Every other keyword goes unchanged to
    ``SentenceTransformer`` (``device``, ``cache_folder``, ``revision``, …);
    code shipped with a model runs only if ``trust_remote_code=True`` is
    passed. Texts are encoded ``batch_size`` at a time.
    """

    def __init__(
        self, model: str | Path, *, batch_size: int = 32, **settings: Any
    ) -> None:
        if not isinstance(model, str | Path):
            raise TypeError("model must be a model name or a path")
        if not str(model):
            raise ValueError("model must not be empty")
        _check_count("batch_size", batch_size)
        library = require_library(
            "sentence_transformers", "embed-sentence-transformers", "This embedder"
        )
        self._model = library.SentenceTransformer(str(model), **settings)
        self._batch_size = batch_size

    async def embed_async(self, texts: list[str]) -> list[list[float]]:
        """``embed``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.embed, texts)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._model.encode(
            list(texts),
            batch_size=self._batch_size,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return [[float(value) for value in vector] for vector in vectors]


def _check_count(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be an integer")
    if value < 1:
        raise ValueError(f"{name} must be at least 1")
