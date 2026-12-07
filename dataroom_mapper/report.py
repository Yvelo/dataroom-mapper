"""Builds the deliverables of a run: overview, inventory CSV, structure, HTML report."""
from __future__ import annotations

import base64
import csv
import datetime as dt
import html
from pathlib import Path

from .config import Config
from urllib.parse import quote

from .store import RunStore, fs
from .summarize import human_size

ROOM_PROMPT = """You are helping an investor run due diligence on an early-stage company \
(often life sciences / biotech / deep tech). Below is the full structure of a virtual data room \
and a short summary of every document that could be read (view-only capture).

Data room: {name}
{counts}

{body}

Write in {language}, in Markdown, a concise overview for the investor with these sections:
## What the data room contains
(organisation of the room and the documents per due-diligence area, in a few bullets each)
## Key facts and figures
(company, product/science, stage, team, financing, valuation, cap table, runway, milestones: \
only what the documents state, citing the document file name in brackets)
## Gaps against a standard early-stage due-diligence list
(what is typically expected and missing or only partially present)
## Inconsistencies and red flags
(contradictions between documents, missing signatures, outdated documents, aggressive assumptions)
## Questions for management
(numbered, specific)
## Documents not read
(files that could not be read or were skipped, if any matter)
Be factual and do not invent anything that is not in the summaries."""

FIELDS = ["Path", "Level", "Type", "Name", "Extension", "Size", "Last modified", "Viewer link",
          "Status", "Document type", "DD area", "Title", "Summary", "Key points", "Key figures",
          "Red flags", "Readability", "Coverage note", "Transcript"]


def _join(v) -> str:
    if isinstance(v, list):
        return " • ".join(str(x) for x in v if x)
    return str(v or "")


def ordered_nodes(store: RunStore) -> list[dict]:
    """Depth-first order: in each folder, sub-folders first, then files, by name."""
    nodes = store.nodes()
    ids = {n["id"] for n in nodes}
    kids: dict = {}
    for n in nodes:
        kids.setdefault(n["parent_id"] if n["parent_id"] in ids else None, []).append(n)
    out = []

    def walk(parent):
        for n in sorted(kids.get(parent, []), key=lambda k: (k["kind"] != "folder", k["name"].lower())):
            out.append(n)
            if n["kind"] == "folder":
                walk(n["id"])

    walk(None)
    return out


def transcript_rel(store: RunStore, node: dict) -> str:
    """Transcript path relative to the run folder, '' if there is none."""
    if node["kind"] != "file":
        return ""
    p = store.transcript_path(node["id"])
    return p.relative_to(store.dir).as_posix() if fs(p).exists() else ""


def inventory_rows(store: RunStore) -> list[dict]:
    root = store.meta().get("root_path", "")
    docs = store.docs()
    rows = []
    for n in ordered_nodes(store):
        rel = n["path"][len(root):].lstrip("/") if root and n["path"].startswith(root) else n["path"]
        d = docs.get(n["id"]) or {}
        s = d.get("summary") or {}
        status = d.get("status", "") if n["kind"] == "file" else ""
        if n["kind"] == "file" and not d:
            status = "not read"
        rows.append({
            "Path": "/" + rel if rel else "/",
            "Level": n["depth"],
            "Type": "Folder" if n["kind"] == "folder" else "File",
            "Name": n["name"],
            "Extension": n["ext"] or "",
            "Size": human_size(n["size"]) if n["kind"] == "file" else "",
            "Last modified": (n["modified"] or "")[:10],
            "Viewer link": n["url"] or "",
            "Status": status,
            "Document type": s.get("document_type", ""),
            "DD area": s.get("dd_area", ""),
            "Title": s.get("title", ""),
            "Summary": s.get("summary", "") or s.get("error", ""),
            "Key points": _join(s.get("key_points")),
            "Key figures": _join(s.get("key_figures")),
            "Red flags": _join(s.get("red_flags")),
            "Readability": s.get("readability", ""),
            "Coverage note": s.get("coverage_note", "") or (d.get("note") or ""),
            "Transcript": transcript_rel(store, n),
        })
    return rows


