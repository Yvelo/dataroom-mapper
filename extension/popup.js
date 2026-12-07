(async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const where = document.getElementById('where');
  const btn = document.getElementById('map');
  let ok = false;
  try {
    const u = new URL(tab.url);
    ok = u.hostname.endsWith('.sharepoint.com') || u.hostname === 'localhost' || u.hostname === '127.0.0.1';
    where.textContent = ok ? `SharePoint page: ${decodeURIComponent(u.pathname).slice(0, 80)}`
                           : 'This tab is not a SharePoint page.';
  } catch (e) {
    where.textContent = 'This tab is not a SharePoint page.';
  }
  btn.disabled = !ok;
  btn.onclick = async () => {
    await chrome.tabs.create({ url: chrome.runtime.getURL(`panel.html?tab=${tab.id}`) });
    window.close();
  };
})();
