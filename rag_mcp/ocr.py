# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""OCR intercambiable: convierte un PDF sin capa de texto en otro con texto seleccionable.

Motores (`RAG_OCR_ENGINE`):
  tesseract  ocrmypdf + Tesseract. El mejor con idiomas con tildes/ñ/ç; es lo que se prefiere.
  rapidocr   RapidOCR (onnxruntime): se instala solo con pip, sin programas externos (útil en Windows/macOS).
             Sus modelos de serie son chino/inglés: las letras con tilde, ñ o ç salen sin diacrítico.
             Con `RAG_RAPIDOCR_REC` + `RAG_RAPIDOCR_KEYS` (modelo y diccionario latinos) se corrige.
  auto       (por defecto) tesseract si está completo; si no, rapidocr; si no, ninguno.
"""
from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
from pathlib import Path

import pymupdf

from .config import Config
from .platform_util import find_exe, tool_env

log = logging.getLogger("rag.ocr")


class OcrError(RuntimeError):
    pass


# ------------------------------------------------------------------ disponibilidad
def _ocrmypdf_cmd() -> list[str] | None:
    """ocrmypdf instalado en este mismo entorno (python -m ocrmypdf) o, si no, el del sistema."""
    if importlib.util.find_spec("ocrmypdf") is not None:
        return [sys.executable, "-m", "ocrmypdf"]
    exe = find_exe("ocrmypdf")
    return [exe] if exe else None


def tesseract_ready() -> bool:
    # ocrmypdf >= 17 no necesita Ghostscript con --output-type pdf; las versiones antiguas sí (y apt lo instala).
    # Si faltara, ocrmypdf falla y en modo auto se cae a RapidOCR.
    return bool(_ocrmypdf_cmd() and find_exe("tesseract"))


def rapidocr_ready() -> bool:
    return importlib.util.find_spec("rapidocr_onnxruntime") is not None


def engine_for(cfg: Config) -> str | None:
    """Motor que se usará con la configuración actual (None = no hay OCR posible)."""
    want = (getattr(cfg, "ocr_engine", "auto") or "auto").lower()
    if want == "tesseract":
        return "tesseract" if tesseract_ready() else None
    if want == "rapidocr":
        return "rapidocr" if rapidocr_ready() else None
    if tesseract_ready():
        return "tesseract"
    return "rapidocr" if rapidocr_ready() else None


# ------------------------------------------------------------------ Tesseract (ocrmypdf)
def _tesseract(src: Path, out: Path, cfg: Config) -> None:
    cmd = _ocrmypdf_cmd()
    env = tool_env()
    langs = cfg.ocr_langs
    tess = find_exe("tesseract")
    if tess:
        r = subprocess.run([tess, "--list-langs"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env)
        have = {l.strip() for l in (r.stdout + "\n" + r.stderr).splitlines()[1:] if l.strip()}
        wanted = [l for l in cfg.ocr_langs.split("+") if l in have]
        langs = "+".join(wanted) if wanted else "eng"
    log.info("OCR (tesseract) de %s (idiomas: %s)…", src.name, langs)
    try:
        subprocess.run(
            [*cmd, "--skip-text", "--rotate-pages", "--output-type", "pdf", "--jobs", "2",
             "-l", langs, str(src), str(out)],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=cfg.ocr_timeout, env=env,
        )
    except subprocess.CalledProcessError as exc:
        raise OcrError(f"ocrmypdf falló: {(exc.stderr or '')[-400:]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise OcrError("ocrmypdf superó el tiempo máximo") from exc


# ------------------------------------------------------------------ RapidOCR
_rapid = None


def _rapid_engine(cfg: Config):
    global _rapid
    if _rapid is None:
        from rapidocr_onnxruntime import RapidOCR
        kw = {}
        rec, keys = getattr(cfg, "rapidocr_rec", ""), getattr(cfg, "rapidocr_keys", "")
        if rec and keys:                          # modelo de reconocimiento latino (tildes, ñ, ç)
            kw = {"rec_model_path": rec, "rec_keys_path": keys}
        _rapid = RapidOCR(**kw)
    return _rapid


def _overlay_text(page: "pymupdf.Page", lines: list, scale: float) -> int:
    """Escribe, invisible (render_mode 3), cada línea reconocida sobre su caja. `scale` = pt por píxel."""
    n = 0
    for box, text, _score in lines:
        text = (text or "").strip()
        if not text:
            continue
        xs, ys = [p[0] * scale for p in box], [p[1] * scale for p in box]
        x0, x1 = min(xs), max(xs)
        h = max(ys) - min(ys)
        if x1 - x0 < 1 or h < 1:
            continue
        fs = max(4.0, min(h * 0.85, 200.0))
        tl = pymupdf.get_text_length(text, fontname="helv", fontsize=fs)
        if tl <= 0:
            continue
        base = pymupdf.Point(x0, max(ys) - h * 0.2)
        page.insert_text(base, text, fontname="helv", fontsize=fs, render_mode=3,
                         morph=(base, pymupdf.Matrix((x1 - x0) / tl, 0, 0, 1, 0, 0)))   # ancho exacto: la selección encaja
        n += 1
    return n


def _rapidocr(src: Path, out: Path, cfg: Config) -> None:
    import numpy as np
    eng = _rapid_engine(cfg)
    log.info("OCR (rapidocr) de %s…", src.name)
    doc = pymupdf.open(src, filetype="pdf")
    done = 0
    try:
        for page in doc:
            if len(page.get_text().strip()) >= 20:        # ya tiene texto: se deja (como --skip-text)
                continue
            if page.rotation:
                log.warning("%s p.%d: página girada, sin OCR en este motor", src.name, page.number + 1)
                continue
            dpi = 300 if max(page.rect.width, page.rect.height) < 900 else 200   # páginas enormes: menos píxeles
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)
            if pix.n == 1:
                img = np.repeat(img, 3, axis=2)
            res, _ = eng(img)
            done += _overlay_text(page, res or [], 72.0 / dpi)
        doc.save(out, garbage=3, deflate=True)
    except Exception as exc:
        raise OcrError(f"rapidocr falló: {exc}") from exc
    finally:
        doc.close()
    log.info("OCR (rapidocr): %d líneas reconocidas", done)


# ------------------------------------------------------------------ API
def ocr_pdf(src: Path, cfg: Config, tag: str) -> Path | None:
    """PDF con capa de texto en cfg.tmp/<tag>.ocr.pdf, o None si no hay ningún motor disponible."""
    eng = engine_for(cfg)
    if not eng:
        log.warning("PDF sin capa de texto, pero no hay OCR disponible (ni Tesseract+ocrmypdf+Ghostscript ni RapidOCR)")
        return None
    cfg.tmp.mkdir(parents=True, exist_ok=True)
    out = cfg.tmp / f"{tag}.ocr.pdf"
    try:
        if eng == "tesseract":
            try:
                _tesseract(src, out, cfg)
            except OcrError as exc:
                if (cfg.ocr_engine or "auto") != "auto" or not rapidocr_ready():
                    raise
                log.warning("%s; se prueba con RapidOCR", exc)
                out.unlink(missing_ok=True)
                _rapidocr(src, out, cfg)
        else:
            _rapidocr(src, out, cfg)
    except Exception:
        out.unlink(missing_ok=True)
        raise
    return out
