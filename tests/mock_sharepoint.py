"""A tiny fake SharePoint site for end-to-end tests of the extension (no real data room needed).

Serves: a document-library page with _spPageContextInfo, the REST folder/file endpoints the
extension calls, and a "viewer" page per document whose pages scroll with Page Down.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

SITE = "/sites/DR"
LIB = SITE + "/Shared Documents"
ROOT = LIB + "/Project Falcon"

# path -> number of pages (None for folders)
TREE = {
    ROOT: None,
    ROOT + "/01 Corporate": None,
    ROOT + "/01 Corporate/Articles of association.pdf": 3,
    ROOT + "/01 Corporate/Cap table 2026.xlsx": ("sheets", [("Cap table", 4, 8)]),
    ROOT + "/03 Finance": None,
    ROOT + "/03 Finance/Financial model.xlsx": ("sheets", [("P&L", 30, 100), ("Funding", 6, 12)]),
    ROOT + "/04 IP": None,
    ROOT + "/04 IP/Patent WO2024123456.pdf": 2,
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
{toc}{pages}
<script>
/* Like real viewers: paint blurry first and sharpen later, and reopen where the reader left off. */
let t; function blur(ms) {{ document.body.classList.add('blur'); clearTimeout(t);
  t = setTimeout(() => document.body.classList.remove('blur'), ms); }}
blur(2500);
setTimeout(() => window.scrollTo(0, document.body.scrollHeight / 2), 300);
window.addEventListener('scroll', () => blur(1200));
</script></body></html>"""


# A small "Excel for the web": toolbar, column letters, row numbers, grid, scrollbar, sheet tabs.
# Keys as in Excel: Ctrl+Home, Page Down/Up, Alt+Page Down/Up (screen right/left), Home
# (column A), Ctrl+Page Down/Up (next/previous sheet). Cells are 100 x 24 px.
EXCEL = """<!doctype html><html><head><title>__NAME__</title><style>body{margin:0;overflow:hidden}</style>
</head><body><canvas id="c"></canvas><script>
const SHEETS = __SHEETS__;
const st = SHEETS.map(() => ({top: 0, left: 0}));
let sheet = 0;
const c = document.getElementById('c'), g = c.getContext('2d');
const TB = 60, CH = 22, RH = 40, TABS = 28, SB = 16, CW = 100, RW = 24;
function vis() { return {rows: Math.floor((innerHeight - TB - CH - TABS) / RW), cols: Math.floor((innerWidth - RH - SB) / CW)}; }
function colName(i) { let s = ''; i += 1; while (i) { s = String.fromCharCode(65 + (i - 1) % 26) + s; i = Math.floor((i - 1) / 26); } return s; }
function draw() {
  c.width = innerWidth; c.height = innerHeight;
  const W = c.width, H = c.height, s = st[sheet], [name, ncols, nrows] = SHEETS[sheet];
  g.fillStyle = '#fff'; g.fillRect(0, 0, W, H);
  g.fillStyle = '#217346'; g.fillRect(0, 0, W, TB);
  g.fillStyle = '#fff'; g.font = '18px Arial'; g.fillText('Excel  |  __NAME__  |  Viewing', 16, 36);
  g.save(); g.beginPath(); g.rect(RH, TB + CH, W - RH - SB, H - TB - CH - TABS); g.clip();
  g.font = '13px Arial';
  for (let r = 0; TB + CH + r * RW < H - TABS; r++) for (let k = 0; RH + k * CW < W - SB; k++) {
    const R = s.top + r, C = s.left + k, x = RH + k * CW, y = TB + CH + r * RW;
    g.strokeStyle = '#e1e1e1'; g.strokeRect(x + 0.5, y + 0.5, CW, RW);
    if (R < nrows && C < ncols) { g.fillStyle = '#000'; g.fillText((R === 0 ? 'Head ' : '') + (sheet + 1) + '.' + (R + 1) + '.' + colName(C), x + 6, y + 17); }
  }
  g.restore();
  g.fillStyle = '#f3f3f3'; g.fillRect(0, TB, W, CH); g.fillRect(0, TB, RH, H - TB - TABS);
  g.fillStyle = '#444'; g.font = '12px Arial';
  for (let k = 0; RH + k * CW < W - SB; k++) g.fillText(colName(s.left + k), RH + k * CW + 45, TB + 16);
  for (let r = 0; TB + CH + r * RW < H - TABS; r++) g.fillText(String(s.top + r + 1), 6, TB + CH + r * RW + 17);
  g.fillStyle = '#eee'; g.fillRect(W - SB, TB + CH, SB, H - TB - CH - TABS);
  g.fillStyle = '#aaa'; g.fillRect(W - SB + 3, TB + CH + Math.min(200, s.top), SB - 6, 60);
  g.fillStyle = '#f3f3f3'; g.fillRect(0, H - TABS, W, TABS);
  SHEETS.forEach((sh, i) => { g.fillStyle = i === sheet ? '#fff' : '#f3f3f3'; g.fillRect(10 + i * 120, H - TABS, 115, TABS);
    g.fillStyle = i === sheet ? '#217346' : '#444'; g.font = (i === sheet ? 'bold ' : '') + '13px Arial'; g.fillText(sh[0], 20 + i * 120, H - 9); });
}
addEventListener('keydown', (e) => {
  const s = st[sheet], v = vis();
  if (e.key === 'Home' && e.ctrlKey) { s.top = 0; s.left = 0; }
  else if (e.key === 'Home') { s.left = 0; }
  else if (e.key === 'PageDown' && e.ctrlKey) { sheet = Math.min(sheet + 1, SHEETS.length - 1); }
  else if (e.key === 'PageUp' && e.ctrlKey) { sheet = Math.max(sheet - 1, 0); }
  else if (e.key === 'PageDown' && e.altKey) { s.left += v.cols; }
  else if (e.key === 'PageUp' && e.altKey) { s.left = Math.max(0, s.left - v.cols); }
  else if (e.key === 'PageDown') { s.top += v.rows; }
  else if (e.key === 'PageUp') { s.top = Math.max(0, s.top - v.rows); }
  else return;
  e.preventDefault(); draw();
});
addEventListener('resize', draw); draw();
</script></body></html>"""


