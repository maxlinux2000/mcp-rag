# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Ingesta: vigila inbox/, extrae, trocea, embebe, indexa y mueve el PDF."""
from __future__ import annotations

import hashlib
import math
import importlib.util
import json
import logging
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

import httpx
from . import langid
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .config import Config
from .db import Store
from .embed import Embedder, EmbeddingUnavailable
from .platform_util import find_exe, tool_env
from . import ocr as ocrlib
from .pdftext import chunk_pages, needs_ocr, read_pdf
from .textdoc import assign_timestamps, chunk_text, local_url, parse_front_matter, read_text_file, total_pages
from .textproc import stems_for_index

log = logging.getLogger("rag_mcp.ingest")

ALLOWED_EXT = (".pdf", ".txt", ".md")
DEFER_SECONDS = 90  # reintento cuando el servidor de embeddings no está disponible


class IngestError(Exception):
    pass


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def wait_stable(path: Path, secs: float, timeout: float = 900) -> bool:
    """Espera a que tamaño y mtime dejen de cambiar (copia terminada)."""
    start = time.monotonic()
    last, since = None, time.monotonic()
    while time.monotonic() - start < timeout:
        try:
            st = path.stat()
        except FileNotFoundError:
            return False
        sig = (st.st_size, st.st_mtime_ns)
        now = time.monotonic()
        if sig != last:
            last, since = sig, now
        elif st.st_size > 0 and now - since >= secs:
            return True
        time.sleep(0.5)
    return False


