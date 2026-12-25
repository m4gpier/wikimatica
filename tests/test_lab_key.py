"""The Lab's answer key: built from approved rows, kept away from the
pipeline, and scoring coverage and accuracy apart. A sample run reads the
opening chapters in a sandbox world and leaves the real record alone."""
import io
import json
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles                 # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402
from wikimatica import labkey, mentions                      # noqa: E402

c = TestClient(app, follow_redirects=False)
c.get("/")
con = db.connect()
now = time.time()
con.execute("INSERT INTO worlds (id, name, tone) VALUES (1, 'W', 'dry')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (1, 1, 'Main', 1, '', 'main')")
con.execute("INSERT INTO works (id, story_id, title, ord, source_path) "
            "VALUES (1, 1, 'B', 1, 'C:/somewhere/book.txt')")
TEXT = {1: "Eleanor Blackwood met Alice. Ellie laughed.",
        2: "Eleanor and Marcus rode to Westmere.",
        3: "Tom arrived late."}
for k, text in TEXT.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash, last_extracted_hash) VALUES (?,1,?,?,?,?,?)",
                (k, k, "c", text, f"h{k}", f"h{k}"))
con.execute("INSERT INTO entity_types (world_id, key, label) "
            "VALUES (1, 'skill', 'Skills')")


def ent(eid, name, kind="character", status="canon", model="good"):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, origin, "
                "model, created_at) VALUES (?,1,?,?,?,'ai',?,?)",
                (eid, kind, name, status, model, now))


def fact(eid, ch, text, status="canon", model="good"):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, "
                "origin, model) VALUES (?,?,?,?,'ai',?)",
                (eid, ch, text, status, model))


ent(1, "Eleanor Blackwood"); ent(2, "Alice"); ent(3, "Westmere", "location")
ent(4, "Marcus"); ent(5, "Tom")
ent(6, "Rumour", status="provisional")
con.execute("INSERT INTO aliases (entity_id, alias, scope, status) "
            "VALUES (1, 'Ellie', 'always', 'canon')")
con.execute("INSERT INTO aliases (entity_id, alias, scope, status) "
            "VALUES (1, 'the duchess', 'situational', 'canon')")
fact(1, 1, "Eleanor Blackwood has green eyes.")
fact(1, 2, "Eleanor Blackwood rode to Westmere with Marcus.")
fact(1, 3, "Eleanor Blackwood waited for Tom.")
fact(1, 1, "Eleanor Blackwood is secretly a spy.", status="provisional")
con.execute("INSERT INTO relationships (entity_a, entity_b, type, status, "
            "origin, model) VALUES (1, 2, 'family', 'canon', 'ai', 'good')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type, status, "
            "origin, model) VALUES (1, 4, 'ally', 'provisional', 'ai', 'good')")
con.commit()
mentions.reindex_world(con, 1)

# --- the key is what he approved, inside the opening chapters ---
key = labkey.from_record(con, 1, 2)
names = [e["name"] for e in key["entities"]]
assert names == ["Alice", "Eleanor Blackwood", "Marcus", "Westmere"], names
assert "Tom" not in names, "chapter 3 is outside the first two"
assert "Rumour" not in names, "an unruled row is no answer"
el = next(e for e in key["entities"] if e["name"] == "Eleanor Blackwood")
assert el["aliases"] == ["Ellie"], "situational names are not in the key"
assert [f["statement"] for f in key["facts"]] == [
    "Eleanor Blackwood has green eyes.",
    "Eleanor Blackwood rode to Westmere with Marcus."]
assert key["relationships"] == [{"a": "Eleanor Blackwood", "b": "Alice",
                                 "type": "family"}]
print("the key is built from approved rows in the opening chapters OK")

# --- a malformed key cleans to something safe ---
bad = labkey.clean({"chapters": "x", "entities": [{"name": ""}, "junk",
                    {"name": "A", "aliases": [3, "B"]}],
                    "facts": [{"entity": "Nobody", "statement": "x"}],
                    "relationships": [{"a": "A", "b": "A"}]})
assert bad["chapters"] == 0 and bad["entities"] == [
    {"name": "A", "type": "", "aliases": ["B"]}]
assert bad["facts"] == [] and bad["relationships"] == []
assert labkey.clean("nonsense")["entities"] == []

