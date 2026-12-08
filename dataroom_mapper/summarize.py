"""Per-document summaries written by Claude from the captured page views."""
from __future__ import annotations

import base64
import json
import queue
import re
import threading
import traceback

from .config import Config
from .store import Registry, RunStore

DOC_PROMPT = """You are helping an investor run due diligence on an early-stage company \
(often life sciences / biotech / deep tech). Below is {source} of ONE document from a \
virtual data room, captured page by page from the browser viewer (view-only).

File path in the data room: {path}
File name: {name}
File size: {size}
Page views captured: {pages}{note}

Read it and answer in {language} with ONE JSON object only, no other text:
{{
  "document_type": "short type, e.g. pitch deck, shareholders' agreement, cap table, financial model, \
patent, clinical study protocol, scientific publication, CV, contract, board minutes",
  "title": "the document's own title, or a short descriptive title",
  "dd_area": "one of: Corporate & Legal, Financials, Cap table & Funding, IP, Science & Preclinical, \
Clinical, Regulatory & Quality, Commercial & Market, Team & HR, Operations, Other",
  "summary": "3 to 5 sentences: what the document is and what it says",
  "key_points": ["up to 6 short bullet points"],
  "key_figures": ["metric: value (context)", "..."],
  "dates": ["important dates mentioned, with what they refer to"],
  "parties": ["companies, people or institutions that matter in it"],
  "red_flags": ["anything an investor should question; empty list if none"],
  "readability": "full | partial | unreadable",
  "coverage_note": "e.g. only the first pages were captured, the viewer showed an error or a login page, \
spreadsheet: only the first sheet visible"
}}
Use only what the document shows. Do not guess numbers. If it shows only an \
error page, a login page or a blank viewer, set readability to "unreadable" and say so in coverage_note."""


TRANSCRIBE_PROMPT = """These are consecutive screenshots of ONE document ("{name}") open in a \
browser viewer, part {part} of {parts}. Transcribe the document's content as Markdown:
- all text, in reading order and in its original language (do not translate);
- headings as Markdown headings, lists as lists, tables as Markdown tables;
- charts, figures, photos, logos, signatures and stamps as one line: [Figure: short description, key values];
- ignore the viewer and browser interface (toolbars, menus, page counters, SharePoint chrome).
The screenshots were taken while scrolling, so consecutive views OVERLAP: write each passage only \
once.{previous}
If the views are labelled with a sheet, a row band and a column band, they are screen tiles of a \
spreadsheet: tiles of the same row band continue each other to the right, the next row band \
continues below. Rebuild each sheet as Markdown tables under a heading "## Sheet n" (use the \
sheet's tab name if it is visible), keeping row and column headings, and write each cell once.
If a view shows an error, a login page or a blank viewer, write [Viewer: what it shows].
Output only the transcription, no comments."""


def human_size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object in the answer")
    return json.loads(text[start:end + 1])


def make_client(cfg: Config):
    if not cfg.api_key:
        return None
    import anthropic
    return anthropic.Anthropic(api_key=cfg.api_key)


def _view_label(f, i: int) -> str:
    m = re.match(r"view-s(\d+)-r(\d+)-c(\d+)", f.name)
    if m:
        return f"View {i} (spreadsheet: sheet {int(m.group(1))}, row band {int(m.group(2))}, column band {int(m.group(3))}):"
    return f"View {i}:"


def _image_blocks(files) -> list:
    out = []
    for i, f in enumerate(files, 1):
        media = "image/png" if f.suffix.lower() == ".png" else "image/jpeg"
        out.append({"type": "text", "text": _view_label(f, i)})
        out.append({"type": "image", "source": {
            "type": "base64", "media_type": media, "data": base64.b64encode(f.read_bytes()).decode()}})
    return out