def structure_text(store: RunStore) -> str:
    lines = []
    for n in ordered_nodes(store):
        icon = "[+]" if n["kind"] == "folder" else "   "
        size = f"  ({human_size(n['size'])})" if n["kind"] == "file" else ""
        lines.append(f"{'    ' * (n['depth'] or 0)}{icon} {n['name']}{size}")
    return "\n".join(lines) + "\n"


def room_overview(client, cfg: Config, store: RunStore) -> str:
    rows = inventory_rows(store)
    meta = store.meta()
    c = store.counts()
    counts = (f"{c.get('folders', 0)} folders, {c.get('files', 0)} files; "
              f"{c.get('summarized', 0)} documents summarised, {c.get('skipped', 0)} skipped, "
              f"{c.get('error', 0) + c.get('summary_error', 0)} could not be read.")
    body = []
    for r in rows:
        indent = "  " * int(r["Level"] or 0)
        if r["Type"] == "Folder":
            body.append(f"{indent}FOLDER {r['Name']}")
            continue
        line = f"{indent}FILE {r['Name']} [{r['Status']}]"
        if r["Summary"]:
            extra = " | ".join(x for x in (
                r["Document type"], r["DD area"], r["Summary"][:900],
                ("Figures: " + r["Key figures"][:500]) if r["Key figures"] else "",
                ("Flags: " + r["Red flags"][:400]) if r["Red flags"] else "") if x)
            line += f" :: {extra}"
        body.append(line)
    prompt = ROOM_PROMPT.format(name=meta.get("name", store.run_id), counts=counts,
                                body="\n".join(body), language=cfg.get("language", "English"))
    msg = client.messages.create(model=cfg["report_model"], max_tokens=6000,
                                 messages=[{"role": "user", "content": prompt}])
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()


# ---------- HTML report (AAF house style) ----------

CSS = """
body{font-family:Calibri,'Segoe UI',Arial,sans-serif;color:#183269;margin:24px 40px;font-size:15px;line-height:1.35}
header{display:flex;align-items:center;gap:18px;margin-bottom:10px}
header img{height:64px}
h1{background:#183269;color:#fff;padding:6px 12px;font-size:22px;margin:16px 0 10px}
h2{background:#336EDB;color:#fff;padding:4px 12px;font-size:17px;margin:18px 0 8px 0}
h3{background:#D9E9F9;color:#183269;padding:3px 12px;font-size:15px}
.overview p,.overview li{text-align:justify}
.muted{color:#5a6b8c;font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px}
th{background:#183269;color:#fff;font-weight:bold;text-align:left;padding:4px 6px;border:1px solid #183269}
td{border:1px solid #183269;padding:4px 6px;vertical-align:top}
tr:nth-child(even) td{background:#D9E9F9}
details{margin:2px 0 2px 18px}
summary{cursor:pointer}
.file{margin:3px 0 3px 18px}
.file .s{margin:2px 0 6px 22px;font-size:13px;text-align:justify}
.flag{color:#a33}
a{color:#336EDB}
"""


def _md(text: str) -> str:
    try:
        import markdown
        return markdown.markdown(text, extensions=["tables"])
    except ImportError:
        return "<pre>" + html.escape(text) + "</pre>"


