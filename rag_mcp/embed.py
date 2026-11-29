"""Cliente de embeddings contra Ollama (/api/embed)."""
from __future__ import annotations

import httpx
import numpy as np

from .config import Config


class EmbeddingUnavailable(Exception):
    """Ollama no responde o falta el modelo: es un fallo temporal, no del PDF."""


class Embedder:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.enabled = cfg.embeddings_enabled
        self.model = cfg.embed_model if self.enabled else ""

    def embed(self, texts: list[str], kind: str = "doc", batch: int = 16) -> np.ndarray:
        if not self.enabled:
            raise EmbeddingUnavailable("embeddings desactivados (RAG_EMBED_MODEL vacío)")
        prefix = self.cfg.embed_doc_prefix if kind == "doc" else self.cfg.embed_query_prefix
        out: list[list[float]] = []
        for i in range(0, len(texts), batch):
            part = [prefix + t for t in texts[i:i + batch]]
            try:
                r = httpx.post(
                    f"{self.cfg.ollama_url}/api/embed",
                    json={"model": self.model, "input": part},
                    timeout=300,
                )
            except httpx.HTTPError as exc:
                raise EmbeddingUnavailable(f"no se pudo contactar con Ollama: {exc}") from exc
            if r.status_code == 404:
                raise EmbeddingUnavailable(
                    f"Ollama no tiene el modelo '{self.model}' (ejecuta: ollama pull {self.model})"
                )
            if r.status_code != 200:
                raise EmbeddingUnavailable(f"Ollama respondió {r.status_code}: {r.text[:200]}")
            embs = r.json().get("embeddings")
            if not embs or len(embs) != len(part):
                raise EmbeddingUnavailable("respuesta de embeddings inesperada")
            out.extend(embs)
        arr = np.asarray(out, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return arr / norms
