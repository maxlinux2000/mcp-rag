#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Instalador multiplataforma de mcp-rag para macOS y Windows (y Linux sin systemd).

Se suele lanzar con install-macos.command / install-windows.bat, que antes preparan Python, Tesseract y llama.cpp.

    python3 install.py [--no-models] [--service] [--with-reranker | --no-reranker] [--no-web] [--uninstall [--purge]]

Hace lo mismo que install.sh pero en Python puro. Sigue el contrato de KASAII: NO crea ningún servicio (KASAII
arranca y para el servidor con start-mcp-rag.sh / start-mcp-rag.bat) y elimina los que dejaron versiones anteriores.
Con --service sí lo crea, para usarlo sin KASAII:
  macOS    LaunchAgent  ~/Library/LaunchAgents/es.rag-mcp.stack.plist
  Windows  Tarea programada «rag-mcp» (al iniciar sesión, sin ventana)
En Linux usa install.sh.

Estructura (igual que en Linux):  ~/IA/{llama.cpp, Modelos/<modelo>, MCP/rag}
Variables opcionales: IA_DIR (o IA_HOME), LLAMA_SERVER, EMBED_PORT, RERANK_PORT, RAG_PORT (solo para un mcp.json nuevo),
                      RAG_WEB_PORT, HF_ENDPOINT, HF_TOKEN
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC))                       # rag_mcp.platform_util / mcpjson son solo biblioteca estándar
from rag_mcp import mcpjson, i18n, models as modelslib   # noqa: E402
from rag_mcp.platform_util import IS_MAC, IS_WINDOWS, find_exe, find_llama_server  # noqa: E402

LABEL = "es.rag-mcp.stack"
TASK = "rag-mcp"
EMBED_FILE, RERANK_FILE = modelslib.EMBED_FILE, modelslib.RERANK_FILE
EMBED_SOURCES, RERANK_SOURCES = modelslib.EMBED_SOURCES, modelslib.RERANK_SOURCES
GPU_NAMES = re.compile(r"^(CUDA|ROCm|HIP|Vulkan|SYCL|MTL|Metal|CANN|OpenCL|MUSA)$")
SOFT_GPU = re.compile(r"llvmpipe|lavapipe|swiftshader|software", re.I)
INTEGRATED = re.compile(r"UHD|Iris|HD Graphics|Intel\(R\) Graphics|Radeon\(TM\) Graphics|AMD Radeon Graphics|Mali|Adreno|VideoCore")
DEV_LINE = re.compile(r"^\s+([A-Za-z]+)\d*:\s*(.*)\((\d+) MiB, (\d+) MiB free\)")


LANG = i18n.norm(os.environ.get("KASAII_LANG")) or "en"      # mensajes en el idioma de KASAII (por defecto, inglés)


def T(key: str, **kw) -> str:
    return i18n.t(key, LANG, **kw)


def info(msg: str) -> None:
    print(f"==> {msg}")


def warn(msg: str) -> None:
    print(f"!!  {msg}", file=sys.stderr)


def die(msg: str) -> None:
    print(f"xx  {msg}", file=sys.stderr)
    sys.exit(1)


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


# ---------------------------------------------------------------- GPU / reranker
def parse_devices(out: str, min_free_mib: int = 1536) -> tuple[bool, str]:
    """(usar_reranker, motivo) a partir de la salida de `llama-server --list-devices`."""
    found = integrated = False
    best = 0
    for line in out.splitlines():
        m = DEV_LINE.match(line)
        if not m or not GPU_NAMES.match(m.group(1)):
            continue
        desc, free = m.group(2), int(m.group(4))
        if SOFT_GPU.search(desc) or INTEGRATED.search(desc):
            integrated = True
            continue
        found = True
        best = max(best, free)
    if found:
        if best >= min_free_mib:
            return True, f"GPU con {best} MiB libres"
        return False, f"weak gpu ({best} MiB free VRAM < {min_free_mib}) - rerank disabled"
    if integrated:
        return False, "no dedicated gpu (integrated/software renderer) - rerank disabled"
    return False, "cpu only - rerank disabled"