# PDF viewers may open with a table-of-contents pane that covers the left of the page.
TOC = """<div id="bar" style="position:fixed;top:0;left:0;right:0;height:36px;background:#333;z-index:3">
<button aria-label="Table of contents" aria-pressed="true" style="margin:6px" onclick="
  const open = this.getAttribute('aria-pressed') === 'true';
  this.setAttribute('aria-pressed', String(!open));
  document.getElementById('toc').style.display = open ? 'none' : 'block';">TOC</button></div>
<nav id="toc" aria-label="Table of contents" style="position:fixed;top:36px;left:0;bottom:0;width:280px;
  background:#556;color:#fff;z-index:2;font-size:20px;padding:10px">Contents<br>1. Intro<br>2. Terms</nav>
<div style="height:36px"></div>"""


# Like the SharePoint / OneDrive PDF viewer: a plain left panel titled "Table of contents", closed
# only by an unlabelled icon button at its top-right; the toolbar toggle has no on/off state.
TOC2 = """<div style="position:fixed;top:0;left:0;right:0;height:36px;background:#2e2e2e;z-index:3">
<button aria-label="Table of contents" style="margin:6px" onclick="document.getElementById('pane').style.display='flex'">&#9776;</button>
<button type="button" role="menuitem" id="closeCommand" aria-label="Close" style="float:right;margin:6px"
  onclick="document.body.innerHTML='<h1>VIEWER CLOSED</h1>'">X</button></div>
<div id="pane" tabindex="-1" role="dialog" aria-labelledby="outline-pane-title" style="display:none;position:fixed;top:44px;left:16px;bottom:12px;width:288px;padding:16px;flex-direction:column;background:rgb(20,20,20);color:#f3f2f1;z-index:2">
  <button type="button" role="button" aria-label="Close" style="position:absolute;top:16px;right:16px;width:32px;height:32px;background:none;border:0"
    onclick="document.getElementById('pane').style.display='none'"><svg width="14" height="14" viewBox="0 0 14 14"><path d="M1 1L13 13M13 1L1 13" stroke="white" stroke-width="2"/></svg></button>
  <h1 id="outline-pane-title" style="height:32px;margin:0 0 10px 12px;font-size:16px">Table of contents</h1>
  <div role="tablist"><button type="button" role="tab" aria-selected="true" aria-label="Table of contents">&#9776;</button>
    <button type="button" role="tab" aria-selected="false" aria-label="Thumbnails">&#9638;</button></div>
  <div style="padding:8px 12px">&gt; Backup</div>
</div>
<div style="height:36px"></div>
<script>setTimeout(() => { document.getElementById('pane').style.display = 'flex'; }, 2500);</script>"""


