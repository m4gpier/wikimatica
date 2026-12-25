"""The unified queue: every kind, one list, two UIs over one set of rulings.

HIS RULING, 2026-08-30. Things used to wait in six places - the entity queue
with its own buttons, the Tinder, blocks, exceptions, duplicate groups and
open flags - and a kind could fall down the gap between them. Relationships
did exactly that: reviewable the whole time, offered by nothing.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# TEMP DATABASE BEFORE THE APP IS IMPORTED.
_tmp = tempfile.mkdtemp()
from wikimatica import db as _db, db_next as _dn          # noqa: E402
_db.DB_PATH = Path(_tmp) / "t.db"
_dn.DB_PATH = Path(_tmp) / "t.db"

from fastapi.testclient import TestClient                  # noqa: E402

from wikimatica import (anchors, app, confidence, nlp,     # noqa: E402
                        oversight, review)

_dn.init()
con = _dn.connect()
con.execute("INSERT INTO worlds (name, created_at) VALUES ('W', 0)")
con.execute("INSERT INTO stories (world_id, name) VALUES (1, 'S')")
con.execute("INSERT INTO works (story_id, title) VALUES (1, 'K')")
for n, body in enumerate([
        "Utarou carried a plain iron sword. He bought it in Richerson.",
        "Hope woke in the Mountain Keep. The gates were shut."], start=1):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, "
                "content_hash) VALUES (1,?,?,?,?)",
                (n, f"Chapter {n}", body, nlp.sentence_hash(body)))
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)

for name, kind in (("Utarou", "character"), ("Hope", "character"),
                   ("Richerson", "location")):
    con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
                "VALUES (1,?,?,'provisional','ai')", (name, kind))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,1,9)")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (2,2,4)")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (3,1,1)")
con.execute("INSERT INTO facts (entity_id, statement, subj, pred, obj, "
            "chapter_id, status, origin) VALUES "
            "(1,'Utarou carried a plain iron sword.','utarou','carried',"
            "'a plain iron sword',1,'provisional','ai')")
con.execute("INSERT INTO events (story_id, chapter_id, description, status, "
            "origin) VALUES (1,2,'The gates were shut.','provisional','ai')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type, note, "
            "status, origin) VALUES (1,2,'ally','Utarou shelters Hope.',"
            "'provisional','ai')")
con.execute("INSERT INTO aliases (entity_id, alias, scope, origin, status) "
            "VALUES (1,'Uta','always','ai','provisional')")
con.commit()
anchors.cite(con, "fact", 1, 1, primary=True)
anchors.cite(con, "event", 1, 4, primary=True)
confidence.rescore(con)
confidence.refresh_derived(con, 1)
con.commit()

# ------------------------------------------------- every kind is in the queue
blocks = review.everything(con, 1)
kinds = {g["kind"] for b in blocks for g in b["groups"]}
assert kinds == {"fact", "event", "relationship", "entity", "alias"}, kinds
assert all("items" not in g for b in blocks for g in b["groups"]), \
    "the group key must not be `items` - Jinja resolves that to the dict METHOD"
print(f"the queue holds every kind: {', '.join(sorted(kinds))} OK")

# ----------------------------------------------- grouped by chapter, then kind
ordinals = [b["ordinal"] for b in blocks]
assert ordinals == sorted(o for o in ordinals if o is not None) or None in ordinals, \
    ordinals
order = {k: i for i, k in enumerate(review.TABLE)}
for b in blocks:
    seen = [order[g["kind"]] for g in b["groups"]]
    assert seen == sorted(seen), (b["ordinal"], seen)
    for g in b["groups"]:
        scores = [r["confidence"] or 0 for r in g["rows"]]
        assert scores == sorted(scores), "worst first inside a group"
print(f"grouped by chapter then kind, worst first: "
      f"{[(b['ordinal'], b['count']) for b in blocks]} OK")

# A row whose chapter cannot be resolved is GATHERED, never dropped: a queue
# that silently hides rows is worse than one that admits what it does not know.
_n = sum(b["count"] for b in blocks)
_all = sum(len(review.pending(con, 1, kind=k)) for k in review.TABLE)
assert _n == _all, f"the list shows {_n} of {_all} waiting rows"
print(f"nothing is dropped: {_n} rows in, {_all} waiting OK")

# ------------------------------------------------------------ the screen works
c = TestClient(app.app)
r = c.get("/world/1/queue")
assert r.status_code == 200, r.status_code
assert r.text.count('class="q-row"') == _n, r.text.count('class="q-row"')
assert 'class="q-block"' in r.text
# Filters narrow it, and live in the URL so a filtered queue is a link.
assert c.get("/world/1/queue?kinds=entity").text.count('class="q-row"') == 3
assert c.get("/world/1/queue?bands=nonexistent").text.count('class="q-row"') == 0
print("the screen renders every waiting row and the filters narrow it OK")

# A card for a DERIVED kind carries its own evidence: an entity has no
# citation and no sentence, so what tells you it is real is how often the book
# names it and what was actually said about it.
card = c.get("/world/1/queue/card.json?kind=entity&id=1").json()
assert card["mentions"] == 9 and card["claim"] == "Utarou", card
assert card["derived_from"], "a derived score must say what it was derived from"
assert card["why"] == [], "there is no weighted table behind a derived score"
assert c.get("/world/1/queue/card.json?kind=fact&id=1").json()["why"], \
    "a signal-scored kind still shows its working"
print("derived kinds carry evidence instead of a weights table OK")

# ------------------------------------------------- both UIs, one set of rulings
before = len(review.pending(con, 1, kind="entity"))
r = c.post("/world/1/review/act", json={"kind": "entity", "id": 3, "action": "approve"})
assert r.status_code == 200, r.text
assert len(review.pending(con, 1, kind="entity")) == before - 1
row = con.execute("SELECT status, protection FROM entities WHERE id=3").fetchone()
assert row["status"] == "canon" and row["protection"] == "no-destroy", dict(row)
print("a ruling from the list screen is the same ruling the Tinder makes OK")

# ------------------------------------------------------------- bulk, carried over
picks = [{"kind": "fact", "id": 1}, {"kind": "event", "id": 1}]
r = c.post("/world/1/queue/bulk", json={"action": "approve", "items": picks})
assert r.json()["done"] == 2, r.json()
assert not r.json()["failed"], r.json()
assert con.execute("SELECT status FROM facts WHERE id=1").fetchone()[0] == "canon"
# A kind nobody knows is refused rather than silently skipped.
r = c.post("/world/1/queue/bulk", json={"action": "approve",
                                "items": [{"kind": "nonsense", "id": 1}]})
assert r.json()["done"] == 0 and r.json()["failed"], r.json()
r = c.post("/world/1/queue/bulk", json={"action": "explode", "items": []})
assert r.status_code == 400, r.status_code

# ------------------------------------------- what each profile throws, his ruling
assert oversight.THROW_FLOOR["strict"] == 0.0
assert oversight.THROW_FLOOR["medium"] == 0.25
assert oversight.THROW_FLOOR["fast"] == 0.50
# THROWN IS `obsolete`, NOT DELETED - nobody looked at these rows, so a
# scoring bug must never cost him real extractions with no trace.
# The sweep RECOMPUTES rather than trusting the row, so the number has to be
# earned: this relationship cites nothing, which is `in_chapter` 0 and
# `grounded` 0, which is 0.10 - complete trash, and below Balanced's floor.
con.execute("UPDATE relationships SET status='provisional'")
con.commit()
sw = oversight.sweep(con, 1, profile="medium")
assert sw["throw_floor"] == 0.25, sw
assert sw["thrown"] >= 1, sw
gone = con.execute("SELECT status FROM relationships WHERE id=1").fetchone()[0]
assert gone == "obsolete", f"thrown must be obsolete, not {gone!r}"
assert con.execute("SELECT COUNT(*) c FROM relationships").fetchone()["c"] == 1, \
    "nothing unseen is deleted"
print(f"Balanced threw {sw['thrown']} below 0.25, as obsolete not deleted OK")

# OVERSIGHT OFF MEANS THE MACHINE DECIDES NOTHING, and throwing is deciding.
# The throw floor is a profile setting on a different axis from the oversight
# level, but "off" is the one value on either that means "do not act for me".
con.execute("UPDATE relationships SET status='provisional'")
con.commit()
sw_off = oversight.sweep(con, 1, profile="fast",
                         run={"oversight": "off", "oversight_audit": 0})
assert sw_off["throw_floor"] == 0.0, sw_off
assert sw_off["thrown"] == 0, "oversight off must throw nothing away"
print("with oversight off, even Quick throws nothing OK")

# THE DUPLICATE GUARD, carried over from the old entity queue. Bulk approve
# must not sweep a suspected duplicate into canon unseen - that is the exact
# mistake the queue exists to prevent. Rejection has no carve-out.
con.execute("UPDATE entities SET status='provisional', dup_hint_entity_id=1 "
            "WHERE id=2")
con.commit()
r = c.post("/world/1/queue/bulk", json={"action": "approve",
                                "items": [{"kind": "entity", "id": 2}]})
assert r.json()["done"] == 0, r.json()
assert r.json()["skipped"], "a duplicate hint must be passed over, and said so"
assert con.execute("SELECT status FROM entities WHERE id=2").fetchone()[0]     == "provisional"
r = c.post("/world/1/queue/bulk", json={"action": "reject",
                                "items": [{"kind": "entity", "id": 2}]})
assert r.json()["done"] == 1, "clearing junk in bulk is the point of bulk"
print("bulk approve passes over duplicates; bulk reject does not OK")
print("bulk rules on a run of rows and refuses what it does not know OK")

# ------------------------------- rejecting an entity takes its record with it
# Every fact names an entity and every relationship names two, so deleting the
# entity alone leaves claims pointing at nothing - invisible until something
# counts them and finds a fact belonging to nobody. Found by this file, when
# the sweep afterwards could not resolve an orphaned relationship's world.
con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
            "VALUES (1,'Doomed','character','provisional','ai')")
_eid = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
con.execute("INSERT INTO facts (entity_id, statement, chapter_id, status, "
            "origin) VALUES (?,'Doomed did a thing.',1,'provisional','ai')",
            (_eid,))
_fid = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
con.execute("INSERT INTO aliases (entity_id, alias, scope, origin, status) "
            "VALUES (?,'Doom','always','ai','provisional')", (_eid,))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?,1,2)",
            (_eid,))
con.commit()
anchors.cite(con, "fact", _fid, 1, primary=True)

review.reject(con, "entity", _eid, world_id=1, propagate=False)
for table, where in (("facts", f"entity_id={_eid}"),
                     ("aliases", f"entity_id={_eid}"),
                     ("mentions", f"entity_id={_eid}"),
                     ("citations", f"target_kind='fact' AND target_id={_fid}")):
    left = con.execute(f"SELECT COUNT(*) c FROM {table} WHERE {where}"
                       ).fetchone()["c"]
    assert left == 0, f"{left} {table} row(s) orphaned by rejecting an entity"
print("rejecting an entity takes its facts, aliases, mentions and citations OK")

# ...and undo brings all of it back. It used to restore the entity's own row
# and nothing else, with the name still blocked, so one wrong press lost every
# fact and said it had not.
assert con.execute("SELECT 1 FROM tombstones WHERE value='Doomed'").fetchone()
assert review.undo(con, 1)["undone"] == "reject"
for table, where in (("facts", f"entity_id={_eid}"),
                     ("aliases", f"entity_id={_eid}"),
                     ("mentions", f"entity_id={_eid}"),
                     ("citations", f"target_kind='fact' AND target_id={_fid}")):
    back = con.execute(f"SELECT COUNT(*) c FROM {table} WHERE {where}"
                       ).fetchone()["c"]
    assert back == 1, f"undo left {table} empty"
assert not con.execute("SELECT 1 FROM tombstones WHERE value='Doomed'"
                       ).fetchone(), "the name must be allowed again"
assert not con.execute("PRAGMA foreign_key_check").fetchall()
print("undoing that brings the whole record back and unblocks the name OK")

# A GROUP IS ONE DECISION, so it is one entry however many rows it had. Each
# rejection used to log itself as well, and undo then had to be pressed once
# for the group and once more for every row in it.
_ids = [con.execute("INSERT INTO facts (entity_id, statement, chapter_id, "
                    "status, origin) VALUES (?,?,1,'provisional','ai')",
                    (_eid, f"Doomed did thing {n}.")).lastrowid
        for n in range(3)]
con.commit()
_logged = "SELECT COUNT(*) c FROM review_actions WHERE undone=0"
_was = con.execute(_logged).fetchone()["c"]
out = review.rule_group(con, 1, [{"kind": "fact", "id": i} for i in _ids],
                        "reject")
assert out["done"] == 3 and out["steps"] == 1, out
assert con.execute(_logged).fetchone()["c"] == _was + 1
review.undo(con, 1)
assert con.execute(f"SELECT COUNT(*) c FROM facts WHERE id IN "
                   f"({','.join(map(str, _ids))})").fetchone()["c"] == 3
print("a rejected group comes back in one press OK")
con.execute(f"DELETE FROM facts WHERE id IN ({','.join(map(str, _ids))})")
con.commit()
review.reject(con, "entity", _eid, world_id=1, propagate=False)

# ------------------------------------ the Tinder OFFERS every kind, too
# Both UIs over one queue means both have to reach all of it. The kind
# selector was built from `oversight.KINDS` - the four the sweep may promote -
# which silently hid the three it does not: relationships, entities, aliases.
r = c.get("/world/1/review")
assert r.status_code == 200
for kind in review.TABLE:
    assert f'value="{kind}"' in r.text, f"the review screen never offers {kind}"
print(f"the one-at-a-time view offers all {len(review.TABLE)} kinds OK")



# ------------------- EVERY WORLD HAS A QUEUE ----------------------------
# His report, 2026-09-01: *"Unified Queue is only unified per world, still
# have the old approval queue."* It was worse than per-world. Not ONE route in
# `review_next` took a world; every one called
# `_world(con)` = `SELECT id FROM worlds ORDER BY id LIMIT 1`. So the rebuilt
# surfaces always showed the LOWEST-ID world, and on a library of three the
# other two had no rebuilt queue at all - not a hidden one, no URL reached
# them. The sidebar hid it: the Author group is world-scoped and its Queue
# entry rendered `/world/{id}/queue`, which was the LEGACY screen. So the old
# approval queue was not merely still present, it was the only queue those
# worlds had.
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Second')")
con.execute("INSERT INTO entities (id, world_id, name, type, status, origin) "
            "VALUES (900, 2, 'Someone Else', 'character', 'provisional', 'ai')")
con.commit()

second = c.get("/world/2/queue").text
assert "Someone Else" in second,     "world 2 must have its own queue, not world 1's"
assert "Utarou" not in second, "and it must not be showing world 1's rows"
first = c.get("/world/1/queue").text
assert "Someone Else" not in first

# A NAMED WORLD THAT DOES NOT EXIST IS AN ERROR, not a reason to show him
# somebody else's book. That substitution is the whole bug: a missing answer
# quietly became a wrong one.
assert c.get("/world/9999/queue").status_code == 404
assert c.get("/world/9999/review").status_code == 404

# The old paths still work, as a visible redirect rather than a silent
# substitution - the world belongs in the address bar.
r = c.get("/queue", follow_redirects=False)
assert r.status_code == 307 and r.headers["location"] == "/world/1/queue",     r.headers.get("location")
r = c.get("/review?kind=fact", follow_redirects=False)
assert r.headers["location"] == "/world/1/review?kind=fact",     "a redirect must keep the query it was given"

# AND THE RULING GOES TO THE RIGHT WORLD. `/review/act` read the same implicit
# world, so a card ruled on any screen was logged against world 1.
r = c.post("/world/2/review/act",
           json={"kind": "entity", "id": 900, "action": "approve"})
assert r.status_code == 200, r.text
assert con.execute("SELECT status FROM entities WHERE id=900"
                   ).fetchone()["status"] == "canon"
assert con.execute(
    "SELECT world_id FROM review_actions WHERE target_kind='entity' "
    "AND target_id=900").fetchone()["world_id"] == 2,     "the ruling must be recorded against the world it was made in"

# The template must not hardcode a world into its own fetches either - that is
# what made every button on the page address world 1.
_qa = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
       / "queue_all.html").read_text(encoding="utf-8")
assert "const WORLD" in _qa and "'/queue/bulk'" not in _qa
print("every world has its own queue, and an unknown one is a 404 OK")

# --------------------- RULING A GROUP: "ALL CHAPTER 2 THINGS" --------------
# His ask, 2026-09-01: the List Queue approves, rejects and skips in GROUPS,
# not only over ticked rows.
con.execute("INSERT INTO entities (id, world_id, name, type, status, origin) "
            "VALUES (910,2,'Groupie','character','provisional','ai'),"
            "       (911,2,'Groupie Two','character','provisional','ai')")
con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) "
            "VALUES (920,910,'Groupie owns a hat.','provisional','ai')")
con.commit()

items = [{"kind": "entity", "id": 910}, {"kind": "entity", "id": 911},
         {"kind": "fact", "id": 920}]
r = c.post("/world/2/queue/group", json={"action": "approve", "items": items})
assert r.status_code == 200, r.text
out = r.json()
assert out["done"] == 3, out
# ONE UNDO STEP PER KIND, not per row: a forty-row chapter must not cost forty
# presses to put back. Two kinds here, so two steps.
assert out["steps"] == 2, out
assert con.execute("SELECT status FROM entities WHERE id=910"
                   ).fetchone()["status"] == "canon"
assert con.execute("SELECT status FROM facts WHERE id=920"
                   ).fetchone()["status"] == "canon"
# The entity's own extras happen in a group too - a group approval is still an
# approval, not a cheaper one.
assert con.execute("SELECT COUNT(*) n FROM pages WHERE entity_id=910"
                   ).fetchone()["n"] == 1

# ...and undo puts the whole kind back in one press.
assert c.post("/world/2/review/undo").json()["undone"]
assert c.post("/world/2/review/undo").json()["undone"]
assert con.execute("SELECT status FROM entities WHERE id=910"
                   ).fetchone()["status"] == "provisional"
assert con.execute("SELECT status FROM facts WHERE id=920"
                   ).fetchone()["status"] == "provisional"

# SKIP IS NOT A RULING, in a group as anywhere else: nothing changes and
# nothing is remembered, the rows just stop occupying the screen.
r = c.post("/world/2/queue/group",
           json={"action": "skip", "items": [{"kind": "entity", "id": 910}]})
assert r.json()["done"] == 1
assert con.execute("SELECT status FROM entities WHERE id=910"
                   ).fetchone()["status"] == "provisional"
assert con.execute("SELECT COUNT(*) n FROM review_skips WHERE "
                   "target_kind='entity' AND target_id=910").fetchone()["n"] == 1

# THE DUPLICATE GUARD HOLDS IN A GROUP TOO, and louder - a row the record
# thinks is already here is exactly what must not be swept past forty at a
# time. Held back AND REPORTED, because a group that quietly left rows behind
# reads as done.
con.execute("UPDATE entities SET dup_hint_entity_id=910 WHERE id=911")
con.commit()
r = c.post("/world/2/queue/group",
           json={"action": "approve", "items": [{"kind": "entity", "id": 911}]})
out = r.json()
assert out["done"] == 0 and len(out["skipped"]) == 1, out
assert con.execute("SELECT status FROM entities WHERE id=911"
                   ).fetchone()["status"] == "provisional"

# A verb a group cannot take is refused rather than half-applied.
assert c.post("/world/2/queue/group",
              json={"action": "edit", "items": items}).status_code == 400
print("a group is approved, rejected or skipped in one press OK")

con.close()
print("all queue tests passed")
