"""Tidying of the runs folder: page-by-page views, and spreadsheets to be read again."""
from __future__ import annotations

import shutil
from pathlib import Path

from .store import Registry, fs

SPREADSHEET_EXT = {"xlsx", "xlsm", "xls", "xlsb", "ods"}
VIEW_SUFFIXES = {".jpg", ".jpeg", ".png"}


def _is_views_dir(d: Path) -> bool:
    """A folder made only of captured views (view-001.jpg, view-s01-r001-c001.jpg…)."""
    files = [f for f in d.iterdir()]
    return bool(files) and all(f.is_file() and f.name.startswith("view-") and f.suffix.lower() in VIEW_SUFFIXES
                               for f in files)


_seen: set = set()


def _remove(path: Path, dry_run: bool, counts: dict, key: str):
    if str(path) in _seen:
        return
    _seen.add(str(path))
    counts[key] = counts.get(key, 0) + 1
    print(("would delete  " if dry_run else "deleted  ") + str(path))
    if dry_run:
        return
    if path.is_dir():
        shutil.rmtree(fs(path), ignore_errors=True)
    else:
        fs(path).unlink(missing_ok=True)


def cleanup(reg: Registry, run_ids: list[str], views: bool, rescan_excel: bool, dry_run: bool,
            rescan_ext: list[str] | None = None, rescan_name: list[str] | None = None):
    exts = {e.lower().lstrip(".") for e in (rescan_ext or [])}
    if rescan_excel:
        exts |= SPREADSHEET_EXT
    names = [n.lower() for n in (rescan_name or [])]
    if not (views or exts or names):
        print("Nothing to do: add --views, --rescan-excel, --rescan-ext and/or --rescan-name.")
        return
    counts: dict = {}
    for run_id in run_ids:
        store = reg.get(run_id)
        print(f"== {run_id}")
        if exts or names:
            for n in store.nodes():
                if n["kind"] != "file":
                    continue
                if not ((n["ext"] or "").lower() in exts or any(x in n["name"].lower() for x in names)):
                    continue
                d0 = store.doc(n["id"])
                if d0 and d0["status"] == "excluded":
                    continue  # excluded documents stay excluded (their note is kept)
                for p in [store.transcript_path(n["id"]), *store.output_images(n["id"])]:
                    if fs(p).exists():
                        _remove(p, dry_run, counts, "transcripts and images")
                for d in (store.doc_dir(n["id"]), store.legacy_doc_dir(n["id"])):
                    if fs(d).is_dir():
                        _remove(d, dry_run, counts, "view folders")
                if store.doc(n["id"]):
                    counts["documents to read again"] = counts.get("documents to read again", 0) + 1
                    if not dry_run:
                        store.forget_doc(n["id"])
        if views:
            # Views of documents still waiting for their transcript are kept: they are needed.
            pending = {doc_id for doc_id, d in store.docs().items() if d["status"] in ("captured", "summary_error")}
            keep = {str(store.doc_dir(x)) for x in pending} | {str(store.legacy_doc_dir(x)) for x in pending}
            if pending:
                print(f"keeping the views of {len(pending)} document(s) not transcribed yet")
            legacy = store.dir / "pages"
            if legacy.is_dir():
                for d in legacy.iterdir():
                    if str(d) not in keep:
                        _remove(d, dry_run, counts, "view folders")
            for d in sorted((p for p in store.dir.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
                if d.exists() and str(d) not in keep and d.name != "output" and _is_views_dir(d):
                    _remove(d, dry_run, counts, "view folders")
    print("\n" + ("Would remove: " if dry_run else "Removed: ")
          + (", ".join(f"{v} {k}" for k, v in counts.items()) or "nothing"))