def detect_gpu(llama: str, min_free_mib: int) -> tuple[bool, str]:
    try:
        r = subprocess.run([llama, "--list-devices"], capture_output=True, text=True, timeout=30,
                           encoding="utf-8", errors="replace")
        if "Available devices" in r.stdout:
            return parse_devices(r.stdout, min_free_mib)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return False, "cpu only - rerank disabled"


# ---------------------------------------------------------------- modelos
is_gguf = modelslib.is_gguf


def download(url: str, dest: Path, validate=None) -> bool:
    last = [-1]

    def progress(done: int, total: int) -> None:
        if total and done * 100 // total != last[0]:
            last[0] = done * 100 // total
            print(f"\r    {last[0]:3d}%  {done >> 20} / {total >> 20} MiB", end="", flush=True)
    err = modelslib.download(url, dest, validate, progress)
    print()
    if err:
        warn(f"download failed: {err}")
    return err is None


# ---------------------------------------------------------------- idiomas de OCR (Tesseract)
OCR_LOCALES = {
    "es": "spa", "ca": "cat", "en": "eng", "fr": "fra", "de": "deu", "it": "ita", "pt": "por", "nl": "nld",
    "pl": "pol", "ru": "rus", "uk": "ukr", "tr": "tur", "sv": "swe", "da": "dan", "nb": "nor", "nn": "nor",
    "no": "nor", "fi": "fin", "cs": "ces", "ro": "ron", "hu": "hun", "el": "ell", "ja": "jpn", "ko": "kor",
    "ar": "ara", "he": "heb", "hi": "hin", "gl": "glg", "eu": "eus",
}
TESSDATA_URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{lang}.traineddata"


def os_ocr_lang(locale_name: str | None = None) -> str:
    """Código de idioma de Tesseract según el idioma del sistema ('' si no se reconoce)."""
    if locale_name is None:
        import locale
        for env in ("LC_ALL", "LC_MESSAGES", "LANG"):
            if os.environ.get(env):
                locale_name = os.environ[env]
                break
        else:
            try:
                locale_name = locale.getlocale()[0] or locale.getdefaultlocale()[0] or ""     # Windows: «Spanish_Spain» o «es_ES»
            except Exception:
                locale_name = ""
    loc = re.split(r"[.@]", locale_name or "")[0]
    lang, _, region = loc.replace("-", "_").partition("_")
    if lang.lower() == "zh":
        return "chi_tra" if region.upper() in ("TW", "HK", "MO") or "traditional" in loc.lower() else "chi_sim"
    names = {"spanish": "es", "catalan": "ca", "english": "en", "french": "fr", "german": "de", "italian": "it",
             "portuguese": "pt", "dutch": "nl"}                      # nombres largos de Windows
    return OCR_LOCALES.get(names.get(lang.lower(), lang.lower()), "")


def user_setting(conf_text: str, key: str) -> str | None:
    """Valor activo de `key` fuera del bloque gestionado (lo que puso el usuario), o None."""
    text = re.sub(re.escape(MANAGED_START) + r".*?" + re.escape(MANAGED_END) + r"\n?", "", conf_text, flags=re.S)
    text = re.sub(r"# >>> install\.sh \(gestionado\).*?# <<< install\.sh \(gestionado\)\n?", "", text, flags=re.S)
    m = re.findall(rf'^{re.escape(key)}="([^"]*)"', text, re.M)
    return m[-1] if m else None


def ocr_langs_plan(conf_text: str, locale_name: str | None = None) -> tuple[str, str, str]:
    """(idiomas a instalar, valor para RAG_OCR_LANGS si lo fijamos nosotros o '', idioma del sistema)."""
    user = user_setting(conf_text, "RAG_OCR_LANGS")
    base = user or "spa+cat+eng"
    sysl = os_ocr_lang(locale_name)
    langs = base.split("+")
    if sysl and sysl not in langs:
        langs.append(sysl)
    if "eng" not in langs:
        langs.append("eng")
    install = "+".join(langs)
    return install, ("" if user else install), sysl


def tesseract_langs() -> tuple[Path | None, set[str]]:
    exe = find_exe("tesseract")
    if not exe:
        return None, set()
    r = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    lines = (r.stdout + "\n" + r.stderr).splitlines()
    m = re.search(r'"([^"]+)"', lines[0]) if lines else None
    return (Path(m.group(1)) if m else None), {l.strip() for l in lines[1:] if l.strip()}


