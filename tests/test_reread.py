"""Reset one kind and read it again (wikimatica/reread.py).

HIS ASK, 2026-09-04: *"We need a 'reset and reread everything' button in the
UI, so Clean slate accessible from UI for any specific set of features that
can be reread (so you can do a new model to test)."*

WHY IT IS NOT A RESCAN. A scan reads every chapter for all six kinds and
skips what it has already read. Tuning one thing - a new model, a changed
ask, a new door guard - needs the opposite: throw ONE kind away across the
book and ask again, leaving the rest untouched. On his record the thread ask
changed four times in a day and the only way to see the difference was a
198-minute rescan of everything.

WHAT THESE PIN:

  * five kinds are resettable and ENTITIES ARE NOT - everything else hangs
    off an entity by foreign key, so "reset the entities" is the world being
    emptied, which is a different button with different confirmations
  * a wipe takes the rows, their CITATIONS, the PROPOSALS waiting on them and
    the progress marks that would make the re-read skip the chapter
  * a single-kind read is ONE call a chapter, which is what makes it
    affordable
  * the form is untrusted: an unknown kind is dropped, an empty pick wipes
    nothing
"""
import inspect
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, db_next as dn, extract, reread, runner

_TMP = Path(tempfile.mkdtemp()) / "next.db"
import wikimatica.db as _db_iso  # noqa: E402

_db_iso.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()
con = dn.connect()

CH = ("Beatrice found a sealed letter under the gate. "
      "She could not read the seal. "
      "Nobody knew who had left it there.")
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash, "
            "last_extracted_hash) VALUES (1,1,1,?,'h1','h1')", (CH,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash) "
            "VALUES (2,1,2,?,'h2')", ("Spring came at last.",))
con.execute("INSERT INTO entities (id, world_id, name, type) VALUES "
            "(1,1,'Beatrice','character')")
con.commit()
anchors.build(con, "chapter", 1)
sid = con.execute("SELECT id FROM sentences WHERE source_kind='chapter' AND "
                  "source_id=1 ORDER BY idx LIMIT 1").fetchone()["id"]


# --------------------------------------------- WHAT MAY BE THROWN AWAY
keys = [k for k, _l, _h in reread.offered()]
assert keys == ["facts", "events", "relationships", "threads", "aliases"], keys
assert "entities" not in reread.RESETTABLE, (
    "every other kind hangs off an entity by foreign key, so resetting them "
    "is emptying the world - a different button, with its own confirmations")
for key, spec in reread.RESETTABLE.items():
    for field in ("label", "table", "scope"):
        assert spec.get(field), f"{key} declares no {field}"
    assert "world_id=?" in spec["scope"], (
        f"{key} must scope to ONE world, or a reset empties another book on "
        "the same shelf")
# THE FORM IS UNTRUSTED.
assert reread.clean(["threads", "nonesuch", "entities"]) == ["threads"]
assert reread.clean([]) == [] and reread.clean(None) == []
print(f"{len(keys)} kinds are resettable, entities are not, and an unknown "
      "name is dropped rather than raising OK")


# ------------------------------------- A WIPE TAKES EVERYTHING THAT POINTS
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (1,1,'Who left it?',1,'ai')")
con.execute("INSERT INTO facts (id, entity_id, statement, origin) VALUES "
            "(1,1,'Beatrice found a letter.','ai')")
con.commit()
anchors.cite(con, "thread", 1, sid, primary=True)
anchors.cite(con, "fact", 1, sid, primary=True)
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action,"
            " proposed, reason, status, created_at) VALUES "
            "(1,'thread',1,'sharpen','Who left the letter?','','pending',0)")
con.execute("INSERT INTO chapter_progress (chapter_id, run_id, kinds_done, "
            "state, text_hash) VALUES (1, 1, 'threads,facts', 'partial', 'h1')")
con.commit()

