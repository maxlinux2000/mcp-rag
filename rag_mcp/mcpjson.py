# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""mcp.json (fuente única del puerto del MCP) y descubrimiento de puerto libre.

Solo biblioteca estándar: lo usa el servidor al arrancar y puede usarlo el instalador.
Funciona igual en Linux, macOS y Windows."""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
from pathlib import Path

HOST = "127.0.0.1"
DEFAULT_PORT = 10007
SCAN_FROM = 10008          # si el puerto preferido está ocupado se busca a partir de aquí
SCAN_SPAN = 200            # y como mucho SCAN_SPAN puertos hacia arriba
MIN_PORT, MAX_PORT = 1024, 65535


def valid_port(p) -> bool:
    return isinstance(p, int) and not isinstance(p, bool) and MIN_PORT <= p <= MAX_PORT


def read(path: Path) -> dict:
    """mcp.json como dict; {} si no existe o es ilegible."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read_port(path: Path, default: int = DEFAULT_PORT) -> int:
    p = read(path).get("port")
    try:
        p = int(p)
    except (TypeError, ValueError):
        return default
    return p if valid_port(p) else default


def write_port(path: Path, port: int) -> bool:
    """Actualiza `port` y `url` de mcp.json de forma atómica, conservando el resto de campos y su orden.
    Devuelve False (sin lanzar) si no se puede escribir: el servidor sigue funcionando en ese puerto."""
    path = Path(path)
    data = read(path)
    if not data and path.exists():
        return False                      # ilegible: no se pisa (lo regenera install.sh con copia .bak)
    data.setdefault("path", "/mcp")
    data["port"] = int(port)
    data["url"] = f"http://{HOST}:{int(port)}{data['path']}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mcp.json.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, path)         # atómico también en Windows
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return True
    except OSError as exc:
        print(f"rag-mcp: no se pudo actualizar {path}: {exc}", file=sys.stderr)
        return False


def sibling_ports(path: Path) -> set[int]:
    """Puertos declarados por los demás servidores MCP (…/MCP/*/mcp.json): se evitan aunque estén parados."""
    out: set[int] = set()
    root = Path(path).resolve().parent.parent
    try:
        for f in root.glob("*/mcp.json"):
            if f.resolve() != Path(path).resolve():
                p = read(f).get("port")
                if isinstance(p, int) and valid_port(p):
                    out.add(p)
    except OSError:
        pass
    return out


def bind_socket(port: int, host: str = HOST) -> socket.socket | None:
    """Reserva el puerto (bind + listen) o devuelve None si está ocupado. El socket se entrega tal cual a
    uvicorn, así no hay ventana entre «comprobar» y «usar» en la que otro proceso pueda quitarlo."""
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            # En Windows SO_REUSEADDR permitiría compartir el puerto con otro proceso: se pide uso exclusivo.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # permite reiniciar sin esperar TIME_WAIT
        s.bind((host, port))
        s.listen(128)
        s.set_inheritable(True)
        return s
    except OSError:
        s.close()
        return None


def reserve_port(preferred: int, avoid: set[int] | frozenset[int] = frozenset(), host: str = HOST,
                 scan_from: int = SCAN_FROM, span: int = SCAN_SPAN) -> tuple[socket.socket, int]:
    """Devuelve (socket_reservado, puerto). Prueba `preferred`; si está ocupado, busca hacia arriba desde
    max(scan_from, preferred+1) saltando los puertos de `avoid`. RuntimeError si no hay ninguno libre."""
    if valid_port(preferred) and preferred not in avoid:
        s = bind_socket(preferred, host)
        if s:
            return s, preferred
    start = max(scan_from, preferred + 1 if valid_port(preferred) and preferred >= scan_from else scan_from)
    for port in range(start, min(start + span, MAX_PORT + 1)):
        if port in avoid or port == preferred:
            continue
        s = bind_socket(port, host)
        if s:
            return s, port
    raise RuntimeError(f"no hay ningún puerto libre entre {start} y {start + span - 1}")


def port_of_url(url: str) -> int | None:
    try:
        from urllib.parse import urlsplit
        return urlsplit(url).port
    except ValueError:
        return None


_DEFAULTS = {                                   # mismo orden que el resto de servidores (url y auth van al final)
    "schema": 1,
    "name": "rag",
    "display_name": {"es": "DOC", "en": "DOC", "fr": "DOC", "it": "DOC", "de": "DOC"},
    "description": {                                # KASAII acepta texto o una tabla por idioma (es, en, fr, it, de)
        "es": "Biblioteca documental local: búsqueda híbrida (palabras clave + semántica) sobre PDF, TXT y MD",
        "en": "Local document library: hybrid search (keywords + semantic) over PDF, TXT and MD files",
        "fr": "Bibliothèque documentaire locale : recherche hybride (mots-clés + sémantique) sur des PDF, TXT et MD",
        "it": "Biblioteca documentale locale: ricerca ibrida (parole chiave + semantica) su PDF, TXT e MD",
        "de": "Lokale Dokumentenbibliothek: hybride Suche (Stichwörter + semantisch) in PDF-, TXT- und MD-Dateien",
    },
    "icon": "📚",
    "enabled": True,
    "transport": "streamable-http",
    "port": DEFAULT_PORT,
    "path": "/mcp",
}


