// View-only document reader. Opens each document in SharePoint's own browser viewer in a
// dedicated Chrome window, then "reads" it like a person would: screenshot, Page Down,
// screenshot... until the view stops changing. Keyboard and mouse events go only to that
// tab, through the Chrome DevTools protocol (chrome.debugger), so your own mouse and
// keyboard stay free. Nothing is downloaded.

/* eslint-disable no-unused-vars */
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function withTimeout(promise, ms, label) {
  let t;
  return Promise.race([
    promise,
    new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${label} timed out`)), ms); }),
  ]).finally(() => clearTimeout(t));
}

// Grey thumbnail used to compare screenshots. Small (64x48) to tell whether two views show the
// same part of the document; larger (240x180) to tell whether a view is still sharpening.
async function fingerprint(b64, W = 64, H = 48) {
  const blob = await (await fetch(`data:image/jpeg;base64,${b64}`)).blob();
  const bmp = await createImageBitmap(blob);
  const c = new OffscreenCanvas(W, H);
  const ctx = c.getContext('2d');
  ctx.drawImage(bmp, 0, 0, W, H);
  const d = ctx.getImageData(0, 0, W, H).data;
  const g = new Float32Array(W * H);
  for (let i = 0; i < W * H; i++) g[i] = 0.299 * d[4 * i] + 0.587 * d[4 * i + 1] + 0.114 * d[4 * i + 2];
  return g;
}

function meanDiff(a, b) {
  let s = 0;
  for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]);
  return s / a.length;
}

function sameView(a, b) {
  return !!(a && b) && meanDiff(a, b) < 1.2; // mean grey-level difference, 0-255 scale
}

class ViewerCapture {
  constructor(opts) {
    this.settleMs = (opts.settle || 7) * 1000;
    this.pageWaitMs = (opts.pageWait || 1.5) * 1000;
    this.maxPages = opts.maxPages || 20;
    this.width = opts.width || 1400;
    this.height = opts.height || 1000;
    this.log = opts.log || (() => {});
    this.windowId = null;
    this.tabId = null;
    this.attached = false;
  }

  async open() {
    const w = await chrome.windows.create({
      url: 'about:blank', type: 'normal', width: this.width, height: this.height, focused: false,
    });
    this.windowId = w.id;
    this.tabId = w.tabs[0].id;
  }

  async close() {
    await this.detach();
    if (this.windowId != null) {
      try { await chrome.windows.remove(this.windowId); } catch (e) { /* already closed */ }
    }
    this.windowId = null;
    this.tabId = null;
  }

  async isOpen() {
    if (this.tabId == null) return false;
    try { await chrome.tabs.get(this.tabId); return true; } catch (e) { return false; }
  }

  async attach() {
    if (this.attached) return;
    try {
      await withTimeout(chrome.debugger.attach({ tabId: this.tabId }, '1.3'), 20000, 'debugger attach');
    } catch (e) {
      if (!String(e.message || e).includes('Already attached')) throw e;
    }
    this.attached = true;
  }

  async detach() {
    if (!this.attached) return;
    try { await chrome.debugger.detach({ tabId: this.tabId }); } catch (e) { /* ignore */ }
    this.attached = false;
  }

  send(method, params = {}, ms = 20000) {
    return withTimeout(chrome.debugger.sendCommand({ tabId: this.tabId }, method, params), ms, method);
  }

  async navigate(url) {
    await chrome.tabs.update(this.tabId, { url });
    const t0 = Date.now();
    await sleep(500);
    for (;;) {
      const tab = await chrome.tabs.get(this.tabId);
      if (tab.status === 'complete' && tab.url && tab.url !== 'about:blank') break;
      if (Date.now() - t0 > 60000) { this.log('  page still loading after 60 s, reading it anyway'); break; }
      await sleep(500);
    }
    await sleep(this.settleMs);
  }

  async screenshot() {
    const shoot = () => this.send('Page.captureScreenshot', { format: 'jpeg', quality: 75, fromSurface: true }, 15000);
    try {
      return (await shoot()).data;
    } catch (e) {
      // A fully covered window may stop painting: bring it forward once and retry.
      this.log('  viewer window not painting, bringing it to the front');
      await chrome.windows.update(this.windowId, { state: 'normal', focused: true });
      await this.send('Page.bringToFront');
      await sleep(1500);
      return (await shoot()).data;
    }
  }

  async viewport() {
    const m = await this.send('Page.getLayoutMetrics');
    const v = m.cssVisualViewport || m.visualViewport || m.layoutViewport;
    return { w: Math.round(v.clientWidth), h: Math.round(v.clientHeight) };
  }

  async click(x, y) {
    await this.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
    await this.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
    await this.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
  }

  async pageDown() {
    const k = { key: 'PageDown', code: 'PageDown', windowsVirtualKeyCode: 34, nativeVirtualKeyCode: 34 };
    await this.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...k });
    await this.send('Input.dispatchKeyEvent', { type: 'keyUp', ...k });
  }

  async wheel(x, y, dy) {
    await this.send('Input.dispatchMouseEvent', { type: 'mouseWheel', x, y, deltaX: 0, deltaY: dy });
  }

  // Reads one document. onPage(index, base64Jpeg) is called for every distinct view.
  // Returns { pages, title, note }.
  // Takes screenshots until two in a row are identical, i.e. the viewer has finished loading and
  // sharpening (viewers first paint a blurry, low-resolution version, then refine it).
  async stableScreenshot(maxMs) {
    const t0 = Date.now();
    let prev = await this.screenshot();
    let prevFp = await fingerprint(prev, 240, 180);
    for (;;) {
      await sleep(700);
      const cur = await this.screenshot();
      const fp = await fingerprint(cur, 240, 180);
      const sizeRatio = cur.length / prev.length;
      if (meanDiff(fp, prevFp) < 0.4 && sizeRatio > 0.985 && sizeRatio < 1.015) return cur;
      if (Date.now() - t0 > maxMs) {
        this.log('  view kept changing, taking it as it is');
        return cur;
      }
      prev = cur;
      prevFp = fp;
    }
  }

  async key(key, code, vk, modifiers = 0) {
    const k = { key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers };
    await this.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...k });
    await this.send('Input.dispatchKeyEvent', { type: 'keyUp', ...k });
  }

  // Back to the first page, whatever position the viewer restored ("pick up where you left off").
  async goToStart(w, h) {
    await this.key('Home', 'Home', 36, 2); // Ctrl+Home
    await this.key('Home', 'Home', 36);
    await this.send('Input.dispatchMouseEvent', {
      type: 'mouseWheel', x: Math.round(w / 2), y: Math.round(h / 2), deltaX: 0, deltaY: -100000,
    });
    try {
      await this.send('Runtime.evaluate', { expression: 'window.scrollTo(0, 0)' });
    } catch (e) { /* not essential */ }
  }

  // Reads one document. onPage(index, base64Jpeg) is called for every distinct view.
  // Returns { pages, title, note }.
  async readDocument(url, onPage, shouldStop) {
    if (!(await this.isOpen())) await this.open();
    await this.detach();
    await this.navigate(url);
    await this.attach();
    await this.send('Page.enable');
    await this.send('Emulation.setFocusEmulationEnabled', { enabled: true }).catch(() => {});

    const tab = await chrome.tabs.get(this.tabId);
    const { w, h } = await this.viewport();
    const stableMax = Math.max(8000, this.settleMs * 2);
    let pages = 0;
    let last = null;
    const keep = async (b64) => {
      const fp = await fingerprint(b64);
      if (sameView(fp, last)) return false;
      last = fp;
      await onPage(pages, b64);
      pages += 1;
      return true;
    };

    // Wait until the viewer has fully rendered, give the document keyboard focus with a click,
    // then go back to the first page before the first screenshot.
    await this.stableScreenshot(stableMax);
    await this.click(Math.round(w / 2), Math.round(h * 0.55));
    await sleep(300);
    await this.goToStart(w, h);
    await sleep(this.pageWaitMs);
    await keep(await this.stableScreenshot(stableMax));

    let mode = 'key';
    let stalls = 0;
    while (pages < this.maxPages) {
      if (shouldStop && shouldStop()) break;
      if (mode === 'key') await this.pageDown();
      else await this.wheel(Math.round(w / 2), Math.round(h / 2), Math.round(h * 0.85));
      await sleep(this.pageWaitMs + stalls * 1500);
      const changed = await keep(await this.stableScreenshot(stableMax));
      if (changed) { stalls = 0; continue; }
      if (mode === 'key' && pages <= 1) { mode = 'wheel'; continue; } // Page Down ignored: try the wheel
      stalls += 1;
      if (stalls >= 2) break; // end of document
    }
    await this.detach();
    let note = '';
    if (pages >= this.maxPages) note = `stopped at the ${this.maxPages}-page limit`;
    return { pages, title: tab.title || '', note };
  }
}
