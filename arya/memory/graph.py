# Adapted from Ultron by AbuZar-Ansarii (github.com/AbuZar-Ansarii/Ultron), MIT per its README.
"""
Memory graph: people, places, projects and things the user told ARYA about, and how they connect.

    remember("Anna", "person", properties={"facts": ["my lab partner"]})
    remember("KiCad board", "project")
    link("Anna", "works on", "KiCad board")
    recall("who helps with the board?")   ->  [{"entity": "kicad board", "score": 0.52, "connections": [
                                                 {"from": "anna", "relation": "works on", "to": "kicad board", …}]}, …]
    forget("Anna")

Storage: SQLite (graph.db next to arya.db, WAL mode), tables nodes / edges / embeddings.

How this differs from the Ultron version it is adapted from, and why:
  - Vectors are sentence embeddings from all-MiniLM-L6-v2 (arya/core/embedder.py, already loaded by ARYA), 384
    float32 values stored as a BLOB, plus the model name. Ultron built each node's vector against a vocabulary of
    the corpus's top-800 tokens *at insert time*; that vocabulary changes size and order as nodes are added, so
    old vectors stop lining up with new query vectors (wrong results, skipped rows). A fixed model gives a fixed
    space: a vector stored today still compares correctly in a year. If the model ever changes, rows with another
    model name are re-embedded on the next recall instead of being compared across spaces.
  - recall() follows edges `depth` hops in both directions (Ultron's stopped after one, whatever depth said).
  - link() creates missing nodes but never resets existing ones (Ultron re-upserted both ends, which wiped
    their type, label and properties).
  - Edges are unique per (from, relation, to): linking again updates the weight instead of adding a duplicate.

Private by design: what's in here goes into the *local* model's prompt only (llm._get_semantic_context), never to
the cloud, like learned memories.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

import numpy as np

from arya.core.logs import get_logger

log = get_logger("memory.graph", "Memory graph")

MODEL_NAME = "all-MiniLM-L6-v2"
DIM = 384
# Cosine similarity a node needs to be put into the prompt by itself (recall() takes min_score separately).
PROMPT_MIN_SCORE = float(os.getenv("ARYA_GRAPH_MIN_SCORE", "0.45"))
PROMPT_TOP = 3
PROMPT_MAX_CHARS = 600

DB_OVERRIDE: str | Path | None = None            # tests: a scratch file
_embed_override: Callable[[str], np.ndarray] | None = None   # tests: a fake embedder

_lock = threading.RLock()


def db_path() -> Path:
    if DB_OVERRIDE:
        return Path(DB_OVERRIDE)
    from arya.memory.database import DB_PATH
    return Path(DB_PATH).with_name("graph.db")


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript("""
            CREATE TABLE IF NOT EXISTS nodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity TEXT NOT NULL UNIQUE,                 -- normalised key: "anna", "kicad board"
                type TEXT NOT NULL DEFAULT 'thing',
                label TEXT NOT NULL,                         -- as the user said it: "Anna", "KiCad board"
                properties TEXT NOT NULL DEFAULT '{}',
                created REAL NOT NULL,
                updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
                target_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
                relation TEXT NOT NULL,
                weight REAL NOT NULL DEFAULT 1.0,
                created REAL NOT NULL,
                UNIQUE (source_id, relation, target_id));
            CREATE TABLE IF NOT EXISTS embeddings (
                node_id INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
                model TEXT NOT NULL,
                vector BLOB NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
            CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
        """)
    return conn


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """One connection for one operation: committed (or rolled back) and closed, under the module lock."""
    with _lock:
        conn = _connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()


# ── Text and vectors ─────────────────────────────────────────────────────────

def key(entity: str) -> str:
    """"  Anna's   Lab " -> "anna's lab": what makes two mentions the same node."""
    return re.sub(r"\s+", " ", (entity or "").strip().lower()).strip(" .,!?")


def _embed(text: str) -> np.ndarray:
    if _embed_override is not None:
        vec = _embed_override(text)
    else:
        from arya.core.embedder import embed_sync
        vec = embed_sync(text)
    vec = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm else vec


def _describe(label: str, type_: str, props: dict) -> str:
    """The text a node is embedded (and shown) as: "Anna (person): my lab partner; email: anna@…"."""
    parts = []
    for k, v in props.items():
        if isinstance(v, list):
            parts.extend(str(x) for x in v)
        elif k in ("fact", "note", "description"):
            parts.append(str(v))
        else:
            parts.append(f"{k}: {v}")
    text = f"{label} ({type_})"
    return text + (": " + "; ".join(parts) if parts else "")


def _merge(old: dict, new: dict) -> dict:
    """Properties are added to, not replaced: lists gain new items, other values are overwritten."""
    out = dict(old)
    for k, v in (new or {}).items():
        if isinstance(v, list) or isinstance(out.get(k), list):
            items = list(out.get(k) or []) if isinstance(out.get(k), list) else ([out[k]] if k in out else [])
            for item in (v if isinstance(v, list) else [v]):
                if item not in items:
                    items.append(item)
            out[k] = items
        else:
            out[k] = v
    return out


def _store_vector(conn: sqlite3.Connection, node_id: int, text: str) -> None:
    vec = _embed(text).astype(np.float32)
    conn.execute("INSERT OR REPLACE INTO embeddings (node_id, model, vector) VALUES (?, ?, ?)",
                 (node_id, MODEL_NAME if _embed_override is None else "test", vec.tobytes()))


# ── API ───────────────────────────────────────────────────────────────────────

def _node(conn: sqlite3.Connection, entity: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM nodes WHERE entity = ?", (key(entity),)).fetchone()


def get(entity: str) -> dict | None:
    """A node as a dict (entity, type, label, properties), or None."""
    with _db() as conn:
        row = _node(conn, entity)
        return _row_dict(row) if row else None


def _row_dict(row: sqlite3.Row) -> dict:
    return {"entity": row["entity"], "type": row["type"], "label": row["label"],
            "properties": json.loads(row["properties"] or "{}")}


def remember(entity: str, type: str | None = None, label: str | None = None,  # noqa: A002 (the spec's name)
             properties: dict | None = None) -> dict:
    """Create the node, or add to it. A given type/label replaces the old one; properties are merged (lists grow).
    Returns the node as stored."""
    k = key(entity)
    if not k:
        raise ValueError("A memory needs a name (who or what it is about).")
    now = time.time()
    with _db() as conn:
        row = _node(conn, k)
        if row is None:
            type_, label_, props = (type or "thing").strip().lower(), (label or entity).strip(), _merge({}, properties)
            cur = conn.execute("INSERT INTO nodes (entity, type, label, properties, created, updated) "
                               "VALUES (?, ?, ?, ?, ?, ?)", (k, type_, label_, json.dumps(props), now, now))
            node_id = cur.lastrowid
        else:
            node_id = row["id"]
            type_ = (type or row["type"]).strip().lower()
            label_ = (label or row["label"]).strip()
            props = _merge(json.loads(row["properties"] or "{}"), properties or {})
            conn.execute("UPDATE nodes SET type = ?, label = ?, properties = ?, updated = ? WHERE id = ?",
                         (type_, label_, json.dumps(props), now, node_id))
        _store_vector(conn, node_id, _describe(label_, type_, props))
        return {"entity": k, "type": type_, "label": label_, "properties": props}


def link(a: str, relation: str, b: str, weight: float = 1.0) -> str:
    """A -relation-> B. Creates A or B if they don't exist yet (as "thing"), never changes them otherwise."""
    rel = re.sub(r"\s+", " ", (relation or "related to").strip().lower().replace("_", " "))
    ids = []
    for name in (a, b):
        if get(name) is None:
            remember(name)
        with _db() as conn:
            ids.append(_node(conn, name)["id"])
    if ids[0] == ids[1]:
        raise ValueError("A memory can't be linked to itself.")
    with _db() as conn:
        conn.execute("INSERT INTO edges (source_id, target_id, relation, weight, created) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT (source_id, relation, target_id) DO UPDATE SET weight = excluded.weight",
                     (ids[0], ids[1], rel, float(weight), time.time()))
    return f"{a} {rel} {b}"


def forget(entity: str) -> bool:
    """Delete a node with its edges and vector. True if there was one."""
    with _db() as conn:
        cur = conn.execute("DELETE FROM nodes WHERE entity = ?", (key(entity),))
        return cur.rowcount > 0


def count() -> int:
    with _db() as conn:
        return conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]