def transcribe_doc(client, cfg: Config, name: str, files: list) -> str:
    """Full Markdown transcript, a few views per call; each call sees the end of the previous part."""
    batch = max(1, int(cfg.get("transcribe_batch", 4)))
    groups = [files[i:i + batch] for i in range(0, len(files), batch)]
    parts = []
    for k, g in enumerate(groups, 1):
        prev = ""
        if parts:
            prev = ("\nThe previous part ended with the text below; continue from there without repeating it:\n"
                    "<<<\n" + parts[-1][-1500:] + "\n>>>")
        content = _image_blocks(g) + [{"type": "text", "text": TRANSCRIBE_PROMPT.format(
            name=name, part=k, parts=len(groups), previous=prev)}]
        text, stop = _ask(client, cfg.get("transcribe_model") or cfg["doc_model"],
                          [{"role": "user", "content": content}], 12000)
        if stop == "max_tokens":
            text += "\n\n[Transcript of this part was cut: too long]"
        parts.append(text.strip())
    return "\n\n".join(parts)


def summarize_doc(client, cfg: Config, store: RunStore, doc_id: str, transcript: str | None = None) -> dict:
    node = store.node(doc_id) or {"name": doc_id, "path": doc_id, "size": 0}
    doc = store.doc(doc_id) or {}
    files = store.page_files(doc_id)[: int(cfg.get("max_images_per_doc", 20))]
    if not files and not transcript:
        raise ValueError("no page images stored for this document")
    note = f"\nCapture note: {doc.get('note')}" if doc.get("note") else ""
    fmt = dict(path=node["path"], name=node["name"], size=human_size(node.get("size")),
               pages=len(files) or doc.get("pages", 0), note=note, language=cfg.get("language", "English"))
    if transcript:
        content = [{"type": "text", "text": DOC_PROMPT.format(source="a transcript (made from screenshots)", **fmt)
                    + "\n\nTRANSCRIPT:\n<<<\n" + transcript[:400000] + "\n>>>"}]
    else:
        content = _image_blocks(files) + [{"type": "text", "text": DOC_PROMPT.format(source="screenshots", **fmt)}]
    messages = [{"role": "user", "content": content}]
    text, stop = _ask(client, cfg["doc_model"], messages, 4000)
    try:
        return parse_json(text)
    except ValueError:
        print(f"[summary retry] {node['name']}: answer was not JSON (stop={stop}): {text[:300]!r}")
    # Second chance: ask again for the JSON only, with more room for the answer.
    messages += [{"role": "assistant", "content": text or "(no answer)"},
                 {"role": "user", "content": "Reply again with ONLY the JSON object described above, "
                                             "starting with { and ending with }, nothing else. Keep it concise."}]
    text2, stop2 = _ask(client, cfg["doc_model"], messages, 6000)
    try:
        return parse_json(text2)
    except ValueError:
        print(f"[summary fallback] {node['name']}: keeping Claude's plain-text answer (stop={stop2})")
    raw = (text2 or text).strip()
    return {"document_type": "", "title": node["name"], "dd_area": "Other", "summary": raw[:3000],
            "key_points": [], "key_figures": [], "dates": [], "parties": [], "red_flags": [],
            "readability": "partial",
            "coverage_note": "Claude did not return the structured format; its plain answer is kept as the summary"}


def _bullets(title: str, items) -> str:
    items = [i for i in (items or []) if i]
    return f"**{title}**\n\n" + "\n".join(f"- {i}" for i in items) + "\n\n" if items else ""


def transcript_markdown(node: dict, doc: dict, summary: dict, transcript: str) -> str:
    s = summary or {}
    head = [f"# {node['name']}", "",
            f"- **Data room path:** {node['path']}",
            f"- **Size:** {human_size(node.get('size'))} · **Last modified:** {(node.get('modified') or '')[:10]}",
            f"- **Viewer link:** {node.get('url') or ''}",
            f"- **Page views captured:** {doc.get('pages', '')}" + (f" ({doc['note']})" if doc.get("note") else ""),
            ""]
    if s.get("summary"):
        head += ["## Summary", "",
                 f"*{s.get('document_type', '')} · {s.get('dd_area', '')} · readability: {s.get('readability', '')}*", "",
                 s["summary"], "",
                 _bullets("Key points", s.get("key_points")) + _bullets("Key figures", s.get("key_figures"))
                 + _bullets("Dates", s.get("dates")) + _bullets("Parties", s.get("parties"))
                 + _bullets("Red flags", s.get("red_flags"))]
        if s.get("coverage_note"):
            head += [f"*Coverage: {s['coverage_note']}*", ""]
    head += ["## Transcript", "",
             "*Transcribed by Claude from screenshots of the browser viewer; check figures against the original.*", "",
             transcript or "*(no transcript)*", ""]
    return "\n".join(head)


