/* global spProbeContext, spResolveWeb, spListFolder, spGuessRoot, spGuessSitePath, spExt, spViewerUrl,
   VIEWABLE_EXT, ViewerCapture, sleep */

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const sourceTabId = Number(params.get('tab'));
const SETTINGS = ['server', 'token', 'maxPages', 'settle', 'pageWait', 'docDelay', 'maxDocs', 'exclude'];

const state = {
  running: false, paused: false, stop: false, runId: null, capture: null,
  folders: 0, files: 0, read: 0, skipped: 0, errors: 0, local: 0, excluded: 0,
};

function log(msg) {
  const el = $('log');
  const t = new Date().toLocaleTimeString();
  el.textContent += `[${t}] ${msg}\n`;
  el.scrollTop = el.scrollHeight;
}

function refreshStats(done, total) {
  $('nFolders').textContent = state.folders;
  $('nFiles').textContent = state.files;
  $('nRead').textContent = state.read;
  $('nSkipped').textContent = state.skipped;
  $('nErrors').textContent = state.errors;
  $('nLocal').textContent = state.local;
  $('nExcluded').textContent = state.excluded;
  if (total) { $('progress').max = total; $('progress').value = done; }
}

const SETTINGS_VERSION = 2;

async function loadSettings() {
  const s = await chrome.storage.local.get(SETTINGS.concat(['lastRunId', 'settingsVersion']));
  if ((s.settingsVersion || 1) < SETTINGS_VERSION) {
    delete s.maxPages; // new default: 100 pages per document
    await chrome.storage.local.remove('maxPages');
    await chrome.storage.local.set({ settingsVersion: SETTINGS_VERSION });
  }
  for (const k of SETTINGS) if (s[k] !== undefined && s[k] !== '') $(k).value = s[k];
  state.runId = s.lastRunId || null;
}

async function saveSettings() {
  const o = {};
  for (const k of SETTINGS) o[k] = $(k).value.trim();
  await chrome.storage.local.set(o);
}

