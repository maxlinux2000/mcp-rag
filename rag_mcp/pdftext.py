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
    label: bool = False       # etiqueta corta en mayúsculas («HÁBITAT Y CULTIVO»): subencabezado
    level: int = 2            # 1 = título grande (entrada, capítulo); 2 = subencabezado
    page_w: float = 0.0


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


def _gaps(spans: list[tuple[float, float]], min_gap: float) -> list[float]:
    """Huecos libres (puntos medios) en una lista de intervalos (a, b) ordenados por a."""
    cuts, reach = [], spans[0][1]
    for a, b in spans[1:]:
        if a - reach >= min_gap:
            cuts.append((reach + a) / 2)
        reach = max(reach, b)
    return cuts


def xy_order(blocks: list[Block], w: float, h: float) -> list[Block]:
    """Orden de lectura con corte XY recursivo: primero bandas horizontales, luego columnas (de izquierda a derecha).
    Evita entrelazar las líneas de columnas distintas, que es lo que pasa al ordenar solo por (y, x)."""
    if len(blocks) <= 1:
        return list(blocks)
    heights = sorted(b.y1 - b.y0 for b in blocks)
    line_h = max(4.0, heights[len(heights) // 2])
    # corte horizontal: hueco vertical que ningún bloque cruza
    by = sorted(blocks, key=lambda b: (b.y0, b.x0))
    cuts = _gaps([(b.y0, b.y1) for b in by], max(3.0, 0.9 * line_h))
    if cuts:
        c = cuts[0]
        top = [b for b in blocks if (b.y0 + b.y1) / 2 < c]
        bot = [b for b in blocks if (b.y0 + b.y1) / 2 >= c]
        if top and bot:
            return xy_order(top, w, h) + xy_order(bot, w, h)
    bx = sorted(blocks, key=lambda b: (b.x0, b.y0))
    cuts = _gaps([(b.x0, b.x1) for b in bx], max(6.0, 0.012 * w))
    if cuts:
        c = cuts[0]
        left = [b for b in blocks if (b.x0 + b.x1) / 2 < c]
        right = [b for b in blocks if (b.x0 + b.x1) / 2 >= c]
        if left and right:
            return xy_order(left, w, h) + xy_order(right, w, h)
    return sorted(blocks, key=lambda b: (b.y0, b.x0))


_BULLET = re.compile(r"^[=1m®■•▪●]\s+\S")


def is_label(text: str) -> bool:
    """Etiqueta corta en mayúsculas (subencabezado tipo «HÁBITAT Y CULTIVO»)."""
    letters = [c for c in text if c.isalpha()]
    words = text.split()
    if len(letters) < 5 or len(words) > 8 or len(text) > 70 or text.rstrip().endswith((".", ",", ";")):
        return False
    return sum(c.isupper() for c in letters) / len(letters) >= 0.85


def _wordlike(text: str) -> bool:
    """Descarta restos de OCR («E A a», «0)») como encabezado: hace falta algo parecido a palabras."""
    words = [w for w in re.split(r"\W+", text) if w]
    letters = sum(c.isalpha() for c in text)
    return letters >= 4 and bool(words) and letters / len(words) >= 2.5


def merge_lines(blocks: list[Block]) -> list[Block]:
    """Une líneas consecutivas de la misma columna en párrafos (los textos de OCR vienen línea a línea; sin esto cada línea
    parece un encabezado o un fragmento propio)."""
    out: list[Block] = []
    for b in blocks:
        p = out[-1] if out else None
        if p is not None:
            lh = max(4.0, min(p.size, b.size))
            gap = b.y0 - p.y1
            same_col = abs(b.x0 - p.x0) <= 14 and b.x0 < p.x1 and b.x1 > p.x0
            sized = 0.8 <= b.size / max(p.size, 0.1) <= 1.25
            lab_p, lab_b = is_label(p.text), is_label(b.text)
            if (same_col and sized and -2 <= gap <= 0.5 * lh and lab_p == lab_b and p.bold == b.bold
                    and not _BULLET.match(b.text)):
                joined = p.text.rstrip()
                p.text = (joined[:-1] + b.text if joined.endswith("-") and b.text[:1].islower() else joined + " " + b.text)
                n1, n2 = len(p.text) - len(b.text), len(b.text)
                p.size = (p.size * n1 + b.size * n2) / max(1, n1 + n2)
                p.bold = p.bold and b.bold
                p.x0, p.x1, p.y1 = min(p.x0, b.x0), max(p.x1, b.x1), max(p.y1, b.y1)
                continue
        out.append(b)
    return out


def extract_blocks(doc: "pymupdf.Document") -> list[tuple[list[Block], list[tuple]]]:
    """Por página: (bloques de texto, rectángulos de imagen)."""
    pages = []
    for page in doc:
        h, pw = page.rect.height, page.rect.width
        blocks: list[Block] = []
        images: list[tuple] = []
        for b in page.get_text("dict")["blocks"]:
            if b["type"] == 1:
                images.append(tuple(b["bbox"]))
                continue
            if b["type"] != 0:
                continue
            lines, sizes, chars, bold = [], 0.0, 0, 0
            for ln in b["lines"]:
                dx, dy = ln.get("dir", (1.0, 0.0))
                if abs(dy) > 0.3 or dx < 0.7:        # texto girado (márgenes, lomos): el OCR lo convierte en basura
                    continue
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
            blocks.append(Block(text, x0, y0, x1, y1, sizes / chars, bold > 0.6 * chars, h, page_w=pw))
        blocks = merge_lines(xy_order(blocks, pw, h))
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

    # Cabeceras corrientes (el nombre de la entrada arriba de cada página): no se repiten palabra por palabra, pero sí su
    # estilo y su posición. Si aparecen en la mitad de las páginas (mínimo 3), son ruido y además engañan como «sección».
    top = lambda b: b.y1 < 0.09 * b.page_h and len(b.text.split()) <= 8
    sig = lambda b: (round(b.size / 2), b.text.isupper(), 0 if (b.x0 + b.x1) / 2 < b.page_w / 2 else 1)
    run_sigs = set()
    if n >= 3:
        cnt = Counter()
        for blocks, _ in raw:
            cnt.update({sig(b) for b in blocks if top(b)})
        run_sigs = {k for k, v in cnt.items() if v >= max(3, n // 2)}

    pages, total, bold_heads, labels = [], 0, 0, 0
    for blocks, images in raw:
        kept = [b for b in blocks if not noise(b, images) and not (top(b) and sig(b) in run_sigs)]
        for b in kept:
            w = len(b.text.split())
            plain = bool(body and w <= 14 and not b.text.rstrip().endswith((".", ":", ";", ",")) and _wordlike(b.text))
            b.heading = plain and b.size >= body * 1.12          # señal fuerte: más grande que el cuerpo
            b.label = not b.heading and is_label(b.text)         # «HÁBITAT Y CULTIVO»: subencabezado aunque sea del tamaño del cuerpo
            b.bold_head = plain and not b.heading and not b.label and b.bold and w <= 10 and b.size >= body * 0.98
            total += 1
            bold_heads += b.bold_head
            labels += b.label
        pages.append(kept)
    # La negrita también se usa para énfasis: si «parece» encabezado en demasiados bloques, se ignora.
    if total and bold_heads / total <= 0.25:
        for p in pages:
            for b in p:
                b.heading = b.heading or b.bold_head
    if total and labels / total <= 0.25:                     # si casi todo está en mayúsculas, no son subencabezados
        for p in pages:
            for b in p:
                b.heading = b.heading or b.label
    else:
        for p in pages:
            for b in p:
                b.label = False
    # Nivel: 1 = título claramente grande (entrada, capítulo); 2 = subencabezado. Sin títulos grandes, todos son de nivel 1.
    big = body * 1.5
    any_big = any(b.heading and not b.label and b.size >= (body * 2.2 if is_label(b.text) else big) for p in pages for b in p)
    for p in pages:
        for b in p:
            # Una etiqueta en mayúsculas («PARTES UTILIZADAS») solo es título si es mucho más grande que el cuerpo
            thr = body * 2.2 if is_label(b.text) else big
            b.level = 1 if (b.heading and not b.label and (b.size >= thr or not any_big)) else 2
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
        self.entry = ""
        self.only_head = False
        self.done: list[tuple[str, str, str]] = []      # (sección, texto, entrada)

    def add(self, text: str, section: str, entry: str, heading: bool = False) -> None:
        if not self.buf:
            self.section, self.entry, self.only_head = section, entry, True
        self.buf.append(text)
        self.size += len(text) + 2
        if not heading:
            self.only_head = False

    def flush(self) -> None:
        if self.buf:
            self.done.append((self.section, "\n\n".join(self.buf), self.entry))
        self.buf, self.size, self.only_head = [], 0, False


def chunk_pages(pages: list[list[Block]], toc: list[tuple[int, str]], cfg: Config) -> list[dict]:
    """Un fragmento nunca cruza de página (cita exacta) ni de encabezado. La sección es «entrada › subencabezado»
    (por ejemplo «MENTA, MENTA PIPERITA › HÁBITAT Y CULTIVO»); persiste entre páginas hasta que aparece otro título del
    mismo nivel y, sin encabezados detectables, se usa el índice (TOC). Los fragmentos muy cortos se unen al vecino."""
    target, hard = cfg.chunk_chars, cfg.chunk_max_chars
    min_chars = max(120, cfg.chunk_min_chars)

    def toc_section(page_no: int) -> str:
        cur = ""
        for p, t in toc:
            if p <= page_no:
                cur = t
            else:
                break
        return cur

    chunks: list[dict] = []
    entry, sub = "", ""
    carry: tuple[str, str, str] | None = None      # encabezado huérfano al final de la página anterior (texto, sección, entrada)

    def section(page_no: int) -> str:
        if not entry and not sub:
            return toc_section(page_no)
        return f"{entry} › {sub}"[:140] if entry and sub else (entry or sub)[:140]

    for page_no, blocks in enumerate(pages, start=1):
        acc = _Acc()
        if carry:
            acc.add(carry[0], carry[1], carry[2], heading=True)
            carry = None
        prev_big = False
        for b in blocks:
            if b.heading:
                if b.level == 1:
                    if prev_big and acc.only_head and acc.buf:         # «Mentha x piperita (Labiadas)» + «MENTA, MENTA PIPERITA»
                        entry = f"{entry} — {b.text}"[:140]
                        acc.buf.append(b.text)
                        acc.size += len(b.text) + 2
                        acc.section, acc.entry = entry, entry
                        continue
                    if not acc.only_head:
                        acc.flush()
                    entry, sub, prev_big = b.text, "", True
                else:
                    if not acc.only_head:
                        acc.flush()
                    sub, prev_big = b.text, False
                held = acc.only_head and bool(acc.buf)        # encabezados seguidos: forman un solo bloque
                acc.add(b.text, section(page_no), entry, heading=True)
                if held:
                    acc.section, acc.entry = section(page_no), entry
                continue
            prev_big = False
            for piece in _split_long(b.text, hard):
                if acc.buf and acc.size + len(piece) > target:
                    last, was_head, sec, ent = acc.buf[-1], acc.only_head, acc.section, acc.entry
                    acc.flush()
                    if not was_head and len(last) < target // 4:   # solape: último párrafo corto
                        acc.add(last, sec, ent)
                acc.add(piece, section(page_no), entry)
        if acc.only_head and acc.buf:
            carry = ("\n\n".join(acc.buf), acc.section, acc.entry)
            acc.buf = []
        else:
            acc.flush()
        done = list(acc.done)
        # fragmentos pequeños: se unen al siguiente de la misma entrada (o, si es el último, al anterior)
        merged: list[tuple[str, str, str]] = []
        for i in range(len(done)):
            sec, txt, ent = done[i]
            if len(txt) < min_chars and i + 1 < len(done) and done[i + 1][2] == ent and len(txt) + len(done[i + 1][1]) <= hard:
                done[i + 1] = (sec, txt + "\n\n" + done[i + 1][1], ent)
            elif len(txt) < min_chars and merged and merged[-1][2] == ent and len(merged[-1][1]) + len(txt) <= hard:
                psec, ptxt, pent = merged[-1]
                merged[-1] = (psec, ptxt + "\n\n" + txt, pent)
            else:
                merged.append((sec, txt, ent))
        for sec, text, _ in merged:
            if len(text.strip()) >= 20:
                chunks.append({"page": page_no, "section": sec, "text": text})
    if carry and len(carry[0]) >= 20:
        chunks.append({"page": len(pages), "section": carry[1], "text": carry[0]})
    for i, ch in enumerate(chunks):
        ch["idx"] = i
    return chunks