def ensure_tessdata(langs: list[str], target: Path, fetch=None, listing=None) -> tuple[Path | None, list[str]]:
    """Si a Tesseract le faltan idiomas (p. ej. el instalador de Windows solo trae inglés), crea `target` con los
    suyos más los que falten (descargados de tessdata_fast). Devuelve (carpeta para TESSDATA_PREFIX o None, fallidos)."""
    fetch = fetch or (lambda url, dest: download(url, dest, validate=lambda p: p.stat().st_size > 100_000))
    sysdir, have = (listing or tesseract_langs)()
    if sysdir is None:
        return None, []
    missing = [l for l in langs if l not in have]
    if not missing:
        return None, []
    target.mkdir(parents=True, exist_ok=True)
    for f in sysdir.glob("*.traineddata"):
        if not (target / f.name).exists():
            shutil.copy2(f, target / f.name)
    failed = []
    for l in missing:
        info(T("inst.tess_lang", code=l))
        if not (target / f"{l}.traineddata").exists() and not fetch(TESSDATA_URL.format(lang=l), target / f"{l}.traineddata"):
            failed.append(l)
    return target, failed


def ensure_model(name: str, directory: Path, filename: str, sources, allow_download: bool) -> bool:
    target = directory / filename
    if is_gguf(target):
        info(T("inst.model_present", name=name, path=target))
        return True
    if not allow_download:
        info(T("inst.model_later", name=name))          # instalación ligera: se descarga desde la web (configuración inicial)
        return False
    directory.mkdir(parents=True, exist_ok=True)
    hf = os.environ.get("HF_ENDPOINT", "https://huggingface.co")
    for repo, rfile in sources:
        info(T("inst.model_downloading", name=name, repo=repo, file=rfile))
        if download(f"{hf}/{repo}/resolve/main/{rfile}", target):
            info(T("inst.model_ready", name=name, path=target))
            return True
        warn(T("inst.model_source_failed", repo=repo))
    warn(T("inst.model_failed", name=name, path=target))
    return False


# ---------------------------------------------------------------- config.env
MANAGED_START = "# >>> install (gestionado): no lo edites, se reescribe al reinstalar"
MANAGED_END = "# <<< install (gestionado)"
TEMPLATE = """# Configuración de rag-mcp (la lee el propio programa; formato CLAVE="valor").
# Todo lo que está fuera del bloque «gestionado» es tuyo: descomenta y cambia lo que quieras.
# La referencia completa de variables RAG_* está en README.md.
#
# El puerto del MCP NO va aquí: su única fuente es mcp.json (campo "port").
#RAG_ALLOWED_ORIGINS="https://mi-app.local:3000"
#RAG_WEB_MAX_MB="200"
#RAG_MIN_SIMILARITY="0.35"
#RAG_OR_WEIGHT="0.4"
#RAG_OCR_LANGS="spa+cat+eng"   # idiomas de Tesseract
#RAG_OCR_ENGINE="auto"         # auto (Tesseract si está completo, si no RapidOCR) | tesseract | rapidocr
#RAG_PHOTO_MAX_PX="3508"      # lado mayor máximo de las fotos al crear un PDF
#RAG_PHOTO_QUALITY="85"
#LLAMA_EXTRA_ARGS="-ngl 99"
#RERANK_NGL="99"
"""


def q(path_or_text) -> str:
    return '"' + str(path_or_text).replace("\\", "/") .replace('"', '\\"') + '"'   # barras / válidas también en Windows


