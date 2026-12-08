"""Fast checks of the local-copy logic (no browser). Run: python3 tests/unit_test.py"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
t = tempfile.mkdtemp(); os.environ["DATAROOM_MAPPER_CONFIG_DIR"] = t
json.dump({"runs_dir": t + "/runs"}, open(t + "/config.json", "w"))
from dataroom_mapper.config import Config
from dataroom_mapper.store import Registry

reg = Registry(Config.load().runs_path)
st = reg.create("R"); st.set_meta(root_path="/s/Room", web_url="https://x.sharepoint.com/sites/s")
ids = {"done": "/s/Room/a.pdf", "pending": "/s/Room/b.pdf", "lost": "/s/Room/c.pdf"}
st.upsert_nodes([{"id": i, "name": i.rsplit("/", 1)[1], "path": i, "kind": "file", "ext": "pdf", "modified": "m"} for i in ids.values()])
st.doc_done(ids["done"], "captured", 1); st.set_summary(ids["done"], {"summary": "s"}); st.write_transcript(ids["done"], "# a")
st.add_page(ids["pending"], 0, b"x"); st.doc_done(ids["pending"], "captured", 1)   # waiting, views present
st.doc_done(ids["lost"], "captured", 3)                                             # waiting, views deleted

assert set(st.done_doc_ids()) == {ids["done"], ids["pending"]}
assert reg.find_local(st, ids["done"], "m") == (True, None)
assert reg.find_local(st, ids["pending"], "m") == (True, None)
assert reg.find_local(st, ids["lost"], "m") == (False, None) and st.doc(ids["lost"]) is None
# a second run reuses only the finished document
st2 = reg.create("R2"); st2.set_meta(root_path="/s/Room", web_url="https://x.sharepoint.com/sites/s")
st2.upsert_nodes([{"id": i, "name": i.rsplit("/", 1)[1], "path": i, "kind": "file", "ext": "pdf", "modified": "m"} for i in ids.values()])
assert reg.find_local(st2, ids["done"], "m") == (True, "R")
assert reg.find_local(st2, ids["pending"], "m") == (False, None)
st3 = reg.create("R3"); st3.set_meta(root_path="/s/Room", web_url="https://x.sharepoint.com/sites/s")
st3.upsert_nodes([{"id": ids["done"], "name": "a.pdf", "path": ids["done"], "kind": "file", "ext": "pdf", "modified": "changed"}])
assert reg.find_local(st3, ids["done"], "changed") == (False, None)   # modified in the data room since
# a finished document whose .md was deleted by hand is read again
from dataroom_mapper.store import fs
fs(st.transcript_path(ids["done"])).unlink()
assert ids["done"] not in st.done_doc_ids()
assert reg.find_local(st, ids["done"], "m") == (True, "R2")   # another run still has it: copied back
assert fs(st.transcript_path(ids["done"])).exists()
# single run (no other copy): deleting the .md means it is read again
solo = Registry(reg.runs_dir.parent / "solo-runs"); solo.runs_dir.mkdir()
so = solo.create("S"); so.set_meta(root_path="/s/Room", web_url="https://y.sharepoint.com/sites/s")
so.upsert_nodes([{"id": ids["done"], "name": "a.pdf", "path": ids["done"], "kind": "file", "ext": "pdf", "modified": "m"}])
so.doc_done(ids["done"], "captured", 1); so.set_summary(ids["done"], {"summary": "s"}); so.write_transcript(ids["done"], "# a")
assert solo.find_local(so, ids["done"], "m") == (True, None)
fs(so.transcript_path(ids["done"])).unlink()
assert solo.find_local(so, ids["done"], "m") == (False, None)
print("unit tests OK")
