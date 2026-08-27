"""Adaptive length scaling, tone plumbing, and prompt proportion rules."""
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
from wikimatica.extraction import build_prompt

# Length scaling: Kinnby-tier vs Utarou-tier.
kinnby = pages.word_target(facts_n=6, chapters_n=1, mentions_n=14)
utarou = pages.word_target(facts_n=80, chapters_n=47, mentions_n=1092)
mid = pages.word_target(facts_n=25, chapters_n=15, mentions_n=200)
print(f"targets: kinnby={kinnby}, mid={mid}, utarou={utarou}")
assert 100 <= kinnby <= 250, kinnby
assert 800 <= mid <= 1500, mid
assert 2500 <= utarou <= 5000, utarou
assert pages.word_target(0, 0, 0) == 100          # floor
assert pages.word_target(500, 100, 99999) == 5000  # cap

# Tone: set via route, reaches extraction prompt.
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('Monster Girls')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.commit()
c = TestClient(app)
r = c.post("/worlds/1/tone", data={"tone": "comedic isekai LitRPG"})
assert r.status_code in (200, 303)
assert con.execute("SELECT tone FROM worlds WHERE id=1").fetchone()["tone"] == \
    "comedic isekai LitRPG"
prompt = build_prompt(con, 1, "C1", "Some chapter.", False, story_id=1)
assert "comedic isekai LitRPG" in prompt

# Prose prompt template has the new rules.
for probe in ["{word_lo}", "{tone}", "single brief interaction gets one sentence",
              "Narrative function", "gap in the record at most once"]:
    assert probe in pages.PROSE_PROMPT, f"missing: {probe}"
print("adaptive prose + tone OK")
