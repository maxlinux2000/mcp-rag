from __future__ import annotations

import argparse
import os
import json
import logging
import shutil
import sys

from . import __version__
from .config import load_config
from .db import Store
from .embed import Embedder
from .ingest import Ingestor, list_documents, unique_dest


def _start_web(cfg, store, embedder, ingestor) -> None:
    """Interfaz web en otro puerto y en un hilo del mismo proceso. Si el puerto está ocupado, se avisa y
    el servidor MCP sigue funcionando."""
    if not cfg.web_enabled:
        return
    import socket
    import threading

    import uvicorn

    from .rerank import Reranker
    from .web import build_web_app

    try:
        with socket.socket(socket.AF_INET6 if ":" in cfg.web_host else socket.AF_INET) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((cfg.web_host, cfg.web_port))
    except OSError as exc:
        logging.warning("Interfaz web NO iniciada: %s:%d no disponible (%s). Cambia RAG_WEB_PORT.",
                        cfg.web_host, cfg.web_port, exc)
        return
    app = build_web_app(cfg, store, embedder, Reranker(cfg), ingestor)
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.web_host, port=cfg.web_port, log_level="warning"))
    threading.Thread(target=server.run, name="web-ui", daemon=True).start()
    logging.info("Interfaz web en http://%s:%d/", cfg.web_host, cfg.web_port)


def _serve() -> None:
    cfg = load_config()
    store = Store(cfg.db_path)
    embedder = Embedder(cfg)
    ingestor = Ingestor(cfg, store, embedder)

    for var in ("RAG_PORT", "RAG_HOST"):
        if os.environ.get(var):
            logging.warning("%s ya no se usa: el puerto del MCP se define en %s y el host es siempre %s",
                            var, cfg.mcp_json, cfg.host)

    logging.info("rag-mcp %s | inbox=%s | embeddings=%s", __version__, cfg.inbox,
                 cfg.embed_model if embedder.enabled else "OFF (solo BM25)")
    ingestor.start()
    _start_web(cfg, store, embedder, ingestor)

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
        "mcp_url": f"http://{cfg.host}:{cfg.port}/mcp", "mcp_json": str(cfg.mcp_json),
        "inbox_docs": len(list_documents(cfg.inbox)),
        "failed_docs": len(list_documents(cfg.failed)),
        "embed_model": cfg.embed_model if cfg.embeddings_enabled else None,
    }, indent=2, ensure_ascii=False))


def _reindex(yes: bool) -> None:
    """Vacía la base de datos y devuelve processed/*.pdf a inbox/ (p. ej. tras cambiar de modelo)."""
    cfg = load_config()
    files = [f for f in sorted(cfg.processed.iterdir()) if f.suffix.lower() in (".pdf", ".txt", ".md")]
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
    confs: list[str] = []
    for case in cases:
        full = retrieval.search(cfg, store, embedder, reranker, case["query"], top_k=k,
                                language=case.get("language"), filename=case.get("filename_filter"))
        res = full["results"]
        confs.append(full["confidence"])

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
    # Calibración: ¿es de fiar la «confianza»? Lo deseable: alta -> casi siempre @1; baja -> casi siempre fallo.
    print("\nconfianza   casos   acierto@1   acierto@%d" % k)
    for level in ("alta", "media", "baja"):
        idx = [i for i, c in enumerate(confs) if c == level]
        if idx:
            a1 = sum(1 for i in idx if hit_at[i] == 1) / len(idx)
            ak = sum(1 for i in idx if hit_at[i]) / len(idx)
            print(f"{level:<10} {len(idx):>6}   {a1:>8.2f}   {ak:>9.2f}")