def write_config(conf: Path, managed: dict[str, str], comments: list[str]) -> None:
    text = conf.read_text(encoding="utf-8") if conf.exists() else TEMPLATE
    text = re.sub(re.escape(MANAGED_START) + r".*?" + re.escape(MANAGED_END) + r"\n?", "", text, flags=re.S)
    # (compat) el bloque que escribe install.sh tiene otra marca
    text = re.sub(r"# >>> install\.sh \(gestionado\).*?# <<< install\.sh \(gestionado\)\n?", "", text, flags=re.S)
    block = [MANAGED_START, *comments, *(f"{k}={q(v)}" for k, v in managed.items()), MANAGED_END]
    conf.write_text(text.rstrip("\n") + "\n\n" + "\n".join(block) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- servicios
def plist_dict(venv: Path, conf: Path, logs: Path) -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": [str(venv / "bin" / "rag-mcp"), "--config", str(conf), "stack"],
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                 "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Background",
        "StandardOutPath": str(logs / "rag-mcp.log"), "StandardErrorPath": str(logs / "rag-mcp.log"),
    }


def schtasks_create_args(venv: Path, conf: Path) -> list[str]:
    pyw = venv / "Scripts" / "pythonw.exe"
    cmd = f'"{pyw}" -m rag_mcp --config "{conf}" stack'
    return ["schtasks", "/Create", "/TN", TASK, "/TR", cmd, "/SC", "ONLOGON", "/RL", "LIMITED", "/F"]


def run(cmd: list[str], check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=check)


def install_service(venv: Path, conf: Path, logs: Path) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        plist.parent.mkdir(parents=True, exist_ok=True)
        with open(plist, "wb") as f:
            plistlib.dump(plist_dict(venv, conf, logs), f)
        domain = f"gui/{os.getuid()}"
        run(["launchctl", "bootout", f"{domain}/{LABEL}"])
        r = run(["launchctl", "bootstrap", domain, str(plist)])
        if r.returncode:
            warn(f"launchctl bootstrap falló: {r.stderr.strip()}. Prueba: launchctl load -w {plist}")
        else:
            info(f"Servicio activo (LaunchAgent {LABEL}); se inicia solo al abrir sesión")
    elif IS_WINDOWS:
        run(["schtasks", "/End", "/TN", TASK])
        r = run(schtasks_create_args(venv, conf))
        if r.returncode:
            warn(f"schtasks falló: {(r.stderr or r.stdout).strip()}")
            return
        run(["schtasks", "/Run", "/TN", TASK])
        info(f"Tarea programada «{TASK}» creada y en marcha; se inicia sola al abrir sesión")
    else:
        warn("En Linux con systemd usa ./install.sh (unidades de usuario). Para lanzarlo a mano: "
             f"{venv}/bin/rag-mcp --config {conf} stack")


def remove_service() -> None:
    """Quita lo que crearon versiones anteriores (o --service): KASAII arranca el servidor él mismo."""
    if IS_MAC:
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"])
        plist.unlink(missing_ok=True)
    elif IS_WINDOWS:
        run(["schtasks", "/End", "/TN", TASK])
        run(["schtasks", "/Delete", "/TN", TASK, "/F"])
        startup = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
        for name in ("rag-mcp.cmd", "rag-mcp.bat", "rag-mcp.vbs"):
            (startup / name).unlink(missing_ok=True)


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


# ---------------------------------------------------------------- principal
def reexec_with_kasaii_python() -> None:
    """KASAII indica en KASAII_PYTHON el Python con el que crear el .venv (en sus versiones empaquetadas puede no haber
    Python en el sistema): si nos lanzaron con otro, nos relanzamos con ese."""
    want = os.environ.get("KASAII_PYTHON", "")
    if not want or os.environ.get("_RAG_REEXEC") or not Path(want).is_file():
        return
    try:
        if Path(want).resolve() == Path(sys.executable).resolve():
            return
    except OSError:
        return
    env = dict(os.environ, _RAG_REEXEC="1")
    sys.exit(subprocess.call([want, *sys.argv], env=env))


