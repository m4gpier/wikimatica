"""P6b: a cast candidate is rulable from both queues (his note 2026-09-02).

*"Make sure that cast list can be put into the unified queues and card queues
like everything else."*

A PENDING CANDIDATE IS A DECISION WAITING ON HIM, and the whole argument of
findings 16 and 18 is that there is ONE decision model — `review.stream()`
merges rows and proposals, `VERBS`/`OPTIONS` declare what a decision carries,
and `test_queue_parity` fails when something is rulable in one view and not
the other. A candidate is a THIRD shape inside it: not a row the record holds
and not a change to one, but a name the book uses that nothing has ruled.

The cast list screen stays regardless. It is also the REPORT of what the book
holds, which a queue is not.
"""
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

from wikimatica import anchors, census, matrix, review  # noqa: E402
from wikimatica import web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1,1,1,'Pinklia walked into the hall. The Duke bowed to "
            "Pinklia. Nothing else happened.')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(1,1,'Julia','character','canon')")
for name, uses, cap, cue, by in (("Pinklia", 53, 0.98, "character", "none"),
                                 ("Duke", 87, 0.87, None, "none"),
                                 ("Hmm", 12, 1.0, None, "mechanical")):
    con.execute(
        "INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
        "first_chapter, kind_cue, ruling, ruled_by) VALUES (1,?,?,?,1,?,"
        "?,?)", (name, uses, cap, cue,
                 "pending" if by == "none" else "word", by))
con.commit()
anchors.build(con, "chapter", 1)


# ---------------------------------------------- IT IS A KIND LIKE THE OTHERS
assert "cast" in review.TABLE and review.CLAIM["cast"] == "name"
assert review.label("cast") == "candidates", \
    "a queue kind is named as a thing, not as an instruction"
rows = review.pending(con, 1, kind="cast")
names = [r["claim"] for r in rows]
# ONLY WHAT A PERSON HAS TO SETTLE. A candidate the COUNT already ruled is
# not waiting — `ruled_by` says who ruled it, and only `none` means nobody
# has. Queueing the mechanically settled ones would bury the four names that
# need him under the two hundred that do not, which is the volume failure the
# whole review surface is designed against.
assert names == ["Duke", "Pinklia"], names
assert "Hmm" not in names, "a name the count already ruled is not a decision"
# SORTED BY USES, because a candidate has no score and how often the book
# says a name is the closest thing to one.
assert rows[0]["uses"] == 87
assert any(r["id"] == rows[0]["id"] for r in review.stream(con, 1, kind="cast"))
print("a pending candidate is a queue kind, only where nobody has ruled it, "
      "commonest first OK")


# -------------------------------------------- THE CARD SAYS WHAT A COUNT CAN
cid = [r["id"] for r in rows if r["claim"] == "Pinklia"][0]
card = review.card(con, "cast", cid)
assert card["claim"] == "Pinklia"
assert "53 uses" in card["derived_from"] and "98%" in card["derived_from"]
# NO BAND AND NO SCORE. A candidate has no citation and nothing anybody
# wrote about it; showing a confidence band would be showing a number that
# does not exist.
assert card["confidence"] is None and card["why"] == []
# THE LINE IT APPEARS IN, because a name alone is not a decision — `Duke` and
# `Pinklia` look identical as strings and the prose is what tells them apart.
assert card["sources"] and "Pinklia" in card["sources"][0]["context"]["cited"]
print("the card shows the count, the casing and a line of the prose, and no "
      "score it does not have OK")


# ------------------------------------------------ THE VERBS ARE THE RULINGS
verbs = [v["key"] for v in card["verbs"]]
assert verbs == ["approve", "reject", "skip", "merge"], verbs
# EDIT IS NOT ONE. It means "what he types is his: locked, canon, origin
# author" — a ruling about a CLAIM — and a candidate is a name the book
# already contains. There is nothing to reword.
assert "edit" not in verbs
opts = {o["key"]: o for o in card["options"]}
assert set(opts) == {"cast_kind", "cast_owner", "banish"}
# THE MECHANICAL CUE IS THE PRESELECTED ANSWER, which is the shape of this
# whole codebase: the mechanics nominate and he rules by pressing Yes or
# changing it.
assert opts["cast_kind"]["value"] == "character"
assert ("character", "character") in opts["cast_kind"]["choices"]
print("the four rulings are the verbs, the mechanical cue is preselected, "
      "and edit is not offered OK")


# ----------------------------------- AND RULING ONE GOES THROUGH ONE DOOR
out = review.approve(con, "cast", cid, world_id=1,
                     options={"cast_kind": "character"})
assert out["approved"] == 1
made = con.execute("SELECT type, status, origin FROM entities WHERE name="
                   "'Pinklia'").fetchone()
assert made["type"] == "character" and made["status"] == "canon", dict(made)
assert made["origin"] == "author", "his ruling is his, not a machine's"
ruled = con.execute("SELECT ruling, ruled_by FROM cast_candidates WHERE id=?",
                    (cid,)).fetchone()
assert (ruled["ruling"], ruled["ruled_by"]) == ("entity", "author"), dict(ruled)
print("approving a candidate creates the entity and stamps the ruling as his "
      "OK")

did = [r["id"] for r in review.pending(con, 1, kind="cast")
       if r["claim"] == "Duke"][0]
out = review.merge(con, "cast", did, world_id=1, into=1)
assert out["merged"] == 1
assert con.execute(
    "SELECT 1 FROM aliases WHERE alias='Duke' AND entity_id=1 AND "
    "scope='situational'").fetchone(), "merge writes the alias"
print("merging a candidate makes it another name for somebody, as a "
      "situational alias OK")

