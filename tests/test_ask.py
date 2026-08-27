"""Ask-the-wiki: evidence gathering, degraded mode, cited linked answers."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ai, ask

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1, 1, 3, 'Adam judges the heretic at Dryholm and reports back.')")
con.execute("INSERT INTO entities (id, world_id, type, name, status, summary) "
            "VALUES (1, 1, 'character', 'Adam', 'active', 'Templar enforcer.')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(1, 1, 'Adam answers to Vicar John.')")
con.commit()

# Evidence: OR-keyword match (a natural question never matches every word).
ev = ask.gather(con, 1, "Who does Adam answer to?")
assert any("Vicar John" in e["text"] for e in ev), ev
assert any(e["source"] == "entity" for e in ev), "summary evidence missing"

# Degraded: the LLM call fails -> note plus raw evidence, no fabricated answer.
with patch("wikimatica.ai.call_json",
           side_effect=ai.ClaudeError("no backend")):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["answer_html"] is None and "failed" in r["note"] and r["evidence"], r

# Happy path: the answer is sanitized and its [Ch N] citations become links
# to the actual cited chapter.
def fake(prompt, model, timeout=600, **kwargs):
    assert "EVIDENCE" in prompt and "Vicar John" in prompt
    return ({"answer_html": "<p>Adam answers to Vicar John. [Ch 3]"
                            "<script>alert(1)</script></p>"},
            {"input_tokens": 5, "output_tokens": 5, "log_name": None})


with patch("wikimatica.ai.call_json", side_effect=fake):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["answer_html"] and "[Ch 3]" in r["answer_html"], r
assert '/world/1/chapter/1' in r["answer_html"], "citation must link the chapter"
assert "<script" not in r["answer_html"], "answer must be sanitized"

# No matching terms at all -> honest empty, no LLM call.
r = ask.ask(con, 1, "zzz qqq xxyzzy")
assert r["answer_html"] is None and not r["evidence"], r
print("ask-the-wiki OK")
