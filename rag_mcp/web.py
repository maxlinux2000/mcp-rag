# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Interfaz web local: subir documentos, ver inbox/processed/failed, borrar y buscar.

Corre en el mismo proceso que el servidor MCP (comparte índice y cola de ingesta), en otro puerto.
Seguridad (la interfaz sube, borra y sirve ficheros): solo loopback por defecto, comprobación de
Host/Origin (anti DNS-rebinding y CSRF), cabecera obligatoria en operaciones que modifican, nombres de
fichero saneados y solo se sirven ficheros que están en inbox/processed/failed."""
from __future__ import annotations

import html
import json
import logging
import math
import os
import shutil
import threading
import time
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import anyio
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from . import crop as cropmod
from . import i18n
from . import mdview
from . import ocr as ocrlib
from . import photos as photolib
from . import models as modelslib
from . import retrieval
from . import runtime
from .config import Config
from .db import Store
from .embed import Embedder
from .ingest import ALLOWED_EXT, Ingestor, is_ocr_copy, list_documents, list_originals, unique_dest
from .platform_util import IS_MAC, IS_WINDOWS
from .rerank import Reranker
from .textdoc import line_of, parse_front_matter, read_text_file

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


_WIN_BAD = re.compile(r'[<>:"|?*]')
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def portable_name(name: str) -> str:
    """Windows no admite <>:\"|?* ni nombres como CON/NUL ni terminar en punto o espacio: en Windows se sustituyen
    para que subir «a:b.pdf» no falle a medias. En Linux/macOS el nombre se respeta tal cual."""
    if os.name != "nt":
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = _WIN_BAD.sub("_", stem).rstrip(" .") or "fichero"
    if stem.split(".")[0].upper() in _WIN_RESERVED:
        stem = "_" + stem
    return f"{stem}.{_WIN_BAD.sub('_', ext)}" if dot else stem


def _inside(directory: Path, name: str) -> Path | None:
    n = safe_name(name)
    if not n:
        return None
    p = (directory / n)
    return p if p.resolve().parent == directory.resolve() else None


FRAME_ANCESTORS = "frame-ancestors http://127.0.0.1:* http://localhost:* http://[::1]:*"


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
        await self.app(scope, receive, self._with_framing(send) if scope["type"] == "http" else send)

    @staticmethod
    def _with_framing(send):
        """KASAII incrusta esta web en un iframe de su panel: nunca X-Frame-Options, y `frame-ancestors` solo para
        páginas de este equipo (si la respuesta ya trae una CSP se le añade esa directiva)."""
        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-frame-options"]
                for i, (k, v) in enumerate(headers):
                    if k.lower() == b"content-security-policy":
                        if b"frame-ancestors" not in v:
                            headers[i] = (k, v + b"; " + FRAME_ANCESTORS.encode())
                        break
                else:
                    headers.append((b"content-security-policy", FRAME_ANCESTORS.encode()))
                message = {**message, "headers": headers}
            await send(message)
        return wrapped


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

    def ocr_file(row) -> Path | None:
        p = _inside(cfg.processed, row["ocr_name"]) if row["ocr_name"] else None
        return p if p and p.is_file() else None

    def drop_ocr_copy(row) -> None:
        """Borra la copia «.OCR.pdf» de un documento (se regenera al re-procesar)."""
        p = ocr_file(row)
        if p:
            p.unlink(missing_ok=True)

    photo_lock = threading.Lock()
    photo_job: dict = {}                      # trabajo «fotos → PDF» en curso (para la barra de progreso de la web)

    def job_phase(label: str, lo: float, hi: float, tau: float, **params) -> None:
        photo_job.update(label=label, params=params, lo=lo, hi=hi, tau=max(tau, 0.5), t0=time.monotonic())

    def job_progress() -> dict | None:
        """Mismo criterio que la ingesta: hitos reales entre fases y, dentro de cada una, avance asintótico."""
        j = dict(photo_job)
        if not j.get("title"):
            return None
        frac = j["lo"] + (j["hi"] - j["lo"]) * (1 - math.exp(-(time.monotonic() - j["t0"]) / j["tau"]))
        return {"title": j["title"], "label": j["label"], "params": j.get("params", {}), "percent": round(min(frac, 0.99) * 100)}

    def photo_path(name: str) -> Path | None:
        p = _inside(cfg.photos, name)
        return p if p and p.suffix.lower() in photolib.PHOTO_EXT else None

    @lru_cache(maxsize=512)
    def _dims(path: str, mtime_ns: int) -> tuple[int, int]:
        return photolib.check_image(Path(path))

    def list_photos() -> list[dict]:
        out = []
        if not cfg.photos.is_dir():
            return out
        for p in sorted(cfg.photos.iterdir(), key=lambda x: x.name.lower()):
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in photolib.PHOTO_EXT:
                st = p.stat()
                try:
                    w, h = _dims(str(p), st.st_mtime_ns)
                except photolib.PhotoError:
                    w = h = 0
                out.append({"name": p.name, "size": st.st_size, "width": w, "height": h, "v": st.st_mtime_ns // 1000000})
        return out

    @lru_cache(maxsize=16)
    def _text(path: str, mtime_ns: int) -> str:
        return read_text_file(path)

    def text_of(p: Path) -> str:
        return _text(str(p), p.stat().st_mtime_ns)

    # --------------------------------------------------------------------- páginas
    async def index(_: Request) -> Response:
        page = _INDEX.read_text(encoding="utf-8")
        page = page.replace("/*I18N*/{}", json.dumps(i18n.all_catalogs(), ensure_ascii=False).replace("</", "<\\/"), 1)
        page = page.replace("__LANG__", i18n.default_lang())
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------- configuración inicial (motor y modelos)
    setup_jobs = runtime.jobs

    def setup_info() -> dict:
        sup = runtime.supervisor
        if sup is None:
            return {"supported": False, "pending": False}
        st = sup.status()
        models = {}
        for kind, comp in st["components"].items():
            job = setup_jobs.get(kind)
            models[kind] = {"present": comp["present"], "running": comp["running"], "path": comp["path"], "port": comp["port"],
                            "mb": modelslib.APPROX_MB[kind], "job": job.as_dict() if job else None}
        return {"supported": True, "pending": st["pending"], "llama": {"found": bool(st["llama"]), "path": st["llama"]},
                "os": "mac" if IS_MAC else "win" if IS_WINDOWS else "linux", "models": models}

    async def setup_download(request: Request) -> Response:
        kind = request.query_params.get("kind", "")
        sup = runtime.supervisor
        if sup is None or kind not in modelslib.SOURCES:
            return _bad("descarga no disponible")
        comp = sup.status()["components"].get(kind)
        if not comp:
            return _bad("ese modelo no está activado en la configuración")
        if comp["present"]:
            return JSONResponse(setup_info())
        old = setup_jobs.get(kind)
        if old and not old.finished:
            return JSONResponse(setup_info())

        def done() -> None:
            sup.reconcile()                    # arranca el llama-server en cuanto hay modelo y motor
        setup_jobs[kind] = modelslib.Job(kind, Path(comp["path"]), on_done=done).start()
        return JSONResponse(setup_info())

    async def model_accept(_: Request) -> Response:
        """Acepta el modelo de embeddings actual como el del índice y recalcula los vectores desde el texto guardado."""
        if not embedder.enabled or embedder.state() not in ("mismatch", "ok"):
            return _bad("no hay un modelo local que aceptar")
        started = await anyio.to_thread.run_sync(embedder.reembed_all)
        return JSONResponse({"started": started, "model": embedder.info()})

    async def setup_recheck(_: Request) -> Response:
        sup = runtime.supervisor
        if sup is not None:
            await anyio.to_thread.run_sync(sup.reconcile)
        return JSONResponse(setup_info())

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
            known_ocr = {d["ocr_name"] for d in docs if d["ocr_name"]}
            processed = []
            for d in docs:
                f = _inside(cfg.processed, d["stored_name"]) if d["stored_name"] else None
                o = _inside(cfg.processed, d["ocr_name"]) if d["ocr_name"] else None
                processed.append({
                    "ocr_file": bool(o and o.is_file()), "ocr_name": d["ocr_name"],
                    "ocr_size": o.stat().st_size if o and o.is_file() else 0,
                    "doc_id": d["doc_id"], "name": d["filename"], "stored_name": d["stored_name"],
                    "kind": d["kind"], "pages": d["pages"], "chunks": d["chunks"], "languages": d["languages"],
                    "size": d["size_bytes"], "added_at": d["added_at"], "ocr": d["ocr"],
                    "missing": not (f and f.is_file()),
                })
            for p in list_documents(cfg.processed):       # ficheros sin entrada en el índice (p. ej. duplicados)
                if p.name not in known and p.name not in known_ocr:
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
                "photos": list_photos(), "progress": ingestor.progress(), "photo_job": job_progress(), "inbox": inbox, "processed": processed, "failed": failed, "orphan_logs": orphan_logs,
                "stats": store.stats(),
                "search": {
                    "embeddings": embedder.model if embedder.enabled else None,
                    "reranker": reranker.url if reranker.enabled else (cfg.rerank_note or "desactivado"),
                    "reranker_on": bool(reranker.enabled),
                    "model": embedder.info(),
                },
                "limits": {"max_mb": cfg.web_max_mb, "extensions": list(ALLOWED_EXT),
                           "photo_extensions": list(photolib.PHOTO_EXT), "photo_max_px": cfg.photo_max_px,
                           "photo_crop": cropmod.available()},
                "ocr_engine": ocrlib.engine_for(cfg),
                "setup": setup_info(),
            }
        return JSONResponse(await anyio.to_thread.run_sync(run))

    # ---------------------------------------------------------------------- subida
    async def upload(request: Request) -> Response:
        name = safe_name(request.query_params.get("name", ""))
        if not name:
            return _bad("nombre de fichero no válido")
        name = portable_name(name)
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

    # ----------------------------------------------------------------------- fotos
    async def upload_photo(request: Request) -> Response:
        name = safe_name(request.query_params.get("name", ""))
        name = portable_name(name) if name else name
        if not name or Path(name).suffix.lower() not in photolib.PHOTO_EXT:
            return _bad(f"foto no válida (solo {', '.join(photolib.PHOTO_EXT)})", 415)
        try:
            if int(request.headers.get("content-length", "0")) > max_bytes:
                return _bad(f"la foto supera el máximo de {cfg.web_max_mb} MB", 413)
        except ValueError:
            pass
        cfg.photos.mkdir(parents=True, exist_ok=True)
        part = cfg.photos / f".{name}.{int(time.time() * 1000)}.part"
        total = 0
        try:
            with open(part, "wb") as f:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"la foto supera el máximo de {cfg.web_max_mb} MB")
                    await anyio.to_thread.run_sync(f.write, chunk)
            if total == 0:
                raise ValueError("fichero vacío")
            await anyio.to_thread.run_sync(photolib.check_image, part)
        except ValueError as exc:                   # incluye PhotoError
            part.unlink(missing_ok=True)
            return _bad(str(exc), 413 if "máximo" in str(exc) else 400)
        except Exception:
            part.unlink(missing_ok=True)
            raise
        dest = unique_dest(cfg.photos, name)
        part.rename(dest)
        return JSONResponse({"name": dest.name, "size": total})

    async def photo_thumb(request: Request) -> Response:
        p = photo_path(request.path_params["name"])
        if not p or not p.is_file():
            return PlainTextResponse("no existe", status_code=404)
        try:
            size = max(80, min(int(request.query_params.get("size", "320")), 1600))
            data = await anyio.to_thread.run_sync(photolib.thumbnail, p, size)
        except Exception:
            return PlainTextResponse("imagen no válida", status_code=422)
        return Response(data, media_type="image/jpeg", headers={
            "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})

    async def delete_photo(request: Request) -> Response:
        p = photo_path(request.path_params["name"])
        if not p or not p.is_file():
            return _bad("no existe", 404)
        p.unlink()
        return JSONResponse({"deleted": p.name})

    async def photos_to_pdf(request: Request) -> Response:
        """Crea UN PDF con las fotos elegidas (en el orden indicado), lo deja en inbox/ para que la
        ingesta lo procese (OCR incluido) y borra las fotos."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        names = body.get("names")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            return _bad("elige al menos una foto")
        if len(set(names)) != len(names):
            return _bad("hay fotos repetidas en la selección")
        crop = bool(body.get("crop"))
        title = re.sub(r"[^\w .,()\-]+", " ", str(body.get("title") or ""), flags=re.UNICODE).strip(" .")[:80]
        title = re.sub(r"\s+", " ", title) or time.strftime("Fotos %Y-%m-%d %H%M")
        title = re.sub(r"(?i)\.pdf$", "", title).strip() or "Fotos"
        title = portable_name(title + ".pdf")[:-4]

        def _ocr_in_place(pdf: Path, tag: str) -> str | None:
            """Pone texto seleccionable en el propio PDF de fotos. Devuelve el motor usado o None (sin OCR / falló:
            el PDF queda solo con imágenes y la ingesta lo intentará de nuevo)."""
            try:
                done = ocrlib.ocr_pdf(pdf, cfg, "ph-" + tag[:30])
            except Exception as exc:
                log.warning("OCR del PDF de fotos: %s", exc)
                return None
            if done is None:
                return None
            shutil.move(str(done), str(pdf))          # puede haber distinto sistema de ficheros entre tmp/ e inbox/
            return ocrlib.engine_for(cfg)

        def run() -> tuple[dict, int]:
            if not photo_lock.acquire(blocking=False):
                return {"error": "ya se está creando otro PDF; espera un momento"}, 409
            try:
                photo_job.clear(); photo_job.update(title=title)
                job_phase("job.prep", 0.01, 0.03, 1)
                paths = []
                for n in names:
                    p = photo_path(n)
                    if not p or not p.is_file():
                        return {"error": f"la foto «{n}» ya no existe"}, 404
                    paths.append(p)
                cfg.tmp.mkdir(parents=True, exist_ok=True)
                tmp_pdf = cfg.inbox / f".{title}.{int(time.time() * 1000)}.photos"   # oculto: el vigilante lo ignora
                try:
                    def on_photo(i: int, n: int) -> None:
                        job_phase("job.photo_crop" if crop else "job.photo",
                                  0.03 + 0.32 * i / n, 0.03 + 0.32 * (i + 1) / n, 2.0 if crop else 1.0, i=i + 1, n=n)
                    info = photolib.make_pdf(paths, tmp_pdf, cfg.photo_max_px, cfg.photo_quality, crop, on_photo)
                    job_phase("job.ocr", 0.35, 0.95, max(10.0, 6.0 * len(paths)))
                    info["ocr"] = _ocr_in_place(tmp_pdf, title)
                    job_phase("job.save", 0.95, 0.99, 1)
                except photolib.PhotoError as exc:
                    tmp_pdf.unlink(missing_ok=True)
                    return {"error": str(exc)}, 400
                except Exception as exc:
                    tmp_pdf.unlink(missing_ok=True)
                    log.exception("fotos -> PDF")
                    return {"error": f"no se pudo crear el PDF: {exc}"}, 500
                dest = unique_dest(cfg.inbox, f"{title}.pdf")
                tmp_pdf.rename(dest)                   # PDF completo y a salvo en inbox/: ya se pueden borrar las fotos
                removed = 0
                for p in paths:
                    try:
                        p.unlink()
                        removed += 1
                    except OSError:
                        log.warning("no se pudo borrar la foto %s", p)
                log.info("fotos -> PDF: %s (%d páginas, %d reducidas, %d recortadas, ocr=%s, %d fotos borradas)",
                         dest.name, info["pages"], info["scaled"], info["cropped"], info["ocr"], removed)
                return {"queued": dest.name, "removed": removed, **info}, 200
            finally:
                photo_job.clear()
                photo_lock.release()
        body_out, code = await anyio.to_thread.run_sync(run)
        return JSONResponse(body_out, status_code=code)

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
            drop_ocr_copy(row)
            log.info("borrado de processed e índice: %s", row["filename"])
            return {"deleted": row["filename"]}, 200
        body, code = await anyio.to_thread.run_sync(run)
        return JSONResponse(body, status_code=code)

    async def delete_processed_file(request: Request) -> Response:
        """Fichero de processed/ que no está en el índice (duplicados…)."""
        p = _inside(cfg.processed, request.path_params["name"])
        if not p or not p.is_file():
            return _bad("no existe", 404)
        if any(p.name in (d["stored_name"], d["ocr_name"]) for d in store.list_docs(None, 100000, 0)[1]):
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
        drop_ocr_copy(row)                      # se volverá a generar al procesar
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
            if any(p.name in (d["stored_name"], d["ocr_name"]) for d in store.list_docs(None, 100000, 0)[1]):
                return {"error": "ese fichero está indexado: usa Re-procesar en su entrada"}, 409
            return {"queued": to_inbox(p, p.name)}, 200
        body, code = await anyio.to_thread.run_sync(run)
        return JSONResponse(body, status_code=code)

    async def reprocess_all(_: Request) -> Response:
        def run() -> dict:
            queued, skipped = 0, []
            docs = store.list_docs(None, 100000, 0)[1]
            known = {n for d in docs for n in (d["stored_name"], d["ocr_name"]) if n}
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
            ocr_copies = [row["ocr_name"] for row in store.list_docs(None, 100000, 0)[1] if row["ocr_name"]]
            store.clear_all()
            for n in ocr_copies:                              # derivadas del índice: se regeneran al re-procesar
                q = _inside(cfg.processed, n)
                if q:
                    q.unlink(missing_ok=True)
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

        lang = i18n.norm(request.query_params.get("lang")) or i18n.from_headers(request.headers) or i18n.default_lang()

        def run() -> dict:
            res = retrieval.search(cfg, store, embedder, reranker, q, top_k=k,
                                   language=request.query_params.get("language") or None,
                                   filename=request.query_params.get("filename") or None, extras=True, lang=lang)
            hits = []
            for r in res["results"]:
                words = r["text"].split()
                preview = " ".join(words[:28]) + (" …" if len(words) > 28 else "")
                row, path = doc_file(r["doc_id"])
                kind = r["kind"]
                view_url = None
                if kind == "pdf":
                    where = {"page": r["page"], "label": i18n.t("where.page", lang, n=r["page"])}
                    url = f"/files/{r['doc_id']}#page={r['page']}" if path else None
                else:
                    where = {"page": r.get("page"), "label": i18n.t("where.page", lang, n=r.get("page"))}
                    if path and r.get("char_start") is not None:
                        txt = text_of(path)
                        a, b = line_of(txt, r["char_start"]), line_of(txt, max(r["char_end"] - 1, r["char_start"]))
                        where["label"] = i18n.t("where.lines", lang, a=a, b=b) if b != a else i18n.t("where.line", lang, a=a)
                    url = f"/view/{r['doc_id']}?chunk={r['chunk_id']}&lang={lang}#hit" if path else None
                    view_url = url
                    if r.get("timestamp"):                  # transcripción de vídeo: se abre el vídeo en ese segundo
                        where["label"] = "▶ " + r["timestamp"]
                        url = r.get("open_url") or r.get("source_url") or url
                    elif r.get("open_url"):                 # página guardada por un sitio espejo: se abre su copia local
                        where["label"] = "🌐 " + (r.get("site") or "web") + " · " + where["label"]
                        url = r["open_url"]
                hits.append({
                    "rank": r["rank"], "chunk_id": r["chunk_id"], "doc_id": r["doc_id"], "filename": r["filename"],
                    "kind": kind, "preview": preview, "page": where["page"], "where": where["label"],
                    "section": r.get("section"), "confidence": r["confidence"], "match": r["match"],
                    "semantic_similarity": r.get("semantic_similarity"),
                    "rerank_relevance": r.get("rerank_relevance"), "open_url": url,
                    "view_url": view_url if kind != "pdf" else None,
                    "text": r["text"][:20000],            # fragmento completo (para «Añadir al chat» de KASAII)
                })
            return {"query": q, "confidence": res["confidence"], "warning": res.get("warning"),
                    "reranked": res.get("reranked", False), "hits": hits}
        return JSONResponse(await anyio.to_thread.run_sync(run))

    # ----------------------------------------------------------------- originales
    async def get_file(request: Request) -> Response:
        row, path = doc_file(request.path_params["doc_id"])
        if not path:
            return PlainTextResponse("no existe", status_code=404)
        shown = path
        if (row["kind"] or "pdf") == "pdf" and request.query_params.get("original") != "1":
            shown = ocr_file(row) or path          # PDF escaneado: se abre la versión con texto seleccionable
        return FileResponse(shown, media_type=_MEDIA.get(row["kind"] or "pdf", "application/octet-stream"),
                            filename=shown.name if shown is not path else row["filename"], content_disposition_type="inline",
                            headers={"X-Content-Type-Options": "nosniff"})

    async def get_ocr_file(request: Request) -> Response:
        """Descarga de la copia con capa de texto (<nombre>.OCR.pdf)."""
        row = store.get_doc(request.path_params["doc_id"])
        p = ocr_file(row) if row else None
        if not p:
            return PlainTextResponse("no existe", status_code=404)
        return FileResponse(p, media_type="application/pdf", filename=p.name,
                            content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    async def view_text(request: Request) -> Response:
        row, path = doc_file(request.path_params["doc_id"])
        if not path or (row["kind"] or "pdf") == "pdf":
            return PlainTextResponse("no existe", status_code=404)

        def run() -> str:
            text = text_of(path)
            start = end = None
            vlang = i18n.norm(request.query_params.get("lang")) or i18n.from_headers(request.headers) or i18n.default_lang()
            cid = request.query_params.get("chunk", "")
            if cid.isdigit():
                ch = store.chunk_row(int(cid))
                if ch and ch["doc_id"] == row["doc_id"] and ch["char_start"] is not None:
                    start, end = min(ch["char_start"], len(text)), min(ch["char_end"], len(text))
            e = html.escape
            note = ""
            if start is not None:
                a, b = line_of(text, start), line_of(text, max(end - 1, start))
                note = i18n.t("view.hit", vlang, where=i18n.t("where.lines", vlang, a=a, b=b) if b != a else i18n.t("where.line", vlang, a=a))
            raw = request.query_params.get("raw") == "1"
            rendered = row["kind"] == "md" and not raw
            extra = json.loads(row["extra"]) if row["extra"] else {}
            video = None if extra.get("page_url") else extra.get("video_url")
            if rendered:
                _, masked = parse_front_matter(text)       # la cabecera --- no se pinta como texto
                body = mdview.render(masked, (start, end) if start is not None else None, video, breaks=bool(video))
                body = f'<main class="md">{body}</main>'
            elif start is None:
                body = f"<pre>{e(text)}</pre>"
            else:
                body = f'<pre>{e(text[:start])}<mark id="hit">{e(text[start:end])}</mark>{e(text[end:])}</pre>'
            links = ""
            if extra.get("page_url"):
                links += f' · <a href="{e(extra["page_url"])}" target="_blank" rel="noopener noreferrer">🌐 {e(extra.get("site") or "web")}</a>'
            elif extra.get("video_url") or extra.get("source_url"):
                links += f' · <a href="{e(extra.get("video_url") or extra["source_url"])}" target="_blank" rel="noopener noreferrer">▶ {e(extra.get("channel") or "video")}</a>'
            if row["kind"] == "md":
                q = {k: v for k, v in request.query_params.items() if k != "raw"}
                if not raw:
                    q["raw"] = "1"
                href = "?" + "&".join(f"{k}={v}" for k, v in q.items() if k in ("chunk", "lang", "raw")) + ("#hit" if start is not None else "")
                links += f' · <a href="{e(href)}">{e(i18n.t("view.rendered" if raw else "view.raw", vlang))}</a>'
            return (
                f'<!doctype html><html lang="{vlang}"><meta charset="utf-8">'
                f"<title>{e(row['filename'])}</title>"
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                "<style>:root{color-scheme:light dark}body{margin:0;font:15px/1.55 ui-monospace,Consolas,monospace}"
                "header{position:sticky;top:0;padding:.6rem 1rem;background:Canvas;border-bottom:1px solid #8884;"
                "font:600 14px system-ui,sans-serif}pre{margin:0;padding:1rem;white-space:pre-wrap;word-wrap:break-word;"
                "max-width:90ch}mark{background:#ffd54a;color:#000;padding:.1em 0;scroll-margin-top:4rem}"
                "header a{font-weight:400;color:LinkText}"
                "main.md{max-width:80ch;margin:0 auto;padding:1rem 1.2rem 4rem;font:16px/1.65 system-ui,sans-serif}"
                "main.md h1,main.md h2,main.md h3{line-height:1.25;margin:1.6em 0 .5em}main.md h1{font-size:1.7em}"
                "main.md pre{background:#8881;padding:.7rem;border-radius:6px;overflow:auto;max-width:none}"
                "main.md code{font:14px ui-monospace,Consolas,monospace;background:#8882;padding:.1em .3em;border-radius:4px}"
                "main.md pre code{background:none;padding:0}main.md blockquote{margin:1em 0;padding:.1em 1em;border-left:4px solid #8886;color:GrayText}"
                "main.md table{border-collapse:collapse}main.md th,main.md td{border:1px solid #8886;padding:.3em .6em}"
                "main.md a.ts{font:13px ui-monospace,monospace;text-decoration:none}"
                "main.md .hit{background:#ffd54a44;border-left:4px solid #ffb300;margin:.3em -.8rem;padding:.1em .8rem;scroll-margin-top:4rem}</style>"
                f"<header>{e(row['filename'])}{e(note)}{links}</header>{body}</html>"
            )
        page = await anyio.to_thread.run_sync(run)
        return HTMLResponse(page, headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    routes = [
        Route("/", index),
        Route("/setup", index),
        Route("/api/status", status),
        Route("/api/setup/download", setup_download, methods=["POST"]),
        Route("/api/setup/recheck", setup_recheck, methods=["POST"]),
        Route("/api/upload", upload, methods=["PUT"]),
        Route("/api/photos", upload_photo, methods=["PUT"]),
        Route("/api/photos/make-pdf", photos_to_pdf, methods=["POST"]),
        Route("/api/photos/{name}/thumb", photo_thumb, methods=["GET"]),
        Route("/api/photos/{name}", delete_photo, methods=["DELETE"]),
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
        Route("/api/model/accept", model_accept, methods=["POST"]),
        Route("/api/failed-log/{name}", get_failed_log, methods=["GET"]),
        Route("/api/failed-log/{name}", delete_failed_log, methods=["DELETE"]),
        Route("/files/{doc_id}/ocr", get_ocr_file),
        Route("/files/{doc_id}", get_file),
        Route("/view/{doc_id}", view_text),
    ]
    app = Starlette(routes=routes)
    loopback = cfg.web_host in ("127.0.0.1", "localhost", "::1")
    app.add_middleware(WebGuard, loopback=loopback)
    return app
