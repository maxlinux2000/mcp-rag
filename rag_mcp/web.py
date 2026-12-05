"""Interfaz web local: subir documentos, ver inbox/processed/failed, borrar y buscar.

Corre en el mismo proceso que el servidor MCP (comparte índice y cola de ingesta), en otro puerto.
Seguridad (la interfaz sube, borra y sirve ficheros): solo loopback por defecto, comprobación de
Host/Origin (anti DNS-rebinding y CSRF), cabecera obligatoria en operaciones que modifican, nombres de
fichero saneados y solo se sirven ficheros que están en inbox/processed/failed."""
from __future__ import annotations

import html
import logging
import shutil
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import anyio
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from . import retrieval
from .config import Config
from .db import Store
from .embed import Embedder
from .ingest import ALLOWED_EXT, Ingestor, list_documents, unique_dest
from .rerank import Reranker
from .textdoc import line_of, read_text_file

log = logging.getLogger("rag_mcp.web")
_INDEX = Path(__file__).with_name("web_ui.html")
_MEDIA = {"pdf": "application/pdf", "txt": "text/plain; charset=utf-8", "md": "text/plain; charset=utf-8"}
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def _bad(msg: str, code: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=code)


def safe_name(name: str) -> str | None:
    """Nombre de fichero simple (sin rutas, sin ocultos, sin caracteres de control) o None."""
    if not name or len(name) > 200 or name != Path(name).name or name.startswith("."):
        return None
    if any(ord(ch) < 32 for ch in name) or "/" in name or "\\" in name:
        return None
    return name


def _inside(directory: Path, name: str) -> Path | None:
    n = safe_name(name)
    if not n:
        return None
    p = (directory / n)
    return p if p.resolve().parent == directory.resolve() else None