async function api(path, body) {
  const server = $('server').value.trim().replace(/\/$/, '');
  const r = await fetch(`${server}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${$('token').value.trim()}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}

async function inTab(func, args = [], world = 'ISOLATED') {
  const [res] = await chrome.scripting.executeScript({ target: { tabId: sourceTabId }, func, args, world });
  return res ? res.result : null;
}

async function detect() {
  try {
    const tab = await chrome.tabs.get(sourceTabId);
    $('source').textContent = tab.title || tab.url;
    const info = await inTab(spProbeContext, [], 'MAIN');
    const root = spGuessRoot(info.href);
    let web = info.webAbsoluteUrl;
    if (!web) web = await inTab(spResolveWeb, [info.origin, spGuessSitePath(root)]);
    if (!web) web = info.origin + spGuessSitePath(root);
    $('webUrl').value = web;
    $('rootPath').value = root;
    const leaf = root.split('/').filter(Boolean).pop() || 'Data room';
    $('runName').value = `${leaf} ${new Date().toISOString().slice(0, 10)}`;
    if (!root) log('Could not work out the top folder from this page: open the folder itself in SharePoint, or type its path.');
    else log(`Detected site ${web} and top folder ${root}`);
  } catch (e) {
    log(`Detection failed: ${e.message}. Is the source tab still open?`);
  }
}

async function waitWhilePaused() {
  while (state.paused && !state.stop) await sleep(500);
}

async function listTree(runId, webUrl, rootPath) {
  const rootName = rootPath.split('/').filter(Boolean).pop() || rootPath;
  await api(`/api/runs/${runId}/nodes`, { nodes: [{ id: rootPath, parent_id: null, kind: 'folder', name: rootName, path: rootPath, depth: 0 }] });
  state.folders = 1;
  const queue = [{ path: rootPath, depth: 0 }];
  const files = [];
  while (queue.length && !state.stop) {
    await waitWhilePaused();
    const { path, depth } = queue.shift();
    const res = await inTab(spListFolder, [webUrl, path]);
    if (!res || res.error) {
      state.errors += 1;
      log(`Cannot list ${path}: ${res ? res.error : 'no answer from the SharePoint tab'}`);
      refreshStats();
      continue;
    }
    const nodes = [];
    for (const f of res.folders) {
      if (depth === 0 && f.name === 'Forms') continue; // SharePoint's internal library folder
      nodes.push({ id: f.path, parent_id: path, kind: 'folder', name: f.name, path: f.path, modified: f.modified, depth: depth + 1 });
      queue.push({ path: f.path, depth: depth + 1 });
    }
    for (const f of res.files) {
      const node = {
        id: f.path, parent_id: path, kind: 'file', name: f.name, path: f.path, size: f.size,
        modified: f.modified, ext: spExt(f.name), depth: depth + 1,
        url: spViewerUrl(new URL(webUrl).origin, webUrl, f), unique_id: f.uniqueId,
      };
      nodes.push(node);
      files.push(node);
    }
    if (nodes.length) await api(`/api/runs/${runId}/nodes`, { nodes });
    state.folders += nodes.filter((n) => n.kind === 'folder').length;
    state.files += res.files.length;
    refreshStats();
    log(`Listed ${path}: ${res.folders.length} folders, ${res.files.length} files`);
  }
  return files;
}

// Keyword of the exclusion list found in the document's path below the top folder, or null.
function exclusionMatch(path, rootPath) {
  const rel = path.startsWith(rootPath) ? path.slice(rootPath.length) : path;
  const hay = rel.toLowerCase();
  for (const k of $('exclude').value.split(';').map((x) => x.trim()).filter(Boolean)) {
    if (hay.includes(k.toLowerCase())) return k;
  }
  return null;
}

async function readDocuments(runId, files, alreadyDone, rootPath) {
  const maxDocs = Number($('maxDocs').value) || 500;
  const docDelay = Number($('docDelay').value) || 0;
  files.sort((a, b) => a.path.localeCompare(b.path));
  state.capture = new ViewerCapture({
    settle: Number($('settle').value), pageWait: Number($('pageWait').value),
    maxPages: Number($('maxPages').value), log,
  });
  let opened = 0;
  let i = 0;
  try {
    for (const f of files) {
      i += 1;
      refreshStats(i - 1, files.length);
      if (state.stop) break;
      await waitWhilePaused();
      const rule = exclusionMatch(f.path, rootPath);
      if (!rule && alreadyDone.has(f.id)) { state.read += 1; continue; }
      if (rule) {
        await api(`/api/runs/${runId}/doc_done`, { doc_id: f.id, status: 'excluded', pages: 0, note: `excluded: name or folder contains "${rule}"` });
        state.excluded += 1;
        log(`Excluded ${f.path} ("${rule}")`);
        continue;
      }
      const known = await api(`/api/runs/${runId}/known`, { doc_id: f.id, modified: f.modified || '' });
      if (known.known) {
        state.local += 1;
        log(`Already in the local copy: ${f.path}${known.from_run ? ` (run "${known.from_run}")` : ''}`);
        continue;
      }
      if (!VIEWABLE_EXT.includes(f.ext)) {
        await api(`/api/runs/${runId}/doc_done`, { doc_id: f.id, status: 'skipped', pages: 0, note: `.${f.ext || '?'} files are not opened` });
        state.skipped += 1;
        continue;
      }
      if (opened >= maxDocs) { log(`Reached the limit of ${maxDocs} documents for this run.`); break; }
      if (opened > 0 && docDelay > 0) await sleep(docDelay * 1000 * (1 + Math.random() * 0.5));
      if (state.stop) break;
      opened += 1;
      log(`Reading ${f.path}`);
      for (let attempt = 1; attempt <= 2; attempt++) {
        try {
          const res = await state.capture.readDocument(f.url, async (index, b64, tile) => {
            await api(`/api/runs/${runId}/pages`, { doc_id: f.id, index, image_b64: b64, mime: 'image/jpeg', tile: tile || null });
          }, () => state.stop, f.ext);
          await api(`/api/runs/${runId}/doc_done`, {
            doc_id: f.id, status: res.pages ? 'captured' : 'error', pages: res.pages,
            note: res.note || (res.pages ? '' : 'nothing captured'), viewer_title: res.title,
          });
          if (res.pages) state.read += 1; else state.errors += 1;
          log(`  ${res.pages} view(s) captured${res.note ? ` (${res.note})` : ''}`);
          break;
        } catch (e) {
          await state.capture.close(); // the next attempt starts in a fresh viewer window
          if (attempt === 1 && !state.stop) { log(`  error: ${e.message}, trying once more`); continue; }
          state.errors += 1;
          log(`  error: ${e.message}`);
          await api(`/api/runs/${runId}/doc_done`, { doc_id: f.id, status: 'error', pages: 0, note: e.message }).catch(() => {});
        }
      }
      refreshStats(i, files.length);
    }
  } finally {
    await state.capture.close();
    state.capture = null;
  }
  refreshStats(files.length, files.length);
}

async function start() {
  await saveSettings();
  const webUrl = $('webUrl').value.trim().replace(/\/$/, '');
  const rootPath = $('rootPath').value.trim().replace(/\/$/, '');
  if (!webUrl || !rootPath) { log('Site URL and top folder are needed.'); return; }
  Object.assign(state, {
    running: true, paused: false, stop: false, folders: 0, files: 0, read: 0, skipped: 0, errors: 0, local: 0, excluded: 0,
  });
  setButtons();
  try {
    const run = await api('/api/runs', {
      name: $('runName').value.trim() || rootPath, web_url: webUrl, root_path: rootPath,
      source_url: (await chrome.tabs.get(sourceTabId)).url,
    });
    state.runId = run.run_id;
    await chrome.storage.local.set({ lastRunId: run.run_id });
    log(`Run "${run.run_id}" started${run.done.length ? ` (resuming: ${run.done.length} documents already read)` : ''}`);
    const files = await listTree(run.run_id, webUrl, rootPath);
    log(`Structure captured: ${state.folders} folders, ${state.files} files.`);
    if ($('readContent').checked && !state.stop) {
      await readDocuments(run.run_id, files, new Set(run.done), rootPath);
      log('Reading finished. Summaries are written by the local app as documents come in.');
    }
    await api(`/api/runs/${run.run_id}/finish`, {});
    log('Done. Click "Build report" once the app shows all summaries are ready.');
  } catch (e) {
    log(`Stopped: ${e.message}`);
  } finally {
    state.running = false;
    setButtons();
  }
}

async function buildReport() {
  if (!state.runId) { log('No run yet.'); return; }
  try {
    await saveSettings();
    await api(`/api/runs/${state.runId}/report`, {});
    log('Report requested. The app waits for pending summaries, then writes the overview.');
    for (let k = 0; k < 600; k++) {
      await sleep(3000);
      const s = await api(`/api/runs/${state.runId}/status`);
      if (s.report_status === 'ready') { log(`Report ready: ${s.report_path}`); return; }
      if (s.report_status === 'error') { log(`Report failed: ${s.report_error}`); return; }
    }
  } catch (e) {
    log(`Report failed: ${e.message}`);
  }
}

function setButtons() {
  $('start').disabled = state.running;
  $('pause').disabled = !state.running;
  $('stop').disabled = !state.running;
  $('pause').textContent = state.paused ? 'Resume' : 'Pause';
}

chrome.debugger.onDetach.addListener((source, reason) => {
  if (state.capture && source.tabId === state.capture.tabId) {
    state.capture.attached = false;
    if (reason === 'canceled_by_user') { state.stop = true; log('Capture cancelled from Chrome\'s debugging bar: stopping.'); }
  }
});

$('test').onclick = async () => {
  await saveSettings();
  try {
    const j = await api('/api/ping');
    $('testResult').textContent = `Connected to Dataroom Mapper ${j.version}${j.claude ? '' : ' (no Claude API key set: content will not be summarised)'}`;
  } catch (e) {
    $('testResult').textContent = `Not connected: ${e.message}`;
  }
};
$('detect').onclick = detect;
$('start').onclick = start;
$('pause').onclick = () => { state.paused = !state.paused; setButtons(); log(state.paused ? 'Paused.' : 'Resumed.'); };
$('stop').onclick = () => { state.stop = true; state.paused = false; log('Stopping after the current document…'); };
$('report').onclick = buildReport;

(async () => {
  const v = chrome.runtime.getManifest().version;
  document.querySelector('h1').textContent = `Dataroom Mapper ${v}`;
  document.title = `Dataroom Mapper ${v}`;
  await loadSettings();
  if (sourceTabId) await detect();
  else log('Open this panel from the extension button while on a SharePoint folder.');
})();
