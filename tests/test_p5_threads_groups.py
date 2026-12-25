"""P5 (plan 8 and 9.1): the payoff citation, questions the record already
answers, and the groups pass.

THREE THINGS THE RECORD KNEW AND NOTHING READ. The `role` column has said
what a citation PROVES since P1 and nothing ever wrote anything but the
default, so a closed thread could not show the line that closed it. Facts
that plainly answer a question were sitting on the record while the same
question was opened as an unresolved thread. And `grouping.py` has been
finding clusters for months with nobody to say whether they are real.
"""
import json
import sys
import tempfile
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

from wikimatica import (anchors, authority, grouppass, intake,  # noqa: E402
                        matrix, profiles, review, ties)

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
CH1 = ("Somebody left a sealed letter on the table. "
       "Nobody in the hall would say who.")
CH2 = ("Henrek admitted he had left the sealed letter himself. "
       "The hall went quiet.")
for cid, ordinal, text in ((1, 1, CH1), (2, 2, CH2)):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
                "VALUES (?,1,?,?)", (cid, ordinal, text))
    anchors.build(con, "chapter", cid)
for eid, nm, kind in ((1, "Henrek", "character"), (2, "May", "character"),
                      (3, "Gareth", "character"),
                      (4, "the Watch", "faction")):
    con.execute("INSERT INTO entities (id, world_id, name, type) "
                "VALUES (?,1,?,?)", (eid, nm, kind))
con.commit()
S1 = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1 AND idx>0")}
S2 = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=2 AND idx>0")}


# ------------------------------------------------- A CITATION SAYS WHAT IT IS
# The column has existed since P1 with a CHECK naming three values and
# NOTHING HAS EVER WRITTEN ANYTHING BUT THE DEFAULT — so a thread's payoff
# sentence, the one line the whole payoff pass exists to find, was filed
# indistinguishably from the sentences the thread was drawn FROM.
assert anchors.ROLES == ("source", "payoff", "contradiction")
tid = con.execute(
    "INSERT INTO threads (story_id, description, planted_chapter, status, "
    "origin) VALUES (1,'Who left the sealed letter?',1,'canon','ai')"
).lastrowid
con.commit()
anchors.cite(con, "thread", tid, S1[1], primary=True)
anchors.cite(con, "thread", tid, S2[1], role="payoff", cited_by="model")
roles = [r["role"] for r in con.execute(
    "SELECT role FROM citations WHERE target_kind='thread' AND target_id=? "
    "ORDER BY id", (tid,))]
assert roles == ["source", "payoff"], roles
# A ROLE THE TABLE DOES NOT KNOW IS `source`, never an exception: a citation
# is evidence whatever a caller calls it, and refusing to record one over a
# label would lose the evidence to save the word.
anchors.cite(con, "thread", tid, S2[2], role="nonsense")
assert con.execute(
    "SELECT role FROM citations WHERE target_kind='thread' AND target_id=? "
    "AND sentence_id=?", (tid, S2[2])).fetchone()["role"] == "source"
print("a citation records what it PROVES, and an unknown role is a source "
      "rather than a refusal OK")


# ----------------------------------- THE PLANT AND THE PAYOFF, SIDE BY SIDE
card = review.card(con, "thread", tid)
assert [s["role"] for s in card["sources"]][0] == "source", \
    "the question comes before its answer, the way it does in the book"
payoff = [s for s in card["sources"] if s["role"] == "payoff"]
assert len(payoff) == 1
# TWO WORDS, because one loses the direction: "Answer" does not say which of
# the two lines is the answer. `payoff` is a programmer's name for it.
assert payoff[0]["role_label"] == "Answered by"
assert "Henrek admitted" in payoff[0]["context"]["cited"]
assert card["sources"][0]["role_label"] == ""
print("the queue card shows the plant and the payoff side by side, in words "
      "rather than column names OK")


# ------------------------------------- A CLOSE CARRIES THE LINE THAT CLOSED IT
# Applied in `authority.resolve` and NOWHERE ELSE, because that is the one
# implementation of what accepting a proposal means: a close he clicks and a
# close the model made on Everything must record the same thing.
tid2 = con.execute(
    "INSERT INTO threads (story_id, description, planted_chapter, status, "
    "origin) VALUES (1,'Who owns the horse?',1,'canon','ai')").lastrowid
