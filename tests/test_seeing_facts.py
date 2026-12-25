"""The loop from a claim back to the sentence that made it.

HIS DESIGN, 2026-08-30: *"Within an article's appendix where the long list of
facts live, clicking that should take you to the chapter view where you can
see the sentence in its chapter context. Additionally chapter view should show
every sentence that's cited and every fact it leads to."*

Two halves, and this file tests that they meet: the appendix links to
`#s<idx>` on a chapter, and that chapter renders an element with exactly that
id. A link whose target does not exist is the failure mode here, and neither
half can catch it alone.
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp()
from wikimatica import db as _db, db_next as _dn          # noqa: E402
_db.DB_PATH = Path(_tmp) / "t.db"
_dn.DB_PATH = Path(_tmp) / "t.db"

from fastapi.testclient import TestClient                  # noqa: E402

from wikimatica import anchors, app, confidence, nlp, pages  # noqa: E402

_dn.init()
con = _dn.connect()
con.execute("INSERT INTO worlds (name, created_at) VALUES ('W', 0)")
con.execute("INSERT INTO stories (world_id, name) VALUES (1, 'S')")
con.execute("INSERT INTO works (story_id, title) VALUES (1, 'K')")
BODY = ("Utarou laid on the field, stabbed in the chest. "
        "He rose again, the wound closing over. "
        "The brigade rode on without looking back.")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1,1,'The Field',?,?)", (BODY, nlp.sentence_hash(BODY)))
con.commit()
anchors.build(con, "chapter", 1)
con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
            "VALUES (1,'Utarou','character','canon','ai')")
con.execute("INSERT INTO facts (entity_id, statement, chapter_id, status, "
            "origin) VALUES (1,'Utarou cannot die of his wounds.',1,'canon','ai')")
con.execute("INSERT INTO events (story_id, chapter_id, description, status, "
            "origin) VALUES (1,1,'Utarou is run down by cavalry.','canon','ai')")
con.commit()

_s2 = con.execute("SELECT id, idx FROM sentences WHERE source_kind='chapter' "
                  "AND source_id=1 AND idx=2").fetchone()
anchors.cite(con, "fact", 1, _s2["id"], primary=True)
anchors.cite(con, "event", 1, _s2["id"], primary=True)
confidence.rescore(con)
con.commit()

# ------------------------------------ the chapter shows what its sentences did
src = anchors.sourced(con, 1)
assert len(src) == 1, src
assert src[0]["idx"] == 2, src[0]
kinds = {b["kind"] for b in src[0]["backs"]}
assert kinds == {"fact", "event"}, kinds
assert all(b["band"] for b in src[0]["backs"]), "each carries its band"
# An orphaned citation names nothing and must not become an empty row.
anchors.cite(con, "fact", 9999, _s2["id"])
assert len(anchors.sourced(con, 1)) == 1, "a citation to nothing is not a source"
print(f"a cited sentence lists everything it produced: "
      f"{', '.join(sorted(kinds))} OK")

# ------------------------------------------- the appendix points at a sentence
# The appendix only builds for a real article, so give the entity one.
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (1,'prose','<p>Utarou is a knight.</p>',0)")
con.commit()
ap = pages.fact_appendix(con, 1, 1)
flat = [f for g in ap for f in g["facts"]]
assert flat and flat[0]["sidx"] == 2, flat
assert flat[0]["chapter_id"] == 1
assert flat[0]["band"], "the appendix says how well backed each claim is"
print(f"the appendix carries the source sentence: Ch {flat[0]['ordinal']} "
      f"s{flat[0]['sidx']} OK")

# ------------------------------------------------------- and the two halves meet
c = TestClient(app.app)
page = c.get("/world/1/entity/1")
assert page.status_code == 200, page.status_code
links = re.findall(r'href="/world/1/chapter/(\d+)#s(\d+)"', page.text)
assert links, "the appendix must link to the sentence, not just name a chapter"

# THE ASSERTION THIS FILE EXISTS FOR: every link lands on something real.
for chapter_id, idx in links:
    ch = c.get(f"/world/1/chapter/{chapter_id}")
    assert ch.status_code == 200, (chapter_id, ch.status_code)
    assert f'id="s{idx}"' in ch.text, \
        f"appendix links to #s{idx} on chapter {chapter_id}, which is not there"
print(f"every one of the {len(links)} appendix links lands on a real "
      "sentence anchor OK")

con.close()
print("all seeing-facts tests passed")
