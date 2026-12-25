"""Refine's scope resolver — the four selectors (plan §18.2).

HIS RULING, 2026-09-01: all four ship and they COMBINE. They cut the record
along different axes — a character, a doubt, a stretch of book, a thing that
went wrong — so a run is their union rather than a choice between them.

  * every selector returns the same three lists every job already takes, so no
    job ever learns how the selection was made
  * `doubtful` is WIDER than confidence alone: unruled, waived and
    `unverified`-cited rows are doubtful too
  * `flagged` finally reads the instrument, which nothing outside a job ever has
  * an EMPTY selection is not "everything" — Refine re-reads the manuscript,
    and a mis-click must not mean the whole book on a local model
  * a re-read caps to the densest chapters, which is what makes it a refine
    rather than a rescan
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import db_next as dn  # noqa: E402

_TMP = Path(tempfile.mkdtemp()) / "next.db"
import wikimatica.db as _db  # noqa: E402
_db.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()
con = dn.connect()

from wikimatica import refine  # noqa: E402

con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'Book One', 1);
INSERT INTO chapters (id, work_id, ordinal, title, text) VALUES
  (1, 1, 1, 'One',   'Anne fell.'),
  (2, 1, 2, 'Two',   'The hare ran.'),
  (3, 1, 3, 'Three', 'The Queen shouted.');
INSERT INTO entities (id, world_id, type, name) VALUES
  (1, 1, 'character', 'Anne Liddell'),
  (2, 1, 'character', 'Bartholomew Hare'),
  (3, 1, 'character', 'The Queen'),
  (4, 1, 'character', 'Nobody Special');
INSERT INTO mentions (entity_id, chapter_id, count) VALUES
  (1, 1, 40), (1, 2, 9), (1, 3, 1), (2, 2, 5);
""")
# One sure fact, and four kinds of doubt -- one per reason `by_doubt` accepts.
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence) "
            "VALUES (1, 4, 'Nobody is certain.', 'canon', 0.95)")
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence) "
            "VALUES (2, 1, 'Anne is unsure.', 'canon', 0.20)")
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence) "
            "VALUES (3, 2, 'The hare is unruled.', 'provisional', 0.99)")
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence, "
            "waived) VALUES (4, 3, 'The Queen was held back.', 'canon', 0.99, "
            "'no citation')")
con.commit()

# A fact that scores perfectly but whose citation nothing ever checked.
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence) "
            "VALUES (5, 3, 'The Queen shouted once.', 'canon', 0.99)")
con.execute("INSERT INTO sentences (id, source_kind, source_id, idx, "
            "start_char, end_char, hash) VALUES (1, 'chapter', 3, 1, 0, 18, 'h')")
con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
            "source_kind, source_id, cited_by) VALUES "
            "('fact', 5, 1, 'chapter', 3, 'unverified')")
con.commit()


# ------------------------------------------------------------- doubtful
d = refine.by_doubt(con, 1)
assert 1 in d["entities"], "a low score is doubt"
assert 2 in d["entities"], "an unruled row is doubt, whatever it scored"
assert 3 in d["entities"], "a waived row is doubt, and an unverified citation is too"
assert 4 not in d["entities"], "a sure fact is not doubt: %r" % (d["entities"],)
print("doubtful: low, unruled, waived and unverified all count OK")

# The bar is the band a writer reads, not an unrelated number.
assert refine.band_of(refine.DOUBT_BAR) == "probably real"
assert refine.band_of(refine.DOUBT_BAR - 0.01) != "probably real"
print("doubtful: the bar and the band agree by construction OK")


# -------------------------------------------------------------- flagged
# The instrument names what went wrong; nothing outside a job ever read it.
for kind, tid, k in (("fact", 2, "held"), ("entity", 2, "collision"),
                     ("thread", 7, "composite")):
    con.execute("INSERT INTO instrument_events (kind, target_kind, target_id) "
                "VALUES (?, ?, ?)", (k, kind, tid))
con.commit()
f = refine.by_flagged(con, 1)
assert 1 in f["entities"], "a troubled FACT scopes to the entity carrying it"
assert 2 in f["entities"], "a troubled entity scopes to itself"
assert 7 in f["threads"]

# A row a later ruling removed must not scope a run: the instrument records
# what HAPPENED, not what is still there.
con.execute("INSERT INTO instrument_events (kind, target_kind, target_id) "
            "VALUES ('held', 'entity', 999)")
con.commit()
assert 999 not in refine.by_flagged(con, 1)["entities"], "scoped to a ghost"
print("flagged: reads the instrument, and skips rows that have since gone OK")


# ------------------------------------------------------------- chapters
c = refine.by_chapters(con, 1, first=2, last=3)
assert c["chapters"] == [2, 3], c
assert len(refine.by_chapters(con, 1)["chapters"]) == 3, "no range means all"
assert refine.by_chapters(con, 1, chapter_ids=[1])["chapters"] == [1]
print("chapters: a range by ordinal, which is what he reads by OK")


# ---------------------------------------------------------- they COMBINE
sel = refine.scope(con, 1, entities=[4], doubtful=True, flagged=True,
                   first=1, last=1)
assert set(sel["selectors"]) == {"entities", "doubtful", "flagged", "chapters"}
assert 4 in sel["entities"], "a hand-picked entity survives the union"
assert 1 in sel["entities"] and 2 in sel["entities"], "so does every other axis"
assert sel["chapters"] == [1]
# One list per kind, sorted and deduplicated, whichever way it was chosen.
assert sel["entities"] == sorted(set(sel["entities"]))
print("scope: the four selectors union rather than compete OK")

# AN EMPTY SELECTION IS NOT EVERYTHING. `secondlook.targets` falls back to the
# whole world, which is right for a sweep and ruinous for a re-read.
empty = refine.scope(con, 1)
assert empty["empty"] is True
assert not empty["entities"] and not empty["chapters"], empty
print("scope: choosing nothing selects nothing, and says so OK")

# Threads follow the chapters when none were named -- one rule for what a
# thread belongs to, shared with `secondlook.targets`.
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "status) VALUES (1, 1, 'Why did Anne fall?', 2, 'canon')")
con.commit()
assert 1 in refine.scope(con, 1, first=2, last=2)["threads"]
assert 1 not in refine.scope(con, 1, entities=[4])["threads"], \
    "an entity selection must not drag in every thread"
print("scope: threads follow the chapters, not the whole story OK")


# ------------------------------------------------- what a re-read reads
# A protagonist appears everywhere, so the cap is what makes this a refine
# rather than a rescan -- the legacy screen's judgement, kept.
assert refine.chapters_for(con, [1]) == [1, 2, 3], "densest first"
assert refine.chapters_for(con, [1], cap=2) == [1, 2]
assert refine.chapters_for(con, []) == []
print("re-read: the densest chapters first, capped OK")


# ----------------------------------------------------------- the quote
s = refine.summarise(con, 1, refine.scope(con, 1, entities=[1, 3]))
assert s["entities"] == 2 and s["facts"] == 3, s
assert s["selectors"] == ["entities"]
print("quote: a run can be priced before it spends OK")

con.close()
print("\ntest_refine_scope OK")