def _vectors(conn: sqlite3.Connection) -> tuple[list[int], np.ndarray]:
    """All node ids and their vectors; rows from another model (or broken ones) are re-embedded first."""
    want = MODEL_NAME if _embed_override is None else "test"
    stale = conn.execute("SELECT n.id, n.label, n.type, n.properties FROM nodes n LEFT JOIN embeddings e "
                         "ON e.node_id = n.id WHERE e.node_id IS NULL OR e.model != ? OR length(e.vector) != ?",
                         (want, DIM * 4)).fetchall()
    for row in stale:
        _store_vector(conn, row["id"], _describe(row["label"], row["type"], json.loads(row["properties"] or "{}")))
    rows = conn.execute("SELECT node_id, vector FROM embeddings ORDER BY node_id").fetchall()
    if not rows:
        return [], np.zeros((0, DIM), dtype=np.float32)
    return [r["node_id"] for r in rows], np.stack([np.frombuffer(r["vector"], dtype=np.float32) for r in rows])


def _connections(conn: sqlite3.Connection, start: int, depth: int) -> list[dict]:
    """Edges reachable from `start` within `depth` hops, either direction; each edge once, nearest first."""
    seen_nodes, frontier, out, seen_edges = {start}, {start}, [], set()
    for hop in range(1, max(0, depth) + 1):
        if not frontier:
            break
        marks = ",".join("?" * len(frontier))
        rows = conn.execute(
            f"SELECT e.id, e.relation, e.weight, e.source_id, e.target_id, s.label AS src, t.label AS dst "
            f"FROM edges e JOIN nodes s ON s.id = e.source_id JOIN nodes t ON t.id = e.target_id "
            f"WHERE e.source_id IN ({marks}) OR e.target_id IN ({marks}) ORDER BY e.weight DESC",
            [*frontier, *frontier]).fetchall()
        nxt = set()
        for r in rows:
            if r["id"] in seen_edges:
                continue
            seen_edges.add(r["id"])
            out.append({"from": r["src"], "relation": r["relation"], "to": r["dst"], "weight": r["weight"],
                        "hops": hop})
            for n in (r["source_id"], r["target_id"]):
                if n not in seen_nodes:
                    seen_nodes.add(n)
                    nxt.add(n)
        frontier = nxt
    return out