pid = con.execute(
    "INSERT INTO proposals (world_id, target_kind, target_id, action, "
    "proposed, reason, status, created_at) VALUES "
    "(1,'thread',?,'update',?,'',"
    "'pending',0)",
    (tid2, json.dumps({"thread_state": "paid_off", "resolved_chapter": 2,
                       "payoff_sentence": S2[1]}))).lastrowid
con.commit()
authority.resolve(con, pid, "accept")
row = con.execute("SELECT thread_state, resolved_chapter FROM threads "
                  "WHERE id=?", (tid2,)).fetchone()
assert row["thread_state"] == "paid_off" and row["resolved_chapter"] == 2
assert con.execute(
    "SELECT role, cited_by FROM citations WHERE target_kind='thread' AND "
    "target_id=?", (tid2,)).fetchone()["role"] == "payoff"
print("accepting a close writes the payoff citation, through the one place "
      "that knows what accepting means OK")


# --------------------------- A QUESTION THE RECORD ANSWERS IS NOT A THREAD
# HIS NOTE 2026-09-02: "there's some questions being asked that are answered
# by the facts of the situation." A thread is a question the story RAISES and
# has NOT answered — opening one the wiki can already answer puts a permanent
# "unresolved" mark on something it knows perfectly well.
fid = con.execute(
    "INSERT INTO facts (entity_id, statement, status, origin, pred, obj) "
    "VALUES (1,'Henrek left the sealed letter on the table.','canon','ai',"
    "'leave','the sealed letter')").lastrowid
con.commit()
anchors.cite(con, "fact", fid, S1[1], primary=True)

cands = intake.answering_facts(con, 1, "Who left the sealed letter?")
assert cands and cands[0]["id"] == fid, cands
# A FACT MERELY ABOUT THE SAME PERSON IS NOT AN ANSWER. The nomination is
# lexical and the bar exists so that "Henrek owns a sword" does not settle a
# question about a letter.
assert not intake.answering_facts(con, 1, "Where will the fleet make port?")
print("the record's own facts are searched for an answer, free, and a fact "
      "about something else is not one OK")


res_ask = matrix.resolve(con, "extract", model="m", profile="max")
assert res_ask["thread_answered"] == "ask", "Everything buys the reading"
assert matrix.resolve(con, "extract", model="m",
                      profile="medium")["thread_answered"] == "mechanical"
assert "thread_answered" in matrix.DIRECT
assert "thread_answered" in profiles.SETTABLE


# ROOM TO WORK. The per-chapter cap is the chapter's LENGTH since his ruling
# of 2026-09-04 - one thread per 500 words - and every chapter in this fixture
# is a sentence or two, so all of them allow exactly one. What is under test
# here is the CLOSING, so the density is opened for these calls rather than
# every assertion below being written around a cap it is not about.
res_room = matrix.resolve(con, "extract", model="m", profile="max",
                          run={"words_per_thread": 1, "thread_cap": 9})
assert res_room["thread_answered"] == "ask"


def offer(desc, chapter_id, judge=None, res=None):
    return intake.take_threads(
        con, [{"description": desc, "sentence_id": None,
               "planted_chapter": chapter_id}],
        res=res or res_room, story_id=1, run_id=None, judge=judge)


# ANSWERED BY AN EARLIER CHAPTER -> NOT A THREAD AT ALL. The story had
# already settled it before this chapter asked, so it was never an open
# question. Logged, never admitted.
#
# A DIFFERENT SUBJECT from the thread already on the record above, because
# the duplicate check fires FIRST and correctly: "the same question, asked
# twice" and "a question the record answers" are two different rulings and
# testing one through the other proves neither.
burned = con.execute(
    "INSERT INTO facts (entity_id, statement, status, origin, pred, obj) "
    "VALUES (3,'Gareth burned the old map in the courtyard.','canon','ai',"
    "'burn','the old map')").lastrowid
