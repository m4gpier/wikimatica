"""Refine's run engine and its absorption of the second look (plan §18.3-18.4).

  * a re-read SKIPS a chapter whose text has not changed (his ruling,
    2026-09-01) -- unless it never yielded anything for that entity, which is
    the blind-spot case, or he forces it
  * a run is priced before it spends, and says what it skipped
  * authority defaults from the profile and is overridable per run
  * REFINE ABSORBS THE SECOND LOOK: every one of its jobs stays reachable, and
    a job that quietly stopped being reachable is what ruling 4 exists to
    prevent
  * a failed chapter never kills the run
"""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import db_next as dn  # noqa: E402

_TMP = Path(tempfile.mkdtemp()) / "next.db"
import wikimatica.db as _db  # noqa: E402
_db.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()
# BOTH SCHEMAS BUILD THIS FILE, as they do in the running app (CLAUDE.md §2.1):
# `facts.authority` is one of the legacy columns `db.init()` adds, and the
# duplicate finder reads it. A fixture with only half the schema tests a
# database the app never has.
_db.init()
con = dn.connect()

from wikimatica import refine, secondlook  # noqa: E402

con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'Book One', 1);
INSERT INTO entities (id, world_id, type, name) VALUES
  (1, 1, 'character', 'Anne Liddell'),
  (2, 1, 'character', 'Bartholomew Hare');
