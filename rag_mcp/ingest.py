"""Ingesta: vigila inbox/, extrae, trocea, embebe, indexa y mueve el PDF."""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import shutil
import subprocess
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

import httpx
from langdetect import DetectorFactory, LangDetectException, detect_langs
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .config import Config
from .db import Store
from .embed import Embedder, EmbeddingUnavailable
from .pdftext import chunk_pages, needs_ocr, read_pdf
from .textdoc import chunk_text, read_text_file, total_pages
from .textproc import stems_for_index

log = logging.getLogger("rag_mcp.ingest")
DetectorFactory.seed = 0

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


def list_documents(directory: Path) -> list[Path]:
    """Ficheros pdf/txt/md visibles de una carpeta (sin temporales ni ocultos), ordenados por nombre."""
    return sorted((p for p in directory.iterdir() if is_candidate(p)), key=lambda p: p.name.lower())




# --------------------------------------------------------------------------
# Extracción y chunking
# --------------------------------------------------------------------------
def ocr_pdf(src: Path, cfg: Config, tag: str) -> Path | None:
    exe = shutil.which("ocrmypdf")
    if not exe:
        log.warning("PDF sin capa de texto pero ocrmypdf no está instalado")
        return None
    langs = cfg.ocr_langs
    if shutil.which("tesseract"):
        r = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True)
        # la primera línea es una cabecera ("List of available languages…")
        have = {l.strip() for l in (r.stdout + "\n" + r.stderr).splitlines()[1:] if l.strip()}
        wanted = [l for l in cfg.ocr_langs.split("+") if l in have]
        langs = "+".join(wanted) if wanted else "eng"
    cfg.tmp.mkdir(parents=True, exist_ok=True)
    out = cfg.tmp / f"{tag}.ocr.pdf"
    log.info("OCR de %s (idiomas: %s)…", src.name, langs)
    try:
        subprocess.run(
            [exe, "--skip-text", "--rotate-pages", "--output-type", "pdf", "--jobs", "2",
             "-l", langs, str(src), str(out)],
            check=True, capture_output=True, text=True, timeout=cfg.ocr_timeout,
        )
    except subprocess.CalledProcessError as exc:
        raise IngestError(f"ocrmypdf falló: {exc.stderr[-400:]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise IngestError("ocrmypdf superó el tiempo máximo") from exc
    return out


# --------------------------------------------------------------------------
# Idioma, palabras clave, resumen
# --------------------------------------------------------------------------
def detect_language(text: str, fallback: str = "und") -> str:
    if len(text) < 40:
        return fallback
    try:
        best = detect_langs(text[:2000])[0]
    except LangDetectException:
        return fallback
    return best.lang if best.prob >= 0.6 else fallback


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
        self.q: "queue.Queue[Path]" = queue.Queue()
        self.pending: set[Path] = set()
        self.deferred: dict[Path, float] = {}
        self.current: str | None = None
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

    def status(self) -> dict:
        failed = [p.name for p in list_documents(self.cfg.failed)]
        return {
            "queue_length": self.q.qsize(),
            "processing": self.current,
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
        used_ocr, toc, meta = False, [], {}
        if kind == "pdf":
            pages, toc, meta = read_pdf(path)
            if needs_ocr(pages) and self.cfg.ocr:
                ocr_path = ocr_pdf(path, self.cfg, doc_id)
                if ocr_path:
                    try:
                        pages, toc2, _ = read_pdf(ocr_path)
                        toc = toc or toc2
                        used_ocr = True
                    finally:
                        ocr_path.unlink(missing_ok=True)
            chunks = chunk_pages(pages, toc, self.cfg)
            n_pages = len(pages)
            if not chunks:
                raise IngestError("no se pudo extraer texto (¿escaneado sin OCR disponible?)")
        else:
            try:
                text = read_text_file(path)
            except ValueError as exc:
                raise IngestError(str(exc)) from exc
            chunks = chunk_text(text, self.cfg, markdown=(kind == "md"))
            n_pages = total_pages(text)
            if not chunks:
                raise IngestError("el fichero está vacío")

        # idioma por fragmento y por documento
        doc_lang_guess = detect_language(" ".join(c["text"] for c in chunks[:12]))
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
        title = (meta.get("title") or "").strip()
        if len(title) < 4:
            title = re.sub(r"^#+\s*", "", chunks[0]["text"].split("\n")[0])[:120].strip() or path.stem

        # embeddings (si fallan de forma temporal, el PDF se queda en inbox y se reintenta).
        # Se embebe «título — sección» + texto para que un fragmento sin contexto propio se ubique
        # semánticamente; en la base de datos y en las respuestas el texto se guarda limpio.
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

        dest = unique_dest(self.cfg.processed, path.name)
        self.store.add_document(
            {
                "doc_id": doc_id, "filename": path.name, "title": title, "language": language,
                "languages": languages, "pages": n_pages, "summary": summary, "topics": topics,
                "ocr": used_ocr, "embed_model": self.embedder.model if self.embedder.enabled else "",
                "size_bytes": path.stat().st_size, "stored_name": dest.name, "kind": kind,
            },
            chunks,
        )
        try:
            shutil.move(str(path), dest)
        except OSError:
            self.store.delete_document(doc_id)     # sin fichero en processed/ no debe quedar en el índice
            raise
        log.info("indexado %s: %d págs, %d fragmentos, idiomas=%s, ocr=%s (%.1fs)",
                 path.name, n_pages, len(chunks), languages, used_ocr, time.time() - t0)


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
             if p.is_file() and p.suffix.lower() in ALLOWED_EXT and ".duplicado-" not in p.name]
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
