# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Cliente de embeddings: API OpenAI-compatible (llama-server --embeddings) u Ollama (/api/embed)."""
from __future__ import annotations

import os
import threading
from pathlib import Path

import httpx
import numpy as np

from . import models, runtime
from .config import Config


class EmbeddingUnavailable(Exception):
    """Fallo TRANSITORIO (servidor caído, cargando el modelo…): el PDF se reintenta más tarde."""


class EmbeddingFailed(Exception):
    """Fallo PERMANENTE (entrada rechazada, respuesta inválida): reintentar no lo arreglaría."""


def _is_ollama(url: str) -> bool:
    return url.rstrip("/").endswith("/api/embed")


class Embedder:
    MAX_CHARS = 6000   # defensa: una entrada enorme haría fallar al servidor (lote físico insuficiente)

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.enabled = cfg.embeddings_enabled
        self.model = cfg.embed_model if self.enabled else ""
        self.store = None
        self._fp_lock = threading.Lock()
        self._fp_key = None          # (tamaño, mtime) del fichero ya hasheado
        self._fp = None              # "tamaño:sha256"
        self._state = "external"     # external | nomodel | ok | mismatch
        self.reembed: dict = {"running": False, "done": 0, "total": 0, "error": None}

    # ---- huella del modelo: el índice solo vale para el modelo con el que se hizo
    def attach(self, store) -> "Embedder":
        self.store = store
        self.state()
        return self

    def _gguf(self) -> Path | None:
        v = os.environ.get("EMBED_GGUF", "")
        return Path(v) if v and self.enabled else None

    def state(self) -> str:
        """external (sin fichero local: Ollama, URL externa…), nomodel (aún no está), ok (coincide con el índice) o
        mismatch (el fichero es otro modelo distinto del que hizo el índice)."""
        g = self._gguf()
        if g is None or self.store is None:
            return "external"
        if not models.is_gguf(g):
            return "nomodel"
        st = g.stat()
        key = (st.st_size, st.st_mtime_ns)
        with self._fp_lock:
            if key == self._fp_key:
                return self._state
            cached = self.store.meta_get("embed_fp_cache")          # "tamaño|mtime|fp": evita rehashear en cada arranque
            if cached and cached.split("|")[:2] == [str(key[0]), str(key[1])]:
                fp = cached.split("|", 2)[2]
            else:
                size, sha = models.fingerprint(g)
                fp = f"{size}:{sha}"
                self.store.meta_set("embed_fp_cache", f"{key[0]}|{key[1]}|{fp}")
            self._fp_key, self._fp = key, fp
            stored = self.store.meta_get("embed_fp")
            if stored is None:                                      # primera vez: este es el modelo del índice
                self.store.meta_set("embed_fp", fp)
                self.store.rename_embed_model(self.model, self._ident(fp))
                self._state = "ok"
            else:
                self._state = "ok" if stored == fp else "mismatch"
            return self._state

    def _ident(self, fp: str | None) -> str:
        return f"{self.model}@{fp.split(':', 1)[1][:12]}" if fp else self.model

    @property
    def ident(self) -> str:
        """Nombre bajo el que se guardan los vectores: modelo + huella (bge-m3@1a2b3c4d5e6f). Sin fichero local, solo el nombre."""
        if not self.enabled:
            return ""
        self.state()
        return self._ident(self._fp) if self._state in ("ok", "mismatch") and self._fp else self.model

    @property
    def mismatch(self) -> bool:
        return self.state() == "mismatch"

    def info(self) -> dict:
        st = self.state()
        stored = self.store.meta_get("embed_fp") if self.store else None
        return {"state": st, "model": self.model, "fingerprint": (self._fp or "").split(":")[-1][:12] or None,
                "index_fingerprint": (stored or "").split(":")[-1][:12] or None,
                "size": int(self._fp.split(":")[0]) if self._fp else None, "reembed": dict(self.reembed)}

    def adopt_current_model(self) -> None:
        """El usuario acepta el modelo nuevo: es el de referencia a partir de ahora (los vectores viejos se recalculan aparte)."""
        if self.state() == "mismatch" and self._fp:
            self.store.meta_set("embed_fp", self._fp)
            self._state = "ok"

    def reembed_all(self) -> bool:
        """Recalcula los vectores de todos los documentos que no son de este modelo, desde el texto ya guardado (sin repetir el OCR)."""
        if self.reembed["running"]:
            return False
        self.adopt_current_model()
        if self.state() != "ok":
            return False
        ident = self.ident
        todo = self.store.docs_to_reembed(ident)
        self.reembed.update(running=True, done=0, total=len(todo), error=None)

        def run() -> None:
            try:
                for doc_id in todo:
                    items = self.store.chunk_texts(doc_id)
                    if items:
                        vecs = self.embed([t for _, t in items], kind="doc")
                        self.store.set_embeddings(doc_id, ident, [i for i, _ in items], vecs)
                    else:
                        self.store.set_embeddings(doc_id, ident, [], [])
                    self.reembed["done"] += 1
            except Exception as exc:      # noqa: BLE001 — se muestra en la web; se puede reintentar
                self.reembed["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                self.reembed["running"] = False
        threading.Thread(target=run, name="reembed", daemon=True).start()
        return True

    @property
    def url(self) -> str:
        """El llama-server que lanzó el supervisor (puerto libre elegido al arrancar) manda sobre config.env."""
        return runtime.embed_url or self.cfg.embed_url

    def embed(self, texts: list[str], kind: str = "doc", batch: int = 16) -> np.ndarray:
        if not self.enabled:
            raise EmbeddingUnavailable("embeddings disabled (RAG_EMBED_MODEL empty)")
        if self.state() == "mismatch" and not self.reembed["running"]:
            raise EmbeddingUnavailable("the embedding model file differs from the one that built the index")
        prefix = self.cfg.embed_doc_prefix if kind == "doc" else self.cfg.embed_query_prefix
        ollama = _is_ollama(self.url)
        timeout = self.cfg.query_timeout if kind == "query" else self.cfg.embed_timeout
        out: list[list[float]] = []
        for i in range(0, len(texts), batch):
            part = [(prefix + t)[: self.MAX_CHARS] for t in texts[i:i + batch]]
            body = {"model": self.model, "input": part}
            if not ollama:
                body["encoding_format"] = "float"
            try:
                r = httpx.post(self.url, json=body, timeout=timeout)
            except httpx.HTTPError as exc:
                raise EmbeddingUnavailable(
                    f"could not reach {self.url} ({type(exc).__name__}, limit {timeout:.0f}s): {exc}") from exc
            if r.status_code in (404, 502, 503, 504):      # modelo cargándose / endpoint o modelo ausente
                raise EmbeddingUnavailable(
                    f"{self.url} answered {r.status_code} (embedding server starting, or missing --embeddings?): "
                    f"{r.text[:160]}")
            if r.status_code != 200:
                raise EmbeddingFailed(f"{self.url} answered {r.status_code}: {r.text[:300]}")
            try:
                data = r.json()
                if ollama:
                    embs = data["embeddings"]
                else:
                    embs = [it["embedding"] for it in sorted(data["data"], key=lambda it: it.get("index", 0))]
            except (ValueError, KeyError, TypeError) as exc:
                raise EmbeddingFailed(f"unexpected embeddings response: {r.text[:200]}") from exc
            if len(embs) != len(part):
                raise EmbeddingFailed(f"{len(part)} embeddings requested, {len(embs)} received")
            out.extend(embs)
        arr = np.asarray(out, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return arr / norms