assert reread.counts(con, 1)["threads"] == 1
gone = reread.wipe(con, 1, ["threads"])
assert gone == {"threads": 1}, gone
assert not con.execute("SELECT 1 FROM threads").fetchone(), "the rows go"
assert not con.execute(
    "SELECT 1 FROM citations WHERE target_kind='thread'").fetchone(), (
    "a kind whose rows go and whose citations stay leaves the record "
    "pointing at nothing")
assert not con.execute(
    "SELECT 1 FROM proposals WHERE target_kind='thread'").fetchone(), (
    "and the queue must not offer cards about rows that no longer exist")
left = con.execute("SELECT kinds_done FROM chapter_progress WHERE "
                   "chapter_id=1").fetchone()["kinds_done"]
assert "threads" not in left and "facts" in left, (
    "the progress mark is what makes a re-read SKIP a chapter: after a wipe "
    f"it would say it had already answered for rows that are gone - {left!r}")
# AND ONLY THAT KIND. The fact and its citation are untouched.
assert con.execute("SELECT 1 FROM facts").fetchone()
assert con.execute(
    "SELECT 1 FROM citations WHERE target_kind='fact'").fetchone()
print("a wipe takes the rows, their citations, the cards waiting on them and "
      "the progress marks - and nothing of any other kind OK")


# ------------------------------------------ IT RE-READS WHAT WAS READ
readable = reread.chapters_to_read(con, 1)
assert readable == [1], (
    "chapter 2 has never been read, and offering it here would turn a tuning "
    f"pass into a scan of the rest of the book - {readable}")


# ------------------------------------- ONE KIND IS ONE CALL A CHAPTER
class _Counting:
    """Answers nothing, and counts how many times it was asked."""

    supports_schema = True

    def __init__(self):
        self.calls = 0

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.calls += 1
        # EVERY KIND, EMPTY. A bare `{}` misses the keys the ask requires and
        # trips the reject ladder into a narrowed re-ask, which would count
        # as a second call and make this test measure the ladder rather than
        # the packing.
        empty = json.dumps({k: [] for k in extract.KINDS})
        return {"text": empty, "input_tokens": 1, "output_tokens": 1,
                "estimated": False}


from wikimatica import matrix  # noqa: E402

matrix.seed_calls(con)
one = _Counting()
extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m", provider=one,
                     kinds=("threads",), profile="medium")
six = _Counting()
extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m", provider=six,
                     profile="medium")
assert one.calls < six.calls, (
    f"asking for one kind must cost less than asking for six - "
    f"{one.calls} against {six.calls}")
assert one.calls == 1, f"one kind is one call a chapter, not {one.calls}"
print(f"a single-kind read is {one.calls} call a chapter against {six.calls} "
      "for the whole scan OK")
# AN UNKNOWN KIND ASKS NOTHING rather than quietly falling back to all six.
none = _Counting()
extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m", provider=none,
                     kinds=("nonesuch",), profile="medium")
assert none.calls == 0, "a kind nothing declares must not become every kind"


# ----------------------------------------- THE RUN IS BOOKED LIKE ANY OTHER
assert "reread" in runner.PURPOSE and "reread" in runner.UNIT, (
    "a run kind with no purpose renders a blank box on the run page")
book = inspect.getsource(runner.start_reread)
assert "reread.clean" in book, "the route's list is untrusted"
assert "_gate(" in book and "clearing" in book, (
    "this is the one run that destroys before it builds, so what is going "
    "has to be in the sentence he confirms")
assert "_execute_scan_next" in book, (
    "a re-read is a scan with a wipe and a filter; a second executor is a "
    "second copy of the crash handling, the stop event and the ghost-run "
    "guard, every one of which was written after something went wrong")
ex = inspect.getsource(runner._execute_scan_next)
assert "wipe_kinds" in ex and "kinds=kinds" in ex
print("a re-read is booked like any other run, names what it deletes in the "
      "confirmation, and reuses the scan executor OK")

con.close()
print("all reread tests passed")
