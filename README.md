# Dataroom Mapper

Maps a **SharePoint data room** from your own logged-in Chrome session and gives you a quick
overview of it:

- the full **folder structure** (names, hierarchy, sizes, dates, links);
- a short **summary of each document**: type, due-diligence area, key points, key figures,
  red flags;
- an **overview of the whole room**: what it contains, key facts, gaps against a standard
  early-stage due-diligence list, inconsistencies, and questions for management.

It works in **view-only mode**. Documents are never downloaded. Each one is opened in
SharePoint's own browser viewer, and the extension pages through it (Page Down) and takes
screenshots. Claude then reads the screenshots. You log in yourself as usual, and the tool never
sees or stores your credentials.

```
 Chrome (your session)                         Your PC
 ┌──────────────────────────┐   localhost   ┌──────────────────────────┐   HTTPS   ┌────────────┐
 │ Extension                │ ────────────► │ Local app (Python)       │ ────────► │ Claude API │
 │ • lists folders (REST)   │  tree + page  │ • stores the run         │  page     └────────────┘
 │ • opens each doc in the  │  screenshots  │ • summarises each doc    │  images
 │   viewer, pages through  │               │ • writes report/CSV/tree │
 │   it, takes screenshots  │               │ • optional Google Sheet  │
 └──────────────────────────┘               └──────────────────────────┘
```

Keyboard and mouse events are sent **only to the viewer tab**, through Chrome's DevTools
protocol. Your own mouse and keyboard stay free while it runs.

## Install (Windows, once)

1. **Python 3.11 or later**: install it from python.org and tick *Add python.exe to PATH*.
2. **Get the code**: clone this repo (or download it as a ZIP and unzip it), for example to
   `C:\Users\yvesl\dataroom-mapper`.
3. **Start the app**: double-click `start.bat`. The first run sets up its Python environment.
   The window then shows:
   - the **access token** that the extension needs;
   - the **runs folder**: `C:\Temp\Dataroom Mapper` (change `runs_dir` in `config.json`);
   - whether Claude summaries are on.
4. **Claude API key**: open `%APPDATA%\DataroomMapper\config.json` and set
   `"anthropic_api_key": "sk-ant-..."`, or set the `ANTHROPIC_API_KEY` environment variable.
   Then restart `start.bat`. Without a key, the tool still captures the structure, but it does
   not summarise the documents.
5. **Chrome extension**: go to `chrome://extensions`, switch on *Developer mode*, click
   *Load unpacked* and select the `extension` folder. Pin the *Dataroom Mapper* icon.

## Use

1. Start the app (`start.bat`) and keep its window open.
2. In Chrome, log in to the data room as usual and open its **top folder**.
3. Click the Dataroom Mapper icon, then **Map this data room**. A control panel opens.
4. The first time only: paste the access token and click **Test connection**.
5. Check the detected *Site URL* and *Top folder*. Change the run name if you like.
6. Click **Start**:
   - The structure is listed first, which takes a few seconds.
   - Then each document opens in a separate Chrome window, one at a time. Keep that window open
     and preferably visible. Chrome shows a *"Dataroom Mapper started debugging this browser"*
     bar during capture. Clicking *Cancel* on that bar stops the run.
   - Summaries are written in the background while the remaining documents are read. Progress is
     visible at http://127.0.0.1:8765.
7. Click **Build report**. The results go to `<runs folder>\<run name>\output\`:
   - `report.html`: overview, clickable tree with a summary per document, and the inventory
     table (AAF style);
   - `inventory.csv`: one row per folder or file, with all summary fields. It opens in Google
     Sheets or Excel;
   - `structure.txt`: the indented folder tree;
   - `overview.md`: the room overview in Markdown.

   Next to `output`, the run folder holds **a copy of the data room's folder structure** with,
   for each document:
   - `<file name>.md`: summary plus the **full transcript** of the document (text, tables in
     Markdown, figures described in one line), in the document's own language;
   - `<file name>.jpg`: the **whole document as one long image**, rebuilt from the page views
     with the overlaps removed (very long documents are split into `-1.jpg`, `-2.jpg`…);
   - `<file name>\view-001.jpg …`: the captured page views.

   The long image and the page views are only kept if `"keep_images": true`. To rebuild the long
   images of an earlier run: `.venv\Scripts\python -m dataroom_mapper stitch "<run name>"`.

**Resume:** start again with the **same run name**. Documents that were already read are
skipped, and documents that failed are retried.

**Structure only:** untick *Read document content*.

## Settings

Set in the panel:

| Setting | Default | Notes |
|---|---|---|
| Max pages per document | 100 | Long documents stop at the limit, and this is noted in the report |
| Wait for viewer to load | 7 s | Raise it if Office Online viewers load slowly |
| Wait after each page turn | 1.5 s | |
| Pause between documents | 8 s (+0–50 % random) | The data room logs every view, so don't make it look like a robot |
| Max documents this run | 500 | |

Set in `%APPDATA%\DataroomMapper\config.json`:

| Key | Default | |
|---|---|---|
| `doc_model` | `claude-haiku-5-5` | Model for the per-document summaries |
| `report_model` | `claude-sonnet-5-5` | Model for the whole-room overview |
| `language` | `English` | Language of the summaries (e.g. `French`) |
| `keep_images` | `false` | Keep the page views next to each transcript (otherwise they're deleted once processed) |
| `transcribe` | `true` | Write the full transcript of each document; the summary is then made from it |
| `transcribe_model` | (= `doc_model`) | Model for transcription; use `claude-sonnet-5-5` for dense scans |
| `transcribe_batch` | 4 | Page views per transcription call |
| `max_images_per_doc` | 20 | Max screenshots for the summary when `transcribe` is off (the transcript uses them all) |
| `runs_dir` | see above | |
| `port`, `token` | 8765, random | |
| `google_client_secret` | empty | Path to an OAuth "Desktop app" client JSON, needed for `--gsheet` |

**Google Sheet export (optional):** run `pip install gspread` in the app's environment, set
`google_client_secret`, then run
`.venv\Scripts\python -m dataroom_mapper report "<run name>" --gsheet`.

Other commands:

- `python -m dataroom_mapper list`: list the runs.
- `python -m dataroom_mapper summarize "<run>"`: summarise documents that were captured but not
  yet summarised, for example after adding an API key.
- `python -m dataroom_mapper config`: show where the settings file is.

## Confidentiality and data-room etiquette

- The local app listens on `127.0.0.1` only, and every call needs the access token.
- Page screenshots are sent to the **Claude API** for summarising and then deleted locally,
  unless `keep_images` is on. Check that the NDA allows this kind of processing.
- The data room records every document you open. The pause between documents and the
  document limit keep the activity reasonable. Some data-room terms forbid automated access:
  check them before running.

## Limits (v0.1)

- **SharePoint / OneDrive for Business only.** Dropbox, Datasite, Intralinks and others would
  each need an adapter, planned next.
- **Excel:** only the first sheet, as displayed in Excel Online.
- **Slides:** Page Down moves through the slides.
- **Files that are not opened:** videos, archives (`.zip`) and other non-viewable types are
  listed but not opened.
- **Session timeouts:** if the SharePoint session expires during a run, the viewer shows a
  login page. Claude marks those documents as *unreadable*. Log in again and resume with the
  same run name.

## Tests

`tests/e2e_test.py` runs the real extension in Chromium against a mock SharePoint site
(`tests/mock_sharepoint.py`), with Claude replaced by a fake client. On Linux:

```
xvfb-run -a python3 tests/e2e_test.py
```
