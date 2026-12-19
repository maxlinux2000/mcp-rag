# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Estado compartido del proceso (lo escribe el supervisor de `stack`, lo leen embeddings, reranker y web).

Los llama-server hijos eligen puerto libre al arrancar, así que su URL real no puede ir en config.env: se guarda aquí."""
from __future__ import annotations

import threading

lock = threading.Lock()
embed_url: str = ""          # URL del llama-server de embeddings que lanzó el supervisor ("" = ninguno en marcha)
rerank_url: str = ""
reserved_ports: set[int] = set()     # puertos ya usados por MCP/web/hijos (para que nadie los pise)
jobs: dict = {}           # descargas de modelos en curso o terminadas: {"embed": models.Job, ...} (las lanza el supervisor o la web)
supervisor = None            # stack.Supervisor, si el proceso se arrancó con `stack`
on_setup_change = None       # callable() que reescribe mcp.json (añade/quita setup_url); lo pone cli._serve
