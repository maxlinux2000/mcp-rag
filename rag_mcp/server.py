# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Servidor MCP (streamable-http) con las herramientas de consulta del RAG."""
from __future__ import annotations

import asyncio
import time
import ipaddress
import logging
import re

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import PlainTextResponse

from . import i18n
from .config import Config
from .db import Store
from .embed import Embedder
from . import retrieval
from .ingest import Ingestor
from .rerank import Reranker

log = logging.getLogger("rag_mcp.server")

INSTRUCTIONS = """\
Local multilingual library of documents (PDF, TXT, MD).

Workflow:
1. get_knowledge_index: which documents exist (title, language, topics, summary).
2. search_knowledge: finds passages (keywords + semantic). The query can be in any language and
   also retrieves passages written in other languages.
3. get_document_sections: more context (chunk_id + around), one page, or a document's outline.

Rules:
- Answer ONLY from the passages returned. If it is not there, say it is not recorded in the
  documents; do not invent it or fill it in from prior knowledge without saying so.
- Do not mix findings from earlier queries: every claim must rest on a passage you have seen in
  this answer.
- If a passage looks cut off or does not fully answer, read it in context: get_document_sections
  with document, chunk_id and around=1 (or repeat the search with around=1).
- If the results are generic or barely related, rephrase with more specific terms, synonyms or the
  document's language, and filter with filename/doc_id/language.
- "rank" is only the order, not a certainty. Judge by reading the text. Look at "match" (all_terms
  is the strongest signal; some_terms/semantic_only may be about another topic) and at
  "warning"/"max_similarity": if they flag poorly matched results, do not use them as an answer:
  rephrase or say it is not recorded.
- "confidence" (high/medium/low) summarises how reliable the best result is: with "low" do NOT
  answer from that content (rephrase or say it is not recorded); with "medium" check that the text
  answers exactly what was asked.
- Always cite file and page."""


_recent: dict = {}   # consultas recientes (detección de repeticiones)


