# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Reranker opcional (cross-encoder) vía HTTP.

Compatible con cualquier servidor que exponga un endpoint /rerank o /v1/rerank con el formato
Jina/Cohere, p. ej. `llama-server --reranking -m bge-reranker-v2-m3.gguf` (llama.cpp).
Petición: {"model", "query", "documents": [...], "top_n"} -> {"results": [{"index", "relevance_score"}]}."""
from __future__ import annotations

import os

import httpx

from . import runtime
from .config import Config


class RerankUnavailable(Exception):
    pass


class Reranker:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.model = cfg.rerank_model
        self.timeout = cfg.rerank_timeout

    @property
    def url(self) -> str:
        """Con llama-server propio (RERANK_GGUF en config.env) la URL es la del hijo en marcha, o ninguna si aún no
        arrancó (falta el motor o el modelo); con un endpoint externo, la de RAG_RERANK_URL."""
        if os.environ.get("RERANK_GGUF"):
            return runtime.rerank_url
        return self.cfg.rerank_url

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def scores(self, query: str, docs: list[str]) -> list[float]:
        """Una puntuación por documento, en el mismo orden de entrada."""
        try:
            r = httpx.post(
                self.url,
                json={"model": self.model, "query": query, "top_n": len(docs),
                      "documents": [d[:2500] for d in docs]},
                timeout=self.timeout,
            )
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RerankUnavailable(
                f"reranker no disponible ({type(exc).__name__}, límite {self.timeout:.0f}s): {exc}") from exc
        items = data.get("results") or data.get("data") or []
        out = [float("-inf")] * len(docs)
        for it in items:
            i = it.get("index")
            sc = it.get("relevance_score", it.get("score"))
            if isinstance(i, int) and 0 <= i < len(docs) and sc is not None:
                out[i] = float(sc)
        if all(x == float("-inf") for x in out):
            raise RerankUnavailable("respuesta de reranker inesperada")
        return out