""")
# Ch1 unchanged and already yielding for Anne. Ch2 unchanged and yielding
# nothing for her. Ch3 edited since it was last read.
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash, "
            "last_extracted_hash) VALUES (1, 1, 1, 'Anne fell.', 'h1', 'h1')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash, "
            "last_extracted_hash) VALUES (2, 1, 2, 'The hare ran.', 'h2', 'h2')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash, "
            "last_extracted_hash) VALUES (3, 1, 3, 'The Queen.', 'NEW', 'h3')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES "
            "(1, 1, 10), (1, 2, 5), (1, 3, 2)")
con.execute("INSERT INTO facts (id, entity_id, statement, status) VALUES "
            "(1, 1, 'Anne fell down a hole.', 'canon')")
con.execute("INSERT INTO sentences (id, source_kind, source_id, idx, "
            "start_char, end_char, hash) VALUES (1, 'chapter', 1, 1, 0, 10, 'x')")
con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
            "source_kind, source_id) VALUES ('fact', 1, 1, 'chapter', 1)")
con.commit()


# ------------------------------------------------- the skip, and its exception
pairs = refine.worth_rereading(con, [1], [1, 2, 3])
got = {cid for cid, _eid, _n in pairs}
assert 1 not in got, "Ch1 is unchanged AND already yielding — skip it"
assert 2 in got, "Ch2 is unchanged but has never yielded for her — still ask"
assert 3 in got, "Ch3's text has moved — always ask"
print("skip: unchanged and already yielding is skipped; the rest is asked OK")

# FORCE is the escape hatch. Without it "re-read it, I think it got this wrong"
# would do nothing at all, which is the way this ruling could go wrong.
forced = {cid for cid, _e, _n in refine.worth_rereading(con, [1], [1, 2, 3],
                                                        force=True)}
assert forced == {1, 2, 3}, forced
assert not refine.worth_rereading(con, [], [1]), "no entity, no pair"
assert not refine.worth_rereading(con, [1], []), "no chapter, no pair"
print("skip: forcing re-reads everything, and an empty side asks nothing OK")


# ------------------------------------------------------------- the quote
sel = refine.scope(con, 1, entities=[1])
p = refine.plan(con, 1, sel)
assert p["reread_calls"] == 2 and p["skipped"] == 1, p
assert p["calls"] == p["reread_calls"] + p["judge_calls"]
assert p["judge_calls"] == 0, "judging is not on unless it was asked for"

both = refine.plan(con, 1, sel, mode=("reread", "judge"))
assert both["judge_calls"] > 0 and set(both["modes"]) == {"reread", "judge"}
print("quote: priced per stage, before anything is spent OK")

# Authority comes from the profile unless the run overrides it (his ruling 2).
assert refine.plan(con, 1, sel)["authority"] in refine.AUTHORITY
assert refine.plan(con, 1, sel, authority="all")["authority"] == "all"
assert refine.plan(con, 1, sel, authority="nonsense")["authority"] == "queue", \
    "an unknown authority must fall back to the safest, not to the loosest"
print("authority: profile default, per-run override, safe fallback OK")

# An unknown mode cannot silently mean "do nothing".
assert refine.plan(con, 1, sel, mode=("nonsense",))["modes"] == ["reread"]
print("mode: an unknown mode falls back to the default, not to silence OK")


# ------------------------------------------ REFINE ABSORBS THE SECOND LOOK
# HIS RULING 4. Two surfaces that both judge facts drift apart the way the two
# queues did, and that cost a day. The guarantee is that nothing was lost on
# the way in: every job second look can run stays reachable through refine.
seen = {}


def fake_secondlook_run(con_, world_id_, **kw):
    seen.update(kw)
    return {"jobs": {name: {} for name in secondlook.RUNNERS}}


with patch("wikimatica.secondlook.run", side_effect=fake_secondlook_run):
    out = refine.run(con, 1, sel, mode=("judge",), model="m")
assert set(out["judge"]["jobs"]) == set(secondlook.RUNNERS), \
    "a second-look job stopped being reachable through refine"
assert seen["entity_ids"] == sel["entities"], "the selection must reach it"
assert seen["overrides"]["second_look_apply"] == out["plan"]["authority"], \
    "refine's authority must BE second look's, not a second vocabulary"
print("absorb: all %d second-look jobs reachable, one authority vocabulary OK"
      % len(secondlook.RUNNERS))

# `may()` stays the ONE place the permission rule lives -- refine must not
# invent a second definition of what is destructive (the §12.8a fault).
assert secondlook.may("reversible", "retire") and not secondlook.may("reversible", "delete")
assert secondlook.may("all", "delete") and not secondlook.may("queue", "retire")
import wikimatica.refine as _r  # noqa: E402
src = Path(_r.__file__).read_text(encoding="utf-8")
assert "destructive" not in src.lower() or "may(" not in src, \
    "refine must defer to secondlook.may, not restate what is destructive"
print("absorb: one definition of what a run may do OK")


# ------------------------------------------- THE CONTRACT, NOT A MOCK
# HE FOUND TWO BUGS BY RUNNING IT THAT THIS FILE MISSED, and the reason is
# exactly the same in both cases: the test MOCKED the function whose contract
# was wrong, so the mock accepted a call the real one refuses.
#   * every chapter died on "build_prompt() missing 2 required positional
#     arguments: source_id and world_id"
#   * and `sweep_entities` returns RAW ITEMS, so counting them as facts
#     would
#     have written nothing to the record even after that was fixed
# So the signatures are asserted against the REAL functions, in the spirit of
# `test_provider_parity`: read what the caller sends, check the callee
# takes it. A mock cannot fail this way; only the real declaration can.
import inspect  # noqa: E402
from wikimatica import extract, intake  # noqa: E402

inspect.signature(extract.build_prompt).bind(
    con, "chapter", 1, 1, ("facts",), res=None, asks=False)
inspect.signature(extract.sweep_entities).bind(
    con, 1, 1, names=["x"], prompt_body="b", model="m", provider=None,
    res=None, run_id=None, say=None)
inspect.signature(intake.take_facts).bind(
    con, [], res=None, run_id=None, task="refine")
for helper in ("_sentence_ids", "_entity_id", "_split_claims"):
    assert hasattr(extract, helper), "refine calls extract.%s" % helper
print("contract: refine calls extract and intake the way they are declared OK")

# And the re-read must actually WRITE. A pass that asks and records nothing is
# indistinguishable from one that found nothing.
src = Path(refine.__file__).read_text(encoding="utf-8")
assert "intake.take_facts" in src,     "the re-read must put what it finds through the door, not just count it"
print("contract: what the re-read finds goes through intake's door OK")


# --------------------------------------------- a failed chapter is survivable
lines = []


def boom(*a, **k):
    raise RuntimeError("the model fell over")


with patch("wikimatica.extract.sweep_entities", side_effect=boom), \
        patch("wikimatica.extract.build_prompt", return_value="body"), \
        patch("wikimatica.matrix.resolve", return_value=None):
    out = refine.run(con, 1, sel, mode=("reread",), model="m",
                     progress=lambda m, lvl=None: lines.append(m))
assert out["reread"]["failed"] >= 1, out["reread"]
assert any("did not re-read" in m for m in lines), lines
print("run: a chapter that fails is reported and the run continues OK")

# IT NARRATES AS IT STARTS, and says what it skipped. A run that quietly did a
# fraction of what was asked reads as a run that found nothing.
assert any(m.startswith("Refine ·") for m in lines), lines
assert any("skipped" in m for m in lines), "the skip must be stated, not silent"
print("run: narrates as it starts, and never caps silently OK")

# ------------------------------- A REFINE MUST JUDGE WHAT IT JUST WROTE
# HIS REPORT, 2026-09-01: "Refine is repeating facts that already exist in the
# database and not properly judging and combing them itself before suggesting
# them." Measured on his run 11: 90 new facts, 19 real duplicate groups on the
# entity, and the sweep filed NOTHING.
#
# The cause was one word in two places. `intake` writes every new fact
# PROVISIONAL -- it says so at each insert -- and both the mechanical finder
# and the duplicate JUDGE selected `status='canon'`. So a refine's duplicate
# stage was structurally blind to every fact the refine had just created.
from wikimatica import extraction  # noqa: E402

con.execute("INSERT INTO facts (id, entity_id, statement, status) VALUES "
            "(20, 1, 'Anne fell down a deep rabbit hole.', 'canon')")
con.execute("INSERT INTO facts (id, entity_id, statement, status) VALUES "
            "(21, 1, 'Anne fell down a deep rabbit hole in the field.', "
            "'provisional')")
con.commit()

canon_only = extraction.find_duplicate_facts(con, [1])
with_unruled = extraction.find_duplicate_facts(con, [1], include_unruled=True)
assert not any(21 in g["members"] for g in canon_only), \
    "the world sweep stays canon-only: a provisional row is already on its way"
assert any(21 in g["members"] and 20 in g["members"] for g in with_unruled), \
    ("a refine must see the fact it just wrote against the one it restates: %r"
     % (with_unruled,))
print("duplicates: a refine sees its own unruled output against canon OK")

# And the refine sweep asks for exactly that, rather than the default.
src = Path(refine.__file__).read_text(encoding="utf-8")
assert "include_unruled=True" in src, \
    "refine's duplicate sweep must include what it just wrote"
print("duplicates: refine's sweep opts in, the world sweep does not OK")

# THE JUDGE TOO. Proposing a group is not the same as ruling on it, and he
# asked for both -- `consolidate_entity` is the duplicate judge and it had the
# same canon-only blindness. It files proposals and applies nothing, so seeing
# an unruled row can only ever put a ruling in front of him.
import wikimatica.consolidate as _cons  # noqa: E402
csrc = Path(_cons.__file__).read_text(encoding="utf-8")
assert "include_unruled=True" in csrc, \
    "the duplicate judge must see unruled facts too"
print("duplicates: the judge sees them as well as the finder OK")


# ---------------------------------- audit adjusts the OTHER NAMES too
# HIS ASK, 2026-09-01: "Audit should be able to change and adjust aliases."
# Through `secondlook.job_aliases`, never a second implementation -- it
# already returns one of five verdicts per alias, each mapping onto machinery
# the app has. Auditing a character's facts while ignoring the names those
# facts are filed under checks half the record.
alias_calls = {}


def _spy_aliases(con_, wid, ids, **kw):
    alias_calls.update(ids=ids, apply_mode=kw.get("apply_mode"))
    return {"asked": 0}


with patch("wikimatica.secondlook.job_aliases", side_effect=_spy_aliases),         patch("wikimatica.refine.audit", return_value={"asked": 0, "pairs": 0}):
    refine.run(con, 1, sel, mode=("audit",), model="m", authority="reversible")
assert alias_calls["ids"] == sel["entities"], alias_calls
assert alias_calls["apply_mode"] == "reversible",     "the alias check must run under the run's own authority"
print("audit: interrogates the aliases as well as the facts OK")


con.close()
print("\ntest_refine_run OK")
