"""P7, plan 12.2: what an article was written from, and what that answers.

`derivations` was declared on day one of the rebuild — *"Summaries and article
sections are derived from FACTS, not read from text, so their provenance is a
list of fact ids. That is what makes a stale summary or section mechanically
detectable"* — and NOTHING in the application had ever inserted a row into it.
The sixth table in that class, after `citations.role`, the contradiction flag
kind, `run_id`, `uncontradicted` and `search_terms`.

WHAT IT FIXES. Staleness was one side of a timestamp: canon facts CREATED
after `generated_at`. So an article stayed "current" after a fact it was built
on was retired, demoted out of canon, or deleted outright — which is the case
that matters most, because the article now states something the record has
withdrawn. Comparing two sets sees both directions and needs no timestamp.

WHAT IS RECORDED IS WHAT THE MODEL WAS GIVEN, exactly — not what the prose
"used". That second question is about paraphrase and cannot be answered
mechanically without a bar to calibrate, and there is no prose article on his
record to calibrate one on: all 40 of his pages are stubs.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import matrix, pages  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1,1,'Utarou','character','canon')")
NOW = time.time()
for i in (1, 2, 3, 4):
    con.execute("INSERT INTO facts (id, entity_id, statement, status, "
                "confidence, created_at) VALUES (?,1,?,'canon',0.9,?)",
                (i, f"Utarou fact {i}.", NOW - 100))
con.commit()


# ------------------------------------------------ NOTHING WROTE TO IT BEFORE
# Stated positively, because "the table exists" was true for a week while
# nothing put a row in it.
import inspect  # noqa: E402

src = inspect.getsource(pages)
assert "INSERT OR IGNORE INTO derivations" in src, \
    "something must actually write the provenance"
assert "record_derivation(con, entity_id, facts_used)" in src, \
    "and the writing pass must call it with what the model was given"


# ------------------------------------------------------ A STUB IS NOT STALE
pages.save_page(con, 1, "<p>stub</p>", "stub")
assert pages.staleness_of(con, 1) == {"added": 0, "removed": 0, "known": True}, \
    "a stub regenerates for nothing, so it is never out of date"


# ------------------------------------- AN ARTICLE, AND WHAT IT WAS MADE FROM
pages.save_page(con, 1, "<p>An article about Utarou.</p>", "prose", "m")
facts = [dict(r) for r in con.execute("SELECT id FROM facts WHERE entity_id=1")]
assert pages.record_derivation(con, 1, facts) == 4
assert pages.staleness_of(con, 1) == {"added": 0, "removed": 0, "known": True}
print("an article records the four facts it was written from, and is not "
      "stale the moment it is written OK")


# -------------------------------------------------- A FACT ADDED SINCE
# AFTER the article, or the timestamp fallback below has nothing to find.
LATER = con.execute("SELECT generated_at FROM pages WHERE entity_id=1"
                    ).fetchone()[0] + 1
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence, "
            "created_at) VALUES (5,1,'Utarou fact 5.','canon',0.9,?)", (LATER,))
con.commit()
assert pages.staleness_of(con, 1)["added"] == 1
print("a fact recorded since the article counts as one addition OK")


# ------------------------------------ AND THE HALF THE OLD COUNT COULD NOT SEE
# THIS is the case that matters: the article STATES something the record has
# withdrawn. A timestamp cannot see it, because nothing was created.
con.execute("UPDATE facts SET status='obsolete' WHERE id=2")
con.commit()
s = pages.staleness_of(con, 1)
assert s == {"added": 1, "removed": 1, "known": True}, s
# It is not the timestamp answering: fact 2 was created BEFORE the article.
assert con.execute("SELECT created_at FROM facts WHERE id=2").fetchone()[0] \
    < con.execute("SELECT generated_at FROM pages WHERE entity_id=1"
                  ).fetchone()[0]
# A deletion counts the same as a retirement — both are the record withdrawing
# what the article rests on.
con.execute("DELETE FROM derivations WHERE fact_id=3")
con.execute("DELETE FROM facts WHERE id=3")
con.commit()
assert pages.staleness_of(con, 1)["removed"] == 1, "the derivation went with it"
print("a fact retired or deleted since counts as one removal, which a "
      "timestamp could never see OK")


# -------------------------------------- AN OLD ARTICLE STILL GETS AN ANSWER
# ...and says which answer it is. An article written before provenance was
# recorded can only be measured the old way, and pretending otherwise would
# turn "I cannot tell" into "nothing has changed".
con.execute("DELETE FROM derivations WHERE target_id=1")
con.commit()
old = pages.staleness_of(con, 1)
assert old["known"] is False, "it must say the answer is the weaker one"
assert old["added"] == 1 and old["removed"] == 0, old
print("an article with no recorded provenance falls back to the timestamp, "
      "and says that is what it did OK")


# ------------------------------------------- BOTH DIRECTIONS REACH THE SCREEN
facts = [dict(r) for r in con.execute(
    "SELECT id FROM facts WHERE entity_id=1 AND status='canon'")]
pages.record_derivation(con, 1, facts)
con.execute("UPDATE facts SET status='obsolete' WHERE id=4")
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence, "
            "created_at) VALUES (6,1,'Utarou fact 6.','canon',0.9,?)", (LATER,))
con.commit()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
body = c.get("/world/1/entity/1").text
assert ">outdated<" in body
assert "1 new" in body and "1 gone" in body, \
    "his rule: no number is hidden, and there are two of them"
# THE WIKI INDEX AGREES, and counts both directions too — it counted only
# additions, so an article whose facts had been withdrawn read as current.
counts = pages.outdated_counts(con, 1)
assert counts.get(1) == 2, counts
print("the entity page and the wiki index both say how far the record has "
      "moved, in both directions OK")

con.close()
print("all derivation tests passed")