def build_server(cfg: Config, store: Store, embedder: Embedder, ingestor: Ingestor) -> FastMCP:
    reranker = Reranker(cfg)
    mcp = FastMCP(
        "rag-local",
        instructions=INSTRUCTIONS + (f"\n\nDomain context:\n{cfg.extra_instructions}" if cfg.extra_instructions else ""),
        host=cfg.host,
        port=cfg.port,
        streamable_http_path="/mcp",
        stateless_http=True,   # sobrevive a reinicios del servicio sin sesiones obsoletas
        json_response=False,
        # La validación Origin/Host la hace LocalGuard (más abajo): el SDK solo admite orígenes
        # http(s) exactos y rechaza con 403 a extensiones de navegador (chrome-extension://…).
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @mcp.tool()
    async def get_knowledge_index(language: str | None = None, limit: int = 100, offset: int = 0) -> dict:
        """Catalogue of indexed documents: doc_id, file name, title, languages, page count, main
        topics and a short summary. Use it first to learn what the library contains.

        language: filter by language code (es, en, ca…). limit/offset: pagination."""
        limit = max(1, min(limit, 500))
        total, docs = await asyncio.to_thread(store.list_docs, language, limit, max(0, offset))
        return {"total": total, "returned": len(docs), "offset": offset, "documents": docs}

    @mcp.tool()
    async def search_knowledge(
        query: str,
        top_k: int = 8,
        language: str | None = None,
        filename: str | None = None,
        doc_id: str | None = None,
        around: int = 0,
        min_confidence: str | None = None,
    ) -> dict:
        """Hybrid search (keywords + multilingual semantic) over the documents. Returns the most
        relevant passages, already sorted (rank 1 = best), with file, page, section and language.
        `rank` only orders: it is not a relevance measure. `semantic_similarity` is the real cosine.
        `match` says how each passage got in: all_terms (contains every query term, stem-based:
        "immobilize" ≈ "immobilise"), most_terms (all but one), some_terms (at least one) or
        semantic_only. `confidence` (high/medium/low) rates the best result using independent
        signals (terms, semantic similarity and, if a reranker is on, its 0-1 relevance in
        `rerank_relevance`). If it is "low" or a `warning` is present, take it seriously: rephrase
        or answer that it is not recorded.

        query: free text in any language. top_k: 1-30.
        language: restrict to passages in that language (es, en, ca…).
        filename: filter by file name (substring). doc_id: restrict to one document.
        around: 0-3; adds to each result the N neighbouring passages (before/after) of the same document.
        min_confidence: "low" | "medium" (alias "mid") | "high". Passages that score below this level are
        dropped before they reach you, so you never see the noise. Default "medium" (the server's
        RAG_MIN_CONFIDENCE). Use "high" when precision matters (doses, figures, rules) and you would rather get
        nothing than a doubtful passage; use "low" to see everything, e.g. when "medium" returned nothing
        (the reply then carries `discarded` and a warning) or the topic is vague or paraphrased.
        Results from video transcripts carry `timestamp` and `open_url` (a link that plays the video at that
        moment; give it to the user as a clickable link) plus `source_url` (the original online video).
        A result with `truncated: true` starts or ends mid-sentence: use `around` or get_document_sections to read it in context."""
        top_k = max(1, min(top_k, 30))
        around = max(0, min(around, 3))
        level = retrieval.norm_confidence(min_confidence, cfg.min_confidence)
        if not query.strip():
            raise ValueError("empty query")

        def run() -> dict:
            return retrieval.search(cfg, store, embedder, reranker, query, top_k, language, filename, doc_id, around, lang="en", min_confidence=level)

        key = (query.strip().lower(), top_k, language, filename, doc_id, around, level)
        now = time.monotonic()
        repeated = now - _recent.get(key, -1e9) < 60
        _recent[key] = now
        if len(_recent) > 200:
            for k in [k for k, t in _recent.items() if now - t > 60]:
                _recent.pop(k, None)
        out = await asyncio.to_thread(run)
        if repeated:
            msg = ("This exact query was just run: repeating it returns the same passages. "
                   "Rephrase it, use `around` or get_document_sections, or answer with what you already have.")
            out["warning"] = (out.get("warning", "") + " " + msg).strip()
        return out

    @mcp.tool()
    async def get_document_sections(
        document: str,
        page: int | None = None,
        chunk_id: int | None = None,
        around: int = 1,
    ) -> dict:
        """Look deeper into one document.

        document: doc_id (or prefix) or file name (a part is enough).
        With no other parameters it returns the outline (the PDF's table of contents, or pages with a preview).
        page: returns all passages on that page.
        chunk_id: returns that passage and `around` neighbouring passages on each side (more context)."""
        around = max(0, min(around, 10))

        def run() -> dict:
            doc = store.resolve_doc(document)
            head = {"doc_id": doc["doc_id"], "filename": doc["filename"], "title": doc["title"],
                    "pages": doc["pages"]}
            if chunk_id is not None:
                base, chunks = store.chunks_around(chunk_id, around)
                if not base or base["doc_id"] != doc["doc_id"]:
                    raise ValueError(f"chunk_id {chunk_id} does not belong to that document")
                return {**head, "chunks": chunks}
            if page is not None:
                return {**head, "page": page, "chunks": store.chunks_by_page(doc["doc_id"], page)}
            return {**head, "outline": store.doc_outline(doc["doc_id"])}

        return await asyncio.to_thread(run)

    @mcp.tool()
    async def get_status() -> dict:
        """Service status: number of documents/passages, ingest queue, failed files and search mode."""
        def run() -> dict:
            return {
                **store.stats(),
                "embeddings": embedder.model if embedder.enabled else "disabled (keyword search only)",
                "embeddings_state": embedder.info() if embedder.enabled else None,
                "reranker": reranker.url if reranker.enabled else (cfg.rerank_note or "disabled"),
                "ingest": ingestor.status(),
            }
        return await asyncio.to_thread(run)

    return mcp


# --------------------------------------------------------------------------
# Acceso desde clientes de navegador (Page Assist, etc.)
# --------------------------------------------------------------------------
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
_ORIGIN_RE = re.compile(
    r"^(?:(?:chrome|moz|safari-web)-extension://[^/]+"
    r"|https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?)$"
)


class LocalGuard:
    """Middleware ASGI puro (no rompe el streaming SSE).

    - Host: si el servidor escucha solo en loopback, exige Host local (anti DNS-rebinding).
    - Origin: sin Origin (curl, clientes de escritorio) pasa; con Origin solo se admiten
      extensiones de navegador, localhost y los de RAG_ALLOWED_ORIGINS. Una web cualquiera
      (https://evil.com) recibe 403.
    """

    def __init__(self, app, loopback: bool, extra_origins: tuple[str, ...]):
        self.app, self.loopback = app, loopback
        self.extra = {o.rstrip("/") for o in extra_origins}

    def _host_ok(self, host: str) -> bool:
        if not self.loopback:
            return True
        name = host.rsplit(":", 1)[0] if not host.endswith("]") and host.count(":") == 1 else host
        return name.lower() in _LOCAL_HOSTS

    def _origin_ok(self, origin: str) -> bool:
        return "*" in self.extra or origin.rstrip("/") in self.extra or bool(_ORIGIN_RE.match(origin))

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            origin = h.get("origin")
            if not self._host_ok(h.get("host", "")) or (origin is not None and not self._origin_ok(origin)):
                log.warning("403: Host=%r Origin=%r (añádelo a RAG_ALLOWED_ORIGINS si es legítimo)",
                            h.get("host"), origin)
                await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
                return
            token = i18n.set_request_lang(i18n.from_headers(h))      # textos de las herramientas en el idioma de KASAII
            try:
                await self.app(scope, receive, send)
            finally:
                i18n.set_request_lang(None)
            return
        await self.app(scope, receive, send)


def build_app(cfg: Config, mcp: FastMCP):
    """App ASGI final: MCP + validación Origin/Host + CORS (preflight incluido)."""
    app = mcp.streamable_http_app()
    try:
        loopback = ipaddress.ip_address(cfg.host).is_loopback
    except ValueError:
        loopback = cfg.host == "localhost"
    app.add_middleware(LocalGuard, loopback=loopback, extra_origins=cfg.allowed_origins)
    star = "*" in cfg.allowed_origins
    app.add_middleware(  # el último añadido es el más externo: responde al preflight antes que nadie
        CORSMiddleware,
        allow_origins=["*"] if star else list(cfg.allowed_origins),
        allow_origin_regex=_ORIGIN_RE.pattern,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id", "Mcp-Protocol-Version"],
        max_age=600,
    )
    return app
