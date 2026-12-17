# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Extracción de texto de PDFs con posición y fuente: limpia cabeceras/pies/créditos, detecta
encabezados y trocea por párrafos cortando en cada encabezado."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

import pymupdf

from .config import Config


@dataclass
class Block:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool
    page_h: float
    heading: bool = False
    bold_head: bool = False   # candidato por negrita (señal débil)


_PAGE_NUM = re.compile(r"^[-–— ]*(?:(?:p(?:ág(?:ina)?|age)?\.?\s*)?\d{1,4}(?:\s*(?:/|de|of)\s*\d{1,4})?|[IVXLCDM]{1,6})[-–— ]*$", re.I)
_CREDIT = re.compile(
    r"^(?:foto(?:grafía)?s?|imagen(?:es)?|ilustraci[oó]n|fuente|source|photos?|images?|credits?|cr[eé]dito|©|\(c\)|copyright)\b",
    re.I)


def clean(text: str) -> str:
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"\s*\n\s*", " ", text)
    return re.sub(r"[ \t\u00a0]+", " ", text).strip()


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", text.lower())).strip()


def extract_blocks(doc: "pymupdf.Document") -> list[tuple[list[Block], list[tuple]]]:
    """Por página: (bloques de texto, rectángulos de imagen)."""
    pages = []
    for page in doc:
        h = page.rect.height
        blocks: list[Block] = []
        images: list[tuple] = []
        for b in page.get_text("dict", sort=True)["blocks"]:
            if b["type"] == 1:
                images.append(tuple(b["bbox"]))
                continue
            if b["type"] != 0:
                continue
            lines, sizes, chars, bold = [], 0.0, 0, 0
            for ln in b["lines"]:
                lines.append("".join(s["text"] for s in ln["spans"]))
                for s in ln["spans"]:
                    n = len(s["text"].strip())
                    chars += n
                    sizes += s["size"] * n
                    if n and (s["flags"] & 16 or "bold" in s["font"].lower()):
                        bold += n
            text = clean("\n".join(lines))
            if not text or chars == 0:
                continue
            x0, y0, x1, y1 = b["bbox"]
            blocks.append(Block(text, x0, y0, x1, y1, sizes / chars, bold > 0.6 * chars, h))
        pages.append((blocks, images))
    return pages


def _near(b: Block, images: list[tuple], pad: float = 25.0) -> bool:
    return any(b.x0 < ix1 + pad and b.x1 > ix0 - pad and b.y0 < iy1 + pad and b.y1 > iy0 - pad
               for ix0, iy0, ix1, iy1 in images)


