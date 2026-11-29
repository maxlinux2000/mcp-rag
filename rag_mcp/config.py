"""Configuración: todo se controla con variables de entorno (RAG_*)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _path(name: str, default: Path) -> Path:
    return Path(os.path.expanduser(os.environ.get(name) or str(default))).resolve()


@dataclass(frozen=True)
class Config:
    home: Path
    inbox: Path
    processed: Path
    failed: Path
    tmp: Path
    db_path: Path
    host: str
    port: int
    ollama_url: str
    embed_model: str          # "" o "none" => solo búsqueda por palabras clave (BM25)
    embed_doc_prefix: str     # p. ej. "passage: " para multilingual-e5
    embed_query_prefix: str   # p. ej. "query: " para multilingual-e5
    embed_context: bool       # antepone «título — sección» al texto que se embebe
    min_similarity: float     # descarta resultados solo-semánticos/parciales por debajo (si queda algo)
    low_similarity: float     # si la mejor similitud es menor, la respuesta incluye un aviso
    or_weight: float          # peso de la rama «alguno de los términos» en la fusión RRF
    rerank_url: str           # endpoint /rerank (estilo Jina/Cohere/llama.cpp); vacío = sin reranker
    rerank_model: str
    summary_model: str        # modelo LLM de Ollama para resumen/temas ("" = extractivo)
    chunk_chars: int
    chunk_max_chars: int
    ocr: bool
    ocr_langs: str
    ocr_timeout: int
    stable_seconds: float
    rescan_seconds: int
    allowed_origins: tuple[str, ...]  # orígenes extra permitidos (CORS); "*" = todos

    @property
    def embeddings_enabled(self) -> bool:
        return self.embed_model.strip().lower() not in ("", "none", "off", "false")


def load_config() -> Config:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    home = _path("RAG_HOME", data_home / "rag-mcp")
    e = os.environ.get
    return Config(
        home=home,
        inbox=_path("RAG_INBOX", home / "inbox"),
        processed=_path("RAG_PROCESSED", home / "processed"),
        failed=_path("RAG_FAILED", home / "failed"),
        tmp=home / "tmp",
        db_path=_path("RAG_DB", home / "db" / "rag.sqlite3"),
        host=e("RAG_HOST", "127.0.0.1"),
        port=int(e("RAG_PORT", "10007")),
        ollama_url=e("RAG_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
        embed_model=e("RAG_EMBED_MODEL", "bge-m3"),
        embed_doc_prefix=e("RAG_EMBED_DOC_PREFIX", ""),
        embed_query_prefix=e("RAG_EMBED_QUERY_PREFIX", ""),
        embed_context=e("RAG_EMBED_CONTEXT", "1").lower() not in ("0", "false", "no", "off"),
        min_similarity=float(e("RAG_MIN_SIMILARITY", "0.35")),
        low_similarity=float(e("RAG_LOW_SIMILARITY", "0.55")),
        or_weight=float(e("RAG_OR_WEIGHT", "0.4")),
        rerank_url=e("RAG_RERANK_URL", "").strip(),
        rerank_model=e("RAG_RERANK_MODEL", ""),
        summary_model=e("RAG_SUMMARY_MODEL", ""),
        chunk_chars=int(e("RAG_CHUNK_CHARS", "1100")),
        chunk_max_chars=int(e("RAG_CHUNK_MAX_CHARS", "1800")),
        ocr=e("RAG_OCR", "1").lower() not in ("0", "false", "no", "off"),
        ocr_langs=e("RAG_OCR_LANGS", "spa+cat+eng"),
        ocr_timeout=int(e("RAG_OCR_TIMEOUT", "3600")),
        stable_seconds=float(e("RAG_STABLE_SECONDS", "2")),
        rescan_seconds=int(e("RAG_RESCAN_SECONDS", "60")),
        allowed_origins=tuple(o.strip() for o in e("RAG_ALLOWED_ORIGINS", "").split(",") if o.strip()),
    )