def process_doc(client, cfg: Config, store: RunStore, doc_id: str) -> dict:
    """Transcribe (if enabled), summarise, write the .md next to the page views, tidy up."""
    node = store.node(doc_id) or {"name": doc_id, "path": doc_id, "size": 0}
    store.migrate_legacy(doc_id)
    files = store.page_files(doc_id)
    if files:
        stitch_doc(store, doc_id)
    transcript = None
    if cfg.get("transcribe", True) and files:
        transcript = transcribe_doc(client, cfg, node["name"], files)
        store.write_transcript(doc_id, transcript_markdown(node, store.doc(doc_id) or {}, {}, transcript))
    summary = summarize_doc(client, cfg, store, doc_id, transcript)
    store.set_summary(doc_id, summary)
    # Always write the .md (summary only when transcription is off): its presence marks the
    # document as done in the local copy.
    store.write_transcript(doc_id, transcript_markdown(node, store.doc(doc_id) or {}, summary, transcript or ""))
    if not cfg.get("keep_page_views"):
        store.delete_pages(doc_id)  # only the .md and the consolidated .jpg stay in the local copy
    return summary


def _ask(client, model: str, messages: list, max_tokens: int) -> tuple[str, str]:
    msg = client.messages.create(model=model, max_tokens=max_tokens, messages=messages)
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    return text, getattr(msg, "stop_reason", "")


def stitch_doc(store: RunStore, doc_id: str):
    """Long image of the whole document (one per sheet for spreadsheets), next to its .md."""
    try:
        from .stitch import stitch_views
        from .store import fs
        d = store.doc_dir(doc_id)
        stitch_views(store.page_files(doc_id), fs(d.parent / d.name))
    except Exception as e:  # never block the summary for this
        print(f"[stitch error] {doc_id}: {e}")


class Summarizer:
    """Background worker: summarises documents as soon as their pages are captured."""

    def __init__(self, cfg: Config, registry: Registry):
        self.cfg = cfg
        self.registry = registry
        self.q: queue.Queue = queue.Queue()
        self.pending: dict[str, int] = {}
        self.lock = threading.Lock()
        self.client = make_client(cfg)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def submit(self, run_id: str, doc_id: str):
        if not self.enabled:
            return
        with self.lock:
            self.pending[run_id] = self.pending.get(run_id, 0) + 1
        self.q.put((run_id, doc_id))

    def pending_for(self, run_id: str) -> int:
        with self.lock:
            return self.pending.get(run_id, 0)

    def resume(self):
        """Queue documents captured earlier but not (successfully) summarised, e.g. after a restart."""
        for run_id in self.registry.list():
            store = self.registry.get(run_id)
            for status in ("captured", "summary_error"):
                for doc_id in store.docs_with_status(status):
                    if store.page_files(doc_id):
                        self.submit(run_id, doc_id)

    def _loop(self):
        while True:
            run_id, doc_id = self.q.get()
            try:
                store = self.registry.get(run_id)
                d = store.doc(doc_id)
                if not d or d["status"] not in ("captured", "summary_error"):
                    continue  # excluded or re-read since it was queued
                process_doc(self.client, self.cfg, store, doc_id)
                print(f"[summary] {doc_id}")
            except Exception as e:  # keep the worker alive whatever happens
                print(f"[summary error] {doc_id}: {e}")
                traceback.print_exc()
                try:
                    self.registry.get(run_id).set_summary(doc_id, {"error": str(e)}, status="summary_error")
                except Exception:
                    pass
            finally:
                with self.lock:
                    self.pending[run_id] = max(0, self.pending.get(run_id, 1) - 1)