def _tree_html(store: RunStore) -> str:
    nodes = store.nodes()
    docs = store.docs()
    children: dict[str | None, list[dict]] = {}
    for n in nodes:
        children.setdefault(n["parent_id"], []).append(n)
    ids = {n["id"] for n in nodes}
    roots = [n for n in nodes if n["parent_id"] not in ids]

    def render(n) -> str:
        e = html.escape
        if n["kind"] == "folder":
            kids = sorted(children.get(n["id"], []), key=lambda k: (k["kind"] != "folder", k["name"].lower()))
            inner = "".join(render(k) for k in kids)
            nfiles = sum(1 for k in kids if k["kind"] == "file")
            return (f"<details open><summary><b>{e(n['name'])}</b> "
                    f"<span class='muted'>({nfiles} file{'s' if nfiles != 1 else ''})</span></summary>{inner}</details>")
        d = docs.get(n["id"]) or {}
        s = d.get("summary") or {}
        link = f" <a href='{e(n['url'])}' target='_blank'>open</a>" if n["url"] else ""
        tr = transcript_rel(store, n)
        if tr:
            link += f" · <a href='../{e(quote(tr))}' target='_blank'>transcript</a>"
        meta = " · ".join(x for x in (s.get("document_type"), s.get("dd_area"), human_size(n["size"])) if x)
        out = f"<div class='file'>📄 {e(n['name'])} <span class='muted'>{e(meta)}</span>{link}"
        if s.get("summary"):
            out += f"<div class='s'>{e(s['summary'])}"
            if s.get("key_figures"):
                out += "<br><b>Figures:</b> " + e(_join(s["key_figures"]))
            if s.get("red_flags"):
                out += "<br><span class='flag'><b>Flags:</b> " + e(_join(s["red_flags"])) + "</span>"
            out += "</div>"
        elif d.get("status") in ("skipped", "error", "summary_error") or not d:
            why = d.get("note") or (s.get("error") if s else "") or d.get("status") or "not read"
            out += f"<div class='s muted'>{e(why)}</div>"
        return out + "</div>"

    return "".join(render(r) for r in roots)


def _origin(url: str) -> str:
    from urllib.parse import urlparse
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}" if u.netloc else ""


def html_report(store: RunStore, overview_md: str) -> str:
    meta = store.meta()
    c = store.counts()
    logo = Path(__file__).parent / "assets" / "logo.png"
    logo_tag = ""
    if logo.exists():
        logo_tag = f"<img src='data:image/png;base64,{base64.b64encode(logo.read_bytes()).decode()}' alt='logo'>"
    rows = inventory_rows(store)
    cols = ["Path", "Type", "Size", "Last modified", "Document type", "DD area", "Summary", "Red flags", "Status"]
    table = "<table><tr>" + "".join(f"<th>{c_}</th>" for c_ in cols) + "</tr>"
    for r in rows:
        if r["Type"] == "Folder":
            continue
        table += "<tr>" + "".join(f"<td>{html.escape(str(r[c_]))}</td>" for c_ in cols) + "</tr>"
    table += "</table>"
    title = html.escape(meta.get("name", store.run_id))
    stamp = dt.datetime.now().strftime("%d/%m/%Y %H:%M")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{title} – Data room overview</title>
<style>{CSS}</style></head><body>
<header>{logo_tag}<div><div style="font-size:24px;font-weight:bold">{title}</div>
<div class="muted">Data room overview · {html.escape(_origin(meta.get('web_url', '')))}{html.escape(meta.get('root_path', ''))} · {stamp}<br>
{c.get('folders', 0)} folders · {c.get('files', 0)} files · {c.get('summarized', 0)} documents summarised ·
{c.get('skipped', 0)} skipped · {c.get('error', 0) + c.get('summary_error', 0)} not readable</div></div></header>
<h1>Overview</h1><div class="overview">{_md(overview_md) if overview_md else '<p class="muted">No overview (Claude API key not set).</p>'}</div>
<h1>Structure and documents</h1>{_tree_html(store)}
<h1>Inventory</h1>{table}
<p class="muted">Captured in view-only mode from the browser viewer. Summaries were written by Claude from page screenshots and may contain reading errors: check key figures in the documents.</p>
</body></html>"""


def build_outputs(store: RunStore, cfg: Config, client, gsheet: bool = False) -> dict:
    out = store.dir / "output"
    out.mkdir(exist_ok=True)
    rows = inventory_rows(store)
    with open(out / "inventory.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    (out / "structure.txt").write_text(structure_text(store), encoding="utf-8")
    overview = ""
    if client is not None and any(r["Summary"] for r in rows):
        overview = room_overview(client, cfg, store)
        (out / "overview.md").write_text(overview, encoding="utf-8")
    report = out / "report.html"
    report.write_text(html_report(store, overview), encoding="utf-8")
    result = {"report": str(report), "inventory": str(out / "inventory.csv"), "structure": str(out / "structure.txt")}
    if gsheet:
        from .gsheet import export_sheet
        result["gsheet"] = export_sheet(cfg, store.meta().get("name", store.run_id), rows, overview)
    return result
