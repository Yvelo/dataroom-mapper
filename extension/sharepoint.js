// SharePoint helpers. Functions named sp* are injected into the SharePoint tab with
// chrome.scripting.executeScript, so they must be self-contained (no outer variables).
// They run inside the user's logged-in page and only READ: folder listings and file
// metadata through the SharePoint REST API. Nothing is downloaded.

/* eslint-disable no-unused-vars */

// Runs in the page's MAIN world to read SharePoint's own page context.
function spProbeContext() {
  const c = window._spPageContextInfo || {};
  return {
    href: location.href,
    origin: location.origin,
    webAbsoluteUrl: c.webAbsoluteUrl || null,
    webServerRelativeUrl: c.webServerRelativeUrl || null,
    listUrl: c.listUrl || null,
    title: document.title,
  };
}

// Fallback when the page context is not available: ask SharePoint for the site URL.
async function spResolveWeb(origin, guessPath) {
  try {
    const r = await fetch(`${origin}${guessPath}/_api/contextinfo`, {
      method: 'POST',
      headers: { Accept: 'application/json;odata=nometadata' },
      credentials: 'include',
    });
    if (!r.ok) return null;
    const j = await r.json();
    return j.WebFullUrl || null;
  } catch (e) {
    return null;
  }
}

// Lists one folder (sub-folders and files). Runs in the SharePoint tab.
async function spListFolder(webUrl, folderPath) {
  const enc = encodeURIComponent(folderPath.replace(/'/g, "''"));
  const base = `${webUrl}/_api/web/GetFolderByServerRelativePath(decodedurl='${enc}')`;
  const headers = { Accept: 'application/json;odata=nometadata' };
  async function getAll(url) {
    const out = [];
    let next = url;
    let guard = 0;
    while (next && guard++ < 200) {
      const r = await fetch(next, { headers, credentials: 'include' });
      if (!r.ok) {
        const t = await r.text();
        throw new Error(`HTTP ${r.status} on ${folderPath}: ${t.slice(0, 200)}`);
      }
      const j = await r.json();
      out.push(...(j.value || []));
      next = j['odata.nextLink'] || j['@odata.nextLink'] || null;
    }
    return out;
  }
  try {
    const folders = await getAll(`${base}/Folders?$select=Name,ServerRelativeUrl,ItemCount,TimeLastModified`);
    const files = await getAll(`${base}/Files?$select=Name,ServerRelativeUrl,Length,TimeLastModified,TimeCreated,UniqueId`);
    return {
      folders: folders.map((f) => ({
        name: f.Name, path: f.ServerRelativeUrl, itemCount: f.ItemCount, modified: f.TimeLastModified,
      })),
      files: files.map((f) => ({
        name: f.Name, path: f.ServerRelativeUrl, size: Number(f.Length) || 0,
        modified: f.TimeLastModified, created: f.TimeCreated, uniqueId: f.UniqueId,
      })),
    };
  } catch (e) {
    return { error: String(e && e.message ? e.message : e) };
  }
}

// ---- Helpers used by the panel (not injected) ----

// Works out the top folder from a SharePoint document-library URL.
function spGuessRoot(href) {
  const u = new URL(href);
  const id = u.searchParams.get('id') || u.searchParams.get('RootFolder');
  if (id) return decodeURIComponent(id);
  const p = decodeURIComponent(u.pathname);
  const i = p.indexOf('/Forms/');
  if (i > 0) return p.slice(0, i);
  return '';
}

// Guesses the site path (/sites/x or /teams/x) from a server-relative folder path.
function spGuessSitePath(rootPath) {
  const m = rootPath.match(/^\/(sites|teams|personal)\/[^/]+/i);
  return m ? m[0] : '';
}

const OFFICE_EXT = ['doc', 'docx', 'docm', 'rtf', 'odt', 'xls', 'xlsx', 'xlsm', 'xlsb', 'ods', 'csv',
  'ppt', 'pptx', 'pptm', 'odp'];
const VIEWABLE_EXT = OFFICE_EXT.concat(['pdf', 'txt', 'md', 'png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff',
  'msg', 'eml', 'htm', 'html', 'json', 'xml']);

function spExt(name) {
  const i = name.lastIndexOf('.');
  return i > 0 ? name.slice(i + 1).toLowerCase() : '';
}

// URL that opens a file in SharePoint's browser viewer (view mode, never a download).
function spViewerUrl(origin, webUrl, file) {
  const ext = spExt(file.name);
  if (OFFICE_EXT.includes(ext) && ext !== 'csv' && file.uniqueId) {
    return `${webUrl}/_layouts/15/Doc.aspx?sourcedoc=%7B${file.uniqueId}%7D&action=view`;
  }
  const encPath = file.path.split('/').map(encodeURIComponent).join('/');
  return `${origin}${encPath}?web=1`;
}

if (typeof module !== 'undefined') {
  module.exports = { spGuessRoot, spGuessSitePath, spExt, spViewerUrl, VIEWABLE_EXT };
}
