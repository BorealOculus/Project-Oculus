"""Local sentence embeddings (fastembed, BAAI/bge-small-en-v1.5, 384 dims, CPU)."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

MODEL_NAME = "BAAI/bge-small-en-v1.5"
MODEL_DIR = Path(__file__).resolve().parent.parent / "data" / "models"
DIMS = 384


class Embedder:
    def __init__(self, model_name: str = MODEL_NAME, cache_dir: Path = MODEL_DIR) -> None:
        self._model_name = model_name
        self._cache_dir = cache_dir
        self._model = None
        self._lock = asyncio.Lock()

    def _load(self):
        from fastembed import TextEmbedding

        # Under a container CPU limit, the default thread pool gets throttled constantly (measured: 229 ms per
        # message at --cpus 1.0 vs 12 ms single-threaded). EMBED_THREADS=1 in docker-compose.yml.
        threads = int(os.environ.get("EMBED_THREADS", "0")) or None
        return TextEmbedding(self._model_name, cache_dir=str(self._cache_dir), threads=threads)

    async def _ensure(self) -> None:
        if self._model is None:
            async with self._lock:
                if self._model is None:
                    self._model = await asyncio.to_thread(self._load)
                    log.info("embedding model loaded")

    async def embed(self, texts: list[str]) -> np.ndarray:
        """Returns an (n, 384) float32 array of unit vectors."""
        await self._ensure()
        vectors = await asyncio.to_thread(lambda: np.array(list(self._model.embed(texts)), dtype=np.float32))
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors / np.maximum(norms, 1e-9)

    async def embed_one(self, text: str) -> np.ndarray:
        return (await self.embed([text]))[0]