# A pane that page scripts cannot recognise: title drawn by CSS, close area without role or label.
# Only the visual fallback (dark pane on the left, click its top-right corner) can close it.
TOC3 = """<style>#p3::before{content:'Table of contents';color:#fff;font:bold 15px Arial;position:absolute;left:28px;top:24px}</style>
<div id="p3" style="position:fixed;top:45px;left:16px;bottom:12px;width:320px;background:#161616;z-index:2;border-radius:6px">
  <div style="position:absolute;top:18px;right:18px;width:28px;height:28px;cursor:pointer"
       onclick="document.getElementById('p3').style.display='none'"></div>
</div>"""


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
                    size = 99999 if isinstance(pages, tuple) else 12345 * (pages + 1)
                    vals.append({"Name": name, "ServerRelativeUrl": p, "Length": str(size),
                                 "TimeLastModified": "2026-11-03T10:00:00Z", "TimeCreated": "2026-10-01T10:00:00Z",
                                 "UniqueId": GUIDS[p]})
            return self.send(200, json.dumps({"value": vals}))
        doc = None
        if path.endswith("/_layouts/15/Doc.aspx"):
            gid = q.get("sourcedoc", [""])[0].strip("{}")
            doc = next((p for p, g in GUIDS.items() if g == gid), None)
        elif q.get("web") == ["1"] and path in TREE:
            doc = path
        if doc and isinstance(TREE[doc], tuple):
            name = doc.rsplit("/", 1)[1]
            return self.send(200, EXCEL.replace("__NAME__", name).replace(
                "__SHEETS__", json.dumps(TREE[doc][1])), "text/html")
        if doc and doc.endswith("Teaser.pdf") and not path.startswith("/frame"):
            # Viewer shown inside a frame from another site (Chrome runs it in its own process).
            return self.send(200, f"""<!doctype html><html><head><title>Teaser.pdf</title></head>
<body style="margin:0;overflow:hidden"><iframe src="http://127.0.0.1:{self.server.server_port}/frame?doc={quote(doc)}"
style="border:0;width:100vw;height:100vh;display:block"></iframe></body></html>""", "text/html")
        if path == "/frame":
            doc = unquote(q.get("doc", [""])[0])
        if doc:
            n = TREE[doc]
            name = doc.rsplit("/", 1)[1]
            colors = ["#fde", "#def", "#efd", "#ffd", "#dff", "#fdf"]
            pages = "".join(f'<div class="pg" style="background:{colors[i % 6]}">{name}<br>page {i + 1}/{n}</div>'
                            for i in range(n))
            toc = (TOC2 if name.startswith("Teaser") else TOC3) if name.endswith(".pdf") else ""
            return self.send(200, VIEWER.format(title=name, h=900, bg="#fff", pages=pages, toc=toc), "text/html")
        self.send(404, "not found", "text/plain")


def start(port=9600):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


if __name__ == "__main__":
    start()
    print("mock SharePoint on http://localhost:9600" + ROOT.replace(" ", "%20"))
    threading.Event().wait()
