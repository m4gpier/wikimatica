"""Mechanical fact dedup: the rewording scorer, the conservative insert gate,
the looser sweep whose findings are Queue proposals, and the entity-page
launcher. Statements are real pairs from Nate's Julia cluster — the 24B local
model's rewordings that the old 0.7 set-overlap test waved through."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import authority, extraction
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 22, 'Ch22', 'Julia eats the paste.', 'h22')")
ch22 = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Julia', 'active', ?)", (time.time(),))
julia = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()

# --- the scorer sees rewordings; distinct facts stay apart ---
A = ("Julia unlocks the hidden skill Aspect of Water, turning her eyes bright "
     "blue and leaving her body completely relaxed.")
B = ("Julia unlocked Aspect of Water during the picnic celebration, causing "
     "her eyes to turn bright blue.")
assert extraction.fact_similarity(A, B) >= 0.6, extraction.fact_similarity(A, B)
assert extraction.fact_similarity(
    "Julia's family surname is Porak.",
    "Julia unlocks the hidden skill Aspect of Water.") < 0.3
# 'regeneration' and 'regenerative' agree through the prefix rule.
assert extraction._words_match("regeneration", "regenerative")
assert not extraction._words_match("counted", "country")
print("similarity scorer OK")


def fact(stmt, auth="ai", chapter=ch22, eid=julia):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, authority, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (eid, chapter, stmt, auth, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


# --- insert gate: a same-chapter rewording is skipped at apply time ---
f_orig = fact("Julia eats the Regenerative Recipe paste and undergoes an "
              "agonizing full-body regeneration, her flesh and bones melting.")
con.commit()
stats = extraction.apply_extraction(con, 1, 1, ch22, {"facts": [
    {"entity": "Julia", "statement":
        "The Regenerative Recipe caused Julia to undergo a painful full-body "
        "metamorphosis, melting and regenerating her flesh and bones."},
    {"entity": "Julia", "statement": "Julia's family surname is Porak."},
]}, "m")
assert stats["dup_facts_skipped"] == 1 and stats["facts"] == 1, stats
print("insert-time gate OK")

# --- the sweep: triple collapses to one keeper; authority picks keepers ---
t1 = fact("Julia's skill tree was replaced by a single new skill called "
          "'Slimenoid'.")
t2 = fact("Julia's skill tree has been replaced with one new skill called "
          "Slimenoid.")
t3 = fact("A single new skill called Slimenoid replaced Julia's entire "
          "skill tree.")
# The guarded copy outranks the older ai one: the ai fact becomes the drop.
g1 = fact("Julia has a crush on Barney which the stray piece shared.")
g2 = fact("Julia's crush on Barney was shared by the stray sentient piece.",
          auth="semi")
# An authorial restatement is never proposed for retirement.
a1 = fact("Julia was born sick and always expected to die of her illness.")
a2 = fact("Julia was born sick and has always expected to die of her illness.",
          auth="authorial")
con.commit()
groups = extraction.find_duplicate_facts(con, [julia])
by_keeper = {g["keeper"]: g for g in groups}
# The triple is ONE group of three, not two competing pairs.
assert set(by_keeper[t1]["members"]) == {t1, t2, t3}, by_keeper[t1]
assert by_keeper[t1]["members"][0] == t1, "the keeper leads the group"
assert set(by_keeper[g2]["members"]) == {g2, g1}, "higher authority is the keeper"
assert set(by_keeper[a2]["members"]) == {a2, a1}, "authorial keeps; the ai copy drops"
assert f_orig not in by_keeper
# An authorial member is never dragged into someone else's group.
assert all(a2 not in g["members"] or g["keeper"] == a2 for g in groups)
print("sweep grouping + keeper selection OK")

# --- findings are Queue GROUPS: tick what to keep, Accept retires the rest ---
n = extraction.file_duplicate_proposals(con, 1, [julia])
assert n == len(groups) and n >= 3, (n, len(groups))
page = c.get("/world/1/queue/classic").text
assert "mechanical duplicate" in page and "duplicate facts" in page
assert 'type="checkbox" name="keep_' in page, "members are multi-select"
assert "3 facts restate each other" in page, "the group reports its size"
assert "Accept selected" in page and ">Apply<" not in page


def fstatus(fid):
    return con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
        "status"]


# The triple is ONE card listing all three wordings.
tri = next(p for p in authority.pending(con, 1) if p["target_id"] == t1)
assert [m["id"] for m in tri["members"]] == [t1, t2, t3], tri["members"]
# Keeping TWO of the three: the untouched one retires, both picks survive —
# a group can hold genuinely distinct facts alongside restatements.
assert authority.resolve(con, tri["id"], ruling="accept", keep=[t1, t3]) \
    == "Proposal accepted."
assert fstatus(t1) == "canon" and fstatus(t3) == "canon"
assert fstatus(t2) == "obsolete"
# Ticking nothing falls back to the computed keeper rather than retiring all.
gmv = next(p for p in authority.pending(con, 1) if p["target_id"] == g2)
assert authority.resolve(con, gmv["id"], ruling="accept", keep=[]) == "Proposal accepted."
assert fstatus(g2) == "canon" and fstatus(g1) == "obsolete"
# Through the route, multi-valued: both ticks arrive, not just the last.
# (A fresh entity: a group whose members already have a pending proposal is
# deliberately left alone, so it could not produce a new card here.)
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Echo', 'active', ?)", (time.time(),))
echo = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
for stmt in ("Echo carries a lantern through the tunnels every night.",
             "Every night Echo carries a lantern through the tunnels.",
             "Echo carries her lantern through the tunnels nightly."):
    fact(stmt, eid=echo)
con.commit()
assert extraction.file_duplicate_proposals(con, 1, [echo]) == 1
amv = next(p for p in authority.pending(con, 1)
           if p["action"] == "dedup" and p["target_label"] == "Echo")
mem = [m["id"] for m in amv["members"]]
assert len(mem) == 3, mem
r = c.post("/world/1/proposals/%d" % amv["id"],
           data={"action": "accept",
                 "keep_%d" % amv["id"]: [str(i) for i in mem[:2]]},
           follow_redirects=False)
assert r.status_code == 303
assert fstatus(mem[0]) == "canon" and fstatus(mem[1]) == "canon"
for gone in mem[2:]:
    assert fstatus(gone) == "obsolete", "unticked members retire"
print("queue multi-keep group path OK")

# --- a ruling STICKS: kept-together facts never regroup ---
# t1 and t3 both survived above; the sweep must not re-ask about them.
again = extraction.find_duplicate_facts(con, [julia])
for g in again:
    assert not {t1, t3} <= set(g["members"]), \
        "facts the author kept together must never regroup"
assert con.execute("SELECT 1 FROM dedup_ok WHERE fact_a=? AND fact_b=?",
                   (min(t1, t3), max(t1, t3))).fetchone()
# Rejecting says "all distinct" — the strongest ruling, and it also sticks.
r1 = fact("Julia polishes her boots before every council meeting.")
r2 = fact("Before every council meeting Julia polishes her boots.")
con.commit()
extraction.file_duplicate_proposals(con, 1, [julia])
rmv = next(p for p in authority.pending(con, 1)
           if r2 in [m["id"] for m in p["members"]])
assert authority.resolve(con, rmv["id"], ruling="reject") == "Proposal rejected."
assert fstatus(r1) == "canon" and fstatus(r2) == "canon", "reject changes nothing"
assert extraction.file_duplicate_proposals(con, 1, [julia]) == 0, \
    "a rejected group must not come back"
for g in extraction.find_duplicate_facts(con, [julia]):
    assert not {r1, r2} <= set(g["members"])
print("rulings stick across sweeps OK")

# --- rulings made before the memory existed are backfilled ---
con.execute("DELETE FROM dedup_ok")
con.commit()
assert any({r1, r2} <= set(g["members"])
           for g in extraction.find_duplicate_facts(con, [julia])), \
    "without the memory the pair regroups — that was the bug"
authority.remember_resolved_dedups(con, 1)
for g in extraction.find_duplicate_facts(con, [julia]):
    assert not {r1, r2} <= set(g["members"]), "backfill restores the ruling"
print("backfill of older rulings OK")

# --- entity-page sweep button: files and reports, or says all-clear ---
# (A fresh pair: pairs already pending in the Queue are never re-filed.)
fact("Julia keeps a small garden behind the bakery.")
fact("Julia keeps a little garden behind the bakery.")
con.commit()
r = c.post("/world/1/entity/%d/dedup" % julia, follow_redirects=False)
assert r.status_code == 303 and "/world/1/queue/classic" in r.headers["location"]
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Loner', 'active', ?)", (time.time(),))
loner = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()
r = c.post("/world/1/entity/%d/dedup" % loner, follow_redirects=False)
assert "No%20duplicate" in r.headers["location"], r.headers["location"]
print("entity dedup endpoint OK")

# --- Accept can also move the survivor to another entity entirely ---
page = c.get("/world/1/queue/classic").text
assert "dd-sendto" in page and 'id="sendto-dlg"' in page
assert "move kept to…" in page
# The a-group's card: keep the ai wording, which retires the authorial one —
# the author's own pick outranks the computed keeper — and move it away.
amv = next(p for p in authority.pending(con, 1)
           if a1 in [m["id"] for m in p["members"]])
r = c.post("/world/1/proposals/%d" % amv["id"],
           data={"action": "accept", "keep_%d" % amv["id"]: str(a1),
                 "sendto_%d" % amv["id"]: str(loner)},
           follow_redirects=False)
assert r.status_code == 303
assert fstatus(a1) == "canon" and fstatus(a2) == "obsolete"
assert con.execute("SELECT entity_id FROM facts WHERE id=?", (a1,)).fetchone()[
    "entity_id"] == loner, "the surviving wording moved to the picked entity"
# An invalid destination is ignored: the survivor stays home.
n1 = fact("Julia hums a tune while cooking stew.")
n2 = fact("Julia hums tunes whenever she cooks stew.")
con.commit()
extraction.file_duplicate_proposals(con, 1, [julia])
pmv = next(p for p in authority.pending(con, 1)
           if n2 in [m["id"] for m in p["members"]])
assert authority.resolve(con, pmv["id"], ruling="accept", keep=n1,
                         send_to=999999) == "Proposal accepted."
assert fstatus(n2) == "obsolete"
assert con.execute("SELECT entity_id FROM facts WHERE id=?", (n1,)).fetchone()[
    "entity_id"] == julia
print("dedup send-to entity OK")

print("all fact-dedup tests passed")
