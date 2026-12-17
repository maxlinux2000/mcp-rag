# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Detección de idioma por palabras funcionales (es, ca, en, fr, pt, it, de). Sin dependencias y determinista:
sustituye a langdetect, que solo se publica como código fuente (sin rueda para Windows/macOS/ARM)."""
from __future__ import annotations

import re

_WORDS = {
    "es": "el la los las un una unos unas de del al y o que en es por con para como pero más muy su sus se lo le les "
          "este esta estos estas ese esa eso fue son ser está están hay también sobre entre cuando donde sin ya si no "
          "nos todo todos cada otro otra mismo hasta desde porque tiene tienen puede pueden había hacer",
    "ca": "serà pagarà primers dies mes segons establert el la els les un una uns unes de del dels al als i o que en és per amb per com però més molt seu seva seus "
          "aquest aquesta aquests aquestes això fou són ser està estan hi ha també sobre entre quan on sense ja si no "
          "ens tot tots cada altre mateix fins des perquè té tenen pot poden havia fer",
    "en": "the of and to in is that it for as with was on be by this are at from or an have not but they his her their "
          "which you all were been has had one more can will would there about when what who also into than then them "
          "these other where being could should while after before between those through during because under",
    "fr": "le la les un une des du de et en est que qui dans pour pas sur au aux avec ce cette ces il elle ils elles "
          "nous vous son sa ses leur leurs plus par mais ou où comme sont été être avoir fait aussi entre sans sous "
          "tout tous cette très peut ont dont ainsi alors donc",
    "pt": "o a os as um uma uns umas de do da dos das e ou que em é por com para como mas mais muito seu sua seus suas "
          "se lhe este esta estes estas esse essa isso foi são ser está estão há também sobre entre quando onde sem já "
          "não nos todo todos cada outro outra mesmo até desde porque tem têm pode podem havia fazer",
    "it": "il lo la i gli le un uno una di del dello della dei degli delle e o che in è per con come ma più molto suo "
          "sua suoi sue si questo questa questi queste quello quella fu sono essere sta stanno c'è anche sopra tra "
          "quando dove senza già non ci tutto tutti ogni altro altra stesso fino da perché ha hanno può possono",
    "de": "der die das den dem des ein eine einer eines und oder dass in ist zu mit für als aber mehr sehr sein seine "
          "sich dies diese dieser war sind werden wird auch über zwischen wenn wo ohne schon nicht wir alle jeder "
          "anderer selbst bis von weil hat haben kann können hatte machen",
}
_TOKEN = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)
_SETS = {k: frozenset(v.split()) for k, v in _WORDS.items()}
# las palabras que solo existen en un idioma pesan doble: es/ca/pt/it comparten casi todas las demás
_UNIQUE = {k: s - frozenset().union(*(o for j, o in _SETS.items() if j != k)) for k, s in _SETS.items()}


def detect(text: str, fallback: str = "und", min_hits: int = 3, min_share: float = 0.5) -> str:
    """Idioma más probable de `text` o `fallback` si no hay señal suficiente (texto corto o mezclado)."""
    words = [w.lower() for w in _TOKEN.findall(text[:2000])]
    if len(words) < 6:
        return fallback
    scores = {lang: sum(1 + (w in _UNIQUE[lang]) for w in words if w in s) for lang, s in _SETS.items()}
    best = max(scores, key=lambda k: scores[k])
    total = sum(scores.values())
    if scores[best] < min_hits or total == 0:
        return fallback
    # es/ca/pt/it comparten muchas palabras: la cuota se mide frente al segundo y no solo frente al total
    second = sorted(scores.values())[-2]
    if scores[best] / total >= min_share or scores[best] >= 1.35 * second:
        return best if scores[best] > second else fallback
    return fallback
