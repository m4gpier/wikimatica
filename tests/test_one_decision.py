"""One decision model: a proposed CHANGE is a queue decision like any other.

The last thing the classic screen owned, and his final ruling of 2026-09-01.

THE ROOT OF THE HODGE-PODGE, from §8.6 of the rebuild plan: two incompatible
notions of "approvable" ran side by side. `review` approves a ROW - the thing
sits `provisional` and four verbs act on it. `authority` approves a CHANGE - a
`proposals` row carrying an action against something usually already canon.
Every other difference between the two screens was downstream of that split,
which is why the proposals list and duplicate groups were the last two things
that could only be ruled on somewhere else.

A DECISION IS A TARGET, AN ACTION AND A PAYLOAD. A provisional row is
`action='create'`; a proposal contributes its own action. Once both are that
shape they are one stream, and nothing can be approvable but unreachable
because there is only one place to be listed.

`authority.resolve` stays the ONLY implementation of what accepting a proposal
does - it knows all eighteen kind/action pairs, and it is where the three dead
branches were found. `review.rule_proposal` is the adapter, not a second copy.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp())
_db_iso.DB_PATH = _TMP / "next.db"
dn.DB_PATH = _TMP / "next.db"
dn.init()
_db_iso.init()

from fastapi.testclient import TestClient        # noqa: E402
from wikimatica import anchors, app, review      # noqa: E402

con = dn.connect()
con.executescript(
    "INSERT INTO worlds (id, name) VALUES (1, 'W');"
    "INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S');"
    "INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1);")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) VALUES "
            "(1,1,1,'One','Hope was born a slave. Hope grew up enslaved.')")
con.execute("INSERT INTO entities (id, world_id, name, type, status, origin) "
            "VALUES (1,1,'Hope','character','canon','ai')")
# Three canon facts that say the same thing, and one provisional row beside
# them - so the block holds a new record AND a change to existing ones.
for i, txt in ((10, "Hope was born a slave."),
               (11, "Hope was born into slavery."),
               (12, "Hope grew up enslaved.")):
    con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) "
                "VALUES (?,1,?,'canon','ai')", (i, txt))
con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) "
            "VALUES (13,1,'Hope has green eyes.','provisional','ai')")
con.commit()
anchors.build(con, "chapter", 1)
sid = con.execute("SELECT id FROM sentences WHERE source_kind='chapter' AND "
                  "source_id=1 AND idx=1").fetchone()["id"]
for fid in (10, 11, 12, 13):
    anchors.cite(con, "fact", fid, sid, primary=True)
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "proposed, reason, status, created_at) VALUES "
            "(1,'fact',10,'dedup','10,11,12','three ways of saying it',"
            "'pending',0)")
con.commit()

c = TestClient(app.app)


# ------------------------------------------- 1. A CHANGE IS IN THE STREAM
ds = review.proposals(con, 1)
assert len(ds) == 1, ds
d = ds[0]
assert d["kind"] == "fact" and d["action"] == "dedup"
assert d["proposal_id"] and d["id"] == 10
# A PROPOSAL HAS NO CITATION OF ITS OWN - it is a change to something that has
# one - so it inherits its target's place rather than piling into the "not
# tied to a chapter" block, which is where the old screen effectively kept
# every one of them.
assert d["chapter_id"] == 1, d

blocks = review.everything(con, 1)
labels = [g["label"] for b in blocks for g in b["groups"]]
assert "duplicate groups" in labels, labels
assert "facts" in labels, labels
# GROUPED BY WHAT THE DECISION IS, not only by kind: "1 fact" and "1 duplicate
# group" are different questions, and answering them in one undifferentiated
# run is how a queue starts feeling arbitrary.
rows = [r for b in blocks for g in b["groups"] for r in g["rows"]]
assert {r.get("action") for r in rows} == {"create", "dedup"}, rows

# The CARD stream carries them too - it could not show a single proposal
# before, because `pending` answers "what ROWS of this kind are unruled".
st = review.stream(con, 1, kind="fact")
assert any(r.get("proposal_id") for r in st), st
# ...and in CHAPTER ORDER, changes after that chapter's new records. Sorting
# every change to the END of the stream was the first version, and with 49
# facts waiting he would have ruled all 49 before meeting one duplicate group.
assert [r["action"] for r in st] == ["create", "dedup"], st


# ------------------------------------------- 2. THE CARD SHOWS BOTH HALVES
card = review.card(con, "fact", 10, "dedup", d["proposal_id"])
assert card["change"]["action"] == "dedup"
assert len(card["change"]["members"]) == 3, card["change"]
assert card["claim"] == "Hope was born a slave."
# A CHANGE TAKES A NARROWER SPINE. Yes means "make this change"; there is
# nothing to merge, and EDIT would be editing the PROPOSAL rather than the
# record - a second write path into the same column, which is the fault
# §12.8a was written for.
keys = [v["key"] for v in card["verbs"]]
assert keys == ["approve", "reject", "skip"], keys
# ONE VERB PER ACTION (his rule 2, 2026-09-03). A proposal used to
# relabel these "Apply" and "Leave it", so one ruling read three ways
# depending on what it was about.
assert [v["label"] for v in card["verbs"]][:2] == ["Keep", "Remove"]
assert "edit" not in keys and "merge" not in keys
print("a proposed change is a decision in both streams OK")


# ------------------------------------------- 3. RULED FROM EITHER QUEUE
# SKIP IS THE QUEUE'S, not the proposal's: nothing changes and nothing is
# remembered. `review_skips` keys on (kind, id) and `proposal` is a kind no
# table uses, so a skipped proposal and a skipped ROW of the same id cannot
# collide - which they would have, since the two are different id spaces.
r = c.post("/world/1/review/act",
           json={"kind": "fact", "id": 10, "action": "skip",
                 "proposal_id": d["proposal_id"]})
assert r.status_code == 200, r.text
assert con.execute("SELECT status FROM proposals WHERE id=?",
                   (d["proposal_id"],)).fetchone()["status"] == "pending"
assert con.execute("SELECT COUNT(*) n FROM review_skips WHERE "
                   "target_kind='proposal'").fetchone()["n"] == 1
assert con.execute("SELECT status FROM facts WHERE id=10"
                   ).fetchone()["status"] == "canon", \
    "skipping a change must not touch the row underneath it"

# APPLYING IT carries which members survive. A group of five can hold two
# genuinely distinct facts and three restatements, so `keep` is a LIST.
r = c.post("/world/1/review/act",
           json={"kind": "fact", "id": 10, "action": "approve",
                 "proposal_id": d["proposal_id"],
                 "options": {"keep": [10, 12]}})
assert r.status_code == 200, r.text
alive = {row["id"] for row in con.execute(
    "SELECT id FROM facts WHERE id IN (10,11,12) AND status='canon'")}
assert alive == {10, 12}, alive
assert con.execute("SELECT status FROM proposals WHERE id=?",
                   (d["proposal_id"],)).fetchone()["status"] == "accepted"
# The skip is cleared by the ruling: it was "not now", and now has happened.
assert con.execute("SELECT COUNT(*) n FROM review_skips WHERE "
                   "target_kind='proposal'").fetchone()["n"] == 0
# ...and the group leaves the queue.
assert not review.proposals(con, 1)
print("a change is skipped and applied from the queue, with its picks OK")


# ------------------------------------------- 4. THE ROW UNDERNEATH IS SAFE
# The dangerous confusion: "yes" on a proposed change must not approve the
# FACT and leave the change pending. Without `proposal_id` on the body, that
# is exactly what /review/act would do.
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "proposed, reason, status, created_at) VALUES "
            "(1,'fact',13,'update','Hope has grey eyes.','a rewording',"
            "'pending',0)")
con.commit()
pid = con.execute("SELECT id FROM proposals WHERE status='pending' "
                  "AND target_id=13 ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/review/act",
           json={"kind": "fact", "id": 13, "action": "approve",
                 "proposal_id": pid})
assert r.status_code == 200, r.text
assert con.execute("SELECT statement FROM facts WHERE id=13"
                   ).fetchone()["statement"] == "Hope has grey eyes."
assert con.execute("SELECT status FROM facts WHERE id=13"
                   ).fetchone()["status"] == "provisional", \
    "applying a change must not also rule on the row"

# A verb a change cannot take is refused rather than half-applied.
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "proposed, reason, status, created_at) VALUES "
            "(1,'fact',13,'update','Hope has blue eyes.','x','pending',0)")
con.commit()
pid2 = con.execute("SELECT id FROM proposals WHERE status='pending' "
                   "ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/review/act",
           json={"kind": "fact", "id": 13, "action": "merge",
                 "proposal_id": pid2})
assert r.status_code == 400, r.text
print("ruling a change never rules the row it is about OK")


# ------------------------------------------- 5. AND BOTH VIEWS RENDER IT
page = c.get("/world/1/queue").text
assert "data-proposal=" in page, "the list must carry the proposal on its row"
assert "duplicate groups" in page or "proposed rewordings" in page, \
    "and say what kind of decision it is"
drawer = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
          / "_queue_options.html").read_text(encoding="utf-8")
assert "data-keep=" in drawer, \
    "the dedup members are picked in the SHARED drawer, so both views can"
assert "qchg-count" in drawer, \
    "the running count is what stops him wondering whether the next press " \
    "rules a member or the next group"
card_tpl = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
            / "review_next.html").read_text(encoding="utf-8")
assert "body.proposal_id = c.proposal_id" in card_tpl
print("both queues render and rule a change OK")

# ------------------------------------------- 6. THE THIRD RULING
# accept / reject / DELETE. Refusing a bad update KEEPS THE WRONG ORIGINAL,
# and before this the author had no way out of the queue - the fact had to be
# hunted down on the entity page afterwards.
con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) "
            "VALUES (20,1,'Hope is nine feet tall.','provisional','ai')")
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "proposed, reason, status, created_at) VALUES "
            "(1,'fact',20,'update','Hope is ten feet tall.','no better',"
            "'pending',0)")
con.commit()
pid3 = con.execute("SELECT id FROM proposals WHERE status='pending' "
                   "AND target_id=20 ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/review/act",
           json={"kind": "fact", "id": 20, "action": "reject",
                 "proposal_id": pid3, "options": {"delete": 1}})
assert r.status_code == 200, r.text
assert con.execute("SELECT COUNT(*) n FROM facts WHERE id=20"
                   ).fetchone()["n"] == 0,     "rejecting WITH delete throws the original out rather than keeping it"
assert "data-opt=\"delete\"" in drawer,     "and it must be reachable from both views, so it lives in the drawer"


# ------------------------------------------- 7. SUMMARY PROPOSALS SURVIVE
# `pages` proposes a rewritten summary against an ENTITY, but `summary` is not
# a queue kind - skipping what is not in `TABLE` would have made every one of
# them invisible the moment the classic screen retired.
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "proposed, reason, status, created_at) VALUES "
            "(1,'summary',1,'update','A woman born a slave.','stale',"
            "'pending',0)")
con.commit()
sm = [d for d in review.proposals(con, 1) if d["action"] == "summary"]
assert len(sm) == 1, review.proposals(con, 1)
assert sm[0]["kind"] == "entity" and sm[0]["id"] == 1
assert review._group_label("entity", "summary") == "proposed summaries"
sc = review.card(con, "entity", 1, "summary", sm[0]["proposal_id"])
assert sc["change"]["proposed"] == "A woman born a slave.", sc["change"]
r = c.post("/world/1/review/act",
           json={"kind": "entity", "id": 1, "action": "approve",
                 "proposal_id": sm[0]["proposal_id"]})
assert r.status_code == 200, r.text
assert con.execute("SELECT summary FROM entities WHERE id=1"
                   ).fetchone()["summary"] == "A woman born a slave."
print("delete and summary proposals both reach the queue OK")


print("all one-decision tests passed")

# ------------------- A DECISION IS FINDABLE BY WHAT IT DECIDES
# HIS REPORT, 2026-09-04: the payoff had found seven threads the book
# answered and he could not find one of them in the queue. Two reasons, and
# the first is the worse:
#
#   1. THEY WERE CALLED "proposed rewordings". `_group_label` took the kind
#      and ignored it, so a thread's `update` - which IS the close, the thing
#      the whole payoff pass exists to produce - wore the generic meaning of
#      the word. He was looking straight at them.
#   2. THEY WERE SEVEN GROUPS OF ONE, scattered by chapter among 52, 49, 39
#      and 33 events, because the queue groups by chapter then by kind and a
#      decision that happens once per chapter never gathers.
import json as _json  # noqa: E402

assert review._group_label("thread", "update") == "threads answered by the book"
assert review._group_label("fact", "update") == "proposed rewordings", (
    "the same action on another kind keeps its own meaning")
assert review._group_label("fact", "create") == "facts"
# `create` needs a word of its own where every kind is counted together,
# which is what a filter chip does: "proposed create" is not English.
assert review.ACTION_LABEL["create"] == "new records"
print("a decision is labelled by what it decides, not by the word the "
      "database happens to use OK")

# AND THE QUEUE NARROWS BY DECISION, the way it already narrows by band.
# `kinds` cannot reach these - they are threads either way - and the question
# he is asking is "show me the closes".
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " thread_state, status, origin) VALUES "
            "(9001,1,'Who left the letter?',1,'open','provisional','ai')")
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action,"
            " proposed, reason, status, created_at) VALUES "
            "(1,'thread',9001,'update',?,'','pending',0)",
            (_json.dumps({"thread_state": "paid_off", "resolved_chapter": 1,
                          "answer": "Marta left it."}),))
con.commit()

n_all = sum(b["count"] for b in review.everything(con, 1))
closes = review.everything(con, 1, actions=["update"])
n_closes = sum(b["count"] for b in closes)
assert n_closes and n_closes < n_all, (
    f"narrowing must narrow - {n_closes} of {n_all}")
labels = set()
for b in closes:
    for g in b["groups"]:
        assert (g.get("action") or "create") == "update", g.get("action")
        labels.add((g["kind"], g["label"]))
# ONE ACTION, TWO MEANINGS, AND BOTH SAID PROPERLY. This fixture holds a
# fact update as well, and the whole point is that they no longer read alike.
assert ("thread", "threads answered by the book") in labels, labels
assert not any(k == "thread" and lab == "proposed rewordings"
               for k, lab in labels), labels
print(f"the queue narrows to one decision - {n_closes} of {n_all} rows, "
      "labelled by what it is OK")

# THE CHIPS ARE BUILT FROM WHAT IS WAITING, so one can never empty the screen
# it sits on, and the commonest sorts first.
chips = review.actions_offered(con, 1)
assert chips and all(c["n"] > 0 for c in chips)
assert [c["n"] for c in chips] == sorted((c["n"] for c in chips), reverse=True)
assert any(c["action"] == "thread:update" and "answered" in c["label"]
           for c in chips), chips
# ONE CHIP PER (KIND, ACTION), because that pair IS the decision: a fact
# rewording sits beside the thread closes under its own name rather than
# collapsing both into the generic word that hid them.
assert any(c["action"] == "fact:update" for c in chips), chips
# ...and a bare action still means every kind of it, so a link kept from
# before the chips became per-kind keeps working.
assert sum(b["count"] for b in review.everything(con, 1, actions=["update"])) >= 2

# AND THE SCREEN CARRIES THEM, in the URL like the other two filters, so a
# queue narrowed to the closes is a link he can keep.
qa = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
      / "queue_all.html").read_text(encoding="utf-8")
for probe in ("data-act-filter", "p.set('actions'", "action_chips"):
    assert probe in qa, probe
print(f"the chips are built from what is waiting - "
      f"{[c['action'] for c in chips]} - and travel in the URL OK")

con.close()
