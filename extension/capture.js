// View-only document reader. Opens each document in SharePoint's own browser viewer in a
// dedicated Chrome window, then "reads" it like a person would: screenshot, Page Down,
// screenshot... until the view stops changing. Keyboard and mouse events go only to that
// tab, through the Chrome DevTools protocol (chrome.debugger), so your own mouse and
// keyboard stay free. Nothing is downloaded.

/* eslint-disable no-unused-vars */
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Waits vary randomly around the configured value (-30 % to +40 %), like a person reading.
const jitter = (ms) => Math.round(ms * (0.7 + Math.random() * 0.7));

const SPREADSHEET_EXT = ['xlsx', 'xlsm', 'xls', 'xlsb', 'ods'];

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

// Does a spreadsheet screen hold data? Counts dark pixels (text, numbers, charts) in the grid
// area, leaving out the toolbars and headers at the top, the row numbers on the left and the
// sheet tabs at the bottom. An empty grid only has light grid lines.
async function hasData(b64) {
  const W = 640; const H = 400; // half resolution: a single line of small text still counts
  const g = await fingerprint(b64, W, H);
  let dark = 0;
  for (let y = Math.round(H * 0.16); y < Math.round(H * 0.92); y++) {
    for (let x = Math.round(W * 0.05); x < Math.round(W * 0.97); x++) {
      if (g[y * W + x] < 150) dark += 1;
    }
  }
  return dark >= 25;
}

function meanDiff(a, b) {
  let s = 0;
  for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]);
  return s / a.length;
}

function sameView(a, b) {
  return !!(a && b) && meanDiff(a, b) < 1.2; // mean grey-level difference, 0-255 scale
}