def _search(args) -> None:
    """Consulta el índice desde la consola (usa la misma lógica y servicios que el servidor MCP)."""
    from . import retrieval
    from .rerank import Reranker

    cfg = load_config()
    store, embedder, reranker = Store(cfg.db_path), Embedder(cfg), Reranker(cfg)
    res = retrieval.search(cfg, store, embedder, reranker, " ".join(args.query), top_k=args.k,
                           language=args.language, filename=args.filename, doc_id=args.doc_id,
                           around=args.around)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    tty = sys.stdout.isatty()
    b = lambda t: f"\033[1m{t}\033[0m" if tty else t
    d = lambda t: f"\033[2m{t}\033[0m" if tty else t
    print(b(f"Confianza: {res['confidence']}") + d(f"   ({res['count']} resultados)"))
    if res.get("aviso"):
        print(d("Aviso: " + res["aviso"]))
    limit = None if args.full else 500
    for r in res["results"]:
        meta = [r["match"]]
        if "semantic_similarity" in r:
            meta.append(f"sim={r['semantic_similarity']:.2f}")
        if "rerank_relevance" in r:
            meta.append(f"rerank={r['rerank_relevance']:.2f}")
        sec = f" [{r['section']}]" if r.get("section") else ""
        print("\n" + b(f"#{r['rank']}  {r['filename']}  p.{r['page']}{sec}") + d(f"  ({', '.join(meta)})  chunk={r['chunk_id']}"))
        for c in r.get("before", []):
            print(d(f"   ↑ p.{c['page']}: {c['text'][:200]!r}"))
        text = r["text"] if limit is None or len(r["text"]) <= limit else r["text"][:limit] + "…"
        print(text)
        for c in r.get("after", []):
            print(d(f"   ↓ p.{c['page']}: {c['text'][:200]!r}"))


def _docs(language: str | None) -> None:
    """Lista los documentos indexados."""
    store = Store(load_config().db_path)
    total, docs = store.list_docs(language, 1000, 0)
    print(f"{total} documentos")
    for x in docs:
        print(f"\n{x['filename']}  [{','.join(x['languages'])}]  {x['pages']} págs, {x['chunks']} fragmentos"
              f"{'  (OCR)' if x['ocr'] else ''}  id={x['doc_id']}")
        if x["topics"]:
            print("   temas: " + ", ".join(x["topics"][:8]))


def main() -> None:
    p = argparse.ArgumentParser(prog="rag-mcp", description="Servidor MCP RAG local multiidioma")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="arranca watcher + servidor MCP (por defecto)")
    sub.add_parser("status", help="muestra estadísticas del índice")
    r = sub.add_parser("reindex", help="reindexa todo desde processed/")
    r.add_argument("--yes", action="store_true")
    q = sub.add_parser("search", help="consulta el índice desde la consola")
    q.add_argument("query", nargs="+", help="texto de la búsqueda (con o sin comillas)")
    q.add_argument("-k", type=int, default=5, help="nº de resultados (def. 5)")
    q.add_argument("-l", "--language", help="solo fragmentos en este idioma (es, en, ca…)")
    q.add_argument("-f", "--filename", help="solo archivos cuyo nombre contenga este texto")
    q.add_argument("-d", "--doc-id", dest="doc_id", help="solo este documento (doc_id)")
    q.add_argument("-a", "--around", type=int, default=0, help="añade N fragmentos vecinos a cada resultado")
    q.add_argument("--full", action="store_true", help="texto completo de cada fragmento (sin recortar)")
    q.add_argument("--json", action="store_true", help="salida JSON completa (para jq/scripts)")
    dd = sub.add_parser("docs", help="lista los documentos indexados")
    dd.add_argument("-l", "--language")
    e = sub.add_parser("eval", help="mide recall@k con un fichero JSONL de preguntas esperadas")
    e.add_argument("file")
    e.add_argument("-k", type=int, default=5)
    e.add_argument("--all", action="store_true", help="muestra también los aciertos en primera posición")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.cmd in ("search", "docs"):
        logging.getLogger().setLevel(logging.ERROR)   # la salida ya incluye los avisos relevantes
    if args.cmd == "search":
        _search(args)
    elif args.cmd == "docs":
        _docs(args.language)
    elif args.cmd == "status":
        _status()
    elif args.cmd == "eval":
        _eval(args.file, args.k, args.all)
    elif args.cmd == "reindex":
        _reindex(args.yes)
    else:
        _serve()


if __name__ == "__main__":
    main()
