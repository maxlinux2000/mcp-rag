# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Servidor MCP (streamable-http) con las herramientas de consulta del RAG."""
from __future__ import annotations

import asyncio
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
Biblioteca local de PDFs multiidioma (español, inglés, catalán/valenciano…).

Flujo:
1. get_knowledge_index: qué documentos existen (título, idioma, temas, resumen).
2. search_knowledge: busca fragmentos (palabras clave + semántica). La consulta puede estar en cualquier
   idioma y recupera también fragmentos en otros idiomas.
3. get_document_sections: más contexto (chunk_id + around), una página, o el esquema de un documento.

Reglas:
- Responde SOLO con lo que aparece en los fragmentos devueltos. Si no está, di que no consta en los
  documentos; no lo inventes ni lo completes con conocimiento previo sin avisarlo.
- No mezcles hallazgos de consultas anteriores: cada afirmación debe apoyarse en un fragmento que hayas
  visto en esta respuesta.
- Si un fragmento parece cortado o no responde del todo, léelo ampliado: get_document_sections con
  document, chunk_id y around=1 (o repite la búsqueda con around=1).
- Si los resultados son genéricos o poco relacionados, reformula con términos más específicos,
  sinónimos o el idioma del documento, y filtra con filename/doc_id/language.
- "rank" es solo el orden; no indica certeza. Juzga leyendo el texto. Fíjate en "match" (all_terms es
  la señal más fuerte; some_terms/semantic_only pueden ser de otro tema) y en "aviso"/"max_similarity":
  si avisan de resultados poco afinados, no los uses como respuesta: reformula o di que no consta.
- "confidence" resume la fiabilidad del mejor resultado: con "baja" NO respondas con ese contenido
  (reformula o di que no consta); con "media" comprueba que el texto responde exactamente a lo preguntado.
- Cita siempre archivo y página."""


def build_server(cfg: Config, store: Store, embedder: Embedder, ingestor: Ingestor) -> FastMCP:
    reranker = Reranker(cfg)
    mcp = FastMCP(
        "rag-local",
        instructions=INSTRUCTIONS + (f"\n\nContexto del dominio:\n{cfg.extra_instructions}" if cfg.extra_instructions else ""),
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
        """Catálogo de documentos indexados: doc_id, nombre, título, idiomas, nº de páginas, temas
        principales y un resumen breve. Úsalo primero para saber qué hay en la biblioteca.

        language: filtra por código de idioma (es, en, ca…). limit/offset: paginación."""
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
    ) -> dict:
        """Búsqueda híbrida (palabras clave + semántica multilingüe) sobre los PDFs. Devuelve los fragmentos
        más relevantes, ya ordenados (rank 1 = el mejor), con archivo, página, sección e idioma.
        `rank` solo ordena: no es una medida de relevancia. `semantic_similarity` es el coseno real.
        `match` indica cómo entró cada fragmento: all_terms (contiene todos los términos de la consulta,
        por raíces: «inmovilizar» ≈ «inmovilice»), most_terms (todos menos uno), some_terms (alguno) o
        semantic_only. `confidence` (alta/media/baja) valora el mejor resultado con señales independientes
        (términos, similitud semántica y, si hay reranker, su relevancia 0-1 en `rerank_relevance`).
        Si es "baja" o hay `aviso`, tómalo en serio: reformula o responde que no consta.

        query: texto libre en cualquier idioma. top_k: 1-30.
        language: restringe a fragmentos en ese idioma (es, en, ca…).
        filename: filtro por nombre de archivo (subcadena). doc_id: restringe a un documento.
        around: 0-3; añade a cada resultado los N fragmentos vecinos (before/after) del mismo documento."""
        top_k = max(1, min(top_k, 30))
        around = max(0, min(around, 3))
        if not query.strip():
            raise ValueError("query vacía")

        def run() -> dict:
            return retrieval.search(cfg, store, embedder, reranker, query, top_k, language, filename, doc_id, around)

        return await asyncio.to_thread(run)

    @mcp.tool()
    async def get_document_sections(
        document: str,
        page: int | None = None,
        chunk_id: int | None = None,
        around: int = 1,
    ) -> dict:
        """Profundiza en un documento.

        document: doc_id (o prefijo) o nombre de archivo (basta una parte).
        Sin más parámetros devuelve el esquema (secciones del índice del PDF, o páginas con vista previa).
        page: devuelve todos los fragmentos de esa página.
        chunk_id: devuelve ese fragmento y `around` fragmentos vecinos a cada lado (más contexto)."""
        around = max(0, min(around, 10))

        def run() -> dict:
            doc = store.resolve_doc(document)
            head = {"doc_id": doc["doc_id"], "filename": doc["filename"], "title": doc["title"],
                    "pages": doc["pages"]}
            if chunk_id is not None:
                base, chunks = store.chunks_around(chunk_id, around)
                if not base or base["doc_id"] != doc["doc_id"]:
                    raise ValueError(f"chunk_id {chunk_id} no pertenece a ese documento")
                return {**head, "chunks": chunks}
            if page is not None:
                return {**head, "page": page, "chunks": store.chunks_by_page(doc["doc_id"], page)}
            return {**head, "outline": store.doc_outline(doc["doc_id"])}

        return await asyncio.to_thread(run)

    @mcp.tool()
    async def get_status() -> dict:
        """Estado del servicio: nº de documentos/fragmentos, cola de ingesta, PDFs fallidos y modo de búsqueda."""
        def run() -> dict:
            return {
                **store.stats(),
                "embeddings": embedder.model if embedder.enabled else "desactivados (solo BM25)",
                "reranker": reranker.url if reranker.enabled else (cfg.rerank_note or "desactivado"),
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
