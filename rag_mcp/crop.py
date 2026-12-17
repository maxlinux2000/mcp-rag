# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Recorte automático de documentos fotografiados (OpenCV).

Busca el contorno del papel (el cuadrilátero más grande y verosímil), lo endereza (transformación de perspectiva)
y devuelve solo el documento. Si no encuentra uno fiable devuelve None y la foto se usa entera: nunca se
estropea una foto por intentar recortarla."""
from __future__ import annotations

import importlib.util
import math

from PIL import Image

DETECT_PX = 900          # la detección se hace en una copia reducida (más rápida y menos sensible al ruido)
MIN_AREA = 0.20          # el documento debe ocupar al menos el 20 % de la foto
MAX_AREA = 0.97          # por encima, la foto ya es el documento (un escaneo): no hay nada que recortar
MIN_ANGLE, MAX_ANGLE = 55.0, 125.0


def available() -> bool:
    return importlib.util.find_spec("cv2") is not None


def _order(pts):
    """Esquinas en orden: arriba-izq, arriba-der, abajo-der, abajo-izq."""
    import numpy as np
    pts = np.asarray(pts, dtype="float32").reshape(4, 2)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], dtype="float32")


def _angles_ok(q) -> bool:
    for i in range(4):
        a, b, c = q[i - 1], q[i], q[(i + 1) % 4]
        v1, v2 = a - b, c - b
        n = math.hypot(*v1) * math.hypot(*v2)
        if n == 0:
            return False
        ang = math.degrees(math.acos(max(-1.0, min(1.0, float(v1 @ v2) / n))))
        if not (MIN_ANGLE <= ang <= MAX_ANGLE):
            return False
    return True


def _candidates(small):
    """Contornos candidatos (varias estrategias, de más a menos fiable)."""
    import cv2
    import numpy as np
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    masks = []
    # 1) papel claro sobre fondo más oscuro (Otsu)
    _, m = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    masks.append(cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))))
    # 2) bordes
    e = cv2.Canny(blur, 40, 130)
    masks.append(cv2.morphologyEx(cv2.dilate(e, k, iterations=1), cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))))
    for m in masks:
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:3]:
            yield c


def find_document(img_bgr):
    """Esquinas (en coordenadas de la imagen original) del documento, o None."""
    import cv2
    import numpy as np
    h, w = img_bgr.shape[:2]
    f = min(1.0, DETECT_PX / max(h, w))
    small = cv2.resize(img_bgr, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA) if f < 1 else img_bgr
    total = small.shape[0] * small.shape[1]
    gray_small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    for c in _candidates(small):
        area = cv2.contourArea(c)
        if area < MIN_AREA * total:
            break                                    # ordenados de mayor a menor: ya no habrá otro mayor
        if area > MAX_AREA * total:
            continue
        hull = cv2.convexHull(c)
        peri = cv2.arcLength(hull, True)
        quad = None
        for eps in (0.02, 0.03, 0.05, 0.08):
            ap = cv2.approxPolyDP(hull, eps * peri, True)
            if len(ap) == 4:
                quad = ap.reshape(4, 2)
                break
        if quad is None:                             # sin cuadrilátero limpio: rectángulo mínimo si el contorno lo llena
            rect = cv2.minAreaRect(hull)
            if cv2.contourArea(hull) / max(1.0, rect[1][0] * rect[1][1]) < 0.85:
                continue
            quad = cv2.boxPoints(rect)
        q = _order(quad)
        if not _angles_ok(q):
            continue
        if cv2.contourArea(q) > MAX_AREA * total:
            continue
        # el papel debe distinguirse del fondo: si dentro y fuera se parecen (p. ej. el bloque de texto de un
        # escaneo) no es un documento sobre una mesa
        inside = np.zeros(gray_small.shape, np.uint8)
        cv2.fillConvexPoly(inside, q.astype("int32"), 255)
        out_px = gray_small[inside == 0]
        if out_px.size < 0.03 * total or abs(float(np.median(gray_small[inside > 0])) - float(np.median(out_px))) < 20:
            continue
        return q / f
    return None


def crop_document(im: Image.Image) -> Image.Image | None:
    """Documento recortado y enderezado (PIL RGB), o None si no se detecta con fiabilidad."""
    import cv2
    import numpy as np
    rgb = np.asarray(im.convert("RGB"))
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    q = find_document(bgr)
    if q is None:
        return None
    c = q.mean(axis=0)
    q = (c + (q - c) * 0.994).astype("float32")      # un pelo hacia dentro: sin la línea del borde de la mesa
    tl, tr, br, bl = q
    w = int(round(max(math.dist(tl, tr), math.dist(bl, br))))
    h = int(round(max(math.dist(tl, bl), math.dist(tr, br))))
    if w < 100 or h < 100 or not (0.2 <= w / h <= 5.0):
        return None
    M = cv2.getPerspectiveTransform(q.astype("float32"), np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype="float32"))
    out = cv2.warpPerspective(bgr, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
