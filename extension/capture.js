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

// Small grey thumbnail used to tell whether two screenshots show the same thing.
async function fingerprint(b64) {
  const blob = await (await fetch(`data:image/jpeg;base64,${b64}`)).blob();
  const bmp = await createImageBitmap(blob);
  const W = 64; const H = 48;
  const c = new OffscreenCanvas(W, H);
  const ctx = c.getContext('2d');
  ctx.drawImage(bmp, 0, 0, W, H);
  const d = ctx.getImageData(0, 0, W, H).data;
  const g = new Float32Array(W * H);
  for (let i = 0; i < W * H; i++) g[i] = 0.299 * d[4 * i] + 0.587 * d[4 * i + 1] + 0.114 * d[4 * i + 2];
  return g;
}

function sameView(a, b) {
  if (!a || !b) return false;
  let s = 0;
  for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]);
  return s / a.length < 1.2; // mean grey-level difference, 0-255 scale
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
  async readDocument(url, onPage, shouldStop) {
    if (!(await this.isOpen())) await this.open();
    await this.detach();
    await this.navigate(url);
    await this.attach();
    await this.send('Page.enable');

    const tab = await chrome.tabs.get(this.tabId);
    const { w, h } = await this.viewport();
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

    await keep(await this.screenshot());

    // Give the document keyboard focus. In slide viewers this may also advance a slide,
    // which is fine: a changed view is simply kept as the next page.
    await this.click(Math.round(w / 2), Math.round(h * 0.55));
    await sleep(this.pageWaitMs);
    await keep(await this.screenshot());

    let mode = 'key';
    let stalls = 0;
    while (pages < this.maxPages) {
      if (shouldStop && shouldStop()) break;
      if (mode === 'key') await this.pageDown();
      else await this.wheel(Math.round(w / 2), Math.round(h / 2), Math.round(h * 0.85));
      await sleep(this.pageWaitMs + stalls * 1500);
      const changed = await keep(await this.screenshot());
      if (changed) { stalls = 0; continue; }
      if (mode === 'key' && pages <= 2) { mode = 'wheel'; continue; } // Page Down ignored: try the wheel
      stalls += 1;
      if (stalls >= 2) break; // end of document
    }
    await this.detach();
    let note = '';
    if (pages >= this.maxPages) note = `stopped at the ${this.maxPages}-page limit`;
    return { pages, title: tab.title || '', note };
  }
}
