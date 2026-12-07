"""Local HTTP server that receives the folder tree and page views from the Chrome extension.

Listens on 127.0.0.1 only and requires the access token from config.json on every API call.
"""
from __future__ import annotations

import base64
import html
import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from .config import VERSION, Config
from .report import build_outputs
from .store import Registry
from .summarize import Summarizer

MAX_BODY = 40 * 1024 * 1024


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.registry = Registry(cfg.runs_path)
        self.summarizer = Summarizer(cfg, self.registry)
        self.summarizer.resume()
        self.reports: dict[str, dict] = {}

    def start_report(self, run_id: str, gsheet: bool):
        store = self.registry.get(run_id)
        self.reports[run_id] = {"status": "running"}

        def work():
            try:
                deadline = time.time() + 3600
                while self.summarizer.pending_for(run_id) and time.time() < deadline:
                    time.sleep(2)
                res = build_outputs(store, self.cfg, self.summarizer.client, gsheet=gsheet)
                self.reports[run_id] = {"status": "ready", **res}
                print(f"[report] {res['report']}")
            except Exception as e:
                traceback.print_exc()
                self.reports[run_id] = {"status": "error", "error": str(e)}

        threading.Thread(target=work, daemon=True).start()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"DataroomMapper/{VERSION}"

        def log_message(self, fmt, *args):  # quieter console
            pass

        def _send(self, code: int, payload, ctype="application/json"):
            body = payload if isinstance(payload, bytes) else (
                json.dumps(payload, ensure_ascii=False).encode() if ctype == "application/json" else payload.encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()

        def _authorized(self) -> bool:
            return self.headers.get("Authorization", "") == f"Bearer {app.cfg['token']}"

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("request too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            try:
                if self.path in ("/", "/index.html"):
                    return self._send(200, status_page(app), "text/html")
                if self.path == "/favicon.png":
                    from pathlib import Path
                    return self._send(200, (Path(__file__).parent / "assets" / "logo.png").read_bytes(), "image/png")
                if not self._authorized():
                    return self._send(401, {"error": "wrong or missing access token"})
                parts = [unquote(p) for p in self.path.strip("/").split("/")]
                if parts == ["api", "ping"]:
                    return self._send(200, {"ok": True, "version": VERSION, "claude": app.summarizer.enabled})
                if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "status":
                    store = app.registry.get(parts[2])
                    rep = app.reports.get(store.run_id, {})
                    return self._send(200, {
                        "counts": store.counts(), "pending_summaries": app.summarizer.pending_for(store.run_id),
                        "report_status": rep.get("status", "none"), "report_path": rep.get("report"),
                        "report_error": rep.get("error"), "gsheet": rep.get("gsheet")})
                return self._send(404, {"error": "not found"})
            except KeyError:
                return self._send(404, {"error": "unknown run"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            try:
                if not self._authorized():
                    return self._send(401, {"error": "wrong or missing access token"})
                parts = [unquote(p) for p in self.path.strip("/").split("/")]
                body = self._body()
                if parts == ["api", "runs"]:
                    store = app.registry.create(body["name"])
                    store.set_meta(name=body["name"], web_url=body.get("web_url", ""),
                                   root_path=body.get("root_path", ""), source_url=body.get("source_url", ""),
                                   started=time.strftime("%Y-%m-%d %H:%M"))
                    print(f"[run] {store.run_id} -> {store.dir}")
                    return self._send(200, {"run_id": store.run_id, "dir": str(store.dir),
                                            "done": store.done_doc_ids()})
                if len(parts) != 4 or parts[:2] != ["api", "runs"]:
                    return self._send(404, {"error": "not found"})
                store = app.registry.get(parts[2])
                action = parts[3]
                if action == "nodes":
                    store.upsert_nodes(body.get("nodes", []))
                    return self._send(200, {"ok": True})
                if action == "pages":
                    store.add_page(body["doc_id"], int(body["index"]), base64.b64decode(body["image_b64"]),
                                   body.get("mime", "image/jpeg"), body.get("tile"))
                    return self._send(200, {"ok": True})
                if action == "doc_done":
                    status = body.get("status", "captured")
                    store.doc_done(body["doc_id"], status, int(body.get("pages", 0)),
                                   body.get("note", ""), body.get("viewer_title", ""))
                    if status == "captured":
                        if app.summarizer.enabled:
                            app.summarizer.submit(store.run_id, body["doc_id"])
                        else:
                            store.set_doc_note(body["doc_id"], "captured; not summarised (no Claude API key)")
                            from .summarize import stitch_doc
                            stitch_doc(store, body["doc_id"])
                    if status == "excluded":
                        store.purge_doc_files(body["doc_id"])  # nothing from an excluded document stays local
                        write_excluded_note(store, body["doc_id"], body.get("note", ""))
                    print(f"[{status}] {body['doc_id']} ({body.get('pages', 0)} views)")
                    return self._send(200, {"ok": True})
                if action == "known":
                    known, from_run = app.registry.find_local(store, body["doc_id"], body.get("modified", ""))
                    if known and from_run:
                        print(f"[already local] {body['doc_id']} (from run {from_run})")
                    return self._send(200, {"known": known, "from_run": from_run})
                if action == "finish":
                    store.set_meta(finished=time.strftime("%Y-%m-%d %H:%M"))
                    return self._send(200, {"ok": True})
                if action == "report":
                    app.start_report(store.run_id, bool(body.get("gsheet", False)))
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": "not found"})
            except KeyError as e:
                return self._send(404, {"error": f"unknown run or missing field {e}"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

    return Handler


def write_excluded_note(store, doc_id: str, note: str):
    """Placeholder in the local copy, so the document is known (and skipped) by later runs."""
    node = store.node(doc_id) or {"name": doc_id, "path": doc_id}
    store.write_transcript(doc_id, f"# {node['name']}\n\n"
                                   f"- **Data room path:** {node['path']}\n"
                                   f"- **Last modified:** {(node.get('modified') or '')[:10]}\n"
                                   f"- **Viewer link:** {node.get('url') or ''}\n\n"
                                   f"**Not scanned:** {note or 'excluded'}. The document was not opened and nothing "
                                   f"from it is stored locally.\n")


def _logo_tag(height: int = 44) -> str:
    from pathlib import Path
    logo = Path(__file__).parent / "assets" / "logo.png"
    if not logo.exists():
        return ""
    return (f"<img src='data:image/png;base64,{base64.b64encode(logo.read_bytes()).decode()}' "
            f"alt='AAF' style='height:{height}px;width:{height}px'>")


def status_page(app: App) -> str:
    rows = []
    for run_id in app.registry.list():
        s = app.registry.get(run_id)
        c = s.counts()
        rep = app.reports.get(run_id, {})
        report = s.dir / "output" / "report.html"
        rows.append(
            f"<tr><td>{html.escape(run_id)}</td><td>{c.get('folders', 0)}</td><td>{c.get('files', 0)}</td>"
            f"<td>{c.get('captured', 0)}</td><td>{c.get('summarized', 0)}</td><td>{c.get('skipped', 0)}</td>"
            f"<td>{c.get('error', 0) + c.get('summary_error', 0)}</td><td>{app.summarizer.pending_for(run_id)}</td>"
            f"<td>{html.escape(rep.get('status', 'ready' if report.exists() else '–'))}</td>"
            f"<td>{html.escape(str(s.dir))}</td></tr>")
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<title>Dataroom Mapper</title><link rel="icon" href="/favicon.png"><style>
body{{font-family:Calibri,Arial,sans-serif;color:#183269;margin:24px}}
h1{{background:#183269;color:#fff;padding:6px 12px;font-size:20px}}
table{{border-collapse:collapse}} th{{background:#183269;color:#fff;padding:4px 8px;border:1px solid #183269}}
td{{border:1px solid #183269;padding:4px 8px}} tr:nth-child(even) td{{background:#D9E9F9}}
</style></head><body><div style="display:flex;align-items:center;gap:12px">{_logo_tag()}
<h1 style="flex:1;margin:0">Dataroom Mapper {VERSION}</h1></div>
<p>Claude summaries: {"on (" + html.escape(app.cfg["doc_model"]) + ")" if app.summarizer.enabled else "<b>off</b> (no API key)"}
· Runs folder: {html.escape(str(app.cfg.runs_path))}</p>
<table><tr><th>Run</th><th>Folders</th><th>Files</th><th>Waiting summary</th><th>Summarised</th>
<th>Skipped</th><th>Errors</th><th>Queue</th><th>Report</th><th>Folder</th></tr>{''.join(rows)}</table>
</body></html>"""


def serve(cfg: Config, port: int | None = None):
    app = App(cfg)
    port = port or int(cfg["port"])
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    print(f"Dataroom Mapper {VERSION} listening on http://127.0.0.1:{port}")
    print(f"Access token for the Chrome extension: {cfg['token']}")
    print(f"Runs folder: {cfg.runs_path}")
    print("Claude summaries: " + ("on" if app.summarizer.enabled else "OFF - set ANTHROPIC_API_KEY or anthropic_api_key in " + str(cfg.path)))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return app