class WebGuard:
    """Middleware ASGI: Host local (si escucha en loopback) y, en PUT/POST/DELETE, mismo origen + cabecera."""

    def __init__(self, app, loopback: bool):
        self.app, self.loopback = app, loopback

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            host = h.get("host", "")
            hostname = host.rsplit(":", 1)[0] if not host.endswith("]") and host.count(":") == 1 else host
            problem = None
            if self.loopback and hostname.lower() not in _LOCAL_HOSTS:
                problem = "host no permitido"
            elif scope["method"] in ("PUT", "POST", "DELETE"):
                origin = h.get("origin")
                if h.get("x-rag-ui") != "1":
                    problem = "falta la cabecera X-RAG-UI"
                elif origin is not None and urlsplit(origin).netloc != host:
                    problem = "origen no permitido"
            if problem:
                log.warning("403 web: %s (Host=%r Origin=%r)", problem, host, h.get("origin"))
                await JSONResponse({"error": problem}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_web_app(cfg: Config, store: Store, embedder: Embedder, reranker: Reranker,
                  ingestor: Ingestor) -> Starlette:
    max_bytes = cfg.web_max_mb * 1024 * 1024

    # ------------------------------------------------------------------ helpers
    def log_path(name: str) -> Path | None:
        """Log de un fichero fallido: <nombre>.log (o el formato antiguo <stem>.log)."""
        for cand in (name + ".log", Path(name).stem + ".log"):
            p = _inside(cfg.failed, cand)
            if p and p.is_file():
                return p
        return None

    def doc_file(doc_id: str) -> tuple[object, Path | None]:
        row = store.get_doc(doc_id)
        if not row or not row["stored_name"]:
            return row, None
        p = _inside(cfg.processed, row["stored_name"])
        return row, (p if p and p.is_file() else None)

    @lru_cache(maxsize=16)
    def _text(path: str, mtime_ns: int) -> str:
        return read_text_file(path)

    def text_of(p: Path) -> str:
        return _text(str(p), p.stat().st_mtime_ns)

    # --------------------------------------------------------------------- páginas
    async def index(_: Request) -> Response:
        return HTMLResponse(_INDEX.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    # ---------------------------------------------------------------------- estado
    async def status(_: Request) -> Response:
        def run() -> dict:
            now = time.time()
            inbox = []
            for p in list_documents(cfg.inbox):
                if p.name == ingestor.current:
                    state = "processing"
                elif ingestor.deferred.get(p, 0) > now:
                    state = "retrying"
                else:
                    state = "waiting"
                st = p.stat()
                inbox.append({"name": p.name, "size": st.st_size, "state": state,
                              "kind": p.suffix.lower().lstrip(".")})

            docs = store.list_docs(None, 100000, 0)[1]
            known = {d["stored_name"] for d in docs if d["stored_name"]}
            processed = []
            for d in docs:
                f = _inside(cfg.processed, d["stored_name"]) if d["stored_name"] else None
                processed.append({
                    "doc_id": d["doc_id"], "name": d["filename"], "stored_name": d["stored_name"],
                    "kind": d["kind"], "pages": d["pages"], "chunks": d["chunks"], "languages": d["languages"],
                    "size": d["size_bytes"], "added_at": d["added_at"], "ocr": d["ocr"],
                    "missing": not (f and f.is_file()),
                })
            for p in list_documents(cfg.processed):       # ficheros sin entrada en el índice (p. ej. duplicados)
                if p.name not in known:
                    processed.append({"doc_id": None, "name": p.name, "stored_name": p.name,
                                      "kind": p.suffix.lower().lstrip("."), "size": p.stat().st_size,
                                      "orphan": True})
            failed, logs_used = [], set()
            for p in list_documents(cfg.failed):
                lp = log_path(p.name)
                if lp:
                    logs_used.add(lp.name)
                failed.append({"name": p.name, "size": p.stat().st_size, "kind": p.suffix.lower().lstrip("."),
                               "log": lp.name if lp else None, "log_size": lp.stat().st_size if lp else 0})
            orphan_logs = [{"name": p.name, "size": p.stat().st_size}
                           for p in sorted(cfg.failed.glob("*.log")) if p.name not in logs_used]
            return {
                "inbox": inbox, "processed": processed, "failed": failed, "orphan_logs": orphan_logs,
                "stats": store.stats(),
                "search": {
                    "embeddings": embedder.model if embedder.enabled else None,
                    "reranker": reranker.url if reranker.enabled else (cfg.rerank_note or "desactivado"),
                },
                "limits": {"max_mb": cfg.web_max_mb, "extensions": list(ALLOWED_EXT)},
            }
        return JSONResponse(await anyio.to_thread.run_sync(run))

    # ---------------------------------------------------------------------- subida
    async def upload(request: Request) -> Response:
        name = safe_name(request.query_params.get("name", ""))
        if not name:
            return _bad("nombre de fichero no válido")
        if Path(name).suffix.lower() not in ALLOWED_EXT:
            return _bad(f"tipo no admitido (solo {', '.join(ALLOWED_EXT)})", 415)
        try:
            declared = int(request.headers.get("content-length", "0"))
        except ValueError:
            declared = 0
        if declared > max_bytes:
            return _bad(f"el fichero supera el máximo de {cfg.web_max_mb} MB", 413)
        part = cfg.inbox / f".{name}.{int(time.time() * 1000)}.part"   # oculto: el vigilante lo ignora
        total, head = 0, b""
        try:
            with open(part, "wb") as f:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"el fichero supera el máximo de {cfg.web_max_mb} MB")
                    if len(head) < 1024:
                        head += chunk[: 1024 - len(head)]
                    await anyio.to_thread.run_sync(f.write, chunk)
            if total == 0:
                raise ValueError("fichero vacío")
            if name.lower().endswith(".pdf") and b"%PDF" not in head:
                raise ValueError("no parece un PDF")
        except ValueError as exc:
            part.unlink(missing_ok=True)
            return _bad(str(exc), 413 if "máximo" in str(exc) else 400)
        except Exception:
            part.unlink(missing_ok=True)
            raise
        dest = unique_dest(cfg.inbox, name)
        part.rename(dest)           # el vigilante verá un fichero completo
        log.info("subido %s (%d bytes)", dest.name, total)
        return JSONResponse({"name": dest.name, "size": total})

    # ---------------------------------------------------------------------- borrado
    async def delete_inbox(request: Request) -> Response:
        p = _inside(cfg.inbox, request.path_params["name"])
        if not p or not p.is_file():
            return _bad("no existe", 404)
        if p.name == ingestor.current:
            return _bad("se está procesando ahora mismo; espera a que termine", 409)
        p.unlink()
        ingestor.deferred.pop(p, None)
        log.info("borrado de inbox: %s", p.name)
        return JSONResponse({"deleted": p.name})

    async def delete_processed(request: Request) -> Response:
        doc_id = request.path_params["doc_id"]

        def run() -> tuple[dict, int]:
            row = store.get_doc(doc_id)
            if not row:
                return {"error": "no existe"}, 404
            p = _inside(cfg.processed, row["stored_name"]) if row["stored_name"] else None
            store.delete_document(doc_id)                 # primero el índice: así no queda nada que apunte al fichero
            if p and p.is_file():
                p.unlink()
            log.info("borrado de processed e índice: %s", row["filename"])
            return {"deleted": row["filename"]}, 200
        body, code = await anyio.to_thread.run_sync(run)
        return JSONResponse(body, status_code=code)

    async def delete_processed_file(request: Request) -> Response:
        """Fichero de processed/ que no está en el índice (duplicados…)."""
        p = _inside(cfg.processed, request.path_params["name"])
        if not p or not p.is_file():
            return _bad("no existe", 404)
        if any(d["stored_name"] == p.name for d in store.list_docs(None, 100000, 0)[1]):
            return _bad("ese fichero está indexado: bórralo desde su entrada", 409)
        p.unlink()
        return JSONResponse({"deleted": p.name})

    async def delete_failed(request: Request) -> Response:
        p = _inside(cfg.failed, request.path_params["name"])
        if not p or not p.is_file() or p.suffix.lower() not in ALLOWED_EXT:
            return _bad("no existe", 404)
        p.unlink()
        return JSONResponse({"deleted": p.name})

    async def get_failed_log(request: Request) -> Response:
        name = request.path_params["name"]
        lp = _inside(cfg.failed, name) if name.lower().endswith(".log") else log_path(name)
        if not lp or not lp.is_file():
            return _bad("no existe", 404)
        return PlainTextResponse(lp.read_text(encoding="utf-8", errors="replace")[:200_000])

    async def delete_failed_log(request: Request) -> Response:
        name = request.path_params["name"]
        lp = _inside(cfg.failed, name) if name.lower().endswith(".log") else log_path(name)
        if not lp or not lp.is_file() or lp.suffix != ".log":
            return _bad("no existe", 404)
        lp.unlink()
        return JSONResponse({"deleted": lp.name})

    # ------------------------------------------------------------- re-procesar / reset
    def to_inbox(src: Path, final_name: str) -> str:
        """Mueve un fichero a inbox/ sin que el vigilante lo vea a medias: primero con nombre oculto."""
        tmp = cfg.inbox / f".{final_name}.{int(time.time() * 1000)}.reprocess"
        shutil.move(str(src), tmp)
        dest = unique_dest(cfg.inbox, final_name)
        tmp.rename(dest)
        return dest.name

    def reprocess_doc(row) -> str:
        """Quita el documento del índice y devuelve su fichero a inbox/.

        Orden importante: el fichero espera oculto mientras se borra el índice; si entrase en inbox/
        con su entrada todavía indexada, la ingesta lo marcaría como duplicado."""
        src = _inside(cfg.processed, row["stored_name"]) if row["stored_name"] else None
        if not src or not src.is_file():
            raise FileNotFoundError("el fichero original ya no está en processed/")
        tmp = cfg.inbox / f".{row['filename']}.{int(time.time() * 1000)}.reprocess"
        shutil.move(str(src), tmp)
        try:
            store.delete_document(row["doc_id"])
        except Exception:
            shutil.move(str(tmp), str(src))     # nada cambia si no se pudo borrar el índice
            raise
        dest = unique_dest(cfg.inbox, row["filename"])
        tmp.rename(dest)
        log.info("re-procesar: %s -> inbox/%s", row["filename"], dest.name)
        return dest.name

    async def reprocess_one(request: Request) -> Response:
        doc_id = request.path_params["doc_id"]

        def run() -> tuple[dict, int]:
            row = store.get_doc(doc_id)
            if not row:
                return {"error": "no existe"}, 404
            try:
                return {"queued": reprocess_doc(row)}, 200
            except FileNotFoundError as exc:
                return {"error": f"{exc}; bórralo y vuelve a subirlo"}, 409
        body, code = await anyio.to_thread.run_sync(run)
        return JSONResponse(body, status_code=code)

    async def reprocess_file(request: Request) -> Response:
        """Fichero de processed/ sin entrada en el índice (tras un reset, duplicados…)."""
        p = _inside(cfg.processed, request.path_params["name"])
        if not p or not p.is_file() or p.suffix.lower() not in ALLOWED_EXT:
            return _bad("no existe", 404)

        def run() -> tuple[dict, int]:
            if any(d["stored_name"] == p.name for d in store.list_docs(None, 100000, 0)[1]):
                return {"error": "ese fichero está indexado: usa Re-procesar en su entrada"}, 409
            return {"queued": to_inbox(p, p.name)}, 200
        body, code = await anyio.to_thread.run_sync(run)
        return JSONResponse(body, status_code=code)

    async def reprocess_all(_: Request) -> Response:
        def run() -> dict:
            queued, skipped = 0, []
            docs = store.list_docs(None, 100000, 0)[1]
            known = {d["stored_name"] for d in docs if d["stored_name"]}
            for row in docs:
                try:
                    reprocess_doc(store.get_doc(row["doc_id"]))
                    queued += 1
                except Exception as exc:
                    skipped.append(f"{row['filename']}: {exc}")
            for p in list_documents(cfg.processed):          # sin índice (los duplicados se omiten)
                if p.name not in known and ".duplicado-" not in p.name:
                    try:
                        to_inbox(p, p.name)
                        queued += 1
                    except Exception as exc:
                        skipped.append(f"{p.name}: {exc}")
            log.info("re-procesar todo: %d en cola, %d omitidos", queued, len(skipped))
            return {"queued": queued, "skipped": skipped}
        return JSONResponse(await anyio.to_thread.run_sync(run))

    async def retry_failed(request: Request) -> Response:
        name = request.path_params["name"]
        p = _inside(cfg.failed, name)
        if not p or not p.is_file() or p.suffix.lower() not in ALLOWED_EXT:
            return _bad("no existe", 404)

        def run() -> dict:
            lp = log_path(p.name)
            queued = to_inbox(p, p.name)
            if lp and lp.is_file():
                lp.unlink()                                   # si vuelve a fallar se generará un log nuevo
            return {"queued": queued}
        return JSONResponse(await anyio.to_thread.run_sync(run))

    async def reset_db(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if body.get("confirm") != "RESETEAR":
            return _bad("falta la confirmación explícita", 400)
        if ingestor.current:
            return _bad("se está procesando un documento; espera a que termine", 409)

        def run() -> dict:
            before = store.stats()
            store.clear_all()
            try:
                store.conn().execute("VACUUM")               # recupera el espacio en disco
            except Exception as exc:                          # p. ej. una búsqueda en curso: no es grave
                log.info("VACUUM omitido: %s", exc)
            log.warning("índice reseteado: %d documentos y %d fragmentos eliminados (los ficheros se conservan)",
                        before["documents"], before["chunks"])
            return {"removed_documents": before["documents"], "removed_chunks": before["chunks"]}
        return JSONResponse(await anyio.to_thread.run_sync(run))

    # ---------------------------------------------------------------------- búsqueda
    async def search(request: Request) -> Response:
        q = request.query_params.get("q", "").strip()
        if not q:
            return _bad("consulta vacía")
        try:
            k = max(1, min(int(request.query_params.get("k", "10")), 30))
        except ValueError:
            k = 10

        def run() -> dict:
            res = retrieval.search(cfg, store, embedder, reranker, q, top_k=k,
                                   language=request.query_params.get("language") or None,
                                   filename=request.query_params.get("filename") or None, extras=True)
            hits = []
            for r in res["results"]:
                words = r["text"].split()
                preview = " ".join(words[:28]) + (" …" if len(words) > 28 else "")
                row, path = doc_file(r["doc_id"])
                kind = r["kind"]
                if kind == "pdf":
                    where = {"page": r["page"], "label": f"p. {r['page']}"}
                    url = f"/files/{r['doc_id']}#page={r['page']}" if path else None
                else:
                    where = {"page": r["page"], "label": f"p. {r['page']}"}
                    if path and r.get("char_start") is not None:
                        txt = text_of(path)
                        a, b = line_of(txt, r["char_start"]), line_of(txt, max(r["char_end"] - 1, r["char_start"]))
                        where["label"] = f"líneas {a}-{b}" if b != a else f"línea {a}"
                    url = f"/view/{r['doc_id']}?chunk={r['chunk_id']}#hit" if path else None
                hits.append({
                    "rank": r["rank"], "chunk_id": r["chunk_id"], "doc_id": r["doc_id"], "filename": r["filename"],
                    "kind": kind, "preview": preview, "page": where["page"], "where": where["label"],
                    "section": r.get("section"), "confidence": r["confidence"], "match": r["match"],
                    "semantic_similarity": r.get("semantic_similarity"),
                    "rerank_relevance": r.get("rerank_relevance"), "open_url": url,
                })
            return {"query": q, "confidence": res["confidence"], "aviso": res.get("aviso"),
                    "reranked": res.get("reranked", False), "hits": hits}
        return JSONResponse(await anyio.to_thread.run_sync(run))

    # ----------------------------------------------------------------- originales
    async def get_file(request: Request) -> Response:
        row, path = doc_file(request.path_params["doc_id"])
        if not path:
            return PlainTextResponse("no existe", status_code=404)
        return FileResponse(path, media_type=_MEDIA.get(row["kind"] or "pdf", "application/octet-stream"),
                            filename=row["filename"], content_disposition_type="inline",
                            headers={"X-Content-Type-Options": "nosniff"})

    async def view_text(request: Request) -> Response:
        row, path = doc_file(request.path_params["doc_id"])
        if not path or (row["kind"] or "pdf") == "pdf":
            return PlainTextResponse("no existe", status_code=404)

        def run() -> str:
            text = text_of(path)
            start = end = None
            cid = request.query_params.get("chunk", "")
            if cid.isdigit():
                ch = store.chunk_row(int(cid))
                if ch and ch["doc_id"] == row["doc_id"] and ch["char_start"] is not None:
                    start, end = min(ch["char_start"], len(text)), min(ch["char_end"], len(text))
            e = html.escape
            if start is None:
                body, note = e(text), ""
            else:
                body = f'{e(text[:start])}<mark id="hit">{e(text[start:end])}</mark>{e(text[end:])}'
                note = f" · fragmento resaltado: líneas {line_of(text, start)}-{line_of(text, max(end - 1, start))}"
            return (
                '<!doctype html><html lang="es"><meta charset="utf-8">'
                f"<title>{e(row['filename'])}</title>"
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                "<style>:root{color-scheme:light dark}body{margin:0;font:15px/1.55 ui-monospace,Consolas,monospace}"
                "header{position:sticky;top:0;padding:.6rem 1rem;background:Canvas;border-bottom:1px solid #8884;"
                "font:600 14px system-ui,sans-serif}pre{margin:0;padding:1rem;white-space:pre-wrap;word-wrap:break-word;"
                "max-width:90ch}mark{background:#ffd54a;color:#000;padding:.1em 0;scroll-margin-top:4rem}</style>"
                f"<header>{e(row['filename'])}{e(note)}</header><pre>{body}</pre></html>"
            )
        page = await anyio.to_thread.run_sync(run)
        return HTMLResponse(page, headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    routes = [
        Route("/", index),
        Route("/api/status", status),
        Route("/api/upload", upload, methods=["PUT"]),
        Route("/api/search", search),
        Route("/api/inbox/{name}", delete_inbox, methods=["DELETE"]),
        Route("/api/processed/{doc_id}", delete_processed, methods=["DELETE"]),
        Route("/api/processed-file/{name}", delete_processed_file, methods=["DELETE"]),
        Route("/api/failed/{name}", delete_failed, methods=["DELETE"]),
        Route("/api/failed-retry/{name}", retry_failed, methods=["POST"]),
        Route("/api/reprocess/{doc_id}", reprocess_one, methods=["POST"]),
        Route("/api/reprocess-file/{name}", reprocess_file, methods=["POST"]),
        Route("/api/reprocess-all", reprocess_all, methods=["POST"]),
        Route("/api/reset-db", reset_db, methods=["POST"]),
        Route("/api/failed-log/{name}", get_failed_log, methods=["GET"]),
        Route("/api/failed-log/{name}", delete_failed_log, methods=["DELETE"]),
        Route("/files/{doc_id}", get_file),
        Route("/view/{doc_id}", view_text),
    ]
    app = Starlette(routes=routes)
    loopback = cfg.web_host in ("127.0.0.1", "localhost", "::1")
    app.add_middleware(WebGuard, loopback=loopback)
    return app
