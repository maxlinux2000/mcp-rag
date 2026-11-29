"""Búsqueda completa: híbrida -> umbral semántico -> rerank opcional -> vecinos -> avisos."""
from __future__ import annotations

import logging

from .config import Config
from .db import Store
from .embed import Embedder, EmbeddingUnavailable
from .rerank import Reranker, RerankUnavailable

log = logging.getLogger("rag_mcp.retrieval")


def search(cfg: Config, store: Store, embedder: Embedder, reranker: Reranker, query: str,
           top_k: int = 8, language: str | None = None, filename: str | None = None,
           doc_id: str | None = None, around: int = 0) -> dict:
    notes: list[str] = []
    qvec = None
    if embedder.enabled:
        try:
            qvec = embedder.embed([query], kind="query")[0]
        except EmbeddingUnavailable as exc:
            notes.append(f"Búsqueda semántica no disponible, solo palabras clave: {exc}")
            log.warning(notes[-1])
    else:
        notes.append("Embeddings desactivados: solo búsqueda por palabras clave.")

    pool = max(top_k * 3, 30) if reranker.enabled else max(top_k * 2, 20)
    cands = store.search(query, qvec, embedder.model, pool, language, filename, doc_id, cfg.or_weight)

    # Umbral semántico: quita lo que ni contiene todos los términos ni se parece lo bastante.
    # Si no quedara nada se conservan los candidatos (y el aviso lo señala).
    if qvec is not None and cfg.min_similarity > 0:
        kept = [c for c in cands if c["match"] == "all_terms"
                or c.get("semantic_similarity") is None
                or c["semantic_similarity"] >= cfg.min_similarity]
        if kept:
            cands = kept

    if reranker.enabled and len(cands) > 1:
        try:
            sc = reranker.scores(query, [c["text"] for c in cands])
            for c, s in zip(cands, sc):
                c["rerank_score"] = round(s, 4)
            cands.sort(key=lambda c: c["rerank_score"], reverse=True)
        except RerankUnavailable as exc:
            notes.append(f"Sin reranking: {exc}")
            log.warning(notes[-1])

    results = cands[:top_k]
    for n, r in enumerate(results, start=1):
        r["rank"] = n
        if around > 0:
            r["before"], r["after"] = store.neighbors(r["_doc_id"], r["_idx"], around)
        r.pop("_doc_id", None)
        r.pop("_idx", None)

    out: dict = {"query": query, "count": len(results), "results": results}
    sims = [r["semantic_similarity"] for r in results if "semantic_similarity" in r]
    if sims:
        out["max_similarity"] = max(sims)
        if max(sims) < cfg.low_similarity:
            notes.append(
                f"Resultados poco afinados (similitud semántica máxima {max(sims):.2f} < {cfg.low_similarity:.2f}): "
                "puede que los documentos no traten esto. Reformula con términos más específicos, sinónimos o "
                "el idioma del documento; si sigue igual, responde que no consta."
            )
    if results and all(r["match"] != "all_terms" for r in results) and len(query.split()) > 1:
        notes.append("Ningún fragmento contiene todos los términos de la consulta (solo coincidencias parciales o semánticas).")
    if notes:
        out["aviso"] = " ".join(notes)
    return out
