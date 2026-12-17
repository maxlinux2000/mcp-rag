# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Fotos (jpg/png) -> un único PDF.

Cada foto se endereza según su EXIF, se reduce si supera `max_px` de lado mayor (más resolución no
mejora una impresión normal y solo engorda el PDF) y pasa a ser una página del tamaño de la foto
a 300 ppp. Opcionalmente se recorta cada foto al documento (crop.py). El OCR (texto seleccionable en el propio
PDF) lo aplica web.py justo después de crearlo."""
from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

PHOTO_EXT = (".jpg", ".jpeg", ".png")
PDF_DPI = 300
MAX_PHOTOS = 200


class PhotoError(ValueError):
    pass


def check_image(path: Path) -> tuple[int, int]:
    """Valida que es un JPEG/PNG legible y devuelve (ancho, alto) sin cargarlo entero."""
    try:
        with Image.open(path) as im:
            if im.format not in ("JPEG", "PNG"):
                raise PhotoError(f"formato no admitido ({im.format}); solo JPG y PNG")
            im.verify()
        with Image.open(path) as im:                  # verify() invalida el objeto: se reabre para las medidas
            w, h = im.size
            if im.getexif().get(0x0112, 1) in (5, 6, 7, 8):
                w, h = h, w                           # girada por EXIF: así se verá
            return w, h
    except PhotoError:
        raise
    except Image.DecompressionBombError as exc:
        raise PhotoError("imagen demasiado grande") from exc
    except Exception as exc:
        raise PhotoError("no es una imagen JPG/PNG válida") from exc


def prepare(path: Path, max_px: int, quality: int, crop: bool = False) -> tuple[bytes, int, int, bool, bool]:
    """Imagen lista para el PDF: (jpeg_bytes, ancho, alto, reducida, recortada).
    Con `crop` se busca el documento en la foto y se endereza; si no se detecta con fiabilidad, va entera."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)              # respeta la orientación de la cámara
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, "white")   # PNG con transparencia: sobre blanco
            bg.paste(im, mask=im.getchannel("A"))
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB") if im.mode != "L" else im
        cropped = False
        if crop:
            from . import crop as croplib
            try:
                c = croplib.crop_document(im)
            except Exception:                         # el recorte es un extra: nunca debe impedir crear el PDF
                c = None
            if c is not None:
                im, cropped = c, True
        scaled = False
        longest = max(im.size)
        if max_px > 0 and longest > max_px:
            f = max_px / longest
            im = im.resize((max(1, round(im.width * f)), max(1, round(im.height * f))), Image.LANCZOS)
            scaled = True
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True, dpi=(PDF_DPI, PDF_DPI))
        return buf.getvalue(), im.width, im.height, scaled, cropped


def make_pdf(paths: list[Path], out: Path, max_px: int = 3508, quality: int = 85, crop: bool = False,
             progress=None) -> dict:
    """Crea `out` con una página por foto, en el orden dado."""
    if not paths:
        raise PhotoError("no hay fotos seleccionadas")
    if len(paths) > MAX_PHOTOS:
        raise PhotoError(f"máximo {MAX_PHOTOS} fotos por PDF")
    if crop:
        from . import crop as croplib
        if not croplib.available():
            raise PhotoError("el recorte automático necesita OpenCV (pip install opencv-python-headless)")
    doc = pymupdf.open()
    scaled_n = cropped_n = 0
    try:
        for i, p in enumerate(paths):
            if progress:
                progress(i, len(paths))
            try:
                data, w, h, scaled, cropped = prepare(p, max_px, quality, crop)
            except PhotoError:
                raise
            except Exception as exc:
                raise PhotoError(f"{p.name}: no se pudo leer ({exc})") from exc
            scaled_n += scaled
            cropped_n += cropped
            wpt, hpt = w * 72 / PDF_DPI, h * 72 / PDF_DPI
            page = doc.new_page(width=wpt, height=hpt)
            page.insert_image(page.rect, stream=data)
        doc.set_metadata({"producer": "rag-mcp", "title": out.stem})
        doc.save(out, garbage=3, deflate=True)
    finally:
        doc.close()
    return {"pages": len(paths), "scaled": scaled_n, "cropped": cropped_n, "size": out.stat().st_size}


def thumbnail(path: Path, size: int = 320) -> bytes:
    """Miniatura JPEG (orientada) para la interfaz."""
    with Image.open(path) as im:
        im.draft("RGB", (size * 2, size * 2))          # JPEG: decodifica ya reducido (mucho más rápido)
        im = ImageOps.exif_transpose(im)
        im.thumbnail((size, size))
        if im.mode != "RGB":
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, "white")
            bg.paste(im, mask=im.getchannel("A"))
            im = bg
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78)
        return buf.getvalue()
