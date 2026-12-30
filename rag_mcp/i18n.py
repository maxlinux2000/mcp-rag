# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Idiomas: español, inglés, francés, italiano y alemán (los de KASAII). Solo biblioteca estándar.

Textos en `locales/<idioma>.json` (clave plana -> texto con marcadores `{nombre}`). El idioma activo sale de, por orden:
  1. la petición: cabecera `X-Kasaii-Lang` o, si no, `Accept-Language` (el primer idioma admitido),
  2. `KASAII_LANG` (lo pone KASAII al arrancar el servidor y al instalar), luego `RAG_LANG`,
  3. el idioma del sistema (`LC_ALL`/`LC_MESSAGES`/`LANG`, o la configuración regional en Windows/macOS),
  4. inglés.
Un idioma que no es uno de los cinco (sueco, portugués…) se trata como inglés.

Uso como programa (lo usa install.sh):  python3 i18n.py [--lang es] clave [nombre=valor …]
"""
from __future__ import annotations

import contextvars
import json
import locale
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

SUPPORTED = ("es", "en", "fr", "it", "de")
FALLBACK = "en"
_DIR = Path(__file__).with_name("locales")
_request_lang: contextvars.ContextVar[str | None] = contextvars.ContextVar("rag_request_lang", default=None)


@lru_cache(maxsize=None)
def catalog(lang: str) -> dict[str, str]:
    try:
        return json.loads((_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def all_catalogs() -> dict[str, dict[str, str]]:
    return {l: catalog(l) for l in SUPPORTED}


def norm(tag: str | None) -> str | None:
    """'fr-FR', 'it_IT.UTF-8', 'Spanish_Spain' -> 'fr' | 'it' | 'es'. None si no es un idioma admitido."""
    if not tag:
        return None
    t = str(tag).strip().lower()
    names = {"spanish": "es", "english": "en", "french": "fr", "italian": "it", "german": "de"}
    head = re.split(r"[-_.@;, ]", t, maxsplit=1)[0]
    head = names.get(head, head)
    return head if head in SUPPORTED else None


def from_accept_language(value: str | None) -> str | None:
    """Primer idioma admitido de una cabecera Accept-Language, respetando los pesos q."""
    if not value:
        return None
    items = []
    for i, part in enumerate(value.split(",")):
        tag, _, q = part.strip().partition(";")
        try:
            w = float(q.split("=")[1]) if "q=" in q else 1.0
        except ValueError:
            w = 1.0
        if tag and tag != "*" and w > 0:
            items.append((-w, i, tag))
    for _, _, tag in sorted(items):
        n = norm(tag)
        if n:
            return n
    return None


def system_lang() -> str | None:
    for var in ("KASAII_LANG", "RAG_LANG"):
        if os.environ.get(var):
            return norm(os.environ[var]) or FALLBACK                 # idioma no admitido -> inglés
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(var)
        if v and v not in ("C", "POSIX"):
            return norm(v) or FALLBACK
    try:
        loc = locale.getlocale()[0]
        if loc:
            return norm(loc) or FALLBACK
    except Exception:
        pass
    return None


def default_lang() -> str:
    return system_lang() or FALLBACK


def from_headers(headers) -> str | None:
    """Idioma pedido por la petición (`headers` con .get, insensible a mayúsculas, o dict en minúsculas)."""
    get = headers.get
    v = get("x-kasaii-lang") or get("X-Kasaii-Lang")
    if v:
        return norm(v) or FALLBACK
    return from_accept_language(get("accept-language") or get("Accept-Language"))


def set_request_lang(lang: str | None):
    return _request_lang.set(lang)


def current() -> str:
    return _request_lang.get() or default_lang()


def t(key: str, lang: str | None = None, **kw) -> str:
    lang = norm(lang) or current()
    for l in (lang, FALLBACK, "es"):
        s = catalog(l).get(key)
        if s is not None:
            break
    else:
        return key
    try:
        return s.format(**kw) if kw else s
    except (KeyError, IndexError, ValueError):
        return s


if __name__ == "__main__":
    args = sys.argv[1:]
    lang = None
    if args[:1] == ["--lang"]:
        lang, args = args[1], args[2:]
    if not args:
        print(default_lang())
        sys.exit(0)
    kv = dict(a.split("=", 1) for a in args[1:] if "=" in a)
    sys.stdout.buffer.write((t(args[0], lang or default_lang(), **kv) + "\n").encode("utf-8"))