def main() -> None:
    reexec_with_kasaii_python()
    ap = argparse.ArgumentParser(description="Instalador multiplataforma de rag-mcp")
    ap.add_argument("--no-models", action="store_true", help="no descarga ningún modelo (el servidor bajará bge-m3 al arrancar)")
    ap.add_argument("--models", action="store_true", help="descarga los modelos aunque sea con KASAII=1 (bge-m3 se baja siempre; el reranker, solo si el hardware lo soporta)")
    ap.add_argument("--service", action="store_true", help="crea un servicio nativo (solo si no usas KASAII)")
    ap.add_argument("--no-service", action="store_true", help="se acepta por compatibilidad; no hace nada")
    ap.add_argument("--with-reranker", action="store_true")
    ap.add_argument("--no-reranker", action="store_true")
    ap.add_argument("--no-web", action="store_true")
    ap.add_argument("--no-apt", action="store_true", help="se acepta por compatibilidad con install.sh; no hace nada")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--purge", action="store_true", help="con --uninstall: borra también la carpeta de datos")
    ap.add_argument("--home", help="carpeta del servidor (KASAII: IA_DIR/MCP/<carpeta>); por defecto <IA>/MCP/rag")
    ap.add_argument("-y", "--yes", action="store_true", help="no interactivo (se acepta por compatibilidad; este instalador nunca pregunta ni usa sudo)")
    a = ap.parse_args()

    if sys.version_info < (3, 10):
        die(T("inst.py_old"))
    given = os.environ.get("IA_HOME") or os.environ.get("IA_DIR")
    ia = Path(given) if given else Path.home() / "IA"
    target = a.home or os.environ.get("KASAII_TARGET")
    if target:
        mcp_dir = Path(target).expanduser().resolve()
        if not given and mcp_dir.parent.name == "MCP":
            ia = mcp_dir.parent.parent
    else:
        mcp_dir = ia / "MCP" / "rag"
    venv = mcp_dir / ".venv"
    conf = mcp_dir / "config.env"
    models = ia / "Modelos"
    embed_dir, rerank_dir = models / "bge-m3", models / "bge-reranker-v2-m3"
    mcp_json = mcp_dir / "mcp.json"
    embed_port = int(os.environ.get("EMBED_PORT", "10008"))
    rerank_port = int(os.environ.get("RERANK_PORT", "10009"))

    if a.uninstall:
        info(T("inst.uninstalling"))
        remove_service()
        if a.purge:
            if mcp_dir.parent.name != "MCP":
                die(T("inst.bad_path", path=mcp_dir))
            shutil.rmtree(mcp_dir, ignore_errors=True)
            info(T("inst.purged", dir=mcp_dir, models=models))
            return
        shutil.rmtree(venv, ignore_errors=True)
        shutil.rmtree(mcp_dir / "venv", ignore_errors=True)
        for n in ("rag-mcp.cmd", "rag-mcp", "start-mcp-rag.sh", "start-mcp-rag.bat"):
            (mcp_dir / n).unlink(missing_ok=True)
        info(T("inst.kept", embed=embed_dir, rerank=rerank_dir, dir=mcp_dir))
        return

    info(T("inst.system", name=sys.platform) + " · " + T("inst.python", v=sys.version.split()[0]))
    for d in ("inbox", "processed", "failed", "db"):
        (mcp_dir / d).mkdir(parents=True, exist_ok=True)

    # --- venv + código
    py = venv_python(venv)
    if venv.exists() and not py.exists():
        shutil.rmtree(venv)
    shutil.rmtree(mcp_dir / "venv", ignore_errors=True)     # nombre anterior (ahora .venv, como pide KASAII)
    info(T("inst.venv", dir=venv))
    r = run([sys.executable, "-m", "venv", str(venv)])
    if r.returncode:
        die(T("inst.no_venv") + f" {r.stderr.strip()}")
    info(T("inst.deps"))
    run([str(py), "-m", "pip", "install", "--quiet", "--upgrade", "pip"])
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy2(SRC / "pyproject.toml", tmp)
        shutil.copytree(SRC / "rag_mcp", Path(tmp) / "rag_mcp", ignore=shutil.ignore_patterns("__pycache__"))
        for extra in (f"{tmp}[ocr]", tmp):               # con OCR en el venv; si falla, sin él
            r = run([str(py), "-m", "pip", "install", "--quiet", "--upgrade", extra])
            if r.returncode == 0:
                break
            warn(f"pip no pudo instalar {'con' if 'ocr' in extra else 'sin'} el extra OCR: {r.stderr.strip()[-300:]}")
        else:
            die("could not install rag-mcp (pip failed)")
        run([str(py), "-m", "pip", "install", "--quiet", "--force-reinstall", "--no-deps", tmp])
    # OCR de respaldo en Python puro: sirve cuando Tesseract no está instalado (Windows/macOS sin brew/winget)
    r = run([str(py), "-m", "pip", "install", "--quiet", "rapidocr-onnxruntime>=1.2"])
    if r.returncode:
        warn(f"no se pudo instalar rapidocr-onnxruntime (OCR de respaldo): {r.stderr.strip()[-200:]}")

    # --- comando rag-mcp
    if IS_WINDOWS:
        (mcp_dir / "rag-mcp.cmd").write_text(
            f'@echo off\r\n"{venv}\\Scripts\\rag-mcp.exe" --config "{conf}" %*\r\n', encoding="utf-8")
        wrapper = mcp_dir / "rag-mcp.cmd"
    else:
        wrapper = mcp_dir / "rag-mcp"
        wrapper.write_text(f'#!/bin/sh\nexec "{venv}/bin/rag-mcp" --config "{conf}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)

    # --- lanzadores para KASAII (primer plano: sin start, sin pause, python.exe y no pythonw.exe)
    start_sh = mcp_dir / "start-mcp-rag.sh"
    start_sh.write_text('#!/bin/sh\n# start-mcp-rag.sh: arranca rag-mcp en primer plano (lo ejecuta KASAII)\n'
                        'cd "$(dirname "$0")" || exit 1\n'
                        'exec ./.venv/bin/python -X utf8 -m rag_mcp --config ./config.env stack "$@"\n', encoding="utf-8")
    start_sh.chmod(0o755)
    (mcp_dir / "start-mcp-rag.bat").write_bytes(
        b'@echo off\r\nrem start-mcp-rag.bat: arranca rag-mcp en primer plano (lo ejecuta KASAII)\r\n'
        b'cd /d "%~dp0"\r\n".venv\\Scripts\\python.exe" -X utf8 -m rag_mcp --config config.env stack %*\r\n')
    info(T("inst.launchers", sh=start_sh))
    if not a.service:
        remove_service()                                      # migración: servicios de versiones anteriores

    # --- mcp.json
    default_port = int(os.environ.get("RAG_PORT", "10007"))
    mcpjson.sync(mcp_json, default_port)
    port = mcpjson.read_port(mcp_json)
    info(T("inst.mcpjson", path=mcp_json, port=port))

    # --- llama-server y reranker
    llama = find_llama_server(ia)
    if llama:
        info(T("inst.llama", path=llama))
    else:
        warn(T("inst.llama_missing1", dir=ia / "llama.cpp" / "build" / "bin"))
        warn(T("inst.llama_missing2"))
    min_free = int(os.environ.get("RERANK_MIN_VRAM_MIB", "1536"))
    rerank_on, note = False, ""
    if a.no_reranker:
        note = "rerank disabled by install option (--no-reranker)"
    elif not llama:
        note = "llama-server not found - rerank disabled"
    elif a.with_reranker:
        rerank_on = True
        info(T("inst.rerank_forced"))
    else:
        rerank_on, why = detect_gpu(llama, min_free)
        if rerank_on:
            info(T("inst.rerank_on", why=why))
        else:
            note = why
            info(T("inst.rerank_off", note=note))

    have_embed = ensure_model("bge-m3 (embeddings)", embed_dir, EMBED_FILE, EMBED_SOURCES,
                              not a.no_models and (a.models or os.environ.get("KASAII") != "1"))
    have_rerank = False
    if rerank_on:
        have_rerank = ensure_model("bge-reranker-v2-m3 (reranking)", rerank_dir, RERANK_FILE, RERANK_SOURCES,
                                   not a.no_models and (a.models or os.environ.get("KASAII") != "1"))
        if not have_rerank:
            note = "reranker model not available - rerank disabled"

    # --- config.env
    web_port = 10010
    old = re.search(r'^RAG_WEB_PORT="(\d+)"', conf.read_text(encoding="utf-8") if conf.exists() else "", re.M)
    web_port = int(os.environ.get("RAG_WEB_PORT") or (old.group(1) if old else 10010))
    while not a.no_web and (web_port in (port, embed_port, rerank_port) or (not port_free(web_port) and not old)) and web_port < 10200:
        web_port += 1
    managed = {"RAG_HOME": str(mcp_dir)}
    managed["RAG_WEB"] = "0" if a.no_web else "1"
    if not a.no_web:
        managed["RAG_WEB_PORT"] = str(web_port)
    # Lo que se QUIERE; lo que hay (motor, modelos, puertos libres) se comprueba en cada arranque, y la ruta de
    # llama-server no se guarda (KASAII borra el motor anterior al actualizarlo).
    managed["RAG_EMBED_MODEL"] = "bge-m3"
    managed["RAG_EMBED_URL"] = f"http://127.0.0.1:{embed_port}/v1/embeddings"
    managed["EMBED_GGUF"] = str(embed_dir / EMBED_FILE)
    if rerank_on:
        managed["RAG_RERANK_URL"] = f"http://127.0.0.1:{rerank_port}/v1/rerank"
        managed["RAG_RERANK_MODEL"] = "bge-reranker-v2-m3"
        managed["RERANK_GGUF"] = str(rerank_dir / RERANK_FILE)
    else:
        managed["RAG_RERANK_NOTE"] = note or "rerank disabled"
    managed.update(EMBED_PORT=str(embed_port), RERANK_PORT=str(rerank_port))
    # --- idiomas de OCR: los de config.env (o spa+cat+eng) más el del sistema
    old_conf = conf.read_text(encoding="utf-8") if conf.exists() else ""
    ocr_install, ocr_set, sys_lang = ocr_langs_plan(old_conf)
    if ocr_set:
        managed["RAG_OCR_LANGS"] = ocr_set
    elif sys_lang and sys_lang not in (user_setting(old_conf, "RAG_OCR_LANGS") or "").split("+"):
        warn(T("inst.ocr_langs_warn", langs=user_setting(old_conf, "RAG_OCR_LANGS") or "", code=sys_lang))
    if find_exe("tesseract") and not user_setting(old_conf, "TESSDATA_PREFIX"):
        tdir, failed = ensure_tessdata(ocr_install.split("+"), mcp_dir / "tessdata")
        if tdir:
            managed["TESSDATA_PREFIX"] = str(tdir)
        if failed:
            warn(f"No se pudieron descargar los idiomas de OCR: {', '.join(failed)} (se usarán los disponibles)")
    write_config(conf, managed, [])
    info(T("inst.conf_kept" if old_conf else "inst.conf_created", path=conf))

    # --- servicio
    if a.service:
        install_service(venv, conf, mcp_dir / "logs")
        if IS_MAC or IS_WINDOWS:
            import time
            for _ in range(20):
                time.sleep(1)
                if not port_free(mcpjson.read_port(mcp_json)):
                    break
            newp = mcpjson.read_port(mcp_json)
            if newp != port:
                warn(T("inst.port_moved", old=port, new=newp))
                port = newp

    if not find_exe("tesseract"):
        ocr_hint_code = (sys_lang or "spa").replace("_", "-")
        hint = ("brew install ocrmypdf tesseract tesseract-lang" if IS_MAC else
                "winget install UB-Mannheim.TesseractOCR ArtifexSoftware.GhostScript" if IS_WINDOWS else
                f"sudo apt install ocrmypdf tesseract-ocr tesseract-ocr-{ocr_hint_code}")
        warn(T("inst.sys_deps", code=ocr_hint_code, cmd=hint))

    web_txt = T("inst.web_off") if a.no_web else f"http://127.0.0.1:{web_port}/"
    print("\n" + T("inst.done"))
    print("  " + T("inst.sum.mcp") + f"http://127.0.0.1:{port}/mcp")
    print("  " + T("inst.sum.mcpjson", path=mcp_json))
    print("  " + T("inst.sum.web", url=web_txt))
    print("  " + T("inst.sum.launcher", path=start_sh))
    print("  " + T("inst.sum.inbox", dir=mcp_dir / "inbox"))
    print("  " + T("inst.sum.config", path=conf))
    print("  " + T("inst.sum.models", a=embed_dir, b=rerank_dir))
    print("  " + T("inst.sum.cli", cmd=wrapper))
    print("  " + T("inst.sum.logs", dir=mcp_dir / "logs"))
    print("\n" + T("inst.nothing_started"))


if __name__ == "__main__":
    main()
