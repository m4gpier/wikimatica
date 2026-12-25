"""Present in a chapter, or only mentioned: read off the text, no model."""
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
from wikimatica import mentions, pages, presence, publish    # noqa: E402

P = presence.in_chapter
# Named twice in the narration: in the scene.
assert P("Marcus crossed the yard. The gate creaked as Marcus pushed it.",
         ["Marcus"]) == "present"
# Named once, but speaking.
assert P('"We ride at dawn," Marcus said.', ["Marcus"]) == "present"
assert P('Marcus wondered where the others had gone.', ["Marcus"]) == "present"
# Only talked about by the people who are there.
assert P('"Marcus will never agree," Alice said. "Marcus hates the sea."',
         ["Marcus"]) == "mentioned"
assert P("“Has anyone seen Marcus?” she asked.", ["Marcus"]) == "mentioned"
# Once, in passing, doing nothing.
assert P("The letter was addressed to Marcus.", ["Marcus"]) == "mentioned"
# Another name of theirs counts; a longer word containing it does not.
assert P("The Captain drew his sword. The Captain waited.",
         ["Marcus", "The Captain"]) == "present"
assert P("Marcusson laughed. Marcusson left.", ["Marcus"]) == ""
assert P("Nothing here.", ["Marcus"]) == "" and P("", []) == ""
# A speech left open at a paragraph break does not swallow the next one.
assert P('"I will find\n\nMarcus ran. Marcus hid.', ["Marcus"]) == "present"
assert presence.narration('He said, "Go now," and left.') == "He said,   and left."
print("present and mentioned are told apart from the text OK")

c = TestClient(app)
c.get("/")
con = db.connect()
now = time.time()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (1, 1, 'Main', 1, '', 'main')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1)")
TEXT = {1: "Marcus crossed the yard. Marcus opened the gate at Westmere.",
        2: '"Marcus is late," Alice said. Alice frowned. The Captain was not '
           'at Westmere.',
        3: "The Captain arrived. The Captain bowed."}
for k, text in TEXT.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?,1,?,?,?,?)", (k, k, "c", text, f"h{k}"))
for eid, name, kind in ((1, "Marcus", "character"), (2, "Alice", "character"),
                        (3, "Westmere", "location")):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, "
                "created_at) VALUES (?,1,?,?,'canon',?)", (eid, kind, name, now))
con.execute("INSERT INTO aliases (entity_id, alias, scope, status) "
            "VALUES (1, 'The Captain', 'situational', 'canon')")
for ch in (1, 2, 3):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) "
                "VALUES (1, ?, 'Marcus is a captain.', 'canon')", (ch,))
con.commit()
mentions.reindex_world(con, 1)

v = pages.entity_view(con, 1, 1)
got = {a["chapter_id"]: a["presence"] for a in v["appearances"]}
assert got[1] == "present" and got[2] == "mentioned", got
# A situational name is not trusted to mean him: chapter 3 is not counted
# as present on its strength.
assert got.get(3, "") != "present", got
page = c.get("/world/1/entity/1").text
assert "Presence" in page and "1 present" in page and ">Mentioned<" in page
# Places are not present or absent: no column.
place = pages.entity_view(con, 3, 1)
assert all("presence" not in a for a in place["appearances"])
assert "Presence</th>" not in c.get("/world/1/entity/3").text
# Kept off the published website until it has been measured.
publish.save(con, 1, {"enabled": True})
publish.build(con, 1)
site = publish.output_dir({"name": "W"})
html = (site / "a" / "marcus.html").read_text("utf-8")
assert "Mentioned" not in html and "Presence" not in html
print("all presence tests passed")
