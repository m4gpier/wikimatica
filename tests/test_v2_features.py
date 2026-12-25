"""Backup, continuity checks, graph data, reader model, batch summaries."""
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

tmp = Path(tempfile.mkdtemp())
db.DB_PATH = tmp / "t.db"
db.BACKUP_DIR = tmp / "backups"
db.init()

from fastapi.testclient import TestClient

from wikimatica import continuity, reader, runner
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name, tone) VALUES ('W', 'comedic')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 1, 'C1', 'x')")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 2, 'C2', 'y')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Mira', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Rook', 'active')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type, note) VALUES "
            "(1, 2, 'ally', 'uneasy')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, 1, 9)")
con.commit()

# --- backup ---
p = db.backup()
assert p and p.is_file() and p.stat().st_size > 0
print("backup OK:", p.name)

# --- continuity: candidate pairing + judged flag + note suppression ---
t0 = time.time()
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1, 1, 'Mira has blue eyes and a scar.', ?)", (t0 - 100,))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1, 2, 'Mira has brown eyes and a scar.', ?)", (t0 + 5,))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(2, 2, 'Rook owns a boat.', ?)", (t0 + 5,))
con.commit()
pairs = continuity.candidate_pairs(con, 1, since=t0)
assert len(pairs) == 1 and pairs[0]["entity"] == "Mira", pairs

verdict = [{"pair": 1, "contradicts": True, "why": "eye color differs"}]
with fakecall.patched(
           return_value=(verdict, {"input_tokens": 100, "output_tokens": 40})):
    stats = continuity.check_run(con, None, 1, since=t0)
assert stats["flagged"] == 1 and stats["suppressed"] == 0, stats
flag = con.execute("SELECT * FROM flags WHERE kind='continuity'").fetchone()
assert "eye color differs" in flag["detail"] and flag["status"] == "open"

# With a misdirection note the same contradiction lands suppressed.
con.execute("DELETE FROM flags")
con.execute("INSERT INTO notes (type, body, target_kind, target_id, created_at) VALUES "
            "('misdirection', 'the eye change is deliberate', 'entity', 1, ?)", (t0,))
con.commit()
with fakecall.patched(
           return_value=(verdict, {"input_tokens": 100, "output_tokens": 40})):
    stats = continuity.check_run(con, None, 1, since=t0)
assert stats["suppressed"] == 1 and stats["flagged"] == 0, stats
print("continuity OK: flagged, then suppressed by misdirection note")

# --- graph data ---
r = c.get("/world/1/graph.json")
g = r.json()
assert len(g["nodes"]) == 2 and len(g["edges"]) == 1, g
assert g["edges"][0]["data"]["label"] == "ally · uneasy"
assert g["edges"][0]["data"]["reltype"] == "ally"
assert c.get("/world/1/graph").status_code == 200
print("graph OK")

# --- reader model ---
con.execute("INSERT INTO events (story_id, chapter_id, description) VALUES "
            "(1, 1, 'Mira arrives in town.')")
con.commit()
fake_model = {"knows": ["Mira arrived in town."],
              "believes": ["The letter is from her father."],
              "wonders": ["Who actually sent the letter?"]}
with fakecall.patched(
           return_value=(fake_model, {"input_tokens": 500, "output_tokens": 200})):
    reader.generate(con, 1, "sonnet")
got = reader.get(con, 1)
assert got["believes"] == ["The letter is from her father."], got
r = c.get("/world/1/reader")
assert "Who actually sent the letter?" in r.text
print("reader model OK")

# --- batch summaries ---
with fakecall.patched(
           return_value=({"1": "Mira, scarred wanderer.", "2": "Rook, boat owner."},
                         {"input_tokens": 300, "output_tokens": 80})):
    run_id = runner.start_summaries(1, "haiku", False)
    for _ in range(50):
        st = con.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()["status"]
        if st != "running":
            break
        time.sleep(0.1)
assert st == "done", st
assert con.execute("SELECT summary FROM entities WHERE id=1").fetchone()["summary"] == \
    "Mira, scarred wanderer."
print("batch summaries OK")

# --- flag dismiss route ---
fid = con.execute("SELECT id FROM flags LIMIT 1").fetchone()["id"]
c.post(f"/world/1/flags/{fid}", data={"action": "dismiss"})
assert con.execute("SELECT status FROM flags WHERE id=?", (fid,)).fetchone()[
    "status"] == "dismissed"
print("flag dismiss OK")
print("all v2 feature tests passed")
