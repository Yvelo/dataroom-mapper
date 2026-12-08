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

## Start or update (every time)

Stop the app first if it is running (Ctrl+C in its window), then in PowerShell:

```powershell
cd C:\Users\yvesl\dataroom-mapper
git pull
.\start.bat
```

`git pull` fetches the latest version, and `start.bat` installs any new library and starts the
app. If `git pull` brought a new version, also click the reload arrow ⟳ of *Dataroom Mapper* in
`chrome://extensions`; the version number shown there and in the panel title must match the one
in the app's window.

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
   - for spreadsheets, `<file name> - sheet 1.jpg`, `- sheet 2.jpg`…: **one image per sheet,
     in both directions**, with the column letters along the top and the row numbers on the left;
   - excluded documents get a short `<file name>.md` saying they were not scanned.

   Only the `.md` and the consolidated `.jpg` are kept: the page-by-page views are deleted once a
   document is processed (set `"keep_page_views": true` to keep them, e.g. for debugging).

**Spreadsheets (Excel for the web):** every sheet is read in two directions. On each sheet the
first band of rows is scanned to the right (Alt+Page Down) until a screen holds no data; that
width is then used for every following band of rows (Home, Page Down), until a band is empty.
Then the next sheet (Ctrl+Page Down). Claude rebuilds each sheet as Markdown tables in the
transcript.

**Already in the local copy:** before opening a document, the app checks whether it was already
read, in this run or an earlier run of the same SharePoint site, and has not been modified in
the data room since. If so it is not opened again: its `.md`, its `.jpg` and its summary are
copied from the earlier run. A document modified since is read again.

**Excluded documents:** documents whose name or folder contains one of the *Exclude* keywords
(default: `Patent; Licence Agreement; License Agreement; Licensing; Lizenz; Commercial Contract`)
are never opened and nothing from them is stored. They are listed in the report and inventory
as *excluded*, and get a placeholder `.md` in the local copy, so later runs skip them too.

**Read a document again:** delete its `.md` in the local copy (and its `.jpg`), then scan again
with the same run name; or use `cleanup --rescan-name` (see below). If an earlier run of the same
site still holds that document, its files are copied back from there instead.

**Resume:** start again with the **same run name**. Documents that were already read are
skipped, and documents that failed are retried.

**Structure only:** untick *Read document content*.

## Settings

Set in the panel:

| Setting | Default | Notes |
|---|---|---|
| Max pages per document | 100 | Views per document (spreadsheet screens included); the limit is noted in the report |
| Wait for viewer to load | 7 s | Raise it if Office Online viewers load slowly. Varies at random from −30 % to +40 % each time |
| Wait after each page turn | 1.5 s | Same random variation. A view is only kept once three screenshots in a row are identical (fully loaded, sharp) |
| Exclude | see above | Keywords, separated by `;`, not case-sensitive, matched on folder and file names |
| Pause between documents | 8 s (+0–50 % random) | The data room logs every view, so don't make it look like a robot |
| Max documents this run | 500 | |

Set in `%APPDATA%\DataroomMapper\config.json`:

| Key | Default | |
|---|---|---|
| `doc_model` | `claude-haiku-5-5` | Model for the per-document summaries |
| `report_model` | `claude-sonnet-5-5` | Model for the whole-room overview |
| `language` | `English` | Language of the summaries (e.g. `French`) |
| `keep_page_views` | `false` | Keep the page-by-page views (otherwise only the `.md` and the consolidated `.jpg` are kept) |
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
- `python -m dataroom_mapper cleanup --views --rescan-excel [--rescan-ext pdf docx …] [--rescan-name "text" …] [--run "<run>"] [--dry-run]`:
  delete the page-by-page views left by earlier versions, and/or delete the `.md` and `.jpg` of
  spreadsheets (or of the file types given, or of the documents whose name contains the text given) and forget them, so the next scan reads them again
  (all runs unless `--run` is given; excluded documents are left as they are). Stop the app first.

## Confidentiality and data-room etiquette

- The local app listens on `127.0.0.1` only, and every call needs the access token.
- Page screenshots are sent to the **Claude API** for transcription and summary. Locally, only the
  transcript (`.md`) and the consolidated image (`.jpg`) are kept. Check that the NDA allows this
  kind of processing, and use the *Exclude* keywords for documents that must not leave the room.
- The data room records every document you open. The pause between documents and the
  document limit keep the activity reasonable. Some data-room terms forbid automated access:
  check them before running.

## Limits (v0.2)

- **SharePoint / OneDrive for Business only.** Dropbox, Datasite, Intralinks and others would
  each need an adapter, planned next.
- **Excel:** every sheet is read, but a sheet whose data starts far from A1, or with large empty
  gaps, may be read only up to the first empty screen.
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