con.commit()
anchors.cite(con, "fact", burned, S1[2], primary=True)
out = offer("Who burned the old map?", 2, judge=lambda q, c: c[0])
assert not out.created and out.refused, out.counts()
assert "already answers this" in out.refused[0][1], out.refused
print("a question the book answered in an earlier chapter is not admitted "
      "at all OK")

# ANSWERED BY THIS CHAPTER -> ADMITTED CLOSED, with the answering fact's
# sentence as its payoff. "The book asks this and answers it here" is worth
# keeping: a wiki that lists those is more useful than one that lists only
# the questions still hanging.
out = offer("Who burned the old map?", 1, judge=lambda q, c: c[0])
assert out.created, out.counts()
new_tid = out.created[0]
row = con.execute("SELECT thread_state FROM threads WHERE id=?",
                  (new_tid,)).fetchone()
assert row["thread_state"] == "paid_off", dict(row)
assert con.execute(
    "SELECT COUNT(*) c FROM citations WHERE target_kind='thread' AND "
    "target_id=? AND role='payoff'", (new_tid,)).fetchone()["c"] == 1
print("a question raised and answered in one chapter is admitted CLOSED, "
      "with the answering line cited OK")

# AN UNAVAILABLE CHECK IS AN ABSENT CHECK. A judge that answers None is not
# the same as a judge that says "yes, answered" — the thread is admitted
# open, which is what happened before any of this existed.
out = offer("Who will the letter destroy?", 1, judge=lambda q, c: None)
assert out.created, out.counts()
assert con.execute("SELECT thread_state FROM threads WHERE id=?",
                   (out.created[0],)).fetchone()["thread_state"] == "open"
# AND `off` ADMITS EVERYTHING, so a profile that does not buy this keeps the
# behaviour it had.
res_off = matrix.resolve(con, "extract", model="m", profile="max")
res_off.dials["thread_answered"] = "off"
hidden = con.execute(
    "INSERT INTO facts (entity_id, statement, status, origin, pred, obj) "
    "VALUES (2,'May hid the iron key beneath the stair.','canon','ai',"
    "'hide','the iron key')").lastrowid
con.commit()
anchors.cite(con, "fact", hidden, S1[2])
out = offer("Who hid the iron key?", 2, res=res_off, judge=lambda q, c: c[0])
assert out.created, "with the dial off, nothing is refused for being answered"
assert con.execute("SELECT thread_state FROM threads WHERE id=?",
                   (out.created[0],)).fetchone()["thread_state"] == "open"
print("an unavailable check admits the thread open, and `off` behaves the "
      "way it always did OK")


# ---------------------------------------------------- 9.1: THE GROUPS PASS
gid = con.execute(
    "INSERT INTO groups (world_id, name, kind, auto_key) VALUES "
    "(1,'Henrek, May and Gareth','cluster','k1')").lastrowid
for eid in (1, 2, 3):
    con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (?,?)",
                (gid, eid))
mine = con.execute(
    "INSERT INTO groups (world_id, name, kind, manual_members) VALUES "
    "(1,'My own lot','manual',1)").lastrowid
con.commit()

got = grouppass.candidates(con, 1)
assert [g["id"] for g in got] == [gid], \
    ("a group HE made is left alone — a model does not rule on what he "
     "typed", got)
prompt = grouppass._prompt(got, grouppass._factions(con, 1), con)
assert "the Watch" in prompt, "the world's factions are the comparison"
assert "Henrek" in prompt and "May" in prompt
print("the pass asks about mechanical clusters only, with the world's own "
      "factions beside them OK")


# THE ANSWER IS CHECKED, the same way `census.rule`'s is: a small model asked
# four things at once gets one of them slightly wrong.
def ruling(payload):
    con.execute("DELETE FROM proposals WHERE target_kind='group'")
    con.commit()
    import wikimatica.call as _call
    real = _call.ask
    _call.ask = lambda *a, **k: (payload, None, {})
    try:
        return grouppass.run(con, 1, model="m", res=res_ask, auto=False)
    finally:
        _call.ask = real


ruling({"groups": [{"cluster": 99, "real": True, "name": "Nowhere"}]})
assert not con.execute(
    "SELECT 1 FROM proposals WHERE target_kind='group'").fetchone(), \
    "a cluster number outside the list is the model wandering"