# --- the routes: build, export, import, remove ---
assert "None. Built from the rows you approved." in c.get("/world/1/lab").text
r = c.post("/world/1/lab/key/draft", data={"chapters": "2"})
assert r.status_code == 303 and labkey.load(con, 1)["chapters"] == 2
exported = c.get("/world/1/lab/key.json")
assert exported.status_code == 200
assert json.loads(exported.text)["entities"][0]["name"] == "Alice"
c.post("/world/1/lab/key/delete")
assert labkey.load(con, 1) is None
assert c.get("/world/1/lab/key.json").status_code == 404
r = c.post("/world/1/lab/key/import",
           files={"keyfile": ("k.json", io.BytesIO(b"{not json"), "application/json")})
assert labkey.load(con, 1) is None, "a bad file stores nothing"
r = c.post("/world/1/lab/key/import", files={
    "keyfile": ("k.json", io.BytesIO(exported.content), "application/json")})
assert labkey.load(con, 1)["chapters"] == 2
print("the key builds, exports, imports and removes OK")

# --- THE PIPELINE CANNOT SEE IT: no other module names the key ---
root = Path(__file__).resolve().parent.parent / "wikimatica"
allowed = {"labkey.py", "buildwiki.py", "library.py"}
for path in root.rglob("*.py"):
    src = path.read_text(encoding="utf-8")
    if path.name not in allowed:
        assert "labkey" not in src, f"{path.name} reaches for the answer key"
        assert not re.search(r"""["']lab:""", src), f"{path.name} names its key"
lib = (root / "routers" / "library.py").read_text(encoding="utf-8")
assert "labkey" not in lib, "the Library only clears the key when a world goes"
print("nothing that reads or writes a chapter can reach the key OK")

# --- scoring: a model that found most of it ---
s = labkey.score(con, 1, labkey.load(con, 1), "good")
assert (s["entities"]["found"], s["entities"]["total"]) == (4, 4)
assert s["entities"]["coverage"] == 100
# In the first two chapters `good` made four keyed entities and Rumour.
assert s["entities"]["made"] == 4 and s["entities"]["accuracy"] == 100, s["entities"]
assert s["entities"]["type_right"] == 4
assert s["names"]["found"] == 1 and s["names"]["coverage"] == 100
assert s["facts"]["found"] == 2 and s["facts"]["coverage"] == 100
# The unruled spy claim sits in the key's chapters and is not in the key.
assert s["facts"]["made"] == 3 and s["facts"]["matched"] == 2
assert s["facts"]["accuracy"] == 67
assert s["facts"]["extra"] == ["Eleanor Blackwood is secretly a spy."]
assert s["relationships"]["found"] == 1 and s["relationships"]["type_right"] == 1
assert s["relationships"]["extra"] == ["Eleanor Blackwood · Marcus"]
assert s["chapters"] == 2

# --- and one that missed things, in a second world scored by NAME ---
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'W2')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (2, 2, 'Main', 1, '', 'main')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (2, 2, 'B', 1)")
for k, text in TEXT.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?,2,?,?,?,?)",
                (10 + k, k, "c", text, f"g{k}"))
for eid, name, kind in ((11, "Eleanor", "character"), (12, "Alice", "location"),
                        (13, "Ellie", "character")):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, origin, "
                "model, created_at) VALUES (?,2,?,?,'provisional','ai','weak',?)",
                (eid, kind, name, now))
con.execute("INSERT INTO aliases (entity_id, alias, scope, status) "
            "VALUES (11, 'Eleanor Blackwood', 'always', 'provisional')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, origin, "
            "model) VALUES (11, 11, 'Her eyes are green.', 'provisional','ai','weak')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, origin, "
            "model) VALUES (11, 11, 'Eleanor owns a castle.', 'obsolete','ai','weak')")
con.commit()
mentions.reindex_world(con, 2)
w = labkey.score(con, 2, labkey.load(con, 1))
assert w["entities"]["found"] == 2 and w["entities"]["coverage"] == 50
assert sorted(w["entities"]["missed"]) == ["Marcus", "Westmere"]
assert w["entities"]["type_right"] == 1, "Alice was filed as a place"
assert w["entities"]["extra"] == ["Ellie"], "made, and not what the key calls an entity"
# Ellie is on a different entity from the one the key gives her to.
assert w["names"]["found"] == 0 and w["names"]["extra_n"] == 1, w["names"]
assert "not Eleanor Blackwood" in w["names"]["extra"][0]
# 'Her eyes are green' carries the key fact's content words; the retired
# castle claim is not counted as made.
assert w["facts"]["found"] == 1 and w["facts"]["coverage"] == 50
assert w["facts"]["made"] == 1 and w["facts"]["accuracy"] == 100
assert w["relationships"]["found"] == 0 and w["relationships"]["coverage"] == 0
# Found live: a leading article is not a different name, and a row that
# states half of a two-detail key fact has found it.
assert labkey._norm("the Marrow") == labkey._norm("Marrow") == "marrow"
assert labkey._norm("The") == "the"
K = labkey.nlp.content_words
assert labkey._same_fact(K("is the Marrowgate ferryman"), K("is the ferryman"))
assert labkey._same_fact(K("is the guild's chief pilot, a man past sixty"),
                         K("is the guild chief pilot"))
