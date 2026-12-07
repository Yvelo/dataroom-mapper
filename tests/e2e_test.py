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
(TMP / "cfg" / "config.json").write_text(json.dumps({"token": "testtoken", "runs_dir": str(TMP / "runs"), "port": 8765}))

import mock_sharepoint  # noqa: E402
from dataroom_mapper.config import Config  # noqa: E402
from dataroom_mapper.server import App, make_handler  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SEEN_IMAGES: dict[str, int] = {}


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
        name = prompt.split("File name: ")[1].split("\n")[0]
        SEEN_IMAGES[name] = len(imgs)
        for c in imgs:  # images must be valid JPEGs
            assert base64.b64decode(c["source"]["data"])[:2] == b"\xff\xd8"
        js = {"document_type": "test doc", "title": name, "dd_area": "Other",
              "summary": f"{name} seen in {len(imgs)} views", "key_points": [], "key_figures": ["views: %d" % len(imgs)],
              "dates": [], "parties": [], "red_flags": [], "readability": "full", "coverage_note": ""}
        return type("M", (), {"content": [FakeBlock("```json\n" + json.dumps(js) + "\n```")]})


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
        wait_text(panel, "#log", "Done.", 240)
        log = panel.text_content("#log")
        panel.click("#report")
        wait_text(panel, "#log", "Report ready", 60)
        log = panel.text_content("#log")
        panel.screenshot(path=str(TMP / "panel.png"), full_page=True)
        ctx.close()

    print(log)
    store = app.registry.get("Falcon test")
    counts = store.counts()
    print("counts", counts)
    print("images per doc", SEEN_IMAGES)
    expected = {k.rsplit("/", 1)[1]: v for k, v in mock_sharepoint.TREE.items() if v}
    assert counts["folders"] == 4 and counts["files"] == 6, counts
    assert counts.get("summarized") == 5 and counts.get("skipped") == 1, counts
    for name, n in expected.items():
        assert SEEN_IMAGES.get(name, 0) >= n, (name, SEEN_IMAGES.get(name), n)
    out = store.dir / "output"
    rep = (out / "report.html").read_text(encoding="utf-8")
    assert "Pitch deck O&#x27;Neil &amp; co.pptx" in rep and "test overview" in rep
    assert not any(store.page_files(d) for d in store.docs()), "images should be deleted after summary"
    print((out / "structure.txt").read_text())
    shutil.copy(out / "report.html", "/tmp/e2e_report.html")
    shutil.copy(TMP / "panel.png", "/tmp/e2e_panel.png")
    print("E2E OK")
    sp.shutdown()


if __name__ == "__main__":
    main()
