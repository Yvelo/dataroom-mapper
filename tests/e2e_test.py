"""End-to-end test: real Chromium + the extension + the local app, against a mock SharePoint.

Run on Linux with:  xvfb-run -a python3 tests/e2e_test.py
Claude is replaced by a fake client, so no API key or network is needed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "tests"))

TMP = Path(tempfile.mkdtemp(prefix="drm-e2e-"))
os.environ["DATAROOM_MAPPER_CONFIG_DIR"] = str(TMP / "cfg")
(TMP / "cfg").mkdir()
(TMP / "cfg" / "config.json").write_text(json.dumps({"token": "testtoken", "runs_dir": str(TMP / "runs"), "port": 8765, "keep_page_views": True}))

import mock_sharepoint  # noqa: E402
from dataroom_mapper.config import Config  # noqa: E402
from dataroom_mapper.server import App, make_handler  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SEEN_IMAGES: dict[str, int] = {}
SPREADSHEET_LABELS: list[str] = []


class FakeBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class FakeMessages:
    def create(self, model, max_tokens, messages):
        content = messages[0]["content"]
        if isinstance(content, str):  # room overview
            assert "Project Falcon" in content or "FILE" in content
            return type("M", (), {"content": [FakeBlock("## What the data room contains\n- test overview")]})
        imgs = [c for c in content if c["type"] == "image"]
        prompt = content[-1]["text"]
        for c in imgs:  # images must be valid JPEGs
            assert base64.b64decode(c["source"]["data"])[:2] == b"\xff\xd8"
        SPREADSHEET_LABELS.extend(c["text"] for c in content if c["type"] == "text" and "spreadsheet: sheet" in c["text"])
        if "Transcribe the document" in prompt:
            name = prompt.split('("')[1].split('")')[0]
            SEEN_IMAGES[name] = SEEN_IMAGES.get(name, 0) + len(imgs)
            part = prompt.split("part ")[1].split(" of")[0]
            return type("M", (), {"content": [FakeBlock(f"## {name}\nText of part {part}")], "stop_reason": "end_turn"})
        assert "TRANSCRIPT:" in prompt and not imgs
        name = prompt.split("File name: ")[1].split("\n")[0]
        n = SEEN_IMAGES.get(name, 0)
        js = {"document_type": "test doc", "title": name, "dd_area": "Other",
              "summary": f"{name} seen in {n} views", "key_points": ["kp"], "key_figures": ["views: %d" % n],
              "dates": [], "parties": [], "red_flags": [], "readability": "full", "coverage_note": ""}
        return type("M", (), {"content": [FakeBlock("```json\n" + json.dumps(js) + "\n```")], "stop_reason": "end_turn"})


class FakeClient:
    messages = FakeMessages()


def wait_text(page, sel, text, timeout):
    end = time.time() + timeout
    while time.time() < end:
        v = page.eval_on_selector(sel, "e => e.value !== undefined && e.tagName === 'INPUT' ? e.value : e.textContent")
        if text in (v or ""):
            return
        time.sleep(0.5)
    print("SP requests:", mock_sharepoint.REQUESTS[-15:])
    raise TimeoutError(f"{sel} never contained {text!r}: {page.text_content('#log')}")


def ext_id(path: Path) -> str:
    h = hashlib.sha256(str(path).encode()).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in h)


def main():
    sp = mock_sharepoint.start(9600)
    cfg = Config.load()
    app = App(cfg)
    app.summarizer.client = FakeClient()
    httpd = ThreadingHTTPServer(("127.0.0.1", 8765), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    ext = TMP / "extension"
    shutil.copytree(ROOT_DIR / "extension", ext)
    eid = ext_id(ext)
    lib_url = ("http://localhost:9600" + quote(mock_sharepoint.LIB) + "/Forms/AllItems.aspx?id="
               + quote(mock_sharepoint.ROOT, safe=""))

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(TMP / "profile"), headless=False,
            args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}", "--window-size=1300,900"])
        sp_page = ctx.new_page()
        sp_page.goto(lib_url)
        panel = ctx.new_page()
        panel.goto(f"chrome-extension://{eid}/popup.html")
        tab_id = panel.evaluate("""async () => (await chrome.tabs.query({url: 'http://localhost/*'}))[0].id""")
        panel.on("console", lambda m: print("PANEL:", m.text, flush=True))
        panel.goto(f"chrome-extension://{eid}/panel.html?tab={tab_id}")
        wait_text(panel, "#rootPath", "/", 15)
        assert panel.input_value("#rootPath") == mock_sharepoint.ROOT, panel.input_value("#rootPath")
        assert panel.input_value("#webUrl") == "http://localhost:9600/sites/DR", panel.input_value("#webUrl")
        panel.fill("#token", "testtoken")
        panel.click("#test")
        wait_text(panel, "#testResult", "Connected", 5)
        panel.fill("#runName", "Falcon test")
        panel.fill("#settle", "2")
        panel.fill("#pageWait", "0.7")
        panel.fill("#docDelay", "0")
        panel.click("#start")
        wait_text(panel, "#log", "Done.", 400)
        panel.click("#report")
        wait_text(panel, "#log", "Report ready", 60)
        log = panel.text_content("#log")
        panel.screenshot(path=str(TMP / "panel.png"), full_page=True)
        # Second run under another name: everything is already in the local copy.
        panel.evaluate("document.getElementById('log').textContent = ''")
        panel.fill("#runName", "Falcon rerun")
        t0 = time.time()
        panel.click("#start")
        wait_text(panel, "#log", "Done.", 120)
        rerun_log = panel.text_content("#log")
        rerun_secs = time.time() - t0
        ctx.close()

    print(log)
    store = app.registry.get("Falcon test")
    counts = store.counts()
    print("counts", counts)
    print("images per doc", SEEN_IMAGES)
    TREE = mock_sharepoint.TREE
    paged = {k.rsplit("/", 1)[1]: v for k, v in TREE.items() if isinstance(v, int) and v and "Patent" not in k}
    assert counts["folders"] == 6 and counts["files"] == 8, counts
    assert counts.get("summarized") == 6 and counts.get("skipped") == 1 and counts.get("excluded") == 1, counts
    for name, n in paged.items():
        assert SEEN_IMAGES.get(name, 0) >= n, (name, SEEN_IMAGES.get(name), n)
    assert "Patent WO2024123456.pdf" not in SEEN_IMAGES
    out = store.dir / "output"
    rep = (out / "report.html").read_text(encoding="utf-8")
    assert "Pitch deck O&#x27;Neil &amp; co.pptx" in rep and "test overview" in rep
    deck = store.dir / "Project Falcon" / "02 Science" / "Pitch deck O'Neil & co.pptx"
    assert (deck / "view-001.jpg").exists(), list(store.dir.rglob("*"))[:20]
    md = (store.dir / "Project Falcon" / "02 Science" / "Pitch deck O'Neil & co.pptx.md").read_text(encoding="utf-8")
    assert "## Summary" in md and "## Transcript" in md and "Text of part 2" in md, md
    assert "transcript</a>" in rep
    inv = (out / "inventory.csv").read_text(encoding="utf-8-sig")
    assert "Project Falcon/02 Science/Pitch deck O'Neil & co.pptx.md" in inv

    # Exclusion: never opened, but referenced in the local copy.
    pat = store.dir / "Project Falcon" / "04 IP" / "Patent WO2024123456.pdf"
    assert not pat.exists() and "Not scanned" in Path(str(pat) + ".md").read_text(encoding="utf-8")
    assert "Excluded" in log and "excluded" in inv
    assert "side pane closed: Table of contents" in log, "the PDF pane in the cross-site frame should be closed"
    assert "side pane closed (dark pane on the left" in log, "the pane invisible to page scripts should be closed visually"

    # Spreadsheets: 3 column bands x 5 row bands on sheet 1, one tile on sheet 2.
    from PIL import Image, ImageFilter, ImageStat
    fm = store.dir / "Project Falcon" / "03 Finance" / "Financial model.xlsx"
    tiles = sorted(f.name for f in fm.iterdir())
    print("   spreadsheet tiles:", tiles)
    s1 = [t for t in tiles if t.startswith("view-s01")]
    s2 = [t for t in tiles if t.startswith("view-s02")]
    tw, th = Image.open(fm / s1[0]).size              # viewport of the fake Excel
    vcols = (tw - 40 - 16) // 100
    ncb = -(-30 // vcols)                                # column bands needed for 30 columns
    nb = len({t[9:13] for t in s1})                      # row bands captured
    vrows = -(-100 // nb)
    print(f"   viewport {tw}x{th}: {vcols} cols per screen -> {nb} x {ncb} tiles")
    assert nb in (-(-100 // ((th - 110) // 24)), -(-100 // ((th - 110) // 24 + 1))), nb
    assert len(s1) == nb * ncb and f"view-s01-r{nb:03d}-c{ncb:03d}.jpg" in s1 and len(s2) == 1, tiles
    m1 = Image.open(fm.parent / "Financial model.xlsx - sheet 1.jpg")
    m2 = Image.open(fm.parent / "Financial model.xlsx - sheet 2.jpg")
    exp_w = 40 + ncb * vcols * 100
    print("   mosaics:", m1.size, m2.size, "expected width about", exp_w)
    assert abs(m1.size[0] - exp_w) < 120 and 60 + 22 + 100 * 24 - 40 <= m1.size[1] < 60 + 22 + (nb + 0.2) * (th - 110), m1.size
    assert SPREADSHEET_LABELS, "transcription should label spreadsheet tiles"
    cap = store.dir / "Project Falcon" / "01 Corporate" / "Cap table 2026.xlsx"
    assert [f.name for f in cap.iterdir()] == ["view-s01-r001-c001.jpg"], list(cap.iterdir())

    # Every paged document must start at page 1 (pink background) and no view may be blurred.
    energies = []
    for d in store.docs().values():
        files = store.page_files(d["doc_id"])
        if not files or d["doc_id"].endswith(".xlsx"):
            continue
        r, g, b = Image.open(files[0]).convert("RGB").getpixel((40, 160))  # left side: the TOC pane must be closed
        assert abs(r - 0xff) < 12 and abs(g - 0xdd) < 12 and abs(b - 0xee) < 12, (d["doc_id"], (r, g, b))
        for f in files:
            e = ImageStat.Stat(Image.open(f).convert("L").filter(ImageFilter.FIND_EDGES)).mean[0]
            energies.append((e, f.name, d["doc_id"].rsplit("/", 1)[1]))
    energies.sort()
    print("lowest edge energies:", energies[:3], "highest:", energies[-1][0])
    assert energies[0][0] > 0.35 * energies[len(energies) // 2][0], "a blurred view was kept"
    # The long image must have the length of the real document (no overlaps, nothing missing).
    for path, n in TREE.items():
        if not isinstance(n, int) or not n or "Patent" in path:
            continue
        rel = path[len(mock_sharepoint.ROOT) - len("Project Falcon"):]
        img = store.dir / (rel + ".jpg")
        hh = Image.open(img).size[1]
        print(f"   stitched {img.name}: {hh}px for {n} page(s) of 904px")
        assert abs(hh - n * 904) <= 0.03 * n * 904 + 10, (img, hh, n * 904)

    # Second run: nothing re-read, files and summaries copied from the first run.
    print(rerun_log)
    print(f"   rerun took {rerun_secs:.0f}s")
    r2 = app.registry.get("Falcon rerun")
    c2 = r2.counts()
    print("   rerun counts", c2)
    assert c2.get("summarized") == 6 and c2.get("skipped") == 1 and c2.get("excluded") == 1, c2
    assert rerun_log.count("Already in the local copy") == 7 and "Reading /" not in rerun_log, rerun_log
    assert (r2.dir / "Project Falcon" / "Teaser.pdf.md").exists()
    assert (r2.dir / "Project Falcon" / "Teaser.pdf.jpg").exists()
    assert (r2.dir / "Project Falcon" / "03 Finance" / "Financial model.xlsx - sheet 1.jpg").exists()
    m1.crop((0, 0, 1600, 900)).save("/tmp/e2e_mosaic_corner.jpg")
    print(md)
    for f in sorted(store.dir.rglob("*")):
        print("  ", f.relative_to(store.dir))
    print((out / "structure.txt").read_text())
    shutil.copy(out / "report.html", "/tmp/e2e_report.html")
    shutil.copy(TMP / "panel.png", "/tmp/e2e_panel.png")
    print("E2E OK")
    sp.shutdown()


if __name__ == "__main__":
    main()
