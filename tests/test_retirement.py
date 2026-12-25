"""Chapter-scoped retirement: after its cutoff, an entity stops receiving
facts, aliases, relationships, and mentions — the shared name passes to its
successors, and the extraction prompt disambiguates automatically from debut
and retirement windows."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import extraction, mentions
import _fakecall as fakecall  # noqa: E402
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
chs = []
for i in range(1, 5):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'Julia walks through the town.', ?)",
                (i, f"Ch{i}", f"h{i}"))
    chs.append(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
con.execute("INSERT INTO entities (world_id, type, name, status, summary, created_at) "
            "VALUES (1, 'character', 'Julia', 'active', 'The original.', ?)",
            (time.time(),))
julia = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.execute("INSERT INTO entities (world_id, type, name, status, summary, created_at) "
            "VALUES (1, 'character', 'Pinklia', 'active', 'Pink slime split-off.', ?)",
            (time.time(),))
pinklia = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
# The narrative quirk: the split-off still answers to the original's name.
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'Julia', 1)",
            (pinklia,))
con.commit()
mentions.reindex_world(con, 1)

# --- the retire route sets the cutoff and the mention index follows ---
r = c.post("/world/1/entity/%d/retire" % julia, data={"chapter_id": str(chs[1])},
           follow_redirects=False)
assert r.status_code == 303 and "retires%20after%20Ch%202" in r.headers["location"]
jch = sorted(r["chapter_id"] for r in con.execute(
    "SELECT chapter_id FROM mentions WHERE entity_id=?", (julia,)).fetchall())
assert jch == chs[:2], (jch, chs)
pch = sorted(r["chapter_id"] for r in con.execute(
    "SELECT chapter_id FROM mentions WHERE entity_id=?", (pinklia,)).fetchall())
# ONE OCCURRENCE, ONE ENTITY (2026-12-19). While the original is active the
# name is hers; the successor takes it from the chapter she is gone.
assert pch == chs[2:], "the successor takes the name once the original retires"
print("retire route + mention cutoff OK")

# --- apply: nothing attaches to the retired page past the cutoff ---
stats = extraction.apply_extraction(con, 1, 1, chs[2], {
    "entities_present": [{"name": "Julia", "new_aliases": ["Jules"]}],
    "facts": [{"entity": "Julia", "statement": "Julia bought a lantern today."}],
    "relationships": [{"a": "Julia", "b": "Pinklia", "type": "family"}],
}, "m")
assert stats["retired_skips"] == 3 and stats["facts"] == 0, stats
assert not con.execute("SELECT 1 FROM facts WHERE entity_id=?", (julia,)).fetchone()
assert not con.execute("SELECT 1 FROM aliases WHERE entity_id=? AND alias='Jules'",
                       (julia,)).fetchone()
assert not con.execute("SELECT 1 FROM relationships WHERE entity_a=? OR entity_b=?",
                       (julia, julia)).fetchone()
# Before the cutoff the page still receives normally.
stats = extraction.apply_extraction(con, 1, 1, chs[0], {
    "facts": [{"entity": "Julia", "statement": "Julia bought a lantern today."}],
}, "m")
assert stats["facts"] == 1 and stats["retired_skips"] == 0, stats
print("apply-time retirement guard OK")

# --- the prompt: RETIRED annotation + automatic disambiguation windows ---
early = extraction.build_prompt(con, 1, "Ch1", "Julia walks.", False,
                                chapter_id=chs[0])
late = extraction.build_prompt(con, 1, "Ch3", "Julia walks.", False,
                               chapter_id=chs[2])
assert "[RETIRED after Ch 2" in late and "[RETIRED" not in early
# Early: both claim the name, cues auto-composed from debut + summary.
assert 'DISAMBIGUATION: the name "Julia"' in early
assert "first appears Ch 1" in early and "Pink slime split-off." in early
# Late: the retired original no longer claims it; one claimant = no ambiguity.
assert "DISAMBIGUATION" not in late
print("prompt annotation + automatic disambiguation OK")

# --- clearing retirement restores everything ---
r = c.post("/world/1/entity/%d/retire" % julia, data={"chapter_id": ""},
           follow_redirects=False)
assert "retirement%20cleared" in r.headers["location"]
jch = sorted(r["chapter_id"] for r in con.execute(
    "SELECT chapter_id FROM mentions WHERE entity_id=?", (julia,)).fetchall())
assert jch == chs
page = c.get("/world/1/entity/%d" % julia).text
assert "retire after" in page and 'name="chapter_id"' in page
print("clear + page control OK")

# --- first appearance: the mirror of retirement ---
# Pinklia does not exist before Ch 3; earlier chapters are not hers.
r = c.post("/world/1/entity/%d/debut" % pinklia, data={"chapter_id": str(chs[2])},
           follow_redirects=False)
assert r.status_code == 303 and "first%20appears%20in%20Ch%203" in r.headers["location"]
pch = sorted(x["chapter_id"] for x in con.execute(
    "SELECT chapter_id FROM mentions WHERE entity_id=?", (pinklia,)).fetchall())
# The original is active throughout again, so every 'Julia' is hers: the
# debut window can only narrow what the successor is credited with.
assert pch == [], (pch, chs)
stats = extraction.apply_extraction(con, 1, 1, chs[0], {
    "entities_present": [{"name": "Pinklia", "new_aliases": ["Pinky"]}],
    "facts": [{"entity": "Pinklia", "statement": "Pinklia bought a lamp."}],
}, "m")
assert stats["retired_skips"] == 2 and stats["facts"] == 0, stats
assert not con.execute("SELECT 1 FROM aliases WHERE entity_id=? AND alias='Pinky'",
                       (pinklia,)).fetchone()
# From her debut onward she receives normally.
stats = extraction.apply_extraction(con, 1, 1, chs[2], {
    "facts": [{"entity": "Pinklia", "statement": "Pinklia bought a lamp."}],
}, "m")
assert stats["facts"] == 1 and stats["retired_skips"] == 0, stats
# The prompt says she is not in the story yet, and stops her claiming the name.
early = extraction.build_prompt(con, 1, "Ch1", "Julia walks.", False,
                                chapter_id=chs[0])
assert "[NOT YET IN THE STORY" in early and "first appears in Ch 3" in early
# Clearing removes the window. The name is still the original's, in every
# chapter, so the successor is credited with none of it.
c.post("/world/1/entity/%d/debut" % pinklia, data={"chapter_id": ""},
       follow_redirects=False)
assert con.execute("SELECT debut_chapter FROM entities WHERE id=?",
                   (pinklia,)).fetchone()["debut_chapter"] is None
assert sorted(x["chapter_id"] for x in con.execute(
    "SELECT chapter_id FROM mentions WHERE entity_id=?",
    (pinklia,)).fetchall()) == []
page = c.get("/world/1/entity/%d" % pinklia).text
assert "first appears" in page and "/debut" in page
# It sits directly before the retire control in the Audit tab.
apane = page.split('id="pane-audit"')[1].split('id="pane-structure"')[0]
assert apane.index("/debut") < apane.index("/retire")
print("first-appearance window OK")

# --- refine's ownership pass: a retired entity's stray facts MUST land ---
from unittest.mock import patch

c.post("/world/1/entity/%d/retire" % julia, data={"chapter_id": str(chs[1])},
       follow_redirects=False)


def tfact(eid, chapter, stmt):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
                "VALUES (?, ?, ?, ?)", (eid, chapter, stmt, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


stray = tfact(julia, chs[2], "Julia the pink one giggled through the market.")
keeps = tfact(julia, chs[0], "Julia was born in Dryholm long before the split.")
con.commit()
captured = {}


def fake(prompt, model, run_id=None, task=None):
    captured["p"] = prompt
    return ({"moves": [{"fact_id": stray, "to": "Pinklia", "why": "the pink one"}]},
            {"input_tokens": 1, "output_tokens": 1})


with fakecall.patched(fake):
    own = extraction.redistribute_facts(con, None, 1, ["Julia"], "m", False)
assert "[OUTSIDE ITS OWNER'S LIFE — must be reassigned]" in captured["p"]
assert "RETIRED after Ch 2" in captured["p"]


def owner(fid):
    return con.execute("SELECT entity_id FROM facts WHERE id=?", (fid,)).fetchone()[
        "entity_id"]


assert owner(stray) == pinklia and owner(keeps) == julia
assert own["unplaced"] == 0
print("ownership pass moves past-retirement strays OK")

# --- what the model skips goes to the QUEUE with a shared-alias guess;
#     only authorial strays fall back to a flag ---
from wikimatica import authority

stray2 = tfact(julia, chs[3], "Julia bought petunias at the harvest fair.")
lock = tfact(julia, chs[3], "Julia's harvest-day vow is sacred ground truth.")
con.execute("UPDATE facts SET authority='authorial' WHERE id=?", (lock,))
con.commit()
with fakecall.patched(
           return_value=({"moves": []}, {"input_tokens": 1, "output_tokens": 1})):
    own = extraction.redistribute_facts(con, None, 1, ["Julia"], "m", False)
assert own["unplaced"] == 2, own
mv = next(p for p in authority.pending(con, 1)
          if p["action"] == "move" and p["target_id"] == stray2)
assert "potentially Pinklia" in mv["reason"], mv["reason"]
assert mv["proposed"] == "belongs to Pinklia"
flag = con.execute(
    "SELECT detail FROM flags WHERE world_id=1 AND kind='continuity' "
    "AND entity_id=? AND status='open'", (julia,)).fetchone()
assert flag and "could not place" in flag["detail"], flag
# Re-running stacks neither proposals (propose() collapses) nor flags.
with fakecall.patched(
           return_value=({"moves": []}, {"input_tokens": 1, "output_tokens": 1})):
    extraction.redistribute_facts(con, None, 1, ["Julia"], "m", False)
assert con.execute(
    "SELECT COUNT(*) n FROM proposals WHERE target_kind='fact' AND target_id=? "
    "AND status='pending'", (stray2,)).fetchone()["n"] == 1
assert con.execute(
    "SELECT COUNT(*) n FROM flags WHERE world_id=1 AND kind='continuity' "
    "AND entity_id=?", (julia,)).fetchone()["n"] == 1
# The card shows the fact PLAIN (a move is not a deletion) with the picker.
qpage = c.get("/world/1/queue/classic").text
assert "change target…" in qpage
assert "<del>Julia bought petunias" not in qpage \
    and "<del class=\"muted\">Julia bought petunias" not in qpage
# Accepting the guess is the manual sort: one click, fact lands.
mv = next(p for p in authority.pending(con, 1)
          if p["action"] == "move" and p["target_id"] == stray2)
assert authority.resolve(con, mv["id"], ruling="accept") == "Proposal accepted."
assert owner(stray2) == pinklia
# And the guess is ONLY a guess: the author's pick from the picker wins.
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'location', 'Harbor Office', 'active', ?)", (time.time(),))
harbor = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
stray3 = tfact(julia, chs[3], "Julia's ledger ended up in the harbor office.")
con.commit()
with fakecall.patched(
           return_value=({"moves": []}, {"input_tokens": 1, "output_tokens": 1})):
    extraction.redistribute_facts(con, None, 1, ["Julia"], "m", False)
mv3 = next(p for p in authority.pending(con, 1)
           if p["action"] == "move" and p["target_id"] == stray3)
r = c.post("/world/1/proposals/%d" % mv3["id"],
           data={"action": "accept", "sendto_%d" % mv3["id"]: str(harbor)},
           follow_redirects=False)
assert r.status_code == 303
assert owner(stray3) == harbor, "the author's pick overrides the guess"
print("unplaced strays queued as guesses, redirectable, authorial flagged OK")

# --- a retired entity with NO successors still surfaces its strays ---
con.execute("INSERT INTO entities (world_id, type, name, status, summary, "
            "retired_after_chapter, created_at) VALUES (1, 'character', 'Solo', "
            "'active', 'Leaves in Ch 2.', ?, ?)", (chs[1], time.time()))
solo = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
tfact(solo, chs[3], "Solo reappeared even though he had left for good.")
con.commit()
own = extraction.redistribute_facts(con, None, 1, ["Solo"], "m", False)
assert own["unplaced"] == 1 and own["clusters"] == [], own
assert con.execute(
    "SELECT 1 FROM flags WHERE world_id=1 AND kind='continuity' AND entity_id=?",
    (solo,)).fetchone(), "no cluster, no LLM — straight to a flag"
print("clusterless retired entity flags its strays OK")

# --- the Audit tab gathers the fact-changery in one pane ---
page = c.get("/world/1/entity/%d" % julia).text
assert 'id="pane-audit"' in page and ">Audit<" in page
for marker in ('id="tool-integrity"', 'id="tool-refine"', 'id="tool-tracking"',
               "/audit", "/dedup", "/retire", "/status"):
    assert marker in page, marker
apane = page.split('id="pane-audit"')[1].split('id="pane-structure"')[0]
assert "/refine" in apane and "/dedup" in apane and "/retire" in apane
gpane = page.split('id="pane-generation"')[1].split('id="pane-audit"')[0]
assert "/dedup" not in gpane and "retire after" not in gpane, \
    "the fact tools left the Generation tab"
print("audit tab consolidation OK")

print("all retirement tests passed")