def prepare(raw: list[tuple[list[Block], list[tuple]]]) -> list[list[Block]]:
    """Quita ruido (cabeceras/pies repetidos, números de página, créditos de imagen) y marca encabezados."""
    n = len(raw)
    sizes = Counter()
    for blocks, _ in raw:
        for b in blocks:
            if len(b.text) >= 40:
                sizes[round(b.size * 2) / 2] += len(b.text)
    body = sizes.most_common(1)[0][0] if sizes else 0.0

    margin = lambda b: b.y1 < 0.10 * b.page_h or b.y0 > 0.90 * b.page_h
    rep = Counter()
    for blocks, _ in raw:
        rep.update({_key(b.text) for b in blocks if margin(b)})
    min_rep = max(3, -(-n * 3 // 10))      # ≥30 % de las páginas (y al menos 3)
    repeated = {k for k, v in rep.items() if v >= min_rep}

    def noise(b: Block, images: list[tuple]) -> bool:
        words = len(b.text.split())
        if margin(b) and (_key(b.text) in repeated or _PAGE_NUM.match(b.text)):
            return True
        near = _near(b, images)
        if words <= 10 and _CREDIT.match(b.text) and (near or (body and b.size <= body * 0.95)):
            return True
        return bool(words <= 6 and body and b.size <= body * 0.92 and near)

    pages, total, bold_heads = [], 0, 0
    for blocks, images in raw:
        kept = [b for b in blocks if not noise(b, images)]
        for b in kept:
            w = len(b.text.split())
            plain = bool(body and w <= 14 and not b.text.rstrip().endswith((".", ":", ";", ",")))
            b.heading = plain and b.size >= body * 1.12          # señal fuerte: más grande que el cuerpo
            b.bold_head = plain and not b.heading and b.bold and w <= 10 and b.size >= body * 0.98
            total += 1
            bold_heads += b.bold_head
        pages.append(kept)
    # La negrita también se usa para énfasis: si «parece» encabezado en demasiados bloques, se ignora.
    if total and bold_heads / total <= 0.25:
        for p in pages:
            for b in p:
                b.heading = b.heading or b.bold_head
    return pages


def read_pdf(path) -> tuple[list[list[Block]], list[tuple[int, str]], dict]:
    from .ingest import IngestError  # evita import circular
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise IngestError("el PDF está cifrado con contraseña")
        pages = prepare(extract_blocks(doc))
        toc = [(p, t.strip()) for lvl, t, p in doc.get_toc(simple=True) if lvl <= 2 and p >= 1 and t.strip()]
        meta = doc.metadata or {}
    return pages, sorted(toc, key=lambda x: x[0]), meta


def needs_ocr(pages: list[list[Block]]) -> bool:
    if not pages:
        return False
    empty = sum(1 for p in pages if sum(len(b.text) for b in p) < 20)
    return empty / len(pages) > 0.3


def _split_long(par: str, limit: int) -> list[str]:
    if len(par) <= limit:
        return [par]
    parts, cur = [], ""
    for s in re.split(r"(?<=[.!?;:])\s+", par):
        while len(s) > limit:
            cut = s.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(s[:cut])
            s = s[cut:].lstrip()
        if cur and len(cur) + len(s) + 1 > limit:
            parts.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        parts.append(cur)
    return parts


class _Acc:
    def __init__(self):
        self.buf: list[str] = []
        self.size = 0
        self.section = ""
        self.only_head = False
        self.done: list[tuple[str, str]] = []

    def add(self, text: str, section: str, heading: bool = False) -> None:
        if not self.buf:
            self.section, self.only_head = section, True
        self.buf.append(text)
        self.size += len(text) + 2
        if not heading:
            self.only_head = False

    def flush(self) -> None:
        if self.buf:
            self.done.append((self.section, "\n\n".join(self.buf)))
        self.buf, self.size, self.only_head = [], 0, False


def chunk_pages(pages: list[list[Block]], toc: list[tuple[int, str]], cfg: Config) -> list[dict]:
    """Un fragmento nunca cruza de página (cita exacta) ni de encabezado. La sección es el último
    encabezado visto (persiste entre páginas); sin encabezados detectables se usa el índice (TOC)."""
    target, hard = cfg.chunk_chars, cfg.chunk_max_chars

    def toc_section(page_no: int) -> str:
        cur = ""
        for p, t in toc:
            if p <= page_no:
                cur = t
            else:
                break
        return cur

    chunks: list[dict] = []
    current = ""
    carry: tuple[str, str] | None = None      # encabezado huérfano al final de la página anterior
    for page_no, blocks in enumerate(pages, start=1):
        acc = _Acc()
        if carry:
            acc.add(carry[0], carry[1], heading=True)
            carry = None
        for b in blocks:
            if b.heading:
                acc.flush()
                current = b.text
                acc.add(b.text, current, heading=True)
                continue
            for piece in _split_long(b.text, hard):
                if acc.buf and acc.size + len(piece) > target:
                    last, was_head, sec = acc.buf[-1], acc.only_head, acc.section
                    acc.flush()
                    if not was_head and len(last) < target // 4:   # solape: último párrafo corto
                        acc.add(last, sec)
                acc.add(piece, current or toc_section(page_no))
        if acc.only_head and acc.buf:
            carry = ("\n\n".join(acc.buf), acc.section)
            acc.buf = []
        else:
            acc.flush()
        done = acc.done
        if len(done) > 1 and len(done[-1][1]) < 120 and done[-1][0] == done[-2][0]:
            tail = done.pop()
            done[-1] = (done[-1][0], done[-1][1] + "\n\n" + tail[1])
        for sec, text in done:
            if len(text.strip()) >= 20:
                chunks.append({"page": page_no, "section": sec, "text": text})
    if carry and len(carry[0]) >= 20:
        chunks.append({"page": len(pages), "section": carry[1], "text": carry[0]})
    for i, ch in enumerate(chunks):
        ch["idx"] = i
    return chunks
