"""A tiny fake SharePoint site for end-to-end tests of the extension (no real data room needed).

Serves: a document-library page with _spPageContextInfo, the REST folder/file endpoints the
extension calls, and a "viewer" page per document whose pages scroll with Page Down.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

SITE = "/sites/DR"
LIB = SITE + "/Shared Documents"
ROOT = LIB + "/Project Falcon"

# path -> number of pages (None for folders)
TREE = {
    ROOT: None,
    ROOT + "/01 Corporate": None,
    ROOT + "/01 Corporate/Articles of association.pdf": 3,
    ROOT + "/01 Corporate/Cap table 2026.xlsx": 1,
    ROOT + "/02 Science": None,
    ROOT + "/02 Science/Preclinical data": None,
    ROOT + "/02 Science/Preclinical data/Mouse study report.docx": 4,
    ROOT + "/02 Science/Pitch deck O'Neil & co.pptx": 5,
    ROOT + "/02 Science/raw_data.zip": 0,
    ROOT + "/Teaser.pdf": 2,
}
GUIDS = {p: f"0000000{i}-aaaa-bbbb-cccc-00000000000{i}" for i, p in enumerate(TREE)}
REQUESTS: list[str] = []


def children(folder):
    for p, pages in TREE.items():
        if p != folder and p.rsplit("/", 1)[0] == folder:
            yield p, pages


VIEWER = """<!doctype html><html><head><title>{title}</title><style>
body{{margin:0;font-family:Arial}} .pg{{height:{h}px;border-bottom:4px solid #333;display:flex;
align-items:center;justify-content:center;font-size:64px;background:{bg}}}
.blur .pg{{filter:blur(7px)}}</style></head><body>
{pages}
<script>
/* Like real viewers: paint blurry first and sharpen later, and reopen where the reader left off. */
let t; function blur(ms) {{ document.body.classList.add('blur'); clearTimeout(t);
  t = setTimeout(() => document.body.classList.remove('blur'), ms); }}
blur(2500);
setTimeout(() => window.scrollTo(0, document.body.scrollHeight / 2), 300);
window.addEventListener('scroll', () => blur(1200));
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        REQUESTS.append("POST " + self.path)
        if self.path.endswith("/_api/contextinfo"):
            return self.send(200, json.dumps({"WebFullUrl": f"http://localhost:{self.server.server_port}{SITE}"}))
        self.send(404, "{}")

    def do_GET(self):
        REQUESTS.append("GET " + self.path)
        u = urlparse(self.path)
        path = unquote(u.path)
        q = parse_qs(u.query)
        base = f"http://localhost:{self.server.server_port}"
        if path.endswith("/Forms/AllItems.aspx"):
            return self.send(200, f"""<!doctype html><html><head><title>Project Falcon - All Documents</title>
<script>window._spPageContextInfo={{webAbsoluteUrl:"{base}{SITE}",webServerRelativeUrl:"{SITE}"}};</script>
</head><body><h1>Documents</h1></body></html>""", "text/html")
        m = re.match(r".*/_api/web/GetFolderByServerRelativePath\(decodedurl='(.*)'\)/(Folders|Files)$", path)
        if m:
            folder = m.group(1).replace("''", "'")
            if folder not in TREE:
                return self.send(404, json.dumps({"error": "not found"}))
            vals = []
            for p, pages in children(folder):
                name = p.rsplit("/", 1)[1]
                if m.group(2) == "Folders" and pages is None:
                    vals.append({"Name": name, "ServerRelativeUrl": p, "ItemCount": 1,
                                 "TimeLastModified": "2026-11-02T10:00:00Z"})
                if m.group(2) == "Files" and pages is not None:
                    vals.append({"Name": name, "ServerRelativeUrl": p, "Length": str(12345 * (pages + 1)),
                                 "TimeLastModified": "2026-11-03T10:00:00Z", "TimeCreated": "2026-10-01T10:00:00Z",
                                 "UniqueId": GUIDS[p]})
            return self.send(200, json.dumps({"value": vals}))
        doc = None
        if path.endswith("/_layouts/15/Doc.aspx"):
            gid = q.get("sourcedoc", [""])[0].strip("{}")
            doc = next((p for p, g in GUIDS.items() if g == gid), None)
        elif q.get("web") == ["1"] and path in TREE:
            doc = path
        if doc:
            n = TREE[doc]
            name = doc.rsplit("/", 1)[1]
            colors = ["#fde", "#def", "#efd", "#ffd", "#dff", "#fdf"]
            pages = "".join(f'<div class="pg" style="background:{colors[i % 6]}">{name}<br>page {i + 1}/{n}</div>'
                            for i in range(n))
            return self.send(200, VIEWER.format(title=name, h=900, bg="#fff", pages=pages), "text/html")
        self.send(404, "not found", "text/plain")


def start(port=9600):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


if __name__ == "__main__":
    start()
    print("mock SharePoint on http://localhost:9600" + ROOT.replace(" ", "%20"))
    threading.Event().wait()
