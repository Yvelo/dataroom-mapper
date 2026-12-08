"""Storage of one run (one data room mapping) in a SQLite file plus page images."""
from __future__ import annotations

import hashlib
import json
import os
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


def fs(p: Path) -> Path:
    """On Windows, use the long-path form so deep data-room trees don't hit the 260-character limit."""
    if os.name != "nt":
        return p
    s = str(p.absolute())
    return p if s.startswith("\\\\?\\") else Path("\\\\?\\" + s)


def safe_segment(name: str) -> str:
    """A file or folder name that Windows accepts."""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    return s or "_"


def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9 _.-]+", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:80] or "run"


class RunStore:
    def __init__(self, run_dir: Path):
        self.dir = run_dir
        self.dir.mkdir(parents=True, exist_ok=True)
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

    # ---- pages and transcripts ----
    # Each document gets a folder named after the file, inside a copy of the data room's folder
    # structure:  <run>/<top folder>/<sub folders>/<file name>/view-001.jpg
    # and its transcript next to it:  <run>/<top folder>/<sub folders>/<file name>.md
    def doc_dir(self, doc_id: str) -> Path:
        root = self.meta().get("root_path", "")
        node = self.node(doc_id)
        path = node["path"] if node else doc_id
        root_name = root.rstrip("/").split("/")[-1] if root else ""
        if root and path.startswith(root.rstrip("/") + "/"):
            rel = [root_name] + path[len(root.rstrip("/")) + 1:].split("/")
        else:
            rel = [p for p in path.split("/") if p]
        return self.dir.joinpath(*[safe_segment(p) for p in rel if p])

    def legacy_doc_dir(self, doc_id: str) -> Path:
        return self.dir / "pages" / hashlib.sha1(doc_id.encode()).hexdigest()[:16]

    def transcript_path(self, doc_id: str) -> Path:
        d = self.doc_dir(doc_id)
        return d.parent / (d.name + ".md")

    def add_page(self, doc_id: str, index: int, data: bytes, mime: str = "image/jpeg", tile: dict | None = None):
        d = fs(self.doc_dir(doc_id))
        d.mkdir(parents=True, exist_ok=True)
        ext = "png" if "png" in mime else "jpg"
        if tile:  # spreadsheet view: sheet, row band, column band (all from 1 in file names)
            name = f"view-s{int(tile['sheet']):02d}-r{int(tile['row']) + 1:03d}-c{int(tile['col']) + 1:03d}.{ext}"
            (d / name).write_bytes(data)
            return
        (d / f"view-{index + 1:03d}.{ext}").write_bytes(data)

    def page_files(self, doc_id: str) -> list[Path]:
        for d in (fs(self.doc_dir(doc_id)), self.legacy_doc_dir(doc_id)):
            if d.is_dir():
                files = sorted(p for p in d.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
                if files:
                    return files
        return []

    def migrate_legacy(self, doc_id: str):
        """Move page views captured by v0.1 (pages/<hash>/) into the mirrored folder structure."""
        old = self.legacy_doc_dir(doc_id)
        if not old.is_dir():
            return
        new = fs(self.doc_dir(doc_id))
        new.mkdir(parents=True, exist_ok=True)
        for i, f in enumerate(sorted(old.iterdir()), 1):
            shutil.move(str(f), str(new / f"view-{i:03d}{f.suffix}"))
        shutil.rmtree(old, ignore_errors=True)

    def output_images(self, doc_id: str) -> list[Path]:
        """Long images rebuilt for this document (<name>.jpg, <name>-1.jpg, <name> - sheet 1.jpg…)."""
        d = self.doc_dir(doc_id)
        parent = fs(d.parent)
        if not parent.is_dir():
            return []
        return sorted(p for p in parent.iterdir()
                      if p.is_file() and p.suffix.lower() == ".jpg" and p.name.startswith(d.name)
                      and (p.name == d.name + ".jpg" or p.name[len(d.name)] in "- "))

    def forget_doc(self, doc_id: str):
        """Removes the document from this run's record, so the next scan reads it again."""
        with self.lock:
            self.db.execute("DELETE FROM docs WHERE doc_id=?", (doc_id,))
            self.db.commit()

    def write_transcript(self, doc_id: str, text: str):
        p = fs(self.transcript_path(doc_id))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def delete_pages(self, doc_id: str):
        shutil.rmtree(fs(self.doc_dir(doc_id)), ignore_errors=True)
        shutil.rmtree(self.legacy_doc_dir(doc_id), ignore_errors=True)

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
        """Documents a new scan of this run must not open again: finished documents whose .md is
        still in the local copy, and documents captured but not yet transcribed while their page
        views are still there to be processed."""
        with self.lock:
            rows = self.db.execute("SELECT doc_id, status FROM docs").fetchall()
        done = []
        for doc_id, status in rows:
            if status == "summarized":
                # Read again when its transcript (.md) was deleted from the local copy.
                if fs(self.transcript_path(doc_id)).exists():
                    done.append(doc_id)
            elif status in ("skipped", "excluded"):
                done.append(doc_id)
            elif status in ("captured", "summary_error") and self.page_files(doc_id):
                done.append(doc_id)
        return done

    def purge_doc_files(self, doc_id: str):
        """Removes everything stored locally for a document: views, transcript, long images."""
        self.delete_pages(doc_id)
        for p in [self.transcript_path(doc_id), *self.output_images(doc_id)]:
            fs(p).unlink(missing_ok=True)

    def counts(self) -> dict:
        with self.lock:
            c = {"folders": 0, "files": 0}
            for r in self.db.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind"):
                c["folders" if r[0] == "folder" else "files"] = r[1]
            for r in self.db.execute("SELECT status, COUNT(*) FROM docs GROUP BY status"):
                c[r[0]] = r[1]
            return c


DONE_STATUSES = ("summarized", "captured", "skipped", "excluded", "summary_error")


def _origin(url: str) -> str:
    from urllib.parse import urlparse
    u = urlparse(url or "")
    return f"{u.scheme}://{u.netloc}".lower()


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

    def find_local(self, store: RunStore, doc_id: str, modified: str) -> tuple[bool, str | None]:
        """Is this document already in the local copy (this run or an earlier one), unchanged since?

        When it is in an earlier run, its transcript, long images, page views and summary are
        copied into this run, so the run's local copy and report are complete without re-reading."""
        d = store.doc(doc_id)
        if d and doc_id in store.done_doc_ids():
            return True, None
        if d and d["status"] in ("captured", "summary_error"):
            # Captured earlier but its views are gone before the transcript was made: read again.
            store.forget_doc(doc_id)
        origin = _origin(store.meta().get("web_url", ""))
        best = None
        for run_id in self.list():
            if run_id == store.run_id:
                continue
            other = self.get(run_id)
            if _origin(other.meta().get("web_url", "")) != origin:
                continue
            od = other.doc(doc_id)
            if not od or od["status"] not in ("summarized", "skipped", "excluded"):
                continue
            if od["status"] in ("summarized", "excluded") and not fs(other.transcript_path(doc_id)).exists():
                continue  # its files were deleted: read it again
            on = other.node(doc_id) or {}
            if modified and on.get("modified") and on["modified"] != modified:
                continue  # changed in the data room since: read it again
            if best is None or (od["updated"] or 0) > (best[1]["updated"] or 0):
                best = (other, od)
        if best is None:
            return False, None
        other, od = best
        # Copy the files of the earlier run into this run's copy of the folder structure.
        src_dir, dst_dir = fs(other.doc_dir(doc_id)), fs(store.doc_dir(doc_id))
        dst_dir.parent.mkdir(parents=True, exist_ok=True)
        src_md = fs(other.transcript_path(doc_id))
        if src_md.exists():
            shutil.copy2(src_md, fs(store.transcript_path(doc_id)))
        for img in other.output_images(doc_id):
            shutil.copy2(img, dst_dir.parent / (store.doc_dir(doc_id).name + img.name[len(src_dir.name):]))
        note = ((od["note"] or "") + f" (from run {other.run_id})").strip()
        store.doc_done(doc_id, od["status"], od["pages"] or 0, note, od["viewer_title"] or "")
        if od["summary"]:
            store.set_summary(doc_id, json.loads(od["summary"]), status=od["status"])
        return True, other.run_id
