"""Storage of one run (one data room mapping) in a SQLite file plus page images."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY, parent_id TEXT, kind TEXT, name TEXT, path TEXT, url TEXT,
    size INTEGER, modified TEXT, ext TEXT, depth INTEGER, seq INTEGER
);
CREATE TABLE IF NOT EXISTS docs (
    doc_id TEXT PRIMARY KEY, status TEXT, pages INTEGER, note TEXT, viewer_title TEXT,
    summary TEXT, updated REAL
);
"""


def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9 _.-]+", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:80] or "run"


class RunStore:
    def __init__(self, run_dir: Path):
        self.dir = run_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "pages").mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.dir / "run.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    @property
    def run_id(self) -> str:
        return self.dir.name

    # ---- meta ----
    def set_meta(self, **kv):
        with self.lock:
            for k, v in kv.items():
                self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (k, json.dumps(v)))
            self.db.commit()

    def meta(self) -> dict:
        with self.lock:
            return {r["key"]: json.loads(r["value"]) for r in self.db.execute("SELECT * FROM meta")}

    # ---- nodes ----
    def upsert_nodes(self, nodes: list[dict]):
        with self.lock:
            seq = self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM nodes").fetchone()[0]
            for n in nodes:
                seq += 1
                self.db.execute(
                    "INSERT OR REPLACE INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (n["id"], n.get("parent_id"), n.get("kind", "file"), n.get("name", ""),
                     n.get("path", n["id"]), n.get("url"), n.get("size"), n.get("modified"),
                     n.get("ext"), n.get("depth", 0), seq),
                )
            self.db.commit()

    def nodes(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM nodes ORDER BY path")]

    def node(self, node_id: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
            return dict(r) if r else None

    # ---- pages ----
    def doc_dir(self, doc_id: str) -> Path:
        return self.dir / "pages" / hashlib.sha1(doc_id.encode()).hexdigest()[:16]

    def add_page(self, doc_id: str, index: int, data: bytes, mime: str = "image/jpeg"):
        d = self.doc_dir(doc_id)
        d.mkdir(parents=True, exist_ok=True)
        ext = "png" if "png" in mime else "jpg"
        (d / f"{index:03d}.{ext}").write_bytes(data)

    def page_files(self, doc_id: str) -> list[Path]:
        d = self.doc_dir(doc_id)
        return sorted(p for p in d.glob("*.*")) if d.exists() else []

    def delete_pages(self, doc_id: str):
        shutil.rmtree(self.doc_dir(doc_id), ignore_errors=True)

    # ---- documents ----
    def doc_done(self, doc_id: str, status: str, pages: int = 0, note: str = "", viewer_title: str = ""):
        with self.lock:
            old = self.doc(doc_id)
            summary = old["summary"] if old and status == "captured" and old["status"] == "summarized" else None
            self.db.execute(
                "INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?,?,?)",
                (doc_id, status, pages, note, viewer_title, summary, time.time()),
            )
            self.db.commit()

    def set_summary(self, doc_id: str, summary: dict, status: str = "summarized"):
        with self.lock:
            self.db.execute(
                "UPDATE docs SET summary=?, status=?, updated=? WHERE doc_id=?",
                (json.dumps(summary, ensure_ascii=False), status, time.time(), doc_id),
            )
            self.db.commit()

    def set_doc_note(self, doc_id: str, note: str):
        with self.lock:
            self.db.execute("UPDATE docs SET note=? WHERE doc_id=?", (note, doc_id))
            self.db.commit()

    def doc(self, doc_id: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
            return dict(r) if r else None

    def docs(self) -> dict[str, dict]:
        with self.lock:
            out = {}
            for r in self.db.execute("SELECT * FROM docs"):
                d = dict(r)
                d["summary"] = json.loads(d["summary"]) if d["summary"] else None
                out[d["doc_id"]] = d
            return out

    def docs_with_status(self, status: str) -> list[str]:
        with self.lock:
            return [r[0] for r in self.db.execute("SELECT doc_id FROM docs WHERE status=?", (status,))]

    def done_doc_ids(self) -> list[str]:
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT doc_id FROM docs WHERE status IN ('captured','summarized','skipped','summary_error')")]

    def counts(self) -> dict:
        with self.lock:
            c = {"folders": 0, "files": 0}
            for r in self.db.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind"):
                c["folders" if r[0] == "folder" else "files"] = r[1]
            for r in self.db.execute("SELECT status, COUNT(*) FROM docs GROUP BY status"):
                c[r[0]] = r[1]
            return c


class Registry:
    """All runs in the runs folder, opened on demand."""

    def __init__(self, runs_dir: Path):
        self.runs_dir = runs_dir
        self._open: dict[str, RunStore] = {}
        self.lock = threading.Lock()

    def get(self, run_id: str) -> RunStore:
        run_id = slugify(run_id)
        with self.lock:
            if run_id not in self._open:
                d = self.runs_dir / run_id
                if not (d / "run.db").exists():
                    raise KeyError(run_id)
                self._open[run_id] = RunStore(d)
            return self._open[run_id]

    def create(self, name: str) -> RunStore:
        run_id = slugify(name)
        with self.lock:
            if run_id not in self._open:
                self._open[run_id] = RunStore(self.runs_dir / run_id)
            return self._open[run_id]

    def list(self) -> list[str]:
        return sorted(p.name for p in self.runs_dir.iterdir() if (p / "run.db").exists())