def recall(query: str, top_k: int = 5, depth: int = 1, min_score: float = 0.0,
           query_vector: np.ndarray | None = None) -> list[dict]:
    """The `top_k` nodes most similar to `query` (cosine, best first, at least `min_score`), each with the edges
    within `depth` hops."""
    if not (query or "").strip() and query_vector is None:
        return []
    with _db() as conn:
        ids, matrix = _vectors(conn)
        if not ids:
            return []
        q = _embed(query) if query_vector is None else np.asarray(query_vector, dtype=np.float32).reshape(-1)
        if q.shape[0] != matrix.shape[1]:
            log.warning("query vector has %d values, stored ones %d — skipped", q.shape[0], matrix.shape[1])
            return []
        scores = matrix @ q
        order = np.argsort(-scores)[:max(1, top_k)]
        out = []
        for i in order:
            score = float(scores[i])
            if score < min_score:
                break
            row = conn.execute("SELECT * FROM nodes WHERE id = ?", (ids[i],)).fetchone()
            if row is None:
                continue
            out.append({**_row_dict(row), "score": round(score, 3),
                        "connections": _connections(conn, ids[i], depth)})
        return out


def describe(hit: dict, max_links: int = 4) -> str:
    """One line for the prompt or a spoken answer: "Anna (person): my lab partner. Anna works on KiCad board."""
    line = _describe(hit["label"], hit["type"], hit["properties"])
    links = [f"{c['from']} {c['relation']} {c['to']}" for c in hit.get("connections", [])[:max_links]]
    return line + (". " + "; ".join(links) if links else "")


def prompt_block(message: str, query_vector: np.ndarray | None = None) -> str:
    """The top 3 memories that clearly match this message, for the local model's system prompt ('' if none)."""
    try:
        hits = recall(message, top_k=PROMPT_TOP, depth=1, min_score=PROMPT_MIN_SCORE, query_vector=query_vector)
    except Exception as exc:
        log.warning("recall skipped: %s: %s", type(exc).__name__, exc)
        return ""
    lines, size = [], 0
    for hit in hits:
        text = describe(hit)
        if size + len(text) > PROMPT_MAX_CHARS:
            break
        lines.append(f"  - {text}")
        size += len(text)
    if not lines:
        return ""
    return ("\n\n### What the user told you about people, places and projects (use it when it helps; "
            "the user's words now override it):\n" + "\n".join(lines))


def snapshot(entity: str) -> dict | None:
    """A node with its edges, to put back exactly as it was (undo)."""
    with _db() as conn:
        row = _node(conn, entity)
        if row is None:
            return None
        edges = conn.execute(
            "SELECT s.entity AS a, e.relation, t.entity AS b, e.weight FROM edges e JOIN nodes s ON s.id = "
            "e.source_id JOIN nodes t ON t.id = e.target_id WHERE e.source_id = ? OR e.target_id = ?",
            (row["id"], row["id"])).fetchall()
        return {**_row_dict(row), "edges": [dict(e) for e in edges]}


def restore(snap: dict | None, entity: str) -> None:
    """Put a node back as `snapshot()` saw it (None = it didn't exist: remove it)."""
    forget(entity)
    if snap is None:
        return
    with _db() as conn:
        now = time.time()
        cur = conn.execute("INSERT INTO nodes (entity, type, label, properties, created, updated) "
                           "VALUES (?, ?, ?, ?, ?, ?)",
                           (snap["entity"], snap["type"], snap["label"], json.dumps(snap["properties"]), now, now))
        _store_vector(conn, cur.lastrowid, _describe(snap["label"], snap["type"], snap["properties"]))
    for e in snap["edges"]:
        if get(e["a"]) is not None and get(e["b"]) is not None:
            link(e["a"], e["relation"], e["b"], e["weight"])

