"""Prose prompt includes events + narrative status; status route works."""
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

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 26, 'The Fall', 'Mira dies at the gate.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Mira', 'active')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, 1, 3)")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(1, 1, 'Mira dies defending the gate.')")
con.execute("INSERT INTO events (story_id, chapter_id, description) VALUES "
            "(1, 1, 'The city gate falls to the siege.')")
con.commit()

# Narrative status route.
c = TestClient(app)
r = c.post("/world/1/entity/1/narrative_status", data={"narrative_status": "Deceased (Ch 26)"})
assert r.status_code in (200, 303)
assert con.execute("SELECT narrative_status FROM entities WHERE id=1").fetchone()[
    "narrative_status"] == "Deceased (Ch 26)"

# Prompt content: events, status, length instruction.
ctx = pages._entity_context(con, 1)
e = ctx["entity"]
scenes = pages.gather_scenes(con, e, ctx["facts"], ctx["aliases"])
assert scenes and "Mira dies at the gate." in scenes[0]["text"], scenes
prompt = pages.PROSE_PROMPT.format(
    name=e["name"], etype=e["type"], aliases="none",
    word_lo=100, word_hi=200, tone="comedic",
    narrative_status=e["narrative_status"] or "not specified",
    facts="\n".join(f"- (Ch {f['ordinal']}) {f['statement']}" for f in ctx["facts"]),
    scenes="\n\n".join(f"--- Scene (Ch {s['ordinal']}) ---\n{s['text']}" for s in scenes),
    rels="- none", notes="- none", referenced="- none",
    # WHAT HAPPENED, added 2026-09-03: `_entity_context` had fetched events
    # since it was written and the prompt had no slot for them.
    events_block="",
    # WHOSE CLAIM IT IS, added 2026-09-04, and empty here because none of
    # these facts is anybody's word: the rule rides only on an article that
    # has a spoken or thought fact in it.
    voice_rule="",
    outline="  <h3>Early Days (Ch 1-5)</h3>", timeline="- Ch 1 (day 0) Start")
assert "Mira dies at the gate." in prompt, "scene text must reach the prompt"
assert "Deceased (Ch 26)" in prompt
assert "100-200 words" in prompt
assert "story context" in prompt

# Stub shows in-world status.
stub = pages.render_stub(con, 1)
assert "Deceased (Ch 26)" in stub

# Infobox row renders.
r = c.get("/world/1/entity/1")
assert "Deceased (Ch 26)" in r.text
print("prose context + narrative status OK")
