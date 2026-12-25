"""Writing statistics: counted from chapter text, no model, no record."""
import sys
import tempfile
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
from wikimatica import writing                               # noqa: E402

# --- dialogue: quotation marks, read per paragraph ---
assert writing.dialogue_words('"Run," she said.') == (1, 3)
assert writing.dialogue_words("“Run now,” she said. “Go!”") == (3, 5)
assert writing.dialogue_words("It's Eleanor's horse.") == (0, 3), \
    "an apostrophe is not a quotation mark"
# A speech left open does not paint the next paragraph as dialogue.
assert writing.dialogue_words('"I will go\n\nThe rain fell hard.') == (3, 7)
assert writing.dialogue_words("") == (0, 0)
assert writing.words_of("Don’t stop—now!") == ["don't", "stop", "now"]
print("dialogue is read per paragraph OK")

c = TestClient(app)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (1, 1, 'Main', 1, '', 'main')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1)")
TEXT = {
    1: "The lantern swung. " + "The silver lantern burned. " * 4
       + '"Bring the silver lantern," Eleanor said.',
    2: "Rain. " * 3,
    3: "The harbour slept under grey cloud while gulls wheeled overhead "
       "and the tide crept up the shingle towards the boats.",
}
for k, text in TEXT.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?,1,?,?,?,?)", (k, k, f"T{k}", text, f"h{k}"))
con.execute("INSERT INTO entities (id, world_id, type, name, status) "
            "VALUES (1, 1, 'character', 'Eleanor', 'canon')")
con.commit()

s = writing.stats(con, 1)
assert s["count"] == 3 and s["words"] == sum(c_["words"] for c_ in s["chapters"])
assert [c_["words"] for c_ in s["chapters"]] == [25, 3, 20]
assert s["mean"] == 16 and s["median"] == 20
assert s["reading"] == "0 min" and s["reading_wpm"] == 250
assert s["longest"][0]["id"] == 1 and s["shortest"] == [], \
    "too few chapters for a separate shortest list"
assert s["chapters"][0]["dialogue"] == 16 and s["chapters"][1]["dialogue"] == 0
assert s["spoken_words"] == 4 and s["dialogue"] == 8
top = {t["word"]: t["n"] for t in s["top_words"]}
assert top["lantern"] == 6 and top["silver"] == 5
assert "the" not in top and "said" not in top, "function words are left out"
assert "eleanor" not in top, "names belong to the cast, not the prose"
assert s["top_phrases"][0] == {"phrase": "silver lantern", "n": 5}
assert s["growth"][0] < s["growth"][-1] == s["distinct"]
print("length, dialogue, vocabulary and frequent words are counted OK")

# --- history: noted when the count changes, and only then ---
assert s["history"] == [] and len(writing.history(con, 1)) == 1
writing.stats(con, 1)
assert len(writing.history(con, 1)) == 1, "an unchanged count adds nothing"
con.execute("UPDATE chapters SET text = text || ' More words here now.' WHERE id=2")
con.commit()
s2 = writing.stats(con, 1)
assert len(writing.history(con, 1)) == 2
assert s2["history"][0]["delta"] == 4 and s2["history_n"] == 1
assert writing.stats(con, 1, keep=False)["history_n"] == 1
print("the word count's history is kept as it changes OK")

page = c.get("/world/1/stats").text
for label in ("Reading time", "Dialogue", "Vocabulary", "Longest",
              "Frequent words", "Revisions", "Median chapter"):
    assert label in page, label
assert "+4" in page and "estimates" not in page
# An empty world renders.
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Empty')")
con.commit()
assert c.get("/world/2/stats").status_code == 200
assert writing.stats(con, 2)["words"] == 0 and writing.history(con, 2) == []
# Syncing a manuscript updates Overview before anyone opens Stats.
from wikimatica import ingest, overview
assert overview.calendar(con, 1)["total"] == 4
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (100,2,'Story',0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (100,100,'Draft',0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (100,1,'Old','Lantern glows.','a')")
con.commit()
draft = TMP / "draft.txt"
draft.write_text("Lantern glows over the bay.", encoding="utf-8")
ingest.sync_work(con, 100, draft)
assert overview.calendar(con, 2)["total"] == 3, writing.history(con, 2)
ingest.sync_work(con, 100, draft)
assert len(writing.history(con, 2)) == 2
assert "+3 words" in c.get("/world/2").text
print("all writing-statistics tests passed")
