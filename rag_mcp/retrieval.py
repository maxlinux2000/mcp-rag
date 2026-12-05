"""Búsqueda completa: híbrida -> umbral semántico -> rerank opcional -> vecinos -> confianza y avisos."""
from __future__ import annotations

import logging
import math

from .config import Config
from .db import Store
from .embed import Embedder, EmbeddingFailed, EmbeddingUnavailable
from .rerank import Reranker, RerankUnavailable

log = logging.getLogger("rag_mcp.retrieval")


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(min(x, 50.0), -50.0)))


def confidence(cfg: Config, top: dict | None) -> tuple[str, dict]:
    """Confianza en que el mejor resultado responde a la consulta (alta / media / baja).

    Se combinan señales independientes sobre el resultado nº 1. «alta»: todas las disponibles se
    cumplen (y hay al menos dos); «baja»: se cumple menos de la mitad; «media»: el resto.
      terms    contiene todos los términos de la consulta, o todos menos uno
      semantic coseno >= RAG_LOW_SIMILARITY
      rerank   relevancia del reranker (sigmoide) >= RAG_RERANK_MIN
    Es una heurística: mide la fiabilidad real con `rag-mcp eval`."""
    if not top:
        return "baja", {}
    sig: dict[str, bool] = {"terms": top["match"] in ("all_terms", "most_terms")}
    if "semantic_similarity" in top:
        sig["semantic"] = top["semantic_similarity"] >= cfg.low_similarity
    if "rerank_relevance" in top:
        sig["rerank"] = top["rerank_relevance"] >= cfg.rerank_min
    ok = sum(sig.values())
    if ok == len(sig) and len(sig) >= 2:
        return "alta", sig
    if ok / len(sig) < 0.5:        # conservador: menos de la mitad de las señales -> baja
        return "baja", sig
    return "media", sig


def search(cfg: Config, store: Store, embedder: Embedder, reranker: Reranker, query: str,
           top_k: int = 8, language: str | None = None, filename: str | None = None,
           doc_id: str | None = None, around: int = 0, extras: bool = False) -> dict:
    """extras=True (interfaz web): añade por resultado `kind`, `char_start`, `char_end` y su propia `confidence`."""
    notes: list[str] = []
    qvec = None
    if embedder.enabled:
        try:
            qvec = embedder.embed([query], kind="query")[0]
        except (EmbeddingUnavailable, EmbeddingFailed) as exc:
            notes.append(f"Búsqueda semántica no disponible, solo palabras clave: {exc}")
            log.warning(notes[-1])
    else:
        notes.append("Embeddings desactivados: solo búsqueda por palabras clave.")

    pool = max(cfg.rerank_pool, top_k) if reranker.enabled else max(top_k * 2, 20)
    cands = store.search(query, qvec, embedder.model, pool, language, filename, doc_id, cfg.or_weight)

    # Umbral semántico: quita lo que no contiene (casi) todos los términos y se parece poco.
    # Si no quedara nada se conservan los candidatos (y la confianza lo reflejará).
    if qvec is not None and cfg.min_similarity > 0:
        kept = [c for c in cands if c["match"] in ("all_terms", "most_terms")
                or c.get("semantic_similarity") is None
                or c["semantic_similarity"] >= cfg.min_similarity]
        if kept:
            cands = kept

    reranked = False
    if reranker.enabled and len(cands) > 1:
        try:
            raw = reranker.scores(query, [c["text"] for c in cands])
            unit = all(0.0 <= x <= 1.0 for x in raw if x != float("-inf"))
            for c, s in zip(cands, raw):
                c["rerank_score"] = round(s, 4)
                c["rerank_relevance"] = round(s if unit else _sigmoid(s), 4)
            cands.sort(key=lambda c: c["rerank_score"], reverse=True)
            reranked = True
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
        kind, start, end = r.pop("_kind", "pdf"), r.pop("_start", None), r.pop("_end", None)
        if extras:
            r["kind"], r["char_start"], r["char_end"] = kind, start, end
            r["confidence"] = confidence(cfg, r)[0]

    conf, signals = confidence(cfg, results[0] if results else None)
    out: dict = {"query": query, "count": len(results), "confidence": conf, "results": results}
    if signals:
        out["confidence_signals"] = signals
    sims = [r["semantic_similarity"] for r in results if "semantic_similarity" in r]
    if sims:
        out["max_similarity"] = max(sims)
    if reranked:
        out["reranked"] = True

    if not results:
        notes.append("Sin resultados: la biblioteca no parece contener esto. Reformula o responde que no consta.")
    elif conf == "baja":
        notes.append(
            "CONFIANZA BAJA: el mejor fragmento cumple pocas señales de relevancia (términos, similitud"
            + (", reranker" if "rerank" in signals else "") + "). No lo presentes como respuesta: "
            "reformula con términos más específicos o sinónimos, y si sigue igual di que no consta."
        )
    elif conf == "media":
        notes.append("Confianza media: verifica leyendo el texto que el fragmento responde exactamente a la pregunta.")
    if results and all(r["match"] != "all_terms" for r in results) and len(query.split()) > 1 and conf != "baja":
        notes.append("Ningún fragmento contiene todos los términos de la consulta.")
    if notes:
        out["aviso"] = " ".join(notes)
    return out
