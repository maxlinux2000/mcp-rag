# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
"""Almacén SQLite: documentos, fragmentos, FTS5 (BM25) y vectores (numpy)."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from .textproc import query_terms, stems_for_index, tokens

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS docs (
    doc_id      TEXT PRIMARY KEY,
    filename    TEXT NOT NULL,
    title       TEXT,
    language    TEXT,
    languages   TEXT,          -- JSON: lista de idiomas presentes
    pages       INTEGER,
    n_chunks    INTEGER,
    summary     TEXT,
    topics      TEXT,          -- JSON: lista de temas/palabras clave
    ocr         INTEGER DEFAULT 0,
    embed_model TEXT,
    size_bytes  INTEGER,
    added_at    TEXT,
    stored_name TEXT,          -- nombre del fichero dentro de processed/ (puede diferir de filename)
    kind        TEXT DEFAULT 'pdf'   -- pdf | txt | md
);
CREATE TABLE IF NOT EXISTS chunks (
    id       INTEGER PRIMARY KEY,
    doc_id   TEXT NOT NULL REFERENCES docs(doc_id) ON DELETE CASCADE,
    idx      INTEGER NOT NULL,
    page     INTEGER,
    section  TEXT,
    language TEXT,
    text     TEXT NOT NULL,
    stems    TEXT,              -- raíces (snowball) de text: es lo que indexa FTS5
    emb      BLOB,
    char_start INTEGER,         -- txt/md: posición del fragmento en el fichero original
    char_end   INTEGER
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id, idx);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    stems, content='chunks', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, stems) VALUES (new.id, new.stems);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, stems) VALUES ('delete', old.id, old.stems);
END;
"""


