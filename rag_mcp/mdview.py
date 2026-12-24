# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Visor de Markdown sin dependencias: pasa un .md a HTML seguro (todo el texto se escapa; solo http, https y
mailto como enlaces; sin imágenes ni scripts) y marca los bloques que contienen el fragmento encontrado.
Cada bloque conserva su posición en el fichero original para poder resaltar el fragmento exacto."""
from __future__ import annotations

import html
import re

_HEAD = re.compile(r" {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_HR = re.compile(r" {0,3}([-*_])([ \t]*\1){2,}[ \t]*$")
_FENCE = re.compile(r" {0,3}(```+|~~~+)")
_ITEM = re.compile(r"([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)")
_SEP = re.compile(r"[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$")
_TS = re.compile(r"\[(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\]")
_SAFE_URL = re.compile(r"(https?://|mailto:)", re.I)


def _inline(text: str, video: str | None = None) -> str:
    """Formato en línea sobre texto ya sin HTML: código, enlaces, negrita, cursiva, tachado y marcas de tiempo."""
    parts = re.split(r"(`+)(.+?)\1", text)           # [texto, `, código, texto, …]
    out, i = [], 0
    while i < len(parts):
        out.append(_spans(parts[i], video))
        if i + 2 < len(parts):
            out.append(f"<code>{html.escape(parts[i + 2].strip())}</code>")
        i += 3
    return "".join(out)


def _spans(t: str, video: str | None) -> str:
    t = html.escape(t, quote=False)

    def link(m: re.Match) -> str:
        label, url = m.group(1), html.unescape(m.group(2).strip().split(" ")[0])
        if _SAFE_URL.match(url):
            return f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">{label}</a>'
        return label
    t = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)[^)]*\)", lambda m: f"[{m.group(1) or 'img'}]", t)      # sin imágenes
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", link, t)
    t = re.sub(r"&lt;(https?://[^\s&]+)&gt;", lambda m: f'<a href="{m.group(1)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>', t)
    t = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__", lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", t)
    t = re.sub(r"(?<![\w*])\*(?=\S)([^*]+?)(?<=\S)\*(?!\w)|(?<![\w_])_(?=\S)([^_]+?)(?<=\S)_(?![\w_])",
               lambda m: f"<em>{m.group(1) or m.group(2)}</em>", t)
    t = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", t)
    if video:
        def ts(m: re.Match) -> str:
            sec = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            return f'<a class="ts" href="{html.escape(video.split("#")[0])}#t={sec}" target="_blank" rel="noopener noreferrer">{m.group(0)}</a>'
        t = _TS.sub(ts, t)
    return t


def _cells(line: str) -> list[str]:
    s = line.strip().strip("|")
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _list_html(lines: list[str], video: str | None) -> str:
    out, stack = [], []                               # stack: (indent, tag)
    for ln in lines:
        m = _ITEM.fullmatch(ln.rstrip())
        if not m:                                     # continuación de un ítem
            out.append(" " + _inline(ln.strip(), video))
            continue
        indent = len(m.group(1).expandtabs(4))
        tag = "ol" if m.group(2)[0].isdigit() else "ul"
        while stack and indent < stack[-1][0]:
            out.append(f"</li></{stack.pop()[1]}>")
        if stack and indent == stack[-1][0] and stack[-1][1] == tag:
            out.append("</li>")
        elif not stack or indent > stack[-1][0]:
            out.append(f"<{tag}>")
            stack.append((indent, tag))
        else:
            out.append(f"</li></{stack.pop()[1]}><{tag}>")
            stack.append((indent, tag))
        body = m.group(3)
        task = re.match(r"\[( |x|X)\][ \t]+(.*)", body)
        out.append("<li>" + (("☑ " if task.group(1) != " " else "☐ ") + _inline(task.group(2), video) if task else _inline(body, video)))
    while stack:
        out.append(f"</li></{stack.pop()[1]}>")
    return "".join(out)


def _starts_block(line: str, nxt: str | None) -> bool:
    return bool(_HEAD.fullmatch(line) or _FENCE.match(line) or line.lstrip().startswith(">") or _ITEM.fullmatch(line.rstrip())
                or _HR.fullmatch(line) or ("|" in line and nxt is not None and _SEP.fullmatch(nxt)))


def blocks(text: str) -> list[tuple[int, int, str, list[str]]]:
    """[(inicio, fin, tipo, líneas)] con posiciones en `text`."""
    lines, pos = [], 0
    for ln in text.split("\n"):
        lines.append((pos, ln))
        pos += len(ln) + 1
    out, i, n = [], 0, len(lines)
    while i < n:
        p, ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        nxt = lines[i + 1][1] if i + 1 < n else None
        j = i + 1
        fm = _FENCE.match(ln)
        if fm:
            fence = fm.group(1)
            while j < n and not lines[j][1].lstrip().startswith(fence[:3]):
                j += 1
            j = min(j + 1, n)
            kind = "code"
        elif _HEAD.fullmatch(ln):
            kind = "h"
        elif _HR.fullmatch(ln):
            kind = "hr"
        elif ln.lstrip().startswith(">"):
            while j < n and lines[j][1].lstrip().startswith(">"):
                j += 1
            kind = "quote"
        elif _ITEM.fullmatch(ln.rstrip()):
            while j < n and lines[j][1].strip() and (_ITEM.fullmatch(lines[j][1].rstrip()) or lines[j][1][:1] in " \t"):
                j += 1
            kind = "list"
        elif "|" in ln and nxt is not None and _SEP.fullmatch(nxt):
            while j < n and "|" in lines[j][1]:
                j += 1
            kind = "table"
        else:
            while j < n and lines[j][1].strip() and not _starts_block(lines[j][1], lines[j + 1][1] if j + 1 < n else None):
                j += 1
            kind = "p"
        last_p, last_ln = lines[j - 1]
        out.append((p, last_p + len(last_ln.rstrip()), kind, [x[1] for x in lines[i:j]]))
        i = j
    return out


def render(text: str, hit: tuple[int, int] | None = None, video: str | None = None, breaks: bool = False) -> str:
    parts, first = [], True
    for start, end, kind, ls in blocks(text):
        if kind == "h":
            m = _HEAD.fullmatch(ls[0])
            lvl = len(m.group(1))
            h = f"<h{lvl}>{_inline(m.group(2), video)}</h{lvl}>"
        elif kind == "hr":
            h = "<hr>"
        elif kind == "code":
            body = ls[1:-1] if len(ls) > 1 and ls[-1].lstrip().startswith(ls[0].lstrip()[:3]) else ls[1:]
            h = f"<pre><code>{html.escape(chr(10).join(body))}</code></pre>"
        elif kind == "quote":
            inner = "\n".join(re.sub(r"^\s*>[ \t]?", "", x) for x in ls)
            h = "<blockquote>" + render(inner, None, video, breaks) + "</blockquote>"
        elif kind == "list":
            h = _list_html(ls, video)
        elif kind == "table":
            head = _cells(ls[0])
            rows = [_cells(x) for x in ls[2:]]
            h = ("<table><thead><tr>" + "".join(f"<th>{_inline(c, video)}</th>" for c in head) + "</tr></thead><tbody>"
                 + "".join("<tr>" + "".join(f"<td>{_inline(c, video)}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table>")
        else:
            sep = "<br>" if breaks else " "
            h = "<p>" + sep.join(_inline(x.strip(), video) for x in ls) + "</p>"
        if hit and start < hit[1] and end > hit[0]:
            h = f'<div class="hit"{" id=hit" if first else ""}>{h}</div>'
            first = False
        parts.append(h)
    return "\n".join(parts)