def unique_dest(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / name
    n = 1
    while dest.exists():
        dest = directory / f"{Path(name).stem}.{n}{Path(name).suffix}"
        n += 1
    return dest


def is_candidate(path: Path) -> bool:
    n = path.name
    return path.suffix.lower() in ALLOWED_EXT and not n.startswith((".", "~")) and path.is_file()


def is_ocr_copy(name: str) -> bool:
    return name.lower().endswith(".ocr.pdf")


def list_documents(directory: Path) -> list[Path]:
    """Ficheros pdf/txt/md visibles de una carpeta (sin temporales ni ocultos), ordenados por nombre."""
    return sorted((p for p in directory.iterdir() if is_candidate(p)), key=lambda p: p.name.lower())


def list_originals(directory: Path) -> list[Path]:
    """Como list_documents pero sin las copias «.OCR.pdf» (son derivadas, no documentos propios)."""
    return [p for p in list_documents(directory) if not is_ocr_copy(p.name)]




# --------------------------------------------------------------------------
# Extracción y chunking
# --------------------------------------------------------------------------
def ocr_pdf(src: Path, cfg: Config, tag: str) -> Path | None:
    """PDF con capa de texto (motor según RAG_OCR_ENGINE; ver ocr.py). None si no hay OCR disponible."""
    try:
        return ocrlib.ocr_pdf(src, cfg, tag)
    except ocrlib.OcrError as exc:
        raise IngestError(str(exc)) from exc


# --------------------------------------------------------------------------
# Idioma, palabras clave, resumen
# --------------------------------------------------------------------------
def detect_language(text: str, fallback: str = "und") -> str:
    return langid.detect(text, fallback)


_STOP = set("""
porque aunque entonces también cuando donde desde hasta sobre entre según durante mediante además
siendo puede pueden había hubiera tienen tiene estos estas esto aquel aquella cada otros otras mismo
which their there would about these other where being could should while after before between those
through during because under against within without however also than then them they have been were
aquest aquesta aquests aquestes també però perquè quan sense sobre entre durant mentre aquell fins
""".split())


def keywords(text: str, n: int = 12) -> list[str]:
    words = re.findall(r"[^\W\d_]{5,}", text.lower())
    return [w for w, _ in Counter(w for w in words if w not in _STOP).most_common(n)]


_BAD_TITLE = re.compile(r"(?i)\.(indd|qxd|pmd|pdf|docx?|odt|pub|ai|psd|tex|rtf)\b|^(untitled|sin t[ií]tulo|document\d*|microsoft word|slide \d+)|^registro de cambios$|^[\w.\-]+$")


def clean_title(raw: str, path: Path) -> str:
    """Título de los metadatos del PDF si parece un título; si es un nombre de fichero de la maquetación, una lista de
    especies pegadas o basura, el nombre del fichero (sin extensión ni sufijos de proceso)."""
    t = re.sub(r"\s+", " ", raw or "").strip()
    junk = (len(t) < 4 or bool(_BAD_TITLE.search(t)) or len(re.findall(r"\s\+\W?\s", t)) >= 2
            or sum(c.isalpha() for c in t) < 0.5 * len(t))
    if not junk:
        return t[:200]
    stem = re.sub(r"(?i)[._ -]*(ocr|versi[oó]n|pdfdrive[\w ]*|pdf)\b", "", path.stem)
    return re.sub(r"[_]+", " ", stem).strip(" .-_") or path.stem


def llm_summary(cfg: Config, title: str, sample: str, language: str) -> tuple[str, list[str]] | None:
    """Resumen y temas con un LLM local vía /v1/chat/completions (llama-server). Opcional."""
    if not cfg.summary_url:
        return None
    prompt = (
        "Eres un bibliotecario. Con el siguiente inicio de un documento devuelve SOLO un JSON con las claves "
        '"summary" (2-3 frases) y "topics" (lista de 5 a 10 temas o argumentos principales, breves). '
        f"Escribe en el idioma del documento (código: {language}).\n\n"
        f"Título: {title}\n\n{sample[:6000]}"
    )
    try:
        r = httpx.post(
            cfg.summary_url,
            json={"model": cfg.summary_model or "default",
                  "messages": [{"role": "user", "content": prompt}],
                  "temperature": 0.1, "max_tokens": 500,
                  "response_format": {"type": "json_object"}},
            timeout=cfg.summary_timeout,
        )
        r.raise_for_status()
        raw = r.json()["choices"][0]["message"]["content"].strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
        data = json.loads(raw)
        topics = [str(t).strip() for t in data.get("topics", []) if str(t).strip()][:12]
        return str(data.get("summary", "")).strip(), topics
    except Exception as exc:  # el resumen nunca debe tumbar la ingesta
        log.warning("resumen con LLM falló (%s); uso resumen extractivo", exc)
        return None


# --------------------------------------------------------------------------
# Orquestador
# --------------------------------------------------------------------------
class Ingestor:
    def __init__(self, cfg: Config, store: Store, embedder: Embedder):
        self.cfg, self.store, self.embedder = cfg, store, embedder
        embedder.attach(store)          # huella del modelo: los vectores se guardan con ella
        self.q: "queue.Queue[Path]" = queue.Queue()
        self.pending: set[Path] = set()
        self.deferred: dict[Path, float] = {}
        self.current: str | None = None
        self.phase = ("", 0.0, 0.0, 1.0, 0.0)      # (nombre, desde, hasta, tau_s, inicio): ver progress()
        self.ocr_tmp: Path | None = None
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        for d in (cfg.inbox, cfg.processed, cfg.failed, cfg.tmp):
            d.mkdir(parents=True, exist_ok=True)

    # -- cola -------------------------------------------------------------
    def submit(self, path: Path) -> None:
        path = Path(path)
        with self.lock:
            if path in self.pending or self.deferred.get(path, 0) > time.time():
                return
            self.pending.add(path)
        self.q.put(path)

    def scan(self) -> None:
        for p in sorted(self.cfg.inbox.iterdir()):
            if is_candidate(p):
                self.submit(p)

    def start(self) -> None:
        threading.Thread(target=lambda: backfill_stored_names(self.store, self.cfg.processed),
                         name="backfill", daemon=True).start()
        threading.Thread(target=self._worker, name="ingest-worker", daemon=True).start()
        threading.Thread(target=self._rescanner, name="ingest-rescan", daemon=True).start()
        handler = _Handler(self)
        obs = Observer()
        obs.schedule(handler, str(self.cfg.inbox), recursive=False)  # solo inbox/
        obs.daemon = True
        obs.start()
        self.observer = obs
        log.info("vigilando %s", self.cfg.inbox)

    def _rescanner(self) -> None:
        self.scan()
        while not self.stop_evt.wait(self.cfg.rescan_seconds):
            try:
                self.scan()
            except Exception:
                log.exception("error en el reescaneo")

    def set_phase(self, name: str, lo: float, hi: float, tau: float) -> None:
        self.phase = (name, lo, hi, max(tau, 0.5), time.monotonic())

    def progress(self) -> dict | None:
        """Avance del documento en curso. Los hitos entre fases son reales; dentro de una fase la barra se
        acerca a su final de forma asintótica (1-e^(-t/tau)), así que siempre se mueve pero nunca llega al 100 %
        hasta que el documento está guardado. Es una estimación, no un cronómetro exacto."""
        if not self.current:
            return None
        name, lo, hi, tau, t0 = self.phase
        frac = lo + (hi - lo) * (1 - math.exp(-(time.monotonic() - t0) / tau))
        return {"phase": name, "percent": round(min(frac, 0.99) * 100)}

    def status(self) -> dict:
        failed = [p.name for p in list_documents(self.cfg.failed)]
        return {
            "queue_length": self.q.qsize(),
            "processing": self.current,
            "progress": self.progress(),
            "waiting_inbox": sorted(p.name for p in self.pending if p.name != self.current),
            "deferred_retry": sorted(p.name for p in self.deferred),
            "failed_files": failed,
        }

    # -- trabajador -------------------------------------------------------
    def _worker(self) -> None:
        while not self.stop_evt.is_set():
            try:
                path = self.q.get(timeout=1)
            except queue.Empty:
                continue
            self.current = path.name
            try:
                self.process(path)
            except EmbeddingUnavailable as exc:
                log.warning("%s aplazado: %s", path.name, exc)
                self.deferred[path] = time.time() + DEFER_SECONDS
            except Exception as exc:
                log.error("fallo con %s: %s", path.name, exc)
                self._fail(path, exc)
            finally:
                if self.ocr_tmp is not None:           # copia OCR que no llegó a processed/ (fallo o aplazamiento)
                    self.ocr_tmp.unlink(missing_ok=True)
                    self.ocr_tmp = None
                with self.lock:
                    self.pending.discard(path)
                self.current = None

    def _fail(self, path: Path, exc: Exception) -> None:
        if not path.exists():
            return
        dest = unique_dest(self.cfg.failed, path.name)
        try:
            shutil.move(str(path), dest)
            Path(str(dest) + ".log").write_text(
                f"{time.strftime('%F %T')}\n{exc}\n\n{traceback.format_exc()}", encoding="utf-8"
            )
        except OSError:
            log.exception("no se pudo mover %s a failed/", path)

    def process(self, path: Path) -> None:
        self.deferred.pop(path, None)
        self.set_phase("extract", 0.0, 0.08, 3)
        if not wait_stable(path, self.cfg.stable_seconds, self.cfg.copy_timeout):
            if not path.exists():
                return
            raise IngestError("el fichero no terminó de copiarse a tiempo")
        kind = path.suffix.lower().lstrip(".")           # pdf | txt | md
        if kind == "pdf":
            with open(path, "rb") as f:
                if b"%PDF" not in f.read(1024):
                    raise IngestError("no parece un PDF")
        doc_id = sha256_file(path)[:16]
        if self.store.has_doc(doc_id):
            dest = unique_dest(self.cfg.processed, f"{path.stem}.duplicado-{doc_id[:6]}{path.suffix.lower()}")
            shutil.move(str(path), dest)
            log.info("%s ya estaba indexado (doc_id %s)", path.name, doc_id)
            return

        t0 = time.time()
        self.set_phase("extract", 0.0, 0.08, 3)
        used_ocr, toc, meta, extra, fm = False, [], {}, None, {}
        ocr_tmp: Path | None = None
        self.ocr_tmp = None
        if kind == "pdf":
            pages, toc, meta = read_pdf(path)
            if needs_ocr(pages) and self.cfg.ocr:
                self.set_phase("ocr", 0.08, 0.60, max(15.0, 6.0 * len(pages)))     # ~6 s/página, orientativo
                ocr_path = ocr_pdf(path, self.cfg, doc_id)
                if ocr_path:
                    ocr_tmp = self.ocr_tmp = ocr_path       # se conserva: pasa a processed/ como <nombre>.OCR.pdf
                    pages, toc2, _ = read_pdf(ocr_path)      # si algo falla, el worker borra el temporal
                    toc = toc or toc2
                    used_ocr = True
            self.set_phase("analyze", 0.60 if used_ocr else 0.08, 0.66 if used_ocr else 0.20, 3)
            chunks = chunk_pages(pages, toc, self.cfg)
            n_pages = len(pages)
            if not chunks:
                raise IngestError("no se pudo extraer texto (¿escaneado sin OCR disponible?)")
        else:
            try:
                text = read_text_file(path)
            except ValueError as exc:
                raise IngestError(str(exc)) from exc
            fm, masked = parse_front_matter(text)
            meta = {k: fm[k] for k in ("title",) if k in fm}
            chunks = chunk_text(masked, self.cfg, markdown=(kind == "md"))
            if fm.get("page_url"):                         # página de un sitio espejo (mcp-web-mirror): no es un vídeo
                extra = {k: fm[k] for k in ("channel", "site", "type", "wp_id", "published", "modified", "source_url", "home_url") if k in fm}
                if local_url(fm["page_url"]):
                    extra["page_url"] = fm["page_url"]
            elif fm.get("video_url") or fm.get("source_url"):
                assign_timestamps(chunks)
                extra = {k: fm[k] for k in ("channel", "playlist", "published", "duration", "source_url") if k in fm}
                if local_url(fm.get("video_url")):
                    extra["video_url"] = fm["video_url"]
            n_pages = total_pages(text)
            if not chunks:
                raise IngestError("el fichero está vacío")

        # idioma por fragmento y por documento
        doc_lang_guess = fm.get("language") or detect_language(" ".join(c["text"] for c in chunks[:12]))
        for c in chunks:
            c["language"] = detect_language(c["text"], doc_lang_guess)
            c["stems"] = stems_for_index(c["text"], c["language"])
        by_chars = Counter()
        for c in chunks:
            by_chars[c["language"]] += len(c["text"])
        total = sum(by_chars.values())
        languages = [l for l, n in by_chars.most_common() if n / total >= 0.10] or [by_chars.most_common(1)[0][0]]
        language = by_chars.most_common(1)[0][0]

        full = "\n".join(c["text"] for c in chunks)
        title = clean_title(meta.get("title") or "", path)

        # embeddings (si fallan de forma temporal, el PDF se queda en inbox y se reintenta).
        # Se embebe «título — sección» + texto para que un fragmento sin contexto propio se ubique
        # semánticamente; en la base de datos y en las respuestas el texto se guarda limpio.
        self.set_phase("embed", 0.66 if used_ocr else 0.20, 0.96, max(4.0, 0.25 * len(chunks)))
        if self.embedder.enabled:
            def to_embed(c: dict) -> str:
                if not self.cfg.embed_context:
                    return c["text"]
                parts = [title]
                if c["section"] and c["section"] != title:
                    parts.append(c["section"])
                return f"{' — '.join(parts)}\n{c['text']}"
            vecs = self.embedder.embed([to_embed(c) for c in chunks], kind="doc")
            for c, v in zip(chunks, vecs):
                c["emb"] = v

        summ = llm_summary(self.cfg, title, full, language)
        if summ:
            summary, topics = summ
        else:
            summary = full[:350].replace("\n", " ").strip() + ("…" if len(full) > 350 else "")
            topics = ([t for _, t in toc][:12]
                      or list(dict.fromkeys(c["section"] for c in chunks if c["section"]))[:12]
                      or keywords(full))
        if not topics:
            topics = keywords(full)

        self.set_phase("store", 0.96, 0.99, 2)
        self._store(path, doc_id, kind, dest_ocr=ocr_tmp, doc={
            "filename": path.name, "title": title, "language": language, "languages": languages,
            "pages": n_pages, "summary": summary, "topics": topics, "ocr": used_ocr, "extra": extra}, chunks=chunks)
        log.info("indexado %s: %d págs, %d fragmentos, idiomas=%s, ocr=%s (%.1fs)",
                 path.name, n_pages, len(chunks), languages, used_ocr, time.time() - t0)

    def _store(self, path: Path, doc_id: str, kind: str, dest_ocr: Path | None, doc: dict, chunks: list[dict]) -> None:
        dest = unique_dest(self.cfg.processed, path.name)
        ocr_dest: Path | None = None
        if dest_ocr is not None and dest_ocr.is_file():
            ocr_dest = unique_dest(self.cfg.processed, f"{dest.stem}.OCR.pdf")
        self.store.add_document(
            {**doc, "doc_id": doc_id, "embed_model": self.embedder.ident,
             "size_bytes": path.stat().st_size, "stored_name": dest.name, "kind": kind, "extra": doc.get("extra"),
             "ocr_name": ocr_dest.name if ocr_dest else None},
            chunks,
        )
        try:
            if ocr_dest:
                shutil.move(str(dest_ocr), ocr_dest)
            shutil.move(str(path), dest)
        except OSError:
            self.store.delete_document(doc_id)
            if ocr_dest:
                ocr_dest.unlink(missing_ok=True)
            raise


def backfill_stored_names(store: Store, processed: Path) -> None:
    """Documentos indexados antes de existir `stored_name`: localiza su fichero en processed/ por tamaño + hash."""
    pend = store.conn().execute(
        "SELECT doc_id, filename, size_bytes FROM docs WHERE stored_name IS NULL").fetchall()
    if not pend or not processed.is_dir():
        return
    by_size: dict[int, list] = {}
    for r in pend:
        by_size.setdefault(r["size_bytes"], []).append(r)
    done: set[str] = set()
    files = [p for p in sorted(processed.iterdir(), key=lambda p: p.name)
             if p.is_file() and p.suffix.lower() in ALLOWED_EXT and ".duplicado-" not in p.name and not is_ocr_copy(p.name)]
    for p in files:
        rows = by_size.get(p.stat().st_size)
        if not rows:
            continue
        h = sha256_file(p)[:16]
        for r in rows:
            if r["doc_id"] == h and h not in done:
                store.set_stored_name(h, p.name, p.suffix.lower().lstrip("."))
                done.add(h)
    left = [r["filename"] for r in pend if r["doc_id"] not in done]
    log.info("stored_name: %d documentos reconciliados%s", len(done),
             f"; sin fichero en processed/: {left[:5]}" if left else "")


class _Handler(FileSystemEventHandler):
    def __init__(self, ing: Ingestor):
        self.ing = ing

    def _maybe(self, p: str) -> None:
        path = Path(p)
        if path.suffix.lower() in ALLOWED_EXT and not path.name.startswith((".", "~")):
            self.ing.submit(path)

    def on_created(self, event):
        if not event.is_directory:
            self._maybe(event.src_path)

    def on_moved(self, event):
        if not event.is_directory:
            self._maybe(event.dest_path)