ruling({"groups": [{"cluster": 1, "real": True, "name": "The Watch",
                    "members": [1, 2, 99], "same_as": "A",
                    "summary": "the town's guard"}]})
p = con.execute("SELECT * FROM proposals WHERE target_kind='group'").fetchone()
payload = json.loads(p["proposed"])
# The numbers are POSITIONS in the list the model was shown, which is ordered
# by name — Gareth, Henrek, May — so 1 and 2 are Gareth and Henrek. Resolving
# by position rather than by id is what lets the prompt stay a short numbered
# list instead of carrying database ids into a 14B.
assert payload["members"] == [3, 1], \
    ("a member number outside the cluster's own list is dropped", payload)
assert payload["same_as"] == 4, payload
print("a wandering cluster number is ignored and a wandering member number "
      "is dropped OK")


# AND IT READS AS A SENTENCE, not as JSON. The card would otherwise ask him
# to approve a data structure — finding 21c, in another kind.
shown = [x for x in authority.pending(con, 1) if x["target_kind"] == "group"]
assert len(shown) == 1, shown
assert "{" not in shown[0]["proposed"], shown[0]["proposed"]
assert "call it" in shown[0]["proposed"] and "the Watch" in shown[0]["proposed"]
assert "member" in shown[0]["current"]
print("a group proposal renders as a sentence and appears in the queue at "
      "all, which without its branch it would not OK")


# APPLYING IT IS `authority.resolve`, one implementation for both routes.
authority.resolve(con, p["id"], "accept")
row = con.execute("SELECT name, kind, manual_members FROM groups WHERE id=?",
                  (gid,)).fetchone()
assert row["name"] == "the Watch", dict(row)
assert row["manual_members"] == 1, \
    ("a RULED membership is not a mechanical one — without this the next "
     "sync would put back exactly the people this ruling took out", dict(row))
members = {r["entity_id"] for r in con.execute(
    "SELECT entity_id FROM group_members WHERE group_id=?", (gid,))}
assert members == {3, 1, 4}, ("May is out; the faction entity joins its own "
                              "group so the page is reachable from either",
                              members)
print("accepting applies the name, the membership and the identification, "
      "through the one door OK")


# NOT A REAL GROUP -> DISMISSED, NEVER DELETED. `dismissed` is what stops
# `grouping.sync_groups` rebuilding the same cluster next sweep, so it is
# both the gentler answer and the only one that STAYS.
other = con.execute(
    "INSERT INTO groups (world_id, name, kind, auto_key) VALUES "
    "(1,'Three people in a room','cluster','k2')").lastrowid
for eid in (2, 3):
    con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (?,?)",
                (other, eid))
con.commit()
ruling({"groups": [{"cluster": 1, "real": False}]})
p2 = con.execute("SELECT * FROM proposals WHERE target_kind='group'").fetchone()
authority.resolve(con, p2["id"], "accept")
assert con.execute("SELECT status FROM groups WHERE id=?",
                   (p2["target_id"],)).fetchone()["status"] == "dismissed"
print("a cluster the story would not recognise is dismissed, not deleted OK")


# HIS RULING ON QUESTION 10: like threads, per profile.
assert matrix.resolve(con, "extract", model="m",
                      profile="max")["groups_pass"] == "auto"
assert matrix.resolve(con, "extract", model="m",
                      profile="fast")["groups_pass"] == "auto"
for key in ("strict", "medium"):
    assert matrix.resolve(con, "extract", model="m",
                          profile=key)["groups_pass"] == "queue", key
print("applied on Everything and Quick, waiting for him on Exacting and "
      "Balanced OK")


# ------------------------------------------------ AND THE PASS ACTUALLY RUNS
import inspect  # noqa: E402

from wikimatica import scan  # noqa: E402

_fin = inspect.getsource(scan.finish)
assert "grouppass.run(" in _fin, \
    "a pass nothing calls is a pass that does not exist"
print("the groups pass runs at the end of a scan OK")

con.close()
print("all P5 thread and group tests passed")
