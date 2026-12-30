#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Falla si a algún idioma le falta o le sobra una clave, o si los marcadores {x} no coinciden con el español.
Uso: python3 scripts/check_i18n.py   (lo ejecuta el CI)"""
import json
import re
import sys
from pathlib import Path

LOC = Path(__file__).resolve().parent.parent / "rag_mcp" / "locales"
LANGS = ("es", "en", "fr", "it", "de")
data = {l: json.loads((LOC / f"{l}.json").read_text(encoding="utf-8")) for l in LANGS}
ph = lambda s: sorted(re.findall(r"\{(\w+)\}", s))
errors = []
base = data["es"]
for l in LANGS[1:]:
    miss, extra = sorted(set(base) - set(data[l])), sorted(set(data[l]) - set(base))
    errors += [f"{l}: falta {k}" for k in miss] + [f"{l}: sobra {k}" for k in extra]
    for k in set(base) & set(data[l]):
        if not str(data[l][k]).strip():
            errors.append(f"{l}: {k} vacía")
        if ph(base[k]) != ph(data[l][k]):
            errors.append(f"{l}: marcadores de {k} distintos ({ph(data[l][k])} ≠ {ph(base[k])})")
for e in errors:
    print("ERROR", e)
print(f"{len(base)} claves × {len(LANGS)} idiomas:", "FALLA" if errors else "OK")
sys.exit(1 if errors else 0)
