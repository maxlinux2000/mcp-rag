# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Configuración: todo se controla con variables de entorno (RAG_*)."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .platform_util import apply_env_file, default_data_home


MCP_HOST = "127.0.0.1"        # fijo: no va en mcp.json para no exponer el servidor por error
MCP_DEFAULT_PORT = 10007


def load_mcp_port(path: Path, default: int = MCP_DEFAULT_PORT) -> int:
    """Puerto del servidor MCP: única fuente = campo `port` de mcp.json (1024-65535).
    Si falta o no es válido se usa el puerto por defecto y se avisa por stderr."""
    try:
        port = int(json.loads(path.read_text(encoding="utf-8"))["port"])
        if 1024 <= port <= 65535:
            return port
        reason = f"puerto {port} fuera del rango 1024-65535"
    except FileNotFoundError:
        reason = "no existe (¿falta ejecutar install.sh?)"
    except Exception as exc:
        reason = f"no se pudo leer el puerto ({type(exc).__name__}: {exc})"
    print(f"rag-mcp: {path}: {reason}; se usa el puerto por defecto {default}", file=sys.stderr)
    return default


def _path(name: str, default: Path) -> Path:
    return Path(os.path.expanduser(os.environ.get(name) or str(default))).resolve()


@dataclass(frozen=True)
class Config:
    home: Path
    inbox: Path
    processed: Path
    failed: Path
    tmp: Path
    photos: Path              # fotos subidas a la espera de convertirse en un PDF
    photo_max_px: int         # lado mayor máximo (px) de una foto en el PDF; mayor => se reduce
    photo_quality: int        # calidad JPEG (1-95) al reducir/convertir
    db_path: Path
    host: str
    port: int
    mcp_json: Path            # descriptor del servidor: de aquí sale el puerto
    embed_url: str            # endpoint de embeddings (OpenAI-compatible /v1/embeddings, u Ollama /api/embed)
    embed_model: str          # "" o "none" => solo búsqueda por palabras clave (BM25)
    embed_doc_prefix: str     # p. ej. "passage: " para multilingual-e5
    embed_query_prefix: str   # p. ej. "query: " para multilingual-e5
    embed_context: bool       # antepone «título — sección» al texto que se embebe
    min_similarity: float     # descarta resultados solo-semánticos/parciales por debajo (si queda algo)
    low_similarity: float     # si la mejor similitud es menor, la respuesta incluye un aviso
    or_weight: float          # peso de la rama «alguno de los términos» en la fusión RRF
    rerank_url: str           # endpoint /rerank (estilo Jina/Cohere/llama.cpp); vacío = sin reranker
    rerank_model: str
    rerank_pool: int          # candidatos que se envían al reranker
    rerank_note: str          # motivo por el que el reranker está desactivado (lo escribe install.sh)
    web_enabled: bool         # interfaz web (subida, estado, buscador)
    web_host: str
    web_port: int
    web_max_mb: int          # tamaño máximo de un fichero subido
    rerank_min: float         # relevancia (0-1, sigmoide) mínima del mejor resultado para dar confianza
    extra_instructions: str   # texto de dominio que se añade a las instrucciones del servidor MCP
    summary_url: str          # endpoint /v1/chat/completions (OpenAI-compatible) para resumen/temas; vacío = extractivo
    summary_model: str        # nombre del modelo para resumen/temas (opcional) ("" = extractivo)
    chunk_chars: int
    chunk_max_chars: int
    chunk_min_chars: int
    min_confidence: str       # corte por defecto de search_knowledge: low | medium | high
    ocr: bool
    ocr_langs: str
    ocr_engine: str           # auto | tesseract | rapidocr
    rapidocr_rec: str         # modelo de reconocimiento latino opcional (RapidOCR)
    rapidocr_keys: str
    ocr_timeout: int
    embed_timeout: float      # s: embeddings al INDEXAR (lotes de 16 fragmentos)
    query_timeout: float      # s: embedding de la consulta al BUSCAR (si vence: solo palabras clave + aviso)
    rerank_timeout: float     # s: reranker al BUSCAR (si vence: sin reranking + aviso)
    summary_timeout: float    # s: resumen con LLM al indexar
    copy_timeout: float       # s: espera máxima a que un PDF termine de copiarse
    stable_seconds: float
    rescan_seconds: int
    allowed_origins: tuple[str, ...]  # orígenes extra permitidos (CORS); "*" = todos

    @property
    def embeddings_enabled(self) -> bool:
        return self.embed_model.strip().lower() not in ("", "none", "off", "false")


def _embed_url() -> str:
    """RAG_EMBED_URL, o (compatibilidad) RAG_OLLAMA_URL + /api/embed; por defecto llama-server local."""
    url = os.environ.get("RAG_EMBED_URL", "").strip()
    if url:
        return url
    ollama = os.environ.get("RAG_OLLAMA_URL", "").strip().rstrip("/")
    return f"{ollama}/api/embed" if ollama else "http://127.0.0.1:10008/v1/embeddings"