_OLD_DESCRIPTIONS = {
    "Biblioteca local de documentos (PDF, TXT, MD): búsqueda híbrida multiidioma con citas",
}


def sync(path: Path, default_port: int = DEFAULT_PORT, schema=None, transport: str | None = None,
         force_port: bool = False, extra: dict | None = None, drop: tuple = ()) -> dict:
    """Crea o completa mcp.json: rellena lo que falte sin tocar lo del usuario, recalcula `url` y `auth`.
    Un fichero ilegible se conserva como .json.bak y se regenera. Siempre reescribe el fichero (aunque no cambie
    nada), porque KASAII espera a que cambie para dar el servidor por arrancado. Conserva `enabled` y las claves
    que no conoce. Devuelve el contenido final."""
    path = Path(path)
    if not valid_port(default_port):
        print(f"!!  puerto por defecto {default_port} fuera de {MIN_PORT}-{MAX_PORT}; se usa {DEFAULT_PORT}", file=sys.stderr)
        default_port = DEFAULT_PORT
    defaults = dict(_DEFAULTS, port=default_port)
    if schema is not None:
        defaults["schema"] = int(schema) if str(schema).isdigit() else schema
    if transport:
        defaults["transport"] = transport
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("no es un objeto JSON")
    except FileNotFoundError:
        cfg = {}
    except Exception as exc:
        import shutil
        shutil.copy2(path, path.with_name(path.name + ".bak"))
        print(f"!!  {path} ilegible ({exc}); copia en {path.name}.bak y se regenera con valores por defecto",
              file=sys.stderr)
        cfg = {}
    for key, val in defaults.items():
        cfg.setdefault(key, val)
    # versiones anteriores escribían texto plano: se pasa a la tabla por idioma (si el usuario lo cambió, se respeta)
    if isinstance(cfg.get("description"), str) and cfg["description"] in _OLD_DESCRIPTIONS:
        cfg["description"] = defaults["description"]
    if cfg.get("display_name") in ("RAG", {"es": "RAG", "en": "RAG", "fr": "RAG", "it": "RAG"}, {
            "es": "DOC · Mis documentos para la IA", "en": "DOC · My documents for the AI",
            "fr": "DOC · Mes documents pour l\u2019IA", "it": "DOC · I miei documenti per l\u2019IA"}):
        cfg["display_name"] = defaults["display_name"]
    # versiones sin alemán: si las tablas son exactamente las de antes (sin tocar), se amplían con el idioma nuevo
    for key in ("display_name", "description"):
        cur, dflt = cfg.get(key), defaults[key]
        if isinstance(cur, dict) and "de" not in cur and cur == {k: v for k, v in dflt.items() if k != "de"}:
            cfg[key] = dflt
    if not (isinstance(cfg["path"], str) and cfg["path"].startswith("/")):
        cfg["path"] = "/mcp"
    port = cfg["port"]
    if not (isinstance(port, int) and valid_port(port)):
        try:
            port = int(port)
            if not valid_port(port):
                raise ValueError
        except (TypeError, ValueError):
            print(f"!!  port inválido en {path.name} ({cfg.get('port')!r}); se usa {default_port}", file=sys.stderr)
            port = default_port
    if force_port:                       # el servidor ya tiene el socket abierto en default_port: ese es el real
        port = default_port
    cfg["port"] = port
    cfg["url"] = f"http://{HOST}:{port}{cfg['path']}"            # derivado: se recalcula siempre
    cfg.update(extra or {})                                      # p. ej. web_url (clave ajena para KASAII, que la conserva)
    for k in drop:                                               # p. ej. setup_url cuando la configuración inicial ya está hecha
        cfg.pop(k, None)
    cfg["auth"] = {"type": "none"}                               # el RAG no tiene token (solo loopback)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mcp.json.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return cfg


if __name__ == "__main__":      # python -m rag_mcp.mcpjson sync RUTA [PUERTO]   |   port RUTA
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "sync":
        sync(Path(args[1]), int(args[2]) if len(args) > 2 and args[2].isdigit() else DEFAULT_PORT,
             schema=os.environ.get("MCP_JSON_SCHEMA"), transport=os.environ.get("MCP_JSON_TRANSPORT"))
    elif len(args) == 2 and args[0] == "port":
        print(read_port(Path(args[1])))
    else:
        sys.exit("uso: python -m rag_mcp.mcpjson sync RUTA [PUERTO] | port RUTA")
