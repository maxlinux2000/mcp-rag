# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""`rag-mcp stack`: arranca TODO en un solo proceso supervisor, igual en Linux, macOS y Windows.

Lanza (si están configurados en config.env) los llama-server de embeddings y de reranking, los reinicia si
se caen y, en el mismo proceso, el servidor MCP + interfaz web. Es lo que ejecutan el LaunchAgent de macOS y
la tarea programada de Windows (en Linux seguís teniendo las unidades systemd de install.sh)."""
from __future__ import annotations

import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import mcpjson, runtime
from . import models
from .models import is_gguf
from .platform_util import IS_WINDOWS, apply_env_file, find_llama_server

log = logging.getLogger("rag_mcp.stack")


_OFF = ("", "none", "off", "false")


def wanted(kind: str, env: dict[str, str] | None = None) -> bool:
    """¿Quiere este servidor su propio llama-server de `kind`? (lo decide config.env; el instalador lo deja escrito)."""
    e = env if env is not None else os.environ
    if kind == "embed":
        return e.get("RAG_EMBED_MODEL", "none").lower() not in _OFF and bool(e.get("EMBED_GGUF"))
    return bool(e.get("RAG_RERANK_URL")) and bool(e.get("RERANK_GGUF"))


def llama_command(kind: str, env: dict[str, str] | None = None, port: int | str | None = None,
                  exe: str | None = None) -> list[str] | None:
    """Línea de comandos del llama-server de `kind` ('embed' | 'rerank'), o None si no procede o falta algo.
    El binario se resuelve en cada llamada (find_llama_server) y el puerto, si no se da, sale de EMBED_PORT/RERANK_PORT."""
    e = env if env is not None else os.environ
    if not wanted(kind, e):
        return None
    exe = exe or (e.get("LLAMA_SERVER") if e.get("LLAMA_SERVER") and Path(e["LLAMA_SERVER"]).is_file() else None) \
        or find_llama_server()
    port = str(port) if port else e.get("EMBED_PORT" if kind == "embed" else "RERANK_PORT", "")
    gguf = e.get("EMBED_GGUF" if kind == "embed" else "RERANK_GGUF", "")
    if not (exe and port and gguf and Path(exe).is_file() and Path(gguf).is_file()):
        return None
    if kind == "embed":
        args = ["--embeddings", "--pooling", "cls", "-c", "8192", "-b", "2048", "-ub", "2048", "-np", "4"]
    else:
        args = ["--reranking", "-ngl", e.get("RERANK_NGL", "99"), "-c", "4096", "-b", "2048", "-ub", "2048", "-np", "2"]
    return [exe, "-m", gguf, "--host", "127.0.0.1", "--port", port, *args,
            *shlex.split(e.get("LLAMA_EXTRA_ARGS", ""), posix=not IS_WINDOWS)]


class Child:
    """Un proceso hijo que se reinicia con espera creciente si termina."""

    def __init__(self, name: str, prepare, log_dir: Path):
        self.name, self.prepare, self.log_dir = name, prepare, log_dir     # prepare() -> orden (con puerto libre) o None
        self.cmd: list[str] = []
        self.port: int | None = None
        self.proc: subprocess.Popen | None = None
        self.stop = threading.Event()
        self.lock = threading.Lock()       # evita lanzar un hijo nuevo justo cuando se está parando todo

    def run(self) -> None:
        delay = 3.0
        self.log_dir.mkdir(parents=True, exist_ok=True)
        while not self.stop.is_set():
            started = time.monotonic()
            self.cmd = self.prepare() or []             # puerto libre y binario resueltos EN CADA arranque
            if not self.cmd:
                self.stop.wait(30)
                continue
            self.port = int(self.cmd[self.cmd.index("--port") + 1])
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
            with open(self.log_dir / f"{self.name}.log", "ab") as out:
                with self.lock:
                    if self.stop.is_set():
                        return
                    try:
                        self.proc = subprocess.Popen(self.cmd, stdout=out, stderr=subprocess.STDOUT,
                                                     stdin=subprocess.DEVNULL, creationflags=flags)
                    except OSError as exc:
                        log.error("%s: no se pudo lanzar (%s)", self.name, exc)
                        self.proc = None
                if self.proc is None:
                    self.stop.wait(30)
                    continue
                log.info("%s arrancado (pid %d)", self.name, self.proc.pid)
                rc = self.proc.wait()
            if self.stop.is_set():
                return
            delay = 3.0 if time.monotonic() - started > 60 else min(delay * 2, 60)
            log.warning("%s terminó con código %s; reinicio en %.0fs (log: %s)", self.name, rc, delay,
                        self.log_dir / f"{self.name}.log")
            self.stop.wait(delay)

    def terminate(self) -> None:
        with self.lock:
            self.stop.set()
            p = self.proc
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


def wait_ports(ports: list[int], timeout: float = 15.0) -> None:
    """Espera (como mucho `timeout`) a que los auxiliares acepten conexiones, para que mcp.json se escriba con todo
    listo. KASAII da 25 s en total al servidor, así que no se espera más; la ingesta reintenta sola si los
    embeddings tardan en cargar."""
    import socket
    end = time.monotonic() + timeout
    pending = set(ports)
    while pending and time.monotonic() < end:
        for p in list(pending):
            with socket.socket() as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", p)) == 0:
                    pending.discard(p)
        if pending:
            time.sleep(0.5)
    if pending:
        log.warning("auxiliares sin responder tras %.0f s (puertos %s): sigo; la ingesta reintentará", timeout, sorted(pending))


class Supervisor:
    """Decide qué llama-server hace falta, dónde está el binario y en qué puerto libre arranca cada uno. Se vuelve a
    evaluar cada pocos segundos: si KASAII instala el motor o termina una descarga, el hijo arranca solo."""

    KINDS = (("embed", "llama-embed", "EMBED_PORT", 10008, "/v1/embeddings"),
             ("rerank", "llama-rerank", "RERANK_PORT", 10009, "/v1/rerank"))

    def __init__(self, log_dir: Path):
        self.log_dir = log_dir
        self.children: dict[str, Child] = {}
        self.lock = threading.Lock()
        self._sig = None
        self.stopping = threading.Event()

    # ---- estado
    def gguf(self, kind: str) -> Path | None:
        v = os.environ.get("EMBED_GGUF" if kind == "embed" else "RERANK_GGUF", "")
        return Path(v) if v else None

    def status(self) -> dict:
        exe = find_llama_server() if any(wanted(k) for k, *_ in self.KINDS) else None
        comps, missing = {}, []
        for kind, name, *_ in self.KINDS:
            if not wanted(kind):
                continue
            g = self.gguf(kind)
            present = bool(g and is_gguf(g))
            ch = self.children.get(kind)
            comps[kind] = {"present": present, "path": str(g), "running": bool(ch and ch.proc and ch.proc.poll() is None),
                           "port": ch.port if ch else None}
            if not present:
                missing.append(kind)
        llama_missing = bool(comps) and not exe
        return {"wanted": bool(comps), "llama": exe, "llama_missing": llama_missing, "components": comps,
                "missing_models": missing, "pending": bool(comps) and (llama_missing or bool(missing))}

    # ---- puertos
    def _avoid(self, own_kind: str) -> set[int]:
        from .config import load_config
        cfg = load_config()
        avoid = set(runtime.reserved_ports) | {cfg.port, cfg.web_port} | mcpjson.sibling_ports(cfg.mcp_json)
        avoid |= {c.port for k, c in self.children.items() if k != own_kind and c.port}
        return {p for p in avoid if p}

    def _pick_port(self, kind: str, env_var: str, default: int) -> int:
        try:
            preferred = int(os.environ.get(env_var, default))
        except ValueError:
            preferred = default
        last = self.children[kind].port if kind in self.children else None
        sock, port = mcpjson.reserve_port(last or preferred, avoid=self._avoid(kind))
        sock.close()
        return port

    def _prepare(self, kind: str, env_var: str, default: int, path: str):
        def prepare():
            if not wanted(kind):
                return None
            port = self._pick_port(kind, env_var, default)
            cmd = llama_command(kind, port=port)
            if cmd:
                url = f"http://127.0.0.1:{port}{path}"
                if kind == "embed":
                    runtime.embed_url = url
                else:
                    runtime.rerank_url = url
                runtime.reserved_ports.add(port)
            return cmd
        return prepare

    # ---- ciclo de vida
    def reconcile(self) -> None:
        """Arranca los hijos que ya se pueden arrancar (binario + modelo presentes). Idempotente."""
        with self.lock:
            if self.stopping.is_set():
                return
            exe = find_llama_server()
            for kind, name, env_var, default, path in self.KINDS:
                if kind in self.children or not wanted(kind) or not exe:
                    continue
                g = self.gguf(kind)
                if not (g and is_gguf(g)):
                    continue
                ch = Child(name, self._prepare(kind, env_var, default, path), self.log_dir)
                self.children[kind] = ch
                threading.Thread(target=ch.run, name=name, daemon=True).start()
        self.auto_download()
        sig = (self.status()["pending"], tuple(sorted(self.children)))
        if sig != self._sig:
            first, self._sig = self._sig is None, sig
            if runtime.on_setup_change and not first:
                runtime.on_setup_change()

    RETRY_AFTER = 300.0        # s entre reintentos si falla la descarga automática

    def auto_download(self) -> None:
        """Baja sin preguntar los modelos que se quieren y faltan: bge-m3 siempre; el reranker solo si está activado
        (el instalador lo activa únicamente con hardware que lo soporta). Sin red o con error reintenta cada 5 min.
        RAG_AUTO_DOWNLOAD=0 lo desactiva (queda el botón de la configuración inicial)."""
        if os.environ.get("RAG_AUTO_DOWNLOAD", "1").lower() in ("0", "false", "off", "no", "none") or self.stopping.is_set():
            return
        for kind in ("embed", "rerank"):
            if not wanted(kind):
                continue
            g = self.gguf(kind)
            if not g or is_gguf(g):
                continue
            job = runtime.jobs.get(kind)
            if job and (not job.finished or time.monotonic() - job.ended < self.RETRY_AFTER):
                continue
            log.info("descargando el modelo %s a %s", kind, g)
            runtime.jobs[kind] = models.Job(kind, g, on_done=self.reconcile).start()

    def watch(self, every: float = 10.0) -> None:
        def loop():
            while not self.stopping.wait(every):
                try:
                    self.reconcile()
                except Exception as exc:      # noqa: BLE001
                    log.warning("supervisor: %s", exc)
        threading.Thread(target=loop, name="supervisor", daemon=True).start()

    def terminate(self) -> None:
        self.stopping.set()
        for c in list(self.children.values()):
            c.terminate()


def run_stack(serve) -> None:
    """Arranca los hijos configurados y ejecuta `serve()` (bloqueante) en este proceso."""
    apply_env_file()                    # los hijos se configuran con config.env antes de que lo lea load_config()
    log_dir = Path(os.environ.get("RAG_HOME", ".")) / "logs"
    sup = Supervisor(log_dir)
    runtime.supervisor = sup
    st = sup.status()
    if st["wanted"]:
        log.info("llama-server: %s", st["llama"] or "NO ENCONTRADO (la web mostrará la configuración inicial)")
    sup.reconcile()
    try:
        end = time.monotonic() + 3          # cada hijo elige su puerto en su hilo: se espera a que lo tenga
        while time.monotonic() < end and any(c.port is None and not c.stop.is_set() for c in sup.children.values()):
            time.sleep(0.1)
        wait_ports([c.port for c in sup.children.values() if c.port])
        sup.watch()
        serve()
    finally:
        sup.terminate()
