"""Scene splitting on ellipsis breaks, scene selection for facts, rank fallback."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ingest, pages

# --- splitting: all ellipsis variants; prose ellipses do NOT split ---
text = ("Scene one. Kaeli waited...\n\n...\n\nScene two with Maren.\n\n. . .\n\n"
        "Scene three.\n\n…\n\nScene four.\n\n....\n\nScene five.")
scenes = ingest.split_scenes(text)
assert len(scenes) == 5, scenes
assert scenes[0].startswith("Scene one") and "waited..." in scenes[0]
assert scenes[3] == "Scene four."
assert not ingest.is_scene_break("He paused... then spoke.")
assert ingest.is_scene_break("  …  ")
assert ingest.is_scene_break(". . .")
print("scene splitting OK:", len(scenes), "scenes")

# --- scene selection: pick the scene backing the fact ---
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
chapter = ("Kaeli argued with the council about the harvest.\n\n...\n\n"
           "Kaeli climbed the tower and stole the sealed letter from the archive.\n\n"
           "...\n\nMaren cooked dinner alone.")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 7, 'C7', ?)",
            (chapter,))
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Kaeli', 'active')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(1, 1, 'Kaeli stole the sealed letter from the archive.')")
con.commit()
e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
facts = con.execute("SELECT id, chapter_id, statement, NULL AS ordinal FROM facts").fetchall()
picked = pages.gather_scenes(con, e, facts, [])
assert len(picked) == 1 and "stole the sealed letter" in picked[0]["text"], picked
assert "cooked dinner" not in picked[0]["text"]
print("scene selection OK")

# --- rank: <=10 facts short-circuits without any call; failure falls back ---
assert pages.rank_facts(con, None, e, facts) == list(facts)
many = [dict(id=i, chapter_id=1, statement=f"fact {i}", ordinal=i) for i in range(20)]
from wikimatica.ai import ClaudeError

with fakecall.patched(side_effect=ClaudeError("boom")):
    try:
        got = pages.rank_facts(con, None, e, many)
    except Exception:
        got = None
assert got is not None and len(got) == 10, got
print("rank fallback OK")

# --- trimming: oversized scenes get cut to the cap ---
big_facts = [dict(id=1, chapter_id=1, statement="Kaeli stole the letter.", ordinal=7)]
con.execute("UPDATE chapters SET text=? WHERE id=1",
            ("Kaeli stole the letter. " * 3000,))
con.commit()
picked = pages.gather_scenes(con, e, big_facts, [], cap=5000)
total = sum(len(s["text"]) for s in picked)
assert total <= 7000, total  # trimmed down toward the cap
assert picked[0]["text"].endswith("[trimmed]")
print("scene trimming OK")
