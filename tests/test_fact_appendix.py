"""Categorized fact appendix on prose pages."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 23, 'C', 'x')")
for n in ("Julia", "May"):
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
                "(1, 'character', ?, 'active')", (n,))
facts = [
    "Julia unlocked the Tier 4 skill Total Cellular Control.",   # Abilities
    "Julia has pink slime hair and a fluid body.",               # Appearance
    "Julia's surname is Porak.",                                 # Background
    "Julia trusts Utarou completely.",                           # Beliefs
    "Julia smashed the goblin and defended Dryholm.",            # Deeds
    "Julia received a recipe from May.",                         # People & dealings
    "Julia hums quietly.",                                       # Miscellaneous
]
for s in facts:
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES (1, 1, ?)", (s,))
con.commit()

groups = pages.fact_appendix(con, 1, 1)
names = [g["category"] for g in groups]
print("categories:", names)
# A CHARACTER'S ORDER, from its section template: background first, history
# and the leftovers last. Every grouping appears whatever the template says.
expected = ["Background & identity", "Appearance & physiology", "Abilities & powers",
            "Beliefs & goals", "People & dealings", "Deeds & events", "Miscellaneous"]
assert names == expected, names
assert [g["heading"] for g in groups] == [
    "Background", "Appearance", "Abilities", "Beliefs and goals", "Dealings",
    "History", "Other"], [g["heading"] for g in groups]
# A place is sectioned as a place, and a kind with no template drops nothing.
for kind in list(pages.SECTION_TEMPLATES) + ["skill"]:
    tmpl = pages.section_template(kind)
    assert {c for c, _ in tmpl} == set(expected), (kind, tmpl)
assert pages.section_template("location")[0] == ("Background & identity", "Description")
con.execute("UPDATE entities SET type='location' WHERE id=1")
assert pages.fact_appendix(con, 1, 1)[0]["heading"] == "Description"
con.execute("UPDATE entities SET type='character' WHERE id=1")
con.commit()
people = next(g for g in groups if g["category"] == "People & dealings")
assert "entity/2" in people["facts"][0]["html"], "May must be linked in the appendix"

# The appendix renders on EVERY page kind, stubs included: a stub is mostly
# its facts, and gating them behind a paid prose run left the free page blank.
r = c.get("/world/1/entity/1")
assert "<h2>Fact appendix" in r.text, "stub pages must get the fact appendix"
assert ">Abilities" in r.text and "Ch 23" in r.text
assert 'class="prov-cite"' in r.text, "the source pointer is a provenance block"
assert "data-cite=" in r.text, "and its mark can show what it points at"
# ...and the stub body no longer carries its own flat copy of the same facts.
assert "<h2>Recorded facts</h2>" not in r.text, "the flat stub list must be gone"

pages.save_page(con, 1, "<h2>Overview</h2><p>Julia.</p>", "prose", "sonnet")
r = c.get("/world/1/entity/1")
assert "<h2>Fact appendix" in r.text
assert ">Abilities" in r.text and "Ch 23" in r.text
assert 'class="prov-cite"' in r.text, "the source pointer is a provenance block"
assert "data-cite=" in r.text, "and its mark can show what it points at"

# Provisional facts appear, but in their OWN section - never merged into the
# approved appendix, and never counted as canon.
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) VALUES "
            "(1, 1, 'Julia may be the lost heir of Porak.', 'provisional')")
con.commit()
assert not any("lost heir" in f["html"]
               for g in pages.fact_appendix(con, 1, 1) for f in g["facts"]), \
    "a provisional fact must never reach the approved appendix"
prov = pages.fact_appendix(con, 1, 1, status="provisional")
assert [f["html"] for g in prov for f in g["facts"]] \
    and any("lost heir" in f["html"] for g in prov for f in g["facts"])
r = c.get("/world/1/entity/1")
assert "Awaiting approval" in r.text, "provisional facts need their own section"
assert "lost heir" in r.text

# As-of mode hides what the reader has not reached, in BOTH buckets.
assert pages.fact_appendix(con, 1, 1, allowed=set()) == []
assert pages.fact_appendix(con, 1, 1, allowed=set(), status="provisional") == []
assert pages.fact_appendix(con, 1, 1, allowed={1}) != []
print("fact appendix OK")
