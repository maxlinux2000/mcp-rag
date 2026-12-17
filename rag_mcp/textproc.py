# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Tokenización y stemming ligero multiidioma (snowball) para el índice léxico."""
from __future__ import annotations

import re
import threading

import snowballstemmer

_NAMES = {"es": "spanish", "ca": "catalan", "en": "english", "fr": "french",
          "pt": "portuguese", "it": "italian", "de": "german"}
_QUERY_LANGS = ("es", "ca", "en")   # idioma de la consulta desconocido: se prueban los tres
_stemmers: dict[str, object] = {}
_lock = threading.Lock()            # los stemmers de snowball guardan estado: no son thread-safe
_TOKEN = re.compile(r"\w+", re.UNICODE)
PREFIX_LEN = 7                      # la consulta se trunca a 7 caracteres y se busca por prefijo


def _get(lang: str):
    name = _NAMES.get(lang, "spanish")
    st = _stemmers.get(name)
    if st is None:
        st = _stemmers[name] = snowballstemmer.stemmer(name)
    return st


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def stem_word(word: str, lang: str) -> str:
    if not word.isalpha():
        return word
    with _lock:
        return _get(lang).stemWord(word)


def stems_for_index(text: str, lang: str) -> str:
    """Texto -> raíces separadas por espacio (lo que se indexa en FTS5)."""
    with _lock:
        st = _get(lang)
        return " ".join(st.stemWord(t) if t.isalpha() else t for t in tokens(text))


def query_terms(token: str) -> list[str]:
    """Términos FTS5 equivalentes a una palabra de la consulta (unión de es/ca/en).

    Stems de >=5 caracteres: truncados a 7 + prefijo, para unificar «inmovilizar» / «inmovilice» /
    «inmovilización». Stems cortos (p. ej. «her» de «heridos»): exactos, un prefijo daría ruido."""
    out: list[str] = []
    for lang in _QUERY_LANGS:
        s = stem_word(token, lang)
        term = f'"{s[:PREFIX_LEN]}"*' if len(s) >= 5 and s.isalpha() else f'"{s}"'
        if term not in out:
            out.append(term)
    return out
