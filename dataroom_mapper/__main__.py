"""Command line: python -m dataroom_mapper [serve|list|summarize|report|config]"""
from __future__ import annotations

import argparse
import sys

from .config import VERSION, Config


def main(argv=None):
    p = argparse.ArgumentParser(prog="dataroom_mapper", description=f"Dataroom Mapper {VERSION}")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="start the local app the Chrome extension talks to (default)")
    s.add_argument("--port", type=int)
    sub.add_parser("list", help="list runs")
    sm = sub.add_parser("summarize", help="transcribe and summarise documents captured but not yet summarised")
    sm.add_argument("run")
    st = sub.add_parser("stitch", help="rebuild the long full-document images of a run from its page views")
    st.add_argument("run")
    r = sub.add_parser("report", help="build the report of a run")
    r.add_argument("run")
    r.add_argument("--gsheet", action="store_true", help="also export the inventory to a Google Sheet")
    cl = sub.add_parser("cleanup", help="tidy the runs folder (all runs, or one with --run)")
    cl.add_argument("--views", action="store_true", help="delete the page-by-page views and their folders")
    cl.add_argument("--rescan-excel", action="store_true",
                    help="delete the .md and .jpg of spreadsheets and forget them, so the next scan reads them again")
    cl.add_argument("--rescan-ext", nargs="+", metavar="EXT",
                    help="same for these file types, e.g. --rescan-ext pdf docx")
    cl.add_argument("--rescan-name", nargs="+", metavar="TEXT",
                    help="same for documents whose file name contains this text (not case-sensitive)")
    cl.add_argument("--run", help="only this run")
    cl.add_argument("--dry-run", action="store_true", help="only show what would be deleted")
    sub.add_parser("config", help="show where the settings file is")
    a = p.parse_args(argv)
    cfg = Config.load()

    if a.cmd in (None, "serve"):
        from .server import serve
        serve(cfg, getattr(a, "port", None))
    elif a.cmd == "config":
        print(cfg.path)
        print(f"token: {cfg['token']}\nruns_dir: {cfg['runs_dir']}\nClaude API key: {'set' if cfg.api_key else 'NOT set'}")
    else:
        from .store import Registry
        from .summarize import make_client, process_doc
        reg = Registry(cfg.runs_path)
        if a.cmd == "cleanup":
            from .cleanup import cleanup
            cleanup(reg, [a.run] if a.run else reg.list(), views=a.views, rescan_excel=a.rescan_excel,
                    dry_run=a.dry_run, rescan_ext=a.rescan_ext, rescan_name=a.rescan_name)
            return
        if a.cmd == "list":
            for run_id in reg.list():
                print(run_id, reg.get(run_id).counts())
            return
        store = reg.get(a.run)
        if a.cmd == "stitch":
            from .summarize import stitch_doc
            for doc_id, d in store.docs().items():
                if store.page_files(doc_id):
                    stitch_doc(store, doc_id)
                    print("ok  ", doc_id)
            return
        client = make_client(cfg)
        if a.cmd == "summarize":
            if client is None:
                sys.exit("No Claude API key set.")
            for doc_id in store.docs_with_status("captured") + store.docs_with_status("summary_error"):
                try:
                    process_doc(client, cfg, store, doc_id)
                    print("ok  ", doc_id)
                except Exception as e:
                    print("FAIL", doc_id, e)
        elif a.cmd == "report":
            from .report import build_outputs
            for k, v in build_outputs(store, cfg, client, gsheet=a.gsheet).items():
                print(f"{k}: {v}")


if __name__ == "__main__":
    main()
