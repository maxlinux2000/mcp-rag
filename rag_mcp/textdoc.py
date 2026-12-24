# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Documentos de texto (txt / md): lectura robusta y chunking por párrafos que conserva la posición
exacta de cada fragmento en el fichero (para poder resaltarlo en el visor)."""
from __future__ import annotations

import bisect
import re
from pathlib import Path

from .config import Config

LINES_PER_PAGE = 50     # «página» virtual de un txt: bloques de 50 líneas
_HEADING = re.compile(r"#{1,6}[ \t]+(\S.*)")


def read_text_file(path: Path | str) -> str:
    """Texto normalizado (saltos de línea \\n). Mismo resultado en ingesta y visor: los offsets coinciden."""
    raw = Path(path).read_bytes()
    if b"\x00" in raw[:8192]:
        raise ValueError("el fichero parece binario, no texto")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


_FRONT = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
_TS = re.compile(r"\[(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\]")
FM_KEYS = ("title", "channel", "playlist", "published", "modified", "duration", "video_url", "source_url", "language",
           "page_url", "site", "type", "wp_id", "home_url")
LOCAL_URL = re.compile(r"http://(127\.0\.0\.1|localhost)(:\d{1,5})?(/|$)", re.I)


def local_url(u: str | None) -> str | None:
    """Solo se aceptan enlaces a servicios del propio equipo (127.0.0.1 o localhost): el .md puede venir de fuera."""
    return u if u and LOCAL_URL.match(u) else None


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Cabecera `---` clave: valor `---` (la que escribe mcp-youtube). Devuelve (metadatos, texto con la cabecera
    sustituida por espacios: los desplazamientos del original no cambian, así el visor sigue coincidiendo)."""
    m = _FRONT.match(text)
    if not m:
        return {}, text
    meta: dict = {}
    for line in m.group(1).split("\n"):
        k, sep, v = line.partition(":")
        k = k.strip().lower()
        if sep and k in FM_KEYS:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            if v:
                meta[k] = v
    if not meta:
        return {}, text
    masked = "".join(ch if ch == "\n" else " " for ch in text[:m.end()]) + text[m.end():]
    return meta, masked


def seconds_of(h: str | None, m: str, s: str) -> int:
    return int(h or 0) * 3600 + int(m) * 60 + int(s)


def assign_timestamps(chunks: list[dict]) -> bool:
    """Pone `t_start` (segundos) a cada fragmento con la primera marca [HH:MM:SS] de su texto; sin marca, hereda la
    última del anterior. True si el documento tiene marcas."""
    last, any_ts = 0, False
    for c in chunks:
        found = [seconds_of(*m.groups()) for m in _TS.finditer(c["text"])]
        if found:
            any_ts = True
            c["t_start"] = found[0]
            last = found[-1]
        else:
            c["t_start"] = last
    return any_ts


def fmt_time(sec: int) -> str:
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def line_of(text: str, pos: int) -> int:
    """Nº de línea (1-based) de una posición."""
    return text.count("\n", 0, max(pos, 0)) + 1


def _paragraph_spans(text: str) -> list[tuple[int, int]]:
    segs, pos = [], 0
    for m in re.finditer(r"\n[ \t]*\n+", text):
        segs.append((pos, m.start()))
        pos = m.end()
    segs.append((pos, len(text)))
    out = []
    for a, b in segs:
        seg = text[a:b]
        lead, end = len(seg) - len(seg.lstrip()), len(seg.rstrip())
        if end > lead:
            out.append((a + lead, a + end))
    return out


def _split_span(text: str, a: int, b: int, limit: int) -> list[tuple[int, int]]:
    """Parte un párrafo enorme en trozos de <= limit, preferentemente al final de una frase."""
    if b - a <= limit:
        return [(a, b)]
    pieces, cur = [], a
    while b - cur > limit:
        window = text[cur:cur + limit]
        last = None
        for m in re.finditer(r"[.!?;:]\s", window):
            last = m
        if last and last.end() > limit // 2:
            cut = cur + last.end()
        else:
            sp = window.rfind(" ")
            cut = cur + (sp if sp > limit // 2 else limit)
        pieces.append((cur, cut))
        cur = cut
        while cur < b and text[cur].isspace():
            cur += 1
    if cur < b:
        pieces.append((cur, b))
    return [(x, x + len(text[x:y].rstrip())) for x, y in pieces if text[x:y].strip()]


def chunk_text(text: str, cfg: Config, markdown: bool = False) -> list[dict]:
    """Fragmentos contiguos del original (text[char_start:char_end]); en md, los encabezados `#` cortan
    y definen la sección. `page` = página virtual (bloques de 50 líneas) donde empieza el fragmento."""
    target, hard = cfg.chunk_chars, cfg.chunk_max_chars
    nl = [m.start() for m in re.finditer("\n", text)]
    page_of = lambda pos: bisect.bisect_right(nl, pos) // LINES_PER_PAGE + 1

    chunks: list[dict] = []
    state = {"s": None, "e": None, "sec": ""}
    section = ""

    def flush() -> None:
        s, e = state["s"], state["e"]
        if s is not None and text[s:e].strip():
            chunks.append({"page": page_of(s), "section": state["sec"], "text": text[s:e],
                           "char_start": s, "char_end": e})
        state["s"] = state["e"] = None

    def add(x: int, y: int) -> None:
        if state["s"] is None:
            state.update(s=x, e=y, sec=section)
        elif y - state["s"] <= target:
            state["e"] = y
        else:
            flush()
            state.update(s=x, e=y, sec=section)

    for a, b in _paragraph_spans(text):
        if markdown:
            first_end = text.find("\n", a, b)
            first_end = b if first_end == -1 else first_end
            m = _HEADING.fullmatch(text[a:first_end].rstrip())
            if m:
                flush()
                section = m.group(1).strip()
                state.update(s=a, e=first_end, sec=section)       # el encabezado abre el fragmento
                a = first_end
                while a < b and text[a].isspace():
                    a += 1
                if a >= b:
                    continue
        for x, y in _split_span(text, a, b, hard):
            add(x, y)
    flush()

    chunks = [c for c in chunks if len(c["text"].strip()) >= 20] or (
        [{"page": 1, "section": "", "text": text.strip(), "char_start": text.find(text.strip()),
          "char_end": text.find(text.strip()) + len(text.strip())}] if text.strip() else [])
    for i, c in enumerate(chunks):
        c["idx"] = i
    return chunks


def total_pages(text: str) -> int:
    return text.count("\n") // LINES_PER_PAGE + 1