def like_escape(s: str) -> str:
    """Escapa %, _ y \\ para usar con LIKE ... ESCAPE '\\'."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# Palabras vacías cortas (es/en/ca): solo se usan para decidir qué términos son obligatorios en la
# consulta AND; en la consulta OR se conservan todas (BM25 ya les da poco peso por idf).
_SHORT_STOP = set("""
de la el en y que los las del un una por con para es se al lo como más o su sus no si ni sin sobre entre
the of and to in is a for on that with by from at as are an or be this it its was were not but
els les dels uns unes per amb és i o ni hi ho ja però també
cómo qué cuál cuáles cuándo dónde quién quiénes cuánto cuántos cuántas cuanta qué cual cuales cuando donde quien
hacer hace puedo puede pueden debo debe debería hay
what how which when where who whom why does do did can could should would will i my me you your
com què quin quina quins quines quan on qui per què puc pot cal
""".split())


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._cache_lock = threading.Lock()
        self._cache: dict | None = None
        c = self.conn()
        self._require_fts5(c)
        migrated = self._migrate_old(c)
        c.executescript(SCHEMA)
        self._ensure_columns(c)
        if migrated:
            c.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
            self._bump(c)
        c.commit()

    @staticmethod
    def _require_fts5(c: sqlite3.Connection) -> None:
        """Algunos Python (builds mínimos de macOS/Windows) traen SQLite sin FTS5: error claro y accionable."""
        try:
            c.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(x)")
            c.execute("DROP TABLE temp._fts5_probe")
        except sqlite3.OperationalError as exc:
            raise RuntimeError(
                "Este Python incluye SQLite sin FTS5 (" + str(exc) + "). Usa el instalador de python.org "
                "(Windows/macOS) o Homebrew (macOS) y vuelve a instalar.") from exc

    @staticmethod
    def _ensure_columns(c: sqlite3.Connection) -> None:
        """Añade columnas nuevas a bases creadas con versiones anteriores."""
        want = {
            "docs": [("stored_name", "TEXT"), ("kind", "TEXT DEFAULT 'pdf'"), ("ocr_name", "TEXT"), ("extra", "TEXT")],
            "chunks": [("char_start", "INTEGER"), ("char_end", "INTEGER"), ("t_start", "INTEGER")],
        }
        for table, cols in want.items():
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            for name, decl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def _migrate_old(self, c: sqlite3.Connection) -> bool:
        """Bases creadas con versiones anteriores: añade `stems`, lo calcula y reconstruye FTS5."""
        exists = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone()
        if not exists:
            return False
        if "stems" in {r["name"] for r in c.execute("PRAGMA table_info(chunks)")}:
            return False
        c.executescript("""
            DROP TRIGGER IF EXISTS chunks_ai; DROP TRIGGER IF EXISTS chunks_ad;
            DROP TABLE IF EXISTS chunks_fts;
            ALTER TABLE chunks ADD COLUMN stems TEXT;
        """)
        rows = c.execute("SELECT id, text, language FROM chunks").fetchall()
        c.executemany("UPDATE chunks SET stems=? WHERE id=?",
                      [(stems_for_index(r["text"], r["language"] or "es"), r["id"]) for r in rows])
        c.commit()
        return True

    # -- conexión (una por hilo) ------------------------------------------
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=60)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.c = c
        return c

    def _bump(self, c: sqlite3.Connection) -> None:
        c.execute(
            "INSERT INTO meta(k, v) VALUES('gen', '1') "
            "ON CONFLICT(k) DO UPDATE SET v = CAST(v AS INTEGER) + 1"
        )

    def _gen(self) -> int:
        r = self.conn().execute("SELECT v FROM meta WHERE k='gen'").fetchone()
        return int(r["v"]) if r else 0

    # -- meta y re-embedding ------------------------------------------------
    def meta_get(self, k: str) -> str | None:
        r = self.conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r["v"] if r else None

    def meta_set(self, k: str, v: str) -> None:
        c = self.conn()
        c.execute("INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
        c.commit()

    def rename_embed_model(self, old: str, new: str) -> int:
        c = self.conn()
        n = c.execute("UPDATE docs SET embed_model=? WHERE embed_model=?", (new, old)).rowcount
        self._bump(c)
        c.commit()
        return n

    def docs_to_reembed(self, ident: str) -> list[str]:
        rows = self.conn().execute("SELECT doc_id FROM docs WHERE COALESCE(embed_model,'') <> ?", (ident,)).fetchall()
        return [r["doc_id"] for r in rows]

    def chunk_texts(self, doc_id: str) -> list[tuple[int, str]]:
        return [(r["id"], r["text"]) for r in
                self.conn().execute("SELECT id, text FROM chunks WHERE doc_id=? ORDER BY idx", (doc_id,)).fetchall()]

    def set_embeddings(self, doc_id: str, ident: str, ids: list[int], vecs) -> None:
        c = self.conn()
        c.executemany("UPDATE chunks SET emb=? WHERE id=?",
                      [(np.asarray(v, dtype=np.float32).tobytes(), i) for i, v in zip(ids, vecs)])
        c.execute("UPDATE docs SET embed_model=? WHERE doc_id=?", (ident, doc_id))
        self._bump(c)
        c.commit()

    # -- escritura --------------------------------------------------------
    def has_doc(self, doc_id: str) -> bool:
        return self.conn().execute("SELECT 1 FROM docs WHERE doc_id=?", (doc_id,)).fetchone() is not None

    def add_document(self, doc: dict, chunks: list[dict]) -> None:
        c = self.conn()
        with c:
            c.execute(
                "INSERT INTO docs(doc_id, filename, title, language, languages, pages, n_chunks, summary,"
                " topics, ocr, embed_model, size_bytes, added_at, stored_name, kind, ocr_name, extra) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    doc["doc_id"], doc["filename"], doc["title"], doc["language"],
                    json.dumps(doc["languages"]), doc["pages"], len(chunks), doc["summary"],
                    json.dumps(doc["topics"], ensure_ascii=False), int(doc["ocr"]),
                    doc["embed_model"], doc["size_bytes"], time.strftime("%Y-%m-%dT%H:%M:%S"),
                    doc.get("stored_name"), doc.get("kind", "pdf"), doc.get("ocr_name"),
                    json.dumps(doc["extra"], ensure_ascii=False) if doc.get("extra") else None,
                ),
            )
            c.executemany(
                "INSERT INTO chunks(doc_id, idx, page, section, language, text, stems, emb, char_start, char_end, t_start)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (doc["doc_id"], ch["idx"], ch["page"], ch["section"], ch["language"], ch["text"],
                     ch.get("stems") or stems_for_index(ch["text"], ch["language"] or "es"),
                     ch["emb"].astype(np.float32).tobytes() if ch.get("emb") is not None else None,
                     ch.get("char_start"), ch.get("char_end"), ch.get("t_start"))
                    for ch in chunks
                ],
            )
            self._bump(c)

    def delete_document(self, doc_id: str) -> bool:
        """Borra el documento y todos sus fragmentos (también de FTS5, vía trigger)."""
        c = self.conn()
        with c:
            c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            n = c.execute("DELETE FROM docs WHERE doc_id=?", (doc_id,)).rowcount
            self._bump(c)
        return n > 0

    def get_doc(self, doc_id: str) -> sqlite3.Row | None:
        return self.conn().execute("SELECT * FROM docs WHERE doc_id=?", (doc_id,)).fetchone()

    def docs_without_stored_name(self) -> list[sqlite3.Row]:
        return self.conn().execute("SELECT doc_id, filename FROM docs WHERE stored_name IS NULL").fetchall()

    def set_stored_name(self, doc_id: str, name: str, kind: str) -> None:
        c = self.conn()
        with c:
            c.execute("UPDATE docs SET stored_name=?, kind=? WHERE doc_id=?", (name, kind, doc_id))

    def chunk_row(self, chunk_id: int) -> sqlite3.Row | None:
        return self.conn().execute(
            "SELECT id, doc_id, idx, page, section, char_start, char_end FROM chunks WHERE id=?", (chunk_id,)
        ).fetchone()

    def clear_all(self) -> None:
        c = self.conn()
        with c:
            c.execute("DELETE FROM chunks")
            c.execute("DELETE FROM docs")
            c.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
            self._bump(c)

    # -- lectura ----------------------------------------------------------
    def stats(self) -> dict:
        c = self.conn()
        return {
            "documents": c.execute("SELECT COUNT(*) FROM docs").fetchone()[0],
            "chunks": c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
        }

    def list_docs(self, language: str | None, limit: int, offset: int) -> tuple[int, list[dict]]:
        c = self.conn()
        where, args = "", []
        if language:
            where = "WHERE EXISTS (SELECT 1 FROM json_each(docs.languages) WHERE value = ?)"
            args.append(language)
        total = c.execute(f"SELECT COUNT(*) FROM docs {where}", args).fetchone()[0]
        rows = c.execute(
            f"SELECT * FROM docs {where} ORDER BY added_at DESC, filename LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
        return total, [self._doc_dict(r) for r in rows]

    @staticmethod
    def _doc_dict(r: sqlite3.Row) -> dict:
        return {
            "doc_id": r["doc_id"],
            "filename": r["filename"],
            "title": r["title"],
            "language": r["language"],
            "languages": json.loads(r["languages"] or "[]"),
            "pages": r["pages"],
            "chunks": r["n_chunks"],
            "topics": json.loads(r["topics"] or "[]"),
            "summary": r["summary"],
            "ocr": bool(r["ocr"]),
            "added_at": r["added_at"],
            "stored_name": r["stored_name"],
            "ocr_name": r["ocr_name"],
            "kind": r["kind"] or "pdf",
            "size_bytes": r["size_bytes"],
        }

    def resolve_doc(self, ref: str) -> sqlite3.Row:
        """Acepta doc_id (o prefijo) o nombre de fichero (exacto o parcial)."""
        c = self.conn()
        ref = ref.strip()
        row = c.execute("SELECT * FROM docs WHERE doc_id=?", (ref,)).fetchone()
        if row:
            return row
        like = like_escape
        for sql, arg in (
            ("SELECT * FROM docs WHERE doc_id LIKE ? ESCAPE '\\'", like(ref) + "%"),
            ("SELECT * FROM docs WHERE lower(filename)=lower(?)", ref),
            ("SELECT * FROM docs WHERE lower(filename) LIKE lower(?) ESCAPE '\\'", "%" + like(ref) + "%"),
        ):
            rows = c.execute(sql, (arg,)).fetchall()
            if len(rows) == 1:
                return rows[0]
            if len(rows) > 1:
                names = ", ".join(f"{r['filename']} ({r['doc_id']})" for r in rows[:8])
                raise ValueError(f"Ambiguous reference '{ref}'. It matches: {names}")
        raise ValueError(f"No document matches '{ref}'")

    def doc_outline(self, doc_id: str) -> list[dict]:
        c = self.conn()
        rows = c.execute(
            "SELECT section, MIN(page) AS p1, MAX(page) AS p2, COUNT(*) AS n, MIN(idx) AS first "
            "FROM chunks WHERE doc_id=? AND COALESCE(section,'')<>'' GROUP BY section ORDER BY first",
            (doc_id,),
        ).fetchall()
        if rows:
            return [{"section": r["section"], "first_page": r["p1"], "last_page": r["p2"], "chunks": r["n"]}
                    for r in rows]
        rows = c.execute(
            "SELECT page, COUNT(*) AS n, MIN(idx) AS first FROM chunks WHERE doc_id=? GROUP BY page ORDER BY page",
            (doc_id,),
        ).fetchall()
        out = []
        for r in rows:
            first = c.execute("SELECT text FROM chunks WHERE doc_id=? AND idx=?", (doc_id, r["first"])).fetchone()
            out.append({"page": r["page"], "chunks": r["n"], "preview": (first["text"][:110] + "…") if first else ""})
        return out

    def chunks_by_page(self, doc_id: str, page: int) -> list[dict]:
        rows = self.conn().execute(
            "SELECT id, idx, page, section, language, text FROM chunks WHERE doc_id=? AND page=? ORDER BY idx",
            (doc_id, page),
        ).fetchall()
        return [dict(r) for r in rows]

    def chunks_around(self, chunk_id: int, around: int) -> tuple[sqlite3.Row | None, list[dict]]:
        c = self.conn()
        base = c.execute("SELECT doc_id, idx FROM chunks WHERE id=?", (chunk_id,)).fetchone()
        if not base:
            return None, []
        rows = c.execute(
            "SELECT id, idx, page, section, language, text FROM chunks "
            "WHERE doc_id=? AND idx BETWEEN ? AND ? ORDER BY idx",
            (base["doc_id"], base["idx"] - around, base["idx"] + around),
        ).fetchall()
        return base, [dict(r) for r in rows]

    # -- búsqueda ---------------------------------------------------------
    def _filter_doc_ids(self, filename: str | None, doc_id: str | None) -> list[str] | None:
        if not filename and not doc_id:
            return None
        c = self.conn()
        sql, args = "SELECT doc_id FROM docs WHERE 1=1", []
        if doc_id:
            sql += " AND doc_id LIKE ? ESCAPE '\\'"
            args.append(like_escape(doc_id) + "%")
        if filename:
            sql += " AND lower(filename) LIKE lower(?) ESCAPE '\\'"
            args.append("%" + like_escape(filename) + "%")
        return [r[0] for r in c.execute(sql, args).fetchall()]

    def _fts(self, match: str, limit: int, language: str | None, docs: list[str] | None) -> list[int]:
        sql = ("SELECT c.id FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
               "WHERE chunks_fts MATCH ?")
        args: list = [match]
        if language:
            sql += " AND c.language = ?"
            args.append(language)
        if docs is not None:
            sql += " AND c.doc_id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(docs))
        sql += " ORDER BY bm25(chunks_fts) LIMIT ?"
        args.append(limit)
        try:
            return [r[0] for r in self.conn().execute(sql, args).fetchall()]
        except sqlite3.OperationalError:
            return []

    def _keyword_hits(self, query: str, limit: int, language: str | None,
                      docs: list[str] | None) -> tuple[list[int], list[int], list[int]]:
        """Devuelve (and_ids, near_ids, or_ids), cada lista ordenada por BM25.

        and_ids:  contienen TODOS los términos con contenido de la consulta.
        near_ids: contienen todos menos uno (solo con ≥3 términos): lo habitual en preguntas en
                  lenguaje natural, donde alguna palabra no aparece en el texto.
        or_ids:   contienen alguno (sin los anteriores).
        Cada palabra se busca por su raíz (es/ca/en): «inmovilizar» encuentra «inmovilice»."""
        toks = list(dict.fromkeys(t for t in tokens(query) if len(t) > 1))[:32]
        if not toks:
            return [], [], []
        group = lambda t: "(" + " OR ".join(query_terms(t)) + ")"
        content = [t for t in toks if t not in _SHORT_STOP]
        and_ids: list[int] = []
        if len(content) >= 2:
            and_ids = self._fts(" AND ".join(group(t) for t in content), limit, language, docs)
        and_set = set(and_ids)
        or_all = self._fts(" OR ".join(group(t) for t in (content or toks)), limit, language, docs)
        near_ids: list[int] = []
        if 3 <= len(content) <= 8:
            near: set[int] = set()
            for i in range(len(content)):
                rest = content[:i] + content[i + 1:]
                near.update(self._fts(" AND ".join(group(t) for t in rest), limit, language, docs))
            near_ids = [c for c in or_all if c in near and c not in and_set]
        used = and_set | set(near_ids)
        return and_ids, near_ids, [c for c in or_all if c not in used]

    def _vectors(self, model: str) -> dict | None:
        gen = self._gen()
        with self._cache_lock:
            if self._cache and self._cache["key"] == (model, gen):
                return self._cache
            rows = self.conn().execute(
                "SELECT c.id, c.doc_id, c.language, c.emb FROM chunks c JOIN docs d ON d.doc_id = c.doc_id "
                "WHERE c.emb IS NOT NULL AND d.embed_model = ?", (model,),
            ).fetchall()
            if not rows:
                self._cache = {"key": (model, gen), "mat": None}
                return self._cache
            dim = len(rows[0]["emb"]) // 4
            good = [r for r in rows if len(r["emb"]) == dim * 4]
            mat = np.vstack([np.frombuffer(r["emb"], dtype=np.float32) for r in good])
            self._cache = {
                "key": (model, gen), "mat": mat, "dim": dim,
                "ids": np.array([r["id"] for r in good]),
                "pos": {int(r["id"]): i for i, r in enumerate(good)},
                "docs": np.array([r["doc_id"] for r in good], dtype=object),
                "langs": np.array([r["language"] or "" for r in good], dtype=object),
            }
            return self._cache

    def neighbors(self, doc_id: str, idx: int, around: int) -> tuple[list[dict], list[dict]]:
        rows = self.conn().execute(
            "SELECT id, idx, page, section, text FROM chunks "
            "WHERE doc_id=? AND idx BETWEEN ? AND ? AND idx<>? ORDER BY idx",
            (doc_id, idx - around, idx + around, idx),
        ).fetchall()
        f = lambda r: {"chunk_id": r["id"], "page": r["page"], "text": r["text"]}
        return [f(r) for r in rows if r["idx"] < idx], [f(r) for r in rows if r["idx"] > idx]

    def search(self, query: str, qvec: np.ndarray | None, model: str, limit: int,
               language: str | None, filename: str | None, doc_id: str | None,
               or_weight: float = 0.4, pool: int = 60) -> list[dict]:
        """Candidatos fusionados (RRF ponderado). Cada uno lleva `match`:
        all_terms (todos los términos), most_terms (todos menos uno), some_terms (alguno) o semantic_only."""
        docs = self._filter_doc_ids(filename, doc_id)
        if docs is not None and not docs:
            return []
        and_ids, near_ids, or_ids = self._keyword_hits(query, pool, language, docs)

        vec_ids: list[int] = []
        vc = None
        if qvec is not None:
            vc = self._vectors(model)
            if vc and vc.get("mat") is not None and vc["dim"] == len(qvec):
                scores = vc["mat"] @ qvec
                mask = np.ones(len(scores), dtype=bool)
                if language:
                    mask &= vc["langs"] == language
                if docs is not None:
                    mask &= np.isin(vc["docs"], docs)
                idxs = np.flatnonzero(mask)
                if idxs.size:
                    k = min(pool, idxs.size)
                    sub = scores[idxs]
                    top = idxs[np.argpartition(-sub, k - 1)[:k]]
                    top = top[np.argsort(-scores[top])]
                    vec_ids = [int(vc["ids"][i]) for i in top]
            else:
                vc = None

        # RRF ponderado: SOLO ordena (su valor no mide relevancia). La rama OR pesa menos para que
        # coincidencias parciales no desplacen a lo que responde a la consulta completa.
        K = 60.0
        fused: dict[int, float] = {}
        for ids, w in ((and_ids, 1.0), (near_ids, 0.7), (or_ids, or_weight), (vec_ids, 1.0)):
            for r, cid in enumerate(ids, start=1):
                fused[cid] = fused.get(cid, 0.0) + w / (K + r)
        if not fused:
            return []
        best = sorted(fused, key=fused.get, reverse=True)[:limit]
        and_set, near_set, or_set = set(and_ids), set(near_ids), set(or_ids)
        vec_rank = {cid: i + 1 for i, cid in enumerate(vec_ids)}

        marks = ",".join("?" * len(best))
        rows = {
            r["id"]: r for r in self.conn().execute(
                f"SELECT c.id, c.doc_id, c.idx, c.page, c.section, c.language, c.text, c.char_start, c.char_end, c.t_start,"
                f" d.filename, d.title, d.kind, d.extra "
                f"FROM chunks c JOIN docs d ON d.doc_id = c.doc_id WHERE c.id IN ({marks})", best,
            ).fetchall()
        }
        out = []
        for cid in best:
            r = rows[cid]
            item = {
                "chunk_id": cid,
                "doc_id": r["doc_id"],
                "filename": r["filename"],
                "title": r["title"],
                "page": r["page"],
                "section": r["section"] or None,
                "language": r["language"],
                "match": ("all_terms" if cid in and_set else "most_terms" if cid in near_set
                          else "some_terms" if cid in or_set else "semantic_only"),
                "text": r["text"],
                "_doc_id": r["doc_id"], "_idx": r["idx"],   # internos (los quita retrieval)
                "_kind": r["kind"] or "pdf", "_start": r["char_start"], "_end": r["char_end"],
                "_t": r["t_start"], "_extra": r["extra"],
            }
            if vc is not None and cid in vc["pos"]:
                item["semantic_similarity"] = round(float(vc["mat"][vc["pos"][cid]] @ qvec), 4)
            if cid in vec_rank:
                item["semantic_rank"] = vec_rank[cid]
            out.append(item)
        return out