// Finds a dark side pane along the left edge of a screenshot (e.g. the "Table of contents" pane of
// the SharePoint PDF viewer), whatever the page's code looks like. Returns its box in screenshot
// pixels, or null. A pane is uniformly dark over most of the height, starts near the left edge and
// is between 180 px and 45 % of the width (a dark slide or page is wider and not at the edge).
async function findDarkPane(b64) {
  const blob = await (await fetch(`data:image/jpeg;base64,${b64}`)).blob();
  const bmp = await createImageBitmap(blob);
  const W = Math.round(bmp.width / 2); const H = Math.round(bmp.height / 2);
  const c = new OffscreenCanvas(W, H);
  const ctx = c.getContext('2d');
  ctx.drawImage(bmp, 0, 0, W, H);
  const d = ctx.getImageData(0, 0, W, H).data;
  const dark = (x, y) => { const i = 4 * (y * W + x); return 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2] < 50; };
  const y0 = Math.round(H * 0.2); const y1 = Math.round(H * 0.9);
  const colDark = (x) => { let n = 0; for (let y = y0; y < y1; y += 2) if (dark(x, y)) n += 1; return n / ((y1 - y0) / 2); };
  let x0 = -1;
  for (let x = 0; x < W * 0.06; x++) if (colDark(x) > 0.9) { x0 = x; break; }
  if (x0 < 0) return null;
  let x1 = x0;
  while (x1 < W * 0.5 && colDark(x1 + 1) > 0.9) x1 += 1;
  const width = (x1 - x0) * 2;
  if (width < 180 || width > bmp.width * 0.45) return null;
  // Top of the pane: first row, from the top, in the pane's own colour (viewer toolbars above it
  // are often dark too, but of a different shade).
  const luma = (x, y) => { const i = 4 * (y * W + x); return 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]; };
  const xa = x0 + Math.round((x1 - x0) * 0.3); const xb = x0 + Math.round((x1 - x0) * 0.7);
  const mids = [];
  for (let y = Math.round(H * 0.5); y < Math.round(H * 0.85); y += 3) for (let x = xa; x < xb; x += 3) mids.push(luma(x, y));
  mids.sort((p, q) => p - q);
  const paneLuma = mids[Math.floor(mids.length / 2)];
  const rowIsPane = (y) => { let n = 0; let t = 0; for (let x = xa; x < xb; x += 2) { t += 1; if (Math.abs(luma(x, y) - paneLuma) < 8) n += 1; } return t ? n / t : 0; };
  let top = 0;
  for (let y = 0; y < H * 0.4; y++) if (rowIsPane(y) > 0.8) { top = y; break; }
  return { left: x0 * 2, right: x1 * 2, top: top * 2, imageWidth: bmp.width };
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
    // Viewers often show the document inside a frame from another site, which Chrome runs in its
    // own process: attach to those frames too, so that scripts can reach their content.
    this.sessions = new Map();
    if (!this.onEvent) {
      this.onEvent = (source, method, params) => {
        if (source.tabId !== this.tabId || !this.sessions) return;
        if (method === 'Target.attachedToTarget') this.sessions.set(params.sessionId, params.targetInfo);
        if (method === 'Target.detachedFromTarget') this.sessions.delete(params.sessionId);
      };
      chrome.debugger.onEvent.addListener(this.onEvent);
    }
    try {
      await this.send('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: false, flatten: true });
    } catch (e) { this.log(`  embedded frames not reachable: ${e.message}`); }
  }

  async detach() {
    if (!this.attached) return;
    try { await chrome.debugger.detach({ tabId: this.tabId }); } catch (e) { /* ignore */ }
    this.attached = false;
    this.sessions = new Map();
  }

  sendTo(sessionId, method, params = {}, ms = 8000) {
    return withTimeout(chrome.debugger.sendCommand({ tabId: this.tabId, sessionId }, method, params), ms, method);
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
    await sleep(jitter(this.settleMs));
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

  // Takes screenshots until three in a row are identical, i.e. the viewer has finished loading and
  // sharpening (viewers first paint a blurry, low-resolution version, then refine it).
  async stableScreenshot(maxMs) {
    const t0 = Date.now();
    let prev = await this.screenshot();
    let prevFp = await fingerprint(prev, 240, 180);
    let same = 0; // a view counts as final after 3 identical screenshots in a row (~1.4 s)
    for (;;) {
      await sleep(700);
      const cur = await this.screenshot();
      const fp = await fingerprint(cur, 240, 180);
      const sizeRatio = cur.length / prev.length;
      if (meanDiff(fp, prevFp) < 0.4 && sizeRatio > 0.985 && sizeRatio < 1.015) {
        same += 1;
        if (same >= 2) return cur;
      } else {
        same = 0;
      }
      if (Date.now() - t0 > maxMs) {
        this.log('  view kept changing, taking it as it is');
        return cur;
      }
      prev = cur;
      prevFp = fp;
    }
  }

  // Viewers (e.g. the SharePoint PDF viewer for files with bookmarks) may open a side pane with
  // the table of contents, bookmarks or thumbnails, which hides part of the page. In every frame
  // of the viewer, click the toggle of such a pane when it is on, or else hide the pane itself.
  async closeSidePanes() {
    const script = `(() => {
      const words = /(table of contents|contents|inhaltsverzeichnis|sommaire|table des mati|outline|bookmark|lesezeichen|signets|thumbnail|miniatur|vignette|sidebar|side pane|navigation pane|seitenleiste|volet)/i;
      const closeWords = /(close|schlie|fermer|dismiss|chiudi|cerrar)/i;
      const label = (e) => [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('data-tooltip'), (e.innerText || '').slice(0, 60)].filter(Boolean).join(' ');
      const all = [];
      const collect = (root) => { for (const el of root.querySelectorAll('*')) { all.push(el); if (el.shadowRoot) collect(el.shadowRoot); } };
      collect(document);
      const visible = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
      const parentOf = (el) => el.parentElement || (el.getRootNode() && el.getRootNode().host) || null;
      const done = [];
      const result = () => ({ done, diag: [], url: location.host, size: innerWidth + 'x' + innerHeight });
      const closeIn = (pane) => {
        // The pane's own close button; never a button of the viewer's command bar (that one closes
        // the whole document, e.g. #closeCommand in the SharePoint viewer).
        const bs = [...pane.querySelectorAll('button, [role=button]')].filter((b) => visible(b)
          && b.getAttribute('role') !== 'menuitem' && b.id !== 'closeCommand' && b.getAttribute('role') !== 'tab');
        return bs.find((b) => closeWords.test(label(b)) || /^[\u00d7\u2715\u2716xX]$/.test((b.innerText || '').trim()));
      };
      // 0. A pane that is a dialog titled "Table of contents"... (SharePoint / OneDrive PDF viewer:
      //    role=dialog, aria-labelledby=outline-pane-title): click its own close button.
      for (const dlg of all) {
        if (!dlg.matches('[role=dialog], [role=complementary], aside, nav') || !visible(dlg)) continue;
        const ids = (dlg.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
        const title = ids.map((id) => { const t = (dlg.getRootNode().getElementById ? dlg.getRootNode().getElementById(id) : document.getElementById(id)); return t ? t.textContent : ''; }).join(' ') || dlg.getAttribute('aria-label') || '';
        if (!words.test(title)) continue;
        const b = closeIn(dlg);
        if (b) { b.click(); done.push('closed: ' + title.trim().slice(0, 40)); }
      }
      if (done.length) return result();
      // 1. A toolbar toggle that is switched on (aria-pressed / aria-expanded). Tabs (aria-selected)
      //    are left alone: inside a pane they switch its content, they do not close it.
      for (const b of all) {
        if (!b.matches('button, [role=button], [role=menuitemcheckbox]') || b.getAttribute('role') === 'tab') continue;
        const on = ['aria-pressed', 'aria-expanded', 'aria-checked'].some((a) => b.getAttribute(a) === 'true');
        if (on && words.test(label(b)) && visible(b)) { b.click(); done.push('closed: ' + label(b).trim().slice(0, 40)); }
      }
      if (done.length) return result();
      // 2. A side pane along the left edge whose title is "Table of contents", "Thumbnails"...:
      //    click its own close button (x), or else hide it. Titles are found from text nodes
      //    (also inside shadow roots), so a title next to its button is found too.
      const titles = [];
      const scanText = (root) => {
        const tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let n = tw.nextNode(); n; n = tw.nextNode()) {
          const t = (n.nodeValue || '').trim();
          if (t && t.length <= 40 && words.test(t) && n.parentElement) titles.push([n.parentElement, t]);
        }
      };
      scanText(document);
      for (const el of all) if (el.shadowRoot) scanText(el.shadowRoot);
      for (const [el, own] of titles) {
        if (!visible(el)) continue;
        let p = el; let pane = null;
        while (p && p !== document.body && p !== document.documentElement) {
          const r = p.getBoundingClientRect();
          if (r.left < 60 && r.width > 150 && r.width < innerWidth * 0.6 && r.height > innerHeight * 0.4) { pane = p; break; }
          p = parentOf(p);
        }
        if (!pane) continue;
        const pr = pane.getBoundingClientRect();
        const buttons = [];
        const gather = (root) => { for (const b of root.querySelectorAll('button, [role=button]')) { if (visible(b)) buttons.push(b); } for (const x of root.querySelectorAll('*')) if (x.shadowRoot) gather(x.shadowRoot); };
        gather(pane);
        const safe = buttons.filter((b) => b.getAttribute('role') !== 'menuitem' && b.id !== 'closeCommand' && b.getAttribute('role') !== 'tab');
        let close = safe.find((b) => closeWords.test(label(b)) || /^[\u00d7\u2715\u2716xX]$/.test((b.innerText || '').trim()));
        if (!close) {
          close = safe.filter((b) => { const r = b.getBoundingClientRect(); return r.top < pr.top + 90 && r.right > pr.right - 90 && r.width < 64; }).pop();
        }
        if (close) { close.click(); done.push('closed: ' + own); }
        else { pane.style.setProperty('display', 'none', 'important'); dispatchEvent(new Event('resize')); done.push('hidden: ' + own); }
        break;
      }
      // 3. Last resort: a navigation / aside element labelled like such a pane.
      if (!done.length) {
        for (const p of all) {
          if (!p.matches('nav, aside, [role=navigation], [role=complementary], [role=tree]')) continue;
          const r = p.getBoundingClientRect();
          if (words.test(label(p)) && r.left < 60 && r.width > 80 && r.height > innerHeight * 0.4 && r.width < innerWidth * 0.5) {
            p.style.setProperty('display', 'none', 'important'); dispatchEvent(new Event('resize')); done.push('hidden: ' + label(p).trim().slice(0, 40));
          }
        }
      }
      const diag = titles.slice(0, 5).map(([el, t]) => { const r = el.getBoundingClientRect(); return t + ' @' + Math.round(r.left) + ',' + Math.round(r.top) + (visible(el) ? '' : ' (hidden)'); });
      return { done, diag, url: location.host + location.pathname.slice(0, 40), size: innerWidth + 'x' + innerHeight };
    })()`;
    const closed = [];
    const seen = [];
    const run = async (send) => {
      const frames = [];
      const walk = (t) => { frames.push(t.frame.id); (t.childFrames || []).forEach(walk); };
      try { walk((await send('Page.getFrameTree')).frameTree); } catch (e) { /* not a page target */ }
      const contexts = [];
      for (const frameId of frames) {
        try { contexts.push((await send('Page.createIsolatedWorld', { frameId, worldName: 'dataroom-mapper' })).executionContextId); } catch (e) { /* gone */ }
      }
      if (!contexts.length) contexts.push(undefined); // default context of the target
      for (const contextId of contexts) {
        try {
          const params = { expression: script, returnByValue: true };
          if (contextId !== undefined) params.contextId = contextId;
          const r = await send('Runtime.evaluate', params);
          const v = r && r.result && r.result.value;
          if (v && Array.isArray(v.done)) { closed.push(...v.done); seen.push(v); }
        } catch (e) { /* frame not reachable */ }
      }
    };
    await run((m, p) => this.send(m, p, 8000));
    for (const sessionId of [...(this.sessions || new Map()).keys()]) {
      await run((m, p) => this.sendTo(sessionId, m, p));
    }
    if (closed.length) {
      this.log(`  side pane ${closed.join('; ')}`);
    } else if (!this.diagLogged) {
      // Describe what the viewer looks like, once per document, so that an unknown pane can be fixed.
      this.diagLogged = true;
      const parts = seen.map((v) => `${v.url} ${v.size}${v.diag.length ? ` [${v.diag.join(' | ')}]` : ''}`);
      this.log(`  viewer frames (${seen.length}, ${(this.sessions || new Map()).size} embedded): ${parts.join(' ;; ')}`.slice(0, 900));
    }
    return closed;
  }

  // Closes a side pane: first through the page's code, then, if a dark pane is still on screen,
  // with the visual fallback. Returns true when something was closed.
  async closePanes(w) {
    const viaCode = (await this.closeSidePanes()).length > 0;
    if (viaCode) {
      await sleep(900);
      if (!(await findDarkPane(await this.screenshot()))) return true;
      this.log('  the pane is still on screen: trying its close button by position');
    }
    return (await this.closeDarkPane(w)) || viaCode;
  }

  // Fallback when the page's code gave nothing: close a dark pane seen on screen by clicking the
  // close button (x) in its top-right corner, and check on a new screenshot that it is gone.
  async closeDarkPane(w) {
    const shot = await this.screenshot();
    const pane = await findDarkPane(shot);
    if (!pane) return false;
    const k = w / pane.imageWidth; // screenshot pixels -> page (CSS) pixels
    const x = Math.round(pane.right * k - 33);
    const y = Math.round(pane.top * k + 32);
    await this.click(x, y);
    await sleep(900);
    if (!(await findDarkPane(await this.screenshot()))) {
      this.log('  side pane closed (dark pane on the left, by its close button)');
      return true;
    }
    await this.key('Escape', 'Escape', 27);
    await sleep(600);
    if (!(await findDarkPane(await this.screenshot()))) {
      this.log('  side pane closed (dark pane on the left, with Escape)');
      return true;
    }
    this.log(`  a dark pane on the left could not be closed (clicked at ${x},${y})`);
    return false;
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
  async readDocument(url, onPage, shouldStop, ext = '') {
    if (!(await this.isOpen())) await this.open();
    await this.detach();
    await this.navigate(url);
    try {
      await this.attach();
      await this.send('Page.enable');
    } catch (e) {
      // A new window that never got painted can leave the debugger hanging: show it and retry.
      this.log(`  viewer not responding (${e.message}), bringing it to the front and retrying`);
      await this.detach();
      await chrome.windows.update(this.windowId, { state: 'normal', focused: true });
      await sleep(2000);
      await this.attach();
      await this.send('Page.enable');
    }
    await this.send('Emulation.setFocusEmulationEnabled', { enabled: true }).catch(() => {});

    const tab = await chrome.tabs.get(this.tabId);
    const { w, h } = await this.viewport();
    this.diagLogged = false;
    if (SPREADSHEET_EXT.includes(ext)) {
      const res = await this.readSpreadsheet(onPage, shouldStop, w, h);
      await this.detach();
      return { ...res, title: tab.title || '' };
    }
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

    // Wait until the viewer has fully rendered, close any table-of-contents pane, give the
    // document keyboard focus with a click, then go back to the first page before the first screenshot.
    await this.stableScreenshot(stableMax);
    if (await this.closePanes(w)) await this.stableScreenshot(stableMax);
    await this.click(Math.round(w / 2), Math.round(h * 0.55));
    await sleep(300);
    await this.goToStart(w, h);
    await sleep(jitter(this.pageWaitMs));
    if (await this.closePanes(w)) await sleep(800);
    await keep(await this.stableScreenshot(stableMax));

    let mode = 'key';
    let stalls = 0;
    while (pages < this.maxPages) {
      if (shouldStop && shouldStop()) break;
      if (mode === 'key') await this.pageDown();
      else await this.wheel(Math.round(w / 2), Math.round(h / 2), Math.round(h * 0.85));
      await sleep(jitter(this.pageWaitMs) + stalls * 1500);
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

  // ---- Spreadsheets (Excel for the web) ----
  // For each sheet: start at A1, scan the first band of rows to the right (Alt+Page Down) until
  // a screen has no data: that gives the width of the data. Then go down one screen at a time
  // (Home, Page Down) and scan the same width, until a whole band is empty. Then the next sheet
  // (Ctrl+Page Down). Each view is sent with its position: sheet, row band, column band.
  async readSpreadsheet(onPage, shouldStop, w, h) {
    const stableMax = Math.max(8000, this.settleMs * 2);
    const maxSheets = 40;
    const maxCols = 15;
    let pages = 0;
    let note = '';
    const turn = async () => sleep(jitter(this.pageWaitMs));
    const shot = async () => this.stableScreenshot(stableMax);
    const send = async (b64, sheet, row, col) => {
      await onPage(pages, b64, { sheet, row, col });
      pages += 1;
    };

    await this.stableScreenshot(stableMax);
    await this.click(Math.round(w / 2), Math.round(h * 0.55)); // focus the grid
    await sleep(300);

    let sheetsDone = 0;
    for (let sheet = 1; sheet <= maxSheets; sheet++) {
      if (shouldStop && shouldStop()) break;
      await this.key('Home', 'Home', 36, 2); // Ctrl+Home: cell A1
      await turn();
      let first = await shot();

      // First band: find how many screens to the right hold data.
      const band0 = [first];
      let prevFp = await fingerprint(first);
      for (let c = 1; c < maxCols; c++) {
        await this.key('PageDown', 'PageDown', 34, 1); // Alt+Page Down: one screen right
        await turn();
        const s = await shot();
        const fp = await fingerprint(s);
        if (sameView(fp, prevFp)) break; // cannot scroll further
        if (!(await hasData(s))) break; // past the data
        band0.push(s);
        prevFp = fp;
      }
      const ncols = band0.length;
      for (let c = 0; c < ncols && pages < this.maxPages; c++) await send(band0[c], sheet, 0, c);

      // Following bands of rows, same width.
      let bandFirstFp = await fingerprint(first);
      for (let r = 1; pages < this.maxPages; r++) {
        if (shouldStop && shouldStop()) break;
        await this.key('Home', 'Home', 36); // back to column A
        await this.key('PageDown', 'PageDown', 34); // one screen down
        await turn();
        const s0 = await shot();
        const fp0 = await fingerprint(s0);
        if (sameView(fp0, bandFirstFp)) break; // cannot scroll further
        bandFirstFp = fp0;
        const band = [s0];
        for (let c = 1; c < ncols; c++) {
          await this.key('PageDown', 'PageDown', 34, 1);
          await turn();
          band.push(await shot());
        }
        let any = false;
        for (const b of band) if (await hasData(b)) { any = true; break; }
        if (!any) break; // below the data
        for (let c = 0; c < band.length && pages < this.maxPages; c++) await send(band[c], sheet, r, c);
      }
      sheetsDone = sheet;
      if (pages >= this.maxPages) { note = `stopped at the ${this.maxPages}-view limit`; break; }

      // Next sheet: Ctrl+Page Down (Excel), else Ctrl+Alt+Page Down (some Excel for the web setups).
      await this.key('Home', 'Home', 36, 2);
      await turn();
      const before = await fingerprint(await shot());
      let moved = false;
      for (const mods of [2, 3]) {
        await this.key('PageDown', 'PageDown', 34, mods);
        await turn();
        const after = await fingerprint(await shot());
        if (!sameView(after, before)) { moved = true; break; }
      }
      if (!moved) break; // last sheet
    }
    return { pages, note: note || `${sheetsDone} sheet(s)` };
  }
}
