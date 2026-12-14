"""Soporte multiplataforma (Linux, macOS, Windows): rutas por defecto, config.env y búsqueda de herramientas."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"


def default_data_home() -> Path:
    """Carpeta de datos si no hay RAG_HOME (el instalador siempre fija ~/IA/MCP/rag)."""
    if IS_WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "rag-mcp"
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / "rag-mcp"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "rag-mcp"


def parse_env_file(path: Path) -> dict[str, str]:
    """Lee un config.env con líneas CLAVE="valor" (el mismo fichero que cargan bash y systemd).
    Sin ejecutar nada: ignora comentarios y líneas que no son asignaciones; expande $HOME, ${VAR} y ~."""
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, val = line.partition("=")
        key = key.strip()
        if not sep or not key.replace("_", "").isalnum() or key[0].isdigit():
            continue
        val = val.strip()
        if val[:1] in ("'", '"'):
            q = val[0]
            end = val.find(q, 1)
            val = val[1:end] if end > 0 else val[1:]
            if q == "'":
                out[key] = val
                continue
        else:
            val = val.split(" #", 1)[0].strip()
        out[key] = os.path.expanduser(os.path.expandvars(val)) if val[:1] in ("~", "$") or "$" in val else val
    return out


def env_file_candidates() -> list[Path]:
    c: list[Path] = []
    if os.environ.get("RAG_CONFIG"):
        c.append(Path(os.path.expanduser(os.environ["RAG_CONFIG"])))
    if os.environ.get("RAG_HOME"):
        c.append(Path(os.path.expanduser(os.environ["RAG_HOME"])) / "config.env")
    c.append(Path.home() / "IA" / "MCP" / "rag" / "config.env")
    c.append(default_data_home() / "config.env")
    return c


def apply_env_file() -> Path | None:
    """Carga el primer config.env que exista en os.environ SIN pisar lo que ya esté definido
    (así, bajo systemd/bash, que ya lo cargaron, no cambia nada). Devuelve el fichero usado."""
    for p in env_file_candidates():
        if p.is_file():
            for k, v in parse_env_file(p).items():
                os.environ.setdefault(k, v)
            return p
    return None


# ---- herramientas externas (ocrmypdf, tesseract, ghostscript, llama-server) -------------------------
def _extra_dirs() -> list[Path]:
    dirs = [Path(sys.executable).parent]                         # Scripts/ o bin/ del venv
    if IS_MAC:
        dirs += [Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/opt/local/bin")]
    if IS_WINDOWS:
        pf = [Path(os.environ.get(v, "")) for v in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(v)]
        for base in pf:
            dirs.append(base / "Tesseract-OCR")
            gs = base / "gs"
            if gs.is_dir():
                dirs += sorted((d / "bin" for d in gs.iterdir() if (d / "bin").is_dir()), reverse=True)
        la = os.environ.get("LOCALAPPDATA")
        if la:
            dirs.append(Path(la) / "Programs" / "Tesseract-OCR")
    return [d for d in dirs if d.is_dir()]


def find_exe(*names: str) -> str | None:
    """PATH y, si no, los sitios habituales (venv, Homebrew, Program Files)."""
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for d in _extra_dirs():
        for n in names:
            for cand in ((d / n), (d / f"{n}.exe")) if IS_WINDOWS else ((d / n),):
                if cand.is_file() and os.access(cand, os.X_OK):
                    return str(cand)
    return None


def tool_env() -> dict[str, str]:
    """Entorno para lanzar ocrmypdf: PATH ampliado con los directorios donde estén tesseract y ghostscript
    (en Windows y bajo launchd no suelen estar en el PATH)."""
    env = dict(os.environ)
    extra = []
    for names in (("tesseract",), ("gs", "gswin64c", "gswin32c")):
        exe = find_exe(*names)
        if exe:
            extra.append(str(Path(exe).parent))
    env["PATH"] = os.pathsep.join(dict.fromkeys([*extra, env.get("PATH", "")]))
    return env


def ia_dir() -> Path:
    """Carpeta ~/IA: IA_DIR / IA_HOME; si no, la que contiene a MCP/<carpeta> (RAG_HOME en KASAII); si no, ~/IA."""
    given = os.environ.get("IA_DIR") or os.environ.get("IA_HOME")
    if given:
        return Path(given).expanduser()
    home = os.environ.get("RAG_HOME")
    if home and Path(home).parent.name == "MCP":
        return Path(home).parent.parent
    return Path.home() / "IA"


def find_llama_server(ia_home: Path | None = None) -> str | None:
    """llama-server, buscado en CADA arranque (KASAII borra la versión anterior del motor al actualizarlo, así que la
    ruta no se guarda). Orden del contrato de KASAII: LLAMA_SERVER (si el usuario lo puso), KASAII_LLAMA_SERVER,
    MAPLE_ENGINE_DIR, `bin_dir` de IA_DIR/engine/current.json, IA_DIR/llama.cpp/… y, por último, el PATH."""
    for var in ("LLAMA_SERVER", "KASAII_LLAMA_SERVER"):
        v = os.environ.get(var)
        if v and Path(v).is_file():
            return v
    ia = Path(ia_home) if ia_home else ia_dir()
    exe = "llama-server.exe" if IS_WINDOWS else "llama-server"
    dirs: list = [os.environ.get("MAPLE_ENGINE_DIR")]
    try:
        import json
        dirs.append(json.loads((ia / "engine" / "current.json").read_text(encoding="utf-8"))["bin_dir"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    dirs += [ia / "llama.cpp" / "build" / "bin" / "Release", ia / "llama.cpp" / "build" / "bin",
             ia / "llama.cpp" / "bin", ia / "llama.cpp"]
    for d in filter(None, dirs):
        p = Path(d) / exe
        if p.is_file():
            return str(p)
    return find_exe("llama-server")


def acquire_single_instance(lock_path: Path):
    """Bloqueo exclusivo de proceso (fcntl en Linux/macOS, msvcrt en Windows). Devuelve el fichero abierto —hay que
    mantenerlo vivo mientras dure el proceso— o None si ya hay otra instancia."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "a+")
    try:
        if IS_WINDOWS:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f