# REJECTING IS TWO DIFFERENT REFUSALS, and the drawer separates them because
# "just a word" and "never create this" have different force.
con.execute("UPDATE cast_candidates SET ruling='pending', ruled_by='none' "
            "WHERE name='Hmm'")
con.commit()
hid = [r["id"] for r in review.pending(con, 1, kind="cast")
       if r["claim"] == "Hmm"][0]
review.reject(con, "cast", hid, world_id=1, options={"banish": True})
assert con.execute("SELECT 1 FROM tombstones WHERE value='Hmm' AND "
                   "kind='entity'").fetchone(), "banish lays the tombstone"
assert not review.pending(con, 1, kind="cast"), "and nothing is left waiting"
print("rejecting says which refusal it is, and banishing lays the tombstone "
      "the door already reads OK")


# ------------------------------------------- ONE IMPLEMENTATION, TWO SCREENS
# The body of this used to live in the cast route, which made it unreachable
# from anywhere else — and a second copy of what "worth an entry" means is
# finding 14 exactly, where approving an entity did four things on one screen
# and one on another for a fortnight.
import inspect  # noqa: E402

from wikimatica.routers import cast as cast_router  # noqa: E402

_route = inspect.getsource(cast_router.cast_overrule)
assert "census.overrule(" in _route
assert "INSERT INTO aliases" not in _route and "author_entity" not in _route, \
    "the route must delegate, not re-implement"
_review = inspect.getsource(review.approve) + inspect.getsource(review.merge)
assert _review.count("census.overrule(") == 2
assert cast_router.RULINGS is census.RULINGS, \
    "one vocabulary, declared beside the table it writes"
print("the cast route and both queues rule through the one implementation OK")


# ------------------------------------------ AND A REFUSAL REACHES HIM
# Finding 21a cost two field-test complaints that were one bug: a failed
# ruling looked exactly like a successful one, the card vanished, and nothing
# was ruled. `census.overrule` refuses a ruling it cannot stand behind, and
# the route turns that into a 400 he can read.
ok, said = census.overrule(con, 1, cid, "alias", owner="")
assert not ok and "Choose which entity" in said, said
ok, said = census.overrule(con, 1, cid, "entity", kind="not_a_kind")
assert not ok and "not a category" in said, said
_act = inspect.getsource(
    __import__("wikimatica.routers.review_next", fromlist=["x"])._act)
_wrap = inspect.getsource(
    __import__("wikimatica.routers.review_next", fromlist=["x"]).act)
assert "except ValueError" in _wrap and "status_code=400" in _wrap, \
    "a refused ruling must reach the browser as an error, not a 500"
print("a ruling the record refuses comes back as something he can read OK")


# ----------------------------------------------- A GROUP, AND TAKING IT BACK
# Approving a group of names set `status` on `cast_candidates`, which has none,
# so the press failed. Undo said it had worked and restored nothing.
ids = {}
for name in ("Rufus", "Hope", "Anya", "Porus", "Yin"):
    ids[name] = con.execute(
        "INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
        "first_chapter, kind_cue, ruling, ruled_by) VALUES (1,?,9,1,1,"
        "'character','pending','none')", (name,)).lastrowid
con.commit()


def _ruling(name):
    r = con.execute("SELECT ruling, ruled_by FROM cast_candidates WHERE id=?",
                    (ids[name],)).fetchone()
    return r["ruling"], r["ruled_by"]


def _has(table, column, value):
    return con.execute(f"SELECT COUNT(*) c FROM {table} WHERE {column}=?",
                       (value,)).fetchone()["c"]


_waiting = ("pending", "none")
group = [{"kind": "cast", "id": ids[n]} for n in ("Rufus", "Hope")]
out = review.rule_group(con, 1, group, "approve")
assert out["done"] == 2 and out["steps"] == 1 and not out["skipped"], out
assert _has("entities", "name", "Rufus") == _has("entities", "name", "Hope") == 1
assert _ruling("Rufus") == ("entity", "author")
review.undo(con, 1)
assert _ruling("Rufus") == _ruling("Hope") == _waiting
assert not _has("entities", "name", "Rufus") and not _has("entities", "name", "Hope")
print("a group of names is approved together and taken back in one press OK")

review.rule_group(con, 1, group, "reject")
assert _ruling("Hope") == ("word", "author")
review.undo(con, 1)
assert _ruling("Rufus") == _ruling("Hope") == _waiting
print("a rejected group of names is one step too OK")

# WHAT THE RECORD HAS BUILT SINCE IS NOT UNDO'S TO DELETE.
review.approve(con, "cast", ids["Anya"], world_id=1)
_anya = con.execute("SELECT id FROM entities WHERE name='Anya'").fetchone()["id"]
con.execute("INSERT INTO facts (entity_id, statement, chapter_id, status, origin) "
            "VALUES (?,'Anya bakes.',1,'provisional','ai')", (_anya,))
con.commit()
review.undo(con, 1)
assert _ruling("Anya") == _waiting and _has("entities", "id", _anya) == 1
assert _has("facts", "entity_id", _anya) == 1
print("undo keeps an entity that has gained facts since OK")

review.merge(con, "cast", ids["Porus"], world_id=1, into=1)
assert _has("aliases", "alias", "Porus") == 1
review.undo(con, 1)
assert _ruling("Porus") == _waiting and not _has("aliases", "alias", "Porus")
review.reject(con, "cast", ids["Yin"], world_id=1, options={"banish": True})
assert _has("tombstones", "value", "Yin") == 1
review.undo(con, 1)
assert _ruling("Yin") == _waiting and not _has("tombstones", "value", "Yin")
print("undo takes back another name and a block OK")

con.close()
print("all cast-queue tests passed")
