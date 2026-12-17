# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Cliente de embeddings: API OpenAI-compatible (llama-server --embeddings) u Ollama (/api/embed)."""
from __future__ import annotations

import httpx
import numpy as np

from . import runtime
from .config import Config


class EmbeddingUnavailable(Exception):
    """Fallo TRANSITORIO (servidor caído, cargando el modelo…): el PDF se reintenta más tarde."""


class EmbeddingFailed(Exception):
    """Fallo PERMANENTE (entrada rechazada, respuesta inválida): reintentar no lo arreglaría."""


def _is_ollama(url: str) -> bool:
    return url.rstrip("/").endswith("/api/embed")


class Embedder:
    MAX_CHARS = 6000   # defensa: una entrada enorme haría fallar al servidor (lote físico insuficiente)

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.enabled = cfg.embeddings_enabled
        self.model = cfg.embed_model if self.enabled else ""

    @property
    def url(self) -> str:
        """El llama-server que lanzó el supervisor (puerto libre elegido al arrancar) manda sobre config.env."""
        return runtime.embed_url or self.cfg.embed_url

    def embed(self, texts: list[str], kind: str = "doc", batch: int = 16) -> np.ndarray:
        if not self.enabled:
            raise EmbeddingUnavailable("embeddings desactivados (RAG_EMBED_MODEL vacío)")
        prefix = self.cfg.embed_doc_prefix if kind == "doc" else self.cfg.embed_query_prefix
        ollama = _is_ollama(self.url)
        timeout = self.cfg.query_timeout if kind == "query" else self.cfg.embed_timeout
        out: list[list[float]] = []
        for i in range(0, len(texts), batch):
            part = [(prefix + t)[: self.MAX_CHARS] for t in texts[i:i + batch]]
            body = {"model": self.model, "input": part}
            if not ollama:
                body["encoding_format"] = "float"
            try:
                r = httpx.post(self.url, json=body, timeout=timeout)
            except httpx.HTTPError as exc:
                raise EmbeddingUnavailable(
                    f"no se pudo contactar con {self.url} ({type(exc).__name__}, límite {timeout:.0f}s): {exc}") from exc
            if r.status_code in (404, 502, 503, 504):      # modelo cargándose / endpoint o modelo ausente
                raise EmbeddingUnavailable(
                    f"{self.url} respondió {r.status_code} (¿servidor de embeddings arrancando o sin --embeddings?): "
                    f"{r.text[:160]}")
            if r.status_code != 200:
                raise EmbeddingFailed(f"{self.url} respondió {r.status_code}: {r.text[:300]}")
            try:
                data = r.json()
                if ollama:
                    embs = data["embeddings"]
                else:
                    embs = [it["embedding"] for it in sorted(data["data"], key=lambda it: it.get("index", 0))]
            except (ValueError, KeyError, TypeError) as exc:
                raise EmbeddingFailed(f"respuesta de embeddings inesperada: {r.text[:200]}") from exc
            if len(embs) != len(part):
                raise EmbeddingFailed(f"se pidieron {len(part)} embeddings y llegaron {len(embs)}")
            out.extend(embs)
        arr = np.asarray(out, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return arr / norms
