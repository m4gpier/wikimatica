"""Sentence numbering, fact structure, citation, and surviving an edit.

The citation layer of the LLM rebuild (wikimatica/nlp.py + anchors.py). Each
test pins a behaviour the design depends on:

  * a mid-sentence quote must not leave an uncitable lowercase fragment
  * a REFORMAT must not break anchors; a REWRITE must
  * "owns a sword" and "has a sword" must collapse; "has a scar" must not
  * a citation that is already recorded must COLLIDE rather than duplicate
  * an edit re-points what it can, marks what it cannot, and sends any row
    left without evidence back to provisional
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, db_next as dn, nlp

_TMP = Path(tempfile.mkdtemp()) / "next.db"
# BOTH paths. One database serves both schemas now, so setting only
# `dn.DB_PATH` leaves `db.DB_PATH` pointing at the REAL record - and
# anything that reaches for `db.connect()` writes to the author's own
# world list. It did exactly that once; never again from this file.
import wikimatica.db as _db  # noqa: E402
_db.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()
con = dn.connect()


# ------------------------------------------------------- sentence boundaries
CH1 = ('Alice was tired. The Queen shouted "Off with her head!" and everyone '
       'fell silent. "Who are you?" said the Caterpillar.')
spans = nlp.split(CH1)
got = [CH1[s:e] for s, e in spans]
assert got == [
    "Alice was tired.",
    'The Queen shouted "Off with her head!" and everyone fell silent.',
    '"Who are you?" said the Caterpillar.',
], got
print("lowercase continuations merge; quote+attribution already whole OK")

assert nlp.split("   ") == [] and nlp.split("") == []
print("empty and whitespace-only text produce no sentences OK")


# ------------------------------------------------------------------- hashing
base = 'She said "hello" - and left.'
assert nlp.sentence_hash(base) == nlp.sentence_hash(
    'She  said\n“hello” — and left.'), \
    "reformatting (whitespace, smart quotes, dash flavour) must NOT break an anchor"
assert nlp.sentence_hash(base) != nlp.sentence_hash('She said "goodbye" - and left.'), \
    "changing a word MUST break the anchor"
assert nlp.sentence_hash("Alice fell.") != nlp.sentence_hash("Alice fell?"), \
    "punctuation carries meaning and must stay in the hash"
print("hash folds formatting, keeps meaning OK")


# ----------------------------------------------------------- fact structure
def spo(s, e=""):
    return nlp.structure(s, e)


assert spo("Utarou has a sword.") == spo("Utarou owns a sword."), \
    "a synonym rewording must produce the same matching key"
assert spo("Utarou has a sword.") != spo("Utarou has a scar."), \
    "same frame, different object: twenty facts, not one restated twenty times"
assert spo("Beatrice resides in the tower.")[1] == "live"
assert spo("Alice fell down the rabbit hole.")[0] == "alice"
print("subject/predicate/object: rewordings collapse, objects stay apart OK")

assert nlp.fingerprint(7, "have", "a sword") == nlp.fingerprint(7, "HAVE", " A Sword ")
print("fingerprint normalises OK")


# ----------------------------------------------------------------- fixtures
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH1,))
con.execute("INSERT INTO notes (id, world_id, type, body, created_at) "
            "VALUES (1, 1, 'inbox', 'Alice was tired.', 0)")
con.execute("INSERT INTO entities (id, world_id, name) VALUES (1, 1, 'Alice')")
con.commit()

assert anchors.build(con, "chapter", 1) == 3
assert anchors.build(con, "note", 1) == 1
ch = con.execute("SELECT * FROM chapters WHERE id=1").fetchone()
assert ch["splitter_version"] == dn.SPLITTER_VERSION and ch["sentences_built_at"]
print("build numbers sentences and stamps the splitter version OK")

s1 = con.execute("SELECT id FROM sentences WHERE source_kind='chapter' AND "
                 "source_id=1 AND idx=1").fetchone()["id"]
s2 = con.execute("SELECT id FROM sentences WHERE source_kind='chapter' AND "
                 "source_id=1 AND idx=2").fetchone()["id"]
n1 = con.execute("SELECT id FROM sentences WHERE source_kind='note'").fetchone()["id"]
assert anchors.text_of(con, s1) == "Alice was tired."
print("a sentence id round-trips back to its prose OK")


# -------------------------------------------------------------- verification
assert anchors.verify(con, s1, "Alice was tired.")
assert anchors.verify(con, s2, "The Queen shouted about a head.")
assert not anchors.verify(con, s1, "Utarou forged a sword in the mountains."), \
    "a claim with no content in common with its cited sentence is not anchored"
assert not anchors.verify(con, 999999, "anything"), "a missing sentence never verifies"
print("verification catches an invented citation OK")


# ----------------------------------------------------------------- citing
con.execute("INSERT INTO facts (id, entity_id, statement) VALUES "
            "(1, 1, 'Alice was tired.')")
con.commit()
assert anchors.cite(con, "fact", 1, s1, primary=True) is True
assert anchors.cite(con, "fact", 1, s1) is False, \
    "the same sentence twice must COLLIDE - this is the anti-rewording guard"
assert con.execute("SELECT COUNT(*) c FROM citations").fetchone()["c"] == 1
assert anchors.cite(con, "fact", 1, n1) is True
assert anchors.support(con, "fact", 1) == {"chapter": 1, "note": 1, "total": 2}
print("citing collides on repeat, and support counts by kind OK")


# ============================================================= SURVIVING AN EDIT
# 1. A pure reformat: nothing breaks.
con.execute("UPDATE chapters SET text=? WHERE id=1",
            (CH1.replace(". ", ".\n\n").replace('"', "“"),))
con.commit()
stats = anchors.reanchor(con, "chapter", 1)
assert stats["broken"] == 0, f"a reformat must break nothing: {stats}"
assert con.execute("SELECT COUNT(*) c FROM citations WHERE anchor_state='broken'"
                   ).fetchone()["c"] == 0
print(f"reformat survives: {stats} OK")

# 2. A real rewrite that DELETES the cited sentence.
con.execute("UPDATE facts SET status='canon' WHERE id=1")
con.execute("UPDATE chapters SET text=? WHERE id=1",
            ('The Queen shouted "Off with her head!" and everyone fell silent. '
             '"Who are you?" said the Caterpillar.',))
con.commit()
stats = anchors.reanchor(con, "chapter", 1)
assert stats["broken"] >= 1, f"a deleted sentence must break its citations: {stats}"
row = con.execute("SELECT * FROM facts WHERE id=1").fetchone()
assert row["status"] == "canon", \
    "the note still supports it, so the fact keeps its ruling"
print(f"deleted sentence breaks its anchor, surviving source holds: {stats} OK")

# 3. Now remove the LAST surviving source: the fact must go back for a ruling.
con.execute("UPDATE citations SET anchor_state='broken' WHERE source_kind='note'")
con.commit()
n = anchors._revert_unsupported(con)
assert n == 1, n
assert con.execute("SELECT status FROM facts WHERE id=1").fetchone()[
    "status"] == "provisional", \
    "a row whose evidence is entirely gone returns to the queue"
print("a fact with no surviving source reverts to provisional OK")

# 4. A detached sentence keeps its row (citations stay referential) and takes a
#    negative index, so nothing can cite it again.
detached = con.execute(
    "SELECT COUNT(*) c FROM sentences WHERE idx < 0").fetchone()["c"]
assert detached >= 1, "a vanished sentence keeps its row, negatively indexed"
assert con.execute("SELECT COUNT(*) c FROM citations WHERE sentence_id NOT IN "
                   "(SELECT id FROM sentences)").fetchone()["c"] == 0, \
    "no citation may be left pointing at nothing"
print("detached sentences keep citations referential OK")


# ------------------------------------------------------- rejections lapse
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (2, 1, 2, 'Beatrice guards the tower.')")
con.commit()
anchors.build(con, "chapter", 2)
sb = con.execute("SELECT id, hash FROM sentences WHERE source_id=2 AND "
                 "source_kind='chapter'").fetchone()
con.execute("INSERT INTO rejections (world_id, target_kind, fingerprint, "
            "sentence_id, source_hash, ruled_at) VALUES (1,'fact','x',?,?,0)",
            (sb["id"], sb["hash"]))
con.commit()

anchors.reanchor(con, "chapter", 2)          # unchanged text
assert con.execute("SELECT COUNT(*) c FROM rejections").fetchone()["c"] == 1, \
    "a rejection must HOLD while its sentence is untouched"

con.execute("UPDATE chapters SET text='Beatrice abandoned the tower.' WHERE id=2")
con.commit()
stats = anchors.reanchor(con, "chapter", 2)
assert stats["lapsed"] == 1, stats
assert con.execute("SELECT COUNT(*) c FROM rejections").fetchone()["c"] == 0, \
    "editing the sentence behind a rejection must let the item be asked again"
print("rejections hold while the source holds, and lapse when it changes OK")

# ============================================================ DRIFT (his ask)
# The three-way distinction. A sentence can survive an edit in three ways, and
# lumping the middle case in with either end loses real information:
#
#   moved / reformatted  -> the text is identical, nothing was lost
#   EDITED               -> recognisably the same sentence, changed
#   gone                 -> nothing supports the citation any more
#
# The middle one is only computable because a SKETCH is stored: after an edit
# the original words are gone, and a hash can only say "different".
assert nlp.similarity(nlp.sketch("Beatrice guards the tower faithfully."),
                      nlp.sketch("Beatrice guards the tall tower faithfully.")
                      ) >= anchors.DRIFT_MATCH, "a light edit must read as drift"
assert nlp.similarity(nlp.sketch("Beatrice guards the tower."),
                      nlp.sketch("The dragon burned the village.")) == 0.0
assert nlp.similarity(nlp.sketch("Alice fell."), nlp.sketch("Alice fell.")) == 1.0
assert nlp.similarity("", nlp.sketch("Alice fell.")) == 0.0
print("sketch similarity separates edit from rewrite OK")

con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(3, 1, 3, 'Beatrice guards the tower faithfully.')")
con.commit()
anchors.build(con, "chapter", 3)
sd = con.execute("SELECT id FROM sentences WHERE source_id=3 AND "
                 "source_kind='chapter'").fetchone()["id"]
assert con.execute("SELECT sketch FROM sentences WHERE id=?",
                   (sd,)).fetchone()["sketch"], "build must store a sketch"

con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence, "
            "confidence_regime, confidence_at) VALUES "
            "(9, 1, 'Beatrice guards the tower.', 'canon', 0.9, 'python', 123.0)")
con.commit()
anchors.cite(con, "fact", 9, sd, primary=True)

# A light edit: one word added.
con.execute("UPDATE chapters SET text='Beatrice guards the tall tower "
            "faithfully.' WHERE id=3")
con.commit()
stats = anchors.reanchor(con, "chapter", 3)
assert stats["drifted"] == 1 and stats["broken"] == 0, stats

cit = con.execute("SELECT anchor_state FROM citations WHERE target_id=9 AND "
                  "target_kind='fact'").fetchone()
assert cit["anchor_state"] == "drifted", cit["anchor_state"]

row = con.execute("SELECT * FROM facts WHERE id=9").fetchone()
assert row["status"] == "canon", \
    "a drifted source must NOT cost the row its ruling - the evidence still " \
    "says roughly this, and reverting would punish the author for a typo fix"
assert row["confidence"] == 0.9, "the score itself is left for phase 4 to redo"
assert row["confidence_at"] is None, \
    "but it is marked STALE, because a source that changed underneath a fact " \
    "is genuinely less certain - no invented penalty number, just 'rescore me'"
assert stats["stale"] == 1, stats
print("a light edit drifts: ruling held, score marked stale OK")

# Drift still counts as evidence, so support does not fall.
assert anchors.support(con, "fact", 9)["total"] == 1, \
    "a drifted citation is weakened, not removed"

# A rewrite past the threshold breaks instead.
con.execute("UPDATE chapters SET text='The dragon burned the village to "
            "ashes.' WHERE id=3")
con.commit()
stats = anchors.reanchor(con, "chapter", 3)
assert stats["broken"] == 1 and stats["drifted"] == 0, stats
assert con.execute("SELECT status FROM facts WHERE id=9").fetchone()[
    "status"] == "provisional", \
    "past the threshold the evidence is gone, and the ruling IS stale"
print("a rewrite past the threshold breaks and reverts OK")


# ------------------------------------------- the purge closes its transaction
# `purge_orphans` used to commit only when it had deleted something. Python's
# sqlite3 opens a write transaction on the first DELETE whether or not any row
# matches, so on a CLEAN database - the state right after a world reset - it
# left that transaction open, holding a RESERVED lock. The scan's other
# connection to the same file then waited out its ten-second busy timeout and
# died with "database is locked" on the first progress line it tried to write.
# Two connections address one file now, so this is not theoretical.
_second = _db.connect()
assert anchors.purge_orphans(con) == 0, "nothing to purge on a clean record"
_second.execute("DELETE FROM worlds WHERE id=9821")
_second.execute("INSERT INTO worlds (id, name) VALUES (9821, 'lockcheck')")
_second.commit()
_second.execute("DELETE FROM worlds WHERE id=9821")
_second.commit()
_second.close()
print("a purge that deletes nothing still releases the database OK")


# ---------------------------------------------- the rarity cache in the pool
# `_RARITY_CACHE` was keyed on `id(con)`. The citation-read pool (plan 5.2)
# gives every worker its own short-lived connection, so a pooled read could
# never hit the cache, and each worker's dead entry churned the 24-slot
# eviction. Keyed on the database FILE the pool shares it; the two writers of
# `sentences` invalidate their source's entry; a lock guards the shared dict.
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (50,1,50,?)",
            ("The wyvern slept. The wyvern dreamed of gold. Gold is heavy.",))
con.commit()
anchors.build(con, "chapter", 50)

w1 = anchors.rarity(con, "chapter", 50)
_worker = dn.connect()
assert anchors.rarity(_worker, "chapter", 50) is w1, \
    "a second connection to the SAME file must hit the cache - the pool's case"

con.execute("UPDATE chapters SET text=? WHERE id=50",
            ("The dragon slept alone.",))
con.commit()
anchors.build(con, "chapter", 50)
w2 = anchors.rarity(_worker, "chapter", 50)
assert w2 is not w1 and "dragon" in w2, \
    "rebuilding a source's sentences must drop its cached weights"
_worker.close()
print("rarity cache is shared per file and dropped on rebuild OK")

_TMP2 = Path(tempfile.mkdtemp()) / "other.db"
dn.init(_TMP2)
_other = dn.connect(_TMP2)
_other.execute("INSERT INTO worlds (id, name) VALUES (1, 'W2')")
_other.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
_other.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'B')")
_other.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (50,1,50,?)",
               ("A knight polished his shield.",))
_other.commit()
anchors.build(_other, "chapter", 50)
w_other = anchors.rarity(_other, "chapter", 50)
assert "knight" in w_other and w_other is not w2, \
    "two databases sharing a source id must not share weights"
assert anchors.rarity(con, "chapter", 50) is w2, \
    "the other file's build must not evict this file's entry"
_other.close()
print("rarity cache keeps two databases apart OK")

import threading as _threading  # noqa: E402

anchors._RARITY_CACHE.clear()
_got: list = []
def _pool_read():
    c = dn.connect()
    try:
        _got.append(anchors.rarity(c, "chapter", 50))
    finally:
        c.close()
_threads = [_threading.Thread(target=_pool_read) for _ in range(4)]
for t in _threads:
    t.start()
for t in _threads:
    t.join()
assert len(_got) == 4 and all(g == _got[0] for g in _got), \
    "four workers racing one source must all get the same weights, no error"
print("rarity cache survives concurrent workers OK")


con.close()
print("all anchor tests passed")