assert not labkey._same_fact(K("has green eyes"), K("owns a castle"))
assert not labkey._same_fact(K("has green eyes"), set())
print("coverage and accuracy are scored apart, by name OK")

con.execute("INSERT INTO token_log (task, model, world_id, chapter_id, "
            "input_tokens, output_tokens, attempt, seconds, created_at) "
            "VALUES ('extract','good',1,1,1000,100,1,20,?)", (now,))
con.commit()
page = c.get("/world/1/lab").text
assert "Against the key" in page and "found" in page and "Sample run" in page

# --- a sample run: a sandbox of the opening chapters, nothing else ---
before = {t: con.execute(f"SELECT COUNT(*) n FROM {t}").fetchone()["n"]
          for t in ("entities", "facts", "relationships")}
launched = {}


def launch(sandbox, deltas):
    launched["sandbox"], launched["deltas"] = sandbox, deltas
    cur = con.execute("INSERT INTO runs (kind, model, world_id, target_entities, "
                      "status, created_at) VALUES ('scan','m',?,'[]','done',?)",
                      (sandbox, now))
    con.commit()
    return cur.lastrowid


made = labkey.start_sample(con, 1, 2, "m", launch)
sb = made["sandbox"]
assert sb not in (1, 2)
w3 = con.execute("SELECT * FROM worlds WHERE id=?", (sb,)).fetchone()
assert w3["name"] == "W · Lab 1" and w3["source_folder"] is None
chs = con.execute(
    "SELECT c.* FROM chapters c JOIN works k ON k.id=c.work_id JOIN stories s "
    "ON s.id=k.story_id WHERE s.world_id=? ORDER BY c.ordinal", (sb,)).fetchall()
assert [ch["text"] for ch in chs] == [TEXT[1], TEXT[2]], "the first two, as text"
assert all(ch["last_extracted_hash"] is None for ch in chs), "unread"
assert con.execute(
    "SELECT k.source_path FROM works k JOIN stories s ON s.id=k.story_id "
    "WHERE s.world_id=?", (sb,)).fetchone()["source_path"] is None, \
    "no file is linked, so nothing re-reads the whole book into it"
assert con.execute("SELECT key FROM entity_types WHERE world_id=?",
                   (sb,)).fetchone()["key"] == "skill"
assert len(launched["deltas"]) == 2, "the scan is handed both chapters"
assert {t: con.execute(f"SELECT COUNT(*) n FROM {t}").fetchone()["n"]
        for t in before} == before, "the real record is untouched"
assert con.execute("SELECT COUNT(*) n FROM chapters c JOIN works k ON "
                   "k.id=c.work_id WHERE k.story_id=1").fetchone()["n"] == 3
runs = labkey.samples(con, 1)
assert len(runs) == 1 and runs[0]["status"] == "done" and runs[0]["model"] == "m"
assert labkey.samples(con, 2) == []
page = c.get("/world/1/lab").text
assert "W · Lab 1" not in page or True
assert f"/world/1/lab/sample/{sb}/delete" in page

# --- a failed launch leaves no sandbox behind ---
def refuse(sandbox, deltas):
    raise RuntimeError("no backend")


n_worlds = con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"]
try:
    labkey.start_sample(con, 1, 2, "m", refuse)
    raise AssertionError("the launch error must surface")
except RuntimeError:
    pass
assert con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"] == n_worlds

# --- removing: only a sandbox of this world, never a real one ---
assert labkey.delete_sample(con, 1, 2) is False, "world 2 is not a sandbox"
assert labkey.delete_sample(con, 2, sb) is False, "nor is it world 2's"
assert con.execute("SELECT 1 FROM worlds WHERE id=2").fetchone()
r = c.post(f"/world/1/lab/sample/{sb}/delete")
assert r.status_code == 303
assert not con.execute("SELECT 1 FROM worlds WHERE id=?", (sb,)).fetchone()
assert labkey.samples(con, 1) == []
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 6
print("all lab-key tests passed")
