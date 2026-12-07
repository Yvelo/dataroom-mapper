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
(often life sciences / biotech / deep tech). Below are screenshots of ONE document from a \
virtual data room, captured page by page from the browser viewer (view-only).

File path in the data room: {path}
File name: {name}
File size: {size}
Page views captured: {pages}{note}

Read the screenshots and answer in {language} with ONE JSON object only, no other text:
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
Use only what is visible in the screenshots. Do not guess numbers. If the screenshots show an \
error page, a login page or a blank viewer, set readability to "unreadable" and say so in coverage_note."""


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


def summarize_doc(client, cfg: Config, store: RunStore, doc_id: str) -> dict:
    node = store.node(doc_id) or {"name": doc_id, "path": doc_id, "size": 0}
    doc = store.doc(doc_id) or {}
    files = store.page_files(doc_id)[: int(cfg.get("max_images_per_doc", 20))]
    if not files:
        raise ValueError("no page images stored for this document")
    note = f"\nCapture note: {doc.get('note')}" if doc.get("note") else ""
    content = []
    for i, f in enumerate(files, 1):
        media = "image/png" if f.suffix == ".png" else "image/jpeg"
        content.append({"type": "text", "text": f"View {i}:"})
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": media, "data": base64.b64encode(f.read_bytes()).decode()}})
    content.append({"type": "text", "text": DOC_PROMPT.format(
        path=node["path"], name=node["name"], size=human_size(node.get("size")), pages=len(files),
        note=note, language=cfg.get("language", "English"))})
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


def _ask(client, model: str, messages: list, max_tokens: int) -> tuple[str, str]:
    msg = client.messages.create(model=model, max_tokens=max_tokens, messages=messages)
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    return text, getattr(msg, "stop_reason", "")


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
                summary = summarize_doc(self.client, self.cfg, store, doc_id)
                store.set_summary(doc_id, summary)
                if not self.cfg.get("keep_images"):
                    store.delete_pages(doc_id)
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
