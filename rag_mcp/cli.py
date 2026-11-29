from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import shutil
import sys

from . import __version__
from .config import load_config
from .db import Store
from .embed import Embedder
from .ingest import Ingestor, unique_dest


def _serve() -> None:
    cfg = load_config()
    store = Store(cfg.db_path)
    embedder = Embedder(cfg)
    ingestor = Ingestor(cfg, store, embedder)

    try:
        loopback = ipaddress.ip_address(cfg.host).is_loopback
    except ValueError:
        loopback = cfg.host == "localhost"
    if not loopback:
        logging.warning("¡RAG_HOST=%s no es loopback! El servidor MCP no tiene autenticación.", cfg.host)

    logging.info("rag-mcp %s | inbox=%s | embeddings=%s", __version__, cfg.inbox,
                 cfg.embed_model if embedder.enabled else "OFF (solo BM25)")
    ingestor.start()

    import uvicorn
    from .server import build_app, build_server
    mcp = build_server(cfg, store, embedder, ingestor)
    app = build_app(cfg, mcp)
    logging.info("MCP escuchando en http://%s:%d/mcp", cfg.host, cfg.port)
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")


def _status() -> None:
    cfg = load_config()
    store = Store(cfg.db_path)
    print(json.dumps({
        **store.stats(),
        "home": str(cfg.home), "inbox": str(cfg.inbox),
        "inbox_pdfs": len(list(cfg.inbox.glob("*.pdf"))),
        "failed_pdfs": len(list(cfg.failed.glob("*.pdf"))),
        "embed_model": cfg.embed_model if cfg.embeddings_enabled else None,
    }, indent=2, ensure_ascii=False))


def _reindex(yes: bool) -> None:
    """Vacía la base de datos y devuelve processed/*.pdf a inbox/ (p. ej. tras cambiar de modelo)."""
    cfg = load_config()
    files = sorted(cfg.processed.glob("*.pdf"))
    print(f"Se vaciará el índice y se moverán {len(files)} PDF(s) de processed/ a inbox/.")
    if not yes:
        print("Añade --yes para confirmar (detén antes el servicio: systemctl --user stop rag-mcp).")
        sys.exit(1)
    Store(cfg.db_path).clear_all()
    for f in files:
        shutil.move(str(f), unique_dest(cfg.inbox, f.name))
    print("Hecho. Arranca el servicio para reindexar.")


def _eval(path: str, k: int, show_all: bool) -> None:
    """Mide recall@1, recall@k y MRR sobre un fichero JSONL de casos.

    Cada línea: {"query": "...", "filename": "sub", "pages": [12, 13], "contains": "texto"}
    (al menos una expectativa; un resultado acierta si cumple todas las que se indiquen)."""
    from . import retrieval
    from .rerank import Reranker

    cfg = load_config()
    store, embedder, reranker = Store(cfg.db_path), Embedder(cfg), Reranker(cfg)
    cases = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip() and not l.lstrip().startswith("#")]
    hit_at: list[int | None] = []
    for case in cases:
        res = retrieval.search(cfg, store, embedder, reranker, case["query"], top_k=k,
                               language=case.get("language"), filename=case.get("filename_filter"))["results"]

        def ok(r: dict) -> bool:
            if "filename" in case and case["filename"].lower() not in r["filename"].lower():
                return False
            if "pages" in case and r["page"] not in case["pages"]:
                return False
            if "contains" in case and case["contains"].lower() not in r["text"].lower():
                return False
            return True

        if not any(x in case for x in ("filename", "pages", "contains")):
            raise SystemExit(f"caso sin expectativas: {case}")
        pos = next((i for i, r in enumerate(res, start=1) if ok(r)), None)
        hit_at.append(pos)
        if show_all or pos is None or pos > 1:
            tag = f"@{pos}" if pos else "FALLO"
            print(f"[{tag:>6}] {case['query']}")
            if pos is None or pos > 3:
                for r in res[:3]:
                    print(f"           · {r['filename']} p.{r['page']} ({r['match']}) {r['text'][:70]!r}")
    n = len(cases)
    r1 = sum(1 for p in hit_at if p == 1) / n
    rk = sum(1 for p in hit_at if p) / n
    mrr = sum(1 / p for p in hit_at if p) / n
    print(f"\ncasos={n}  recall@1={r1:.2f}  recall@{k}={rk:.2f}  MRR={mrr:.3f}")


def main() -> None:
    p = argparse.ArgumentParser(prog="rag-mcp", description="Servidor MCP RAG local multiidioma")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="arranca watcher + servidor MCP (por defecto)")
    sub.add_parser("status", help="muestra estadísticas del índice")
    r = sub.add_parser("reindex", help="reindexa todo desde processed/")
    r.add_argument("--yes", action="store_true")
    e = sub.add_parser("eval", help="mide recall@k con un fichero JSONL de preguntas esperadas")
    e.add_argument("file")
    e.add_argument("-k", type=int, default=5)
    e.add_argument("--all", action="store_true", help="muestra también los aciertos en primera posición")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.cmd == "status":
        _status()
    elif args.cmd == "eval":
        _eval(args.file, args.k, args.all)
    elif args.cmd == "reindex":
        _reindex(args.yes)
    else:
        _serve()


if __name__ == "__main__":
    main()
