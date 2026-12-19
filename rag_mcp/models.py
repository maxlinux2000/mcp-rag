# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Modelos GGUF (embeddings y reranker): fuentes, comprobación y descarga con progreso.
Solo biblioteca estándar: la usan install.py (antes de que exista el venv) y la página de configuración de la web."""
from __future__ import annotations

import os
import threading
import time
import urllib.request
from pathlib import Path

EMBED_FILE, RERANK_FILE = "bge-m3-Q8_0.gguf", "bge-reranker-v2-m3-Q8_0.gguf"
EMBED_SOURCES = [("gpustack/bge-m3-GGUF", "bge-m3-Q8_0.gguf")]
RERANK_SOURCES = [("gpustack/bge-reranker-v2-m3-GGUF", "bge-reranker-v2-m3-Q8_0.gguf"),
                  ("klnstpr/bge-reranker-v2-m3-Q8_0-GGUF", "bge-reranker-v2-m3-q8_0.gguf")]
SOURCES = {"embed": EMBED_SOURCES, "rerank": RERANK_SOURCES}
APPROX_MB = {"embed": 640, "rerank": 640}


def is_gguf(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(4) == b"GGUF"
    except OSError:
        return False


def fingerprint(path: Path) -> tuple[int, str]:
    """(tamaño en bytes, sha256 en hex) de un fichero. 635 MB tardan unos segundos: quien llama lo cachea por (tamaño, fecha)."""
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
    return path.stat().st_size, h.hexdigest()


def download(url: str, dest: Path, validate=None, progress=None, cancel: threading.Event | None = None) -> str | None:
    """Descarga `url` a `dest` (vía .part, y se valida antes de colocarlo). Devuelve None si fue bien o el motivo del
    fallo. `progress(hecho_bytes, total_bytes)` se llama al avanzar."""
    validate = validate or is_gguf
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "rag-mcp"})
    if os.environ.get("HF_TOKEN"):
        req.add_header("Authorization", "Bearer " + os.environ["HF_TOKEN"])
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 20):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("cancelled")
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except Exception as exc:                      # red, disco, cancelación…
        part.unlink(missing_ok=True)
        return f"{type(exc).__name__}: {exc}"
    if not validate(part):
        part.unlink(missing_ok=True)
        return "not a valid GGUF file"
    os.replace(part, dest)
    return None


def fetch_model(kind: str, target: Path, progress=None, cancel=None, log=None) -> str | None:
    """Prueba cada fuente de `kind` hasta que una funcione. Devuelve None si el modelo quedó en `target`."""
    hf = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
    err = "no source"
    for repo, rfile in SOURCES[kind]:
        if log:
            log(repo, rfile)
        err = download(f"{hf}/{repo}/resolve/main/{rfile}", target, progress=progress, cancel=cancel) or None
        if err is None:
            return None
    return err


class Job:
    """Descarga en segundo plano de un modelo, con progreso consultable."""

    def __init__(self, kind: str, target: Path, on_done=None):
        self.kind, self.target, self.on_done = kind, target, on_done
        self.done_bytes, self.total_bytes = 0, 0
        self.error: str | None = None
        self.finished = False
        self.ended = 0.0           # time.monotonic() al terminar (para espaciar reintentos)
        self.cancel = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"download-{kind}", daemon=True)

    def start(self) -> "Job":
        self.thread.start()
        return self

    def _progress(self, done: int, total: int) -> None:
        self.done_bytes, self.total_bytes = done, total

    def _run(self) -> None:
        try:
            self.error = fetch_model(self.kind, self.target, self._progress, self.cancel)
        finally:
            self.ended = time.monotonic()
            self.finished = True
            if self.error is None and self.on_done:
                try:
                    self.on_done()
                except Exception:      # noqa: BLE001 — el aviso va al registro del llamador
                    pass

    @property
    def percent(self) -> int:
        if self.finished and self.error is None:
            return 100
        return int(self.done_bytes * 100 / self.total_bytes) if self.total_bytes else 0

    def as_dict(self) -> dict:
        return {"running": not self.finished, "percent": self.percent, "error": self.error,
                "done_mb": self.done_bytes >> 20, "total_mb": self.total_bytes >> 20}