def _extra_instructions() -> str:
    """RAG_EXTRA_INSTRUCTIONS (texto) o RAG_EXTRA_INSTRUCTIONS_FILE (ruta a un fichero)."""
    path = os.environ.get("RAG_EXTRA_INSTRUCTIONS_FILE", "").strip()
    if path:
        try:
            return Path(os.path.expanduser(path)).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return os.environ.get("RAG_EXTRA_INSTRUCTIONS", "").replace("\\n", "\n").strip()


def load_config() -> Config:
    apply_env_file()           # config.env (si existe): permite arrancar sin bash ni systemd (macOS, Windows)
    home = _path("RAG_HOME", default_data_home())
    e = os.environ.get
    mcp_json = _path("RAG_MCP_JSON", home / "mcp.json")
    return Config(
        home=home,
        inbox=_path("RAG_INBOX", home / "inbox"),
        processed=_path("RAG_PROCESSED", home / "processed"),
        failed=_path("RAG_FAILED", home / "failed"),
        tmp=home / "tmp",
        photos=_path("RAG_PHOTOS", home / "photos"),
        photo_max_px=int(e("RAG_PHOTO_MAX_PX", "3508")),
        photo_quality=max(1, min(int(e("RAG_PHOTO_QUALITY", "85")), 95)),
        db_path=_path("RAG_DB", home / "db" / "rag.sqlite3"),
        host=MCP_HOST,
        port=load_mcp_port(mcp_json),
        mcp_json=mcp_json,
        embed_url=_embed_url(),
        embed_model=e("RAG_EMBED_MODEL", "bge-m3"),
        embed_doc_prefix=e("RAG_EMBED_DOC_PREFIX", ""),
        embed_query_prefix=e("RAG_EMBED_QUERY_PREFIX", ""),
        embed_context=e("RAG_EMBED_CONTEXT", "1").lower() not in ("0", "false", "no", "off"),
        min_similarity=float(e("RAG_MIN_SIMILARITY", "0.35")),
        low_similarity=float(e("RAG_LOW_SIMILARITY", "0.55")),
        or_weight=float(e("RAG_OR_WEIGHT", "0.4")),
        rerank_url=e("RAG_RERANK_URL", "").strip(),
        rerank_model=e("RAG_RERANK_MODEL", ""),
        rerank_pool=int(e("RAG_RERANK_POOL", "60")),
        rerank_min=float(e("RAG_RERANK_MIN", "0.5")),
        rerank_note=e("RAG_RERANK_NOTE", "").strip(),
        web_enabled=e("RAG_WEB", "1").lower() not in ("0", "false", "no", "off"),
        web_host=e("RAG_WEB_HOST", "127.0.0.1"),
        web_port=int(e("RAG_WEB_PORT", "10010")),
        web_max_mb=int(e("RAG_WEB_MAX_MB", "200")),
        extra_instructions=_extra_instructions(),
        summary_url=e("RAG_SUMMARY_URL", "").strip(),
        summary_model=e("RAG_SUMMARY_MODEL", ""),
        chunk_chars=int(e("RAG_CHUNK_CHARS", "1100")),
        chunk_max_chars=int(e("RAG_CHUNK_MAX_CHARS", "1800")),
        chunk_min_chars=int(e("RAG_CHUNK_MIN_CHARS", "250")),
        min_confidence=e("RAG_MIN_CONFIDENCE", "medium").strip().lower(),
        ocr=e("RAG_OCR", "1").lower() not in ("0", "false", "no", "off"),
        ocr_langs=e("RAG_OCR_LANGS", "spa+cat+eng"),
        ocr_engine=e("RAG_OCR_ENGINE", "auto").strip().lower(),
        rapidocr_rec=e("RAG_RAPIDOCR_REC", ""),
        rapidocr_keys=e("RAG_RAPIDOCR_KEYS", ""),
        ocr_timeout=int(e("RAG_OCR_TIMEOUT", "3600")),
        embed_timeout=float(e("RAG_EMBED_TIMEOUT", "300")),
        query_timeout=float(e("RAG_QUERY_TIMEOUT", "30")),
        rerank_timeout=float(e("RAG_RERANK_TIMEOUT", "45")),
        summary_timeout=float(e("RAG_SUMMARY_TIMEOUT", "300")),
        copy_timeout=float(e("RAG_COPY_TIMEOUT", "900")),
        stable_seconds=float(e("RAG_STABLE_SECONDS", "2")),
        rescan_seconds=int(e("RAG_RESCAN_SECONDS", "60")),
        allowed_origins=tuple(o.strip() for o in e("RAG_ALLOWED_ORIGINS", "").split(",") if o.strip()),
    )
