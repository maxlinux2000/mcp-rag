# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Búsqueda completa: híbrida -> umbral semántico -> rerank opcional -> vecinos -> confianza y avisos."""
from __future__ import annotations

import json

import logging
import math

from . import i18n
from .config import Config
from .textdoc import fmt_time
from .db import Store
from .embed import Embedder, EmbeddingFailed, EmbeddingUnavailable
from .rerank import Reranker, RerankUnavailable

log = logging.getLogger("rag_mcp.retrieval")


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(min(x, 50.0), -50.0)))


def confidence(cfg: Config, top: dict | None) -> tuple[str, dict]:
    """Confianza en que el mejor resultado responde a la consulta (high / medium / low).

    Se combinan señales independientes sobre el resultado nº 1. «high»: todas las disponibles se
    cumplen (y hay al menos dos); «low»: se cumple menos de la mitad; «medium»: el resto.
      terms    contiene todos los términos de la consulta, o todos menos uno
      semantic coseno >= RAG_LOW_SIMILARITY
      rerank   relevancia del reranker (sigmoide) >= RAG_RERANK_MIN
    Es una heurística: mide la fiabilidad real con `rag-mcp eval`."""
    if not top:
        return "low", {}
    sig: dict[str, bool] = {"terms": top["match"] in ("all_terms", "most_terms")}
    if "semantic_similarity" in top:
        sig["semantic"] = top["semantic_similarity"] >= cfg.low_similarity
    if "rerank_relevance" in top:
        sig["rerank"] = top["rerank_relevance"] >= cfg.rerank_min
    ok = sum(sig.values())
    if ok == len(sig) and len(sig) >= 2:
        return "high", sig
    if ok / len(sig) < 0.5:        # conservador: menos de la mitad de las señales -> baja
        return "low", sig
    return "medium", sig


SHORT_CHARS = 150
_LEVELS = {"low": 0, "medium": 1, "high": 2}
_ALIASES = {"mid": "medium", "med": "medium", "middle": "medium", "hight": "high"}


def norm_confidence(value: str | None, default: str = "medium") -> str:
    """Nivel mínimo de confianza (low / medium / high; también mid, med, hight). Error en inglés: lo lee el modelo."""
    v = (value or default).strip().lower()
    v = _ALIASES.get(v, v)
    if v not in _LEVELS:
        raise ValueError(f"min_confidence must be 'low', 'medium' (or 'mid') or 'high', not {value!r}")
    return v


def _video(extra_json: str | None, t: int | None) -> dict:
    """Campos de un fragmento de transcripción: timestamp, open_url (vídeo local en ese segundo) y source_url."""
    if not extra_json:
        return {}
    try:
        ex = json.loads(extra_json)
    except ValueError:
        return {}
    if ex.get("page_url") or (t is None and ex.get("source_url")):       # página web guardada: se abre su copia local
        out = {k: ex[k] for k in ("site", "source_url") if ex.get(k)}
        if ex.get("page_url"):
            out["open_url"] = ex["page_url"]
        return out
    if t is None:
        return {}
    out = {"timestamp": fmt_time(t)}
    if ex.get("video_url"):
        out["open_url"] = f"{ex['video_url'].split('#')[0]}#t={t}"
    if ex.get("source_url"):
        sep = "&" if "?" in ex["source_url"] else "?"
        out["source_url"] = f"{ex['source_url']}{sep}t={t}s"
    for k in ("channel", "playlist"):
        if ex.get(k):
            out[k] = ex[k]
    return out


def _cut(text: str) -> bool:
    """¿El fragmento empieza o acaba a media frase? (para que el modelo lo lea en contexto)."""
    t = text.strip()
    return bool(t) and (t[0].islower() or t[-1] not in ".!?:;)»\"”…")


def search(cfg: Config, store: Store, embedder: Embedder, reranker: Reranker, query: str,
           top_k: int = 8, language: str | None = None, filename: str | None = None,
           doc_id: str | None = None, around: int = 0, extras: bool = False, lang: str | None = None,
           min_confidence: str = "low") -> dict:
    """extras=True (interfaz web): añade por resultado `kind`, `char_start`, `char_end` y su propia `confidence`."""
    notes: list[str] = []
    qvec = None
    if embedder.enabled and embedder.store is None:
        embedder.attach(store)
    if embedder.enabled and embedder.mismatch:
        notes.append(i18n.t("note.modelchanged", lang))
    elif embedder.enabled:
        try:
            qvec = embedder.embed([query], kind="query")[0]
        except (EmbeddingUnavailable, EmbeddingFailed) as exc:
            notes.append(i18n.t("note.nosem", lang, err=exc))
            log.warning(notes[-1])
    else:
        notes.append(i18n.t("note.noemb", lang))

    pool = max(cfg.rerank_pool, top_k) if reranker.enabled else max(top_k * 2, 20)
    cands = store.search(query, qvec, embedder.ident, pool, language, filename, doc_id, cfg.or_weight)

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
            notes.append(i18n.t("note.norerank", lang, err=exc))
            log.warning(notes[-1])

    need = _LEVELS[norm_confidence(min_confidence, "low")]
    discarded, best_dropped = 0, None
    if need:                                              # corte: se descarta lo que no llega al nivel pedido
        keep = []
        for c in cands:
            lvl = _LEVELS[confidence(cfg, c)[0]]
            if lvl >= need:
                keep.append(c)
            elif best_dropped is None or lvl > best_dropped:
                best_dropped = lvl
        discarded = len(cands) - len(keep)
        cands = keep
    results = cands[:top_k]
    for n, r in enumerate(results, start=1):
        r["rank"] = n
        if around > 0:
            r["before"], r["after"] = store.neighbors(r["_doc_id"], r["_idx"], around)
        elif len(r["text"]) < SHORT_CHARS:                # un fragmento diminuto no dice nada solo: se añade el siguiente
            r["after"] = store.neighbors(r["_doc_id"], r["_idx"], 1)[1]
        t, extra = r.pop("_t", None), r.pop("_extra", None)
        video = _video(extra, t)
        if video:                                        # vídeo: enlace al segundo exacto; web: su copia local
            if "timestamp" in video:
                r.pop("page", None)
            r.update(video)
        if "timestamp" in video:
            pass
        elif _cut(r["text"]):
            r["truncated"] = True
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
    if need:
        out["min_confidence"] = norm_confidence(min_confidence, "low")
        if discarded:
            out["discarded"] = discarded
            if not results:
                best = [k for k, v in _LEVELS.items() if v == best_dropped][0]
                notes.append(f"No passage reached confidence '{out['min_confidence']}' ({discarded} weaker passages were "
                             f"discarded; the best was '{best}'). Do not conclude the library has nothing: retry with "
                             f"min_confidence='low' (or rephrase the query) and judge those passages yourself.")
    sims = [r["semantic_similarity"] for r in results if "semantic_similarity" in r]
    if sims:
        out["max_similarity"] = max(sims)
    if reranked:
        out["reranked"] = True

    if not results and discarded:
        pass                                              # el aviso del corte de confianza ya explica qué hacer
    elif not results:
        notes.append(i18n.t("note.none", lang))
    elif conf == "low":
        notes.append(i18n.t("note.low", lang, signals=i18n.t("note.low.sig_rerank" if "rerank" in signals else "note.low.sig_terms", lang)))
    elif conf == "medium":
        notes.append(i18n.t("note.mid", lang))
    if results and all(r["match"] != "all_terms" for r in results) and len(query.split()) > 1 and conf != "low":
        notes.append(i18n.t("note.notall", lang))
    if notes:
        out["warning"] = " ".join(notes)
    return out
