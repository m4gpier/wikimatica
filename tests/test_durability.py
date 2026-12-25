"""The durability check (2026-09-04, his ruling): a fact that reads like a
moment is nominated mechanically, ruled by the model, and a `momentary`
verdict is held for his eye or refiled as the event it is - never lost.

Pins, in order: the two dials have all four halves; the cues nominate the
rows his field test found and leave lasting truths alone; the door holds,
refiles, and accumulates onto an echoed event; an absent verdict changes
nothing; `judge_durability` keeps only answers about claims it asked; the
author refile moves the citations, remembers the rejection and undoes
cleanly; the model refile is reversible by construction; an accepted
proposal lands in the one implementation; and the queue verb is declared
for facts alone.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db

tmp = Path(tempfile.mkdtemp())
db.DB_PATH = tmp / "t.db"
db.BACKUP_DIR = tmp / "backups"
db.init()

import wikimatica.db_next as db_next

db_next.init()

from wikimatica import (authority, call as call_mod, extract, intake, matrix,
                        nlp, profiles, review, secondlook)

profiles.USER_DIR = Path(tempfile.mkdtemp())

# ----------------------------------------------- the dials have four halves
for name in ("fact_durability", "durability_batch"):
    assert name in profiles.SETTABLE, f"{name} is not profile-settable"
    assert name in matrix.DIRECT, f"{name} is not a DIRECT dial"
    assert name in matrix.DEFAULTS, f"{name} has no shipped default"
for p in profiles.all_profiles():
    stated = profiles.dials_of(p["key"])
    for name in ("fact_durability", "durability_batch"):
        assert name in stated, f"{p['key']} says nothing about {name}"
# RETIRED FROM EVERY PROFILE, 2026-12-19: all facts are historical, so no
# shipped profile spends a call ruling lasting from momentary. The check
# itself stays, reachable by setting the dial.
for p in profiles.all_profiles():
    assert profiles.dials_of(p["key"])["fact_durability"] == "off", p["key"]
assert profiles.dials_of("minimal")["durability_batch"] == 0
assert matrix._coerce("durability_batch", "all") == 0
con = db.connect()
matrix.seed_calls(con)
r = matrix.resolve(con, "durability-check", profile="max")
assert r["fact_durability"] == "off", r["fact_durability"]
assert r.won["fact_durability"] == "profile_file", r.won["fact_durability"]
r = matrix.resolve(con, "extract", profile="medium",
                   run={"fact_durability": "hold"})
assert r["fact_durability"] == "hold" and r.won["fact_durability"] == \
    "run", "prove a dial by .won, never its value alone"
print("fact_durability and durability_batch: declared, defaulted, settable, "
      "stated by all nine profiles OK")

# ------------------------------------------------- the cues, on his own rows
moments = {
    "Utarou is naked": "names a passing state",
    "Barney Junior is holding an apple slice in his mouth":
        "written as something happening",
    "Henrek knocked Joelson out cold with a chair.":
        "told in the past tense, like an action",
    "May is currently stirring a large pot of monster meat soup.":
        "pinned to the story's now",
}
for st, expect in moments.items():
    cues = nlp.durability_cues(st)
    assert any(expect in c for c in cues), f"{st!r} -> {cues}"
for st in ("Utarou has perfect immortality",
           "The Church forbids its priests from carrying steel.",
           "Hope has cat-like eyes with yellow irises and slitted pupils.",
           "Utarou was born in the Mountain Keep."):
    assert nlp.durability_cues(st) == [], \
        f"a lasting truth must not nominate: {st!r} -> " \
        f"{nlp.durability_cues(st)}"
print("cues nominate the field-test rows and leave lasting truths alone OK")

# ------------------------------------------------------------- a tiny world
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',0)")
TEXT = ("Utarou stood in the bath, naked as the day he was born. "
        "Henrek knocked Joelson out cold with a chair. "
        "Utarou has held perfect immortality since his tenth year.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (1,1,1,'C1',?, 'h1')", (TEXT,))
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1,1,'Utarou','character','canon')")
con.commit()
from wikimatica import anchors

anchors.build(con, "chapter", 1)
SIDS = [r["id"] for r in con.execute(
    "SELECT id FROM sentences WHERE source_kind='chapter' AND source_id=1 "
    "AND idx > 0 ORDER BY idx")]


class Res(dict):
    tier = "strict"

    def get(self, k, d=None):
        return dict.get(self, k, d)


# ---------------------------------------------- the door: hold, and no-verdict
res = Res(fact_durability="hold", weak_facts="refuse", quote_gate="hold",
          confidence_regime="python")
out = intake.take_facts(con, [{
    "entity_id": 1, "statement": "Utarou is naked",
    "sentence_id": SIDS[0], "durability": "momentary",
    "durability_why": "names a passing state", "chapter_id": 1,
}], res=res)
assert len(out.created) == 1 and not out.refiled
held = con.execute("SELECT waived FROM facts WHERE id=?",
                   (out.created[0],)).fetchone()
assert "moment" in held["waived"], held["waived"]
# No verdict = the door acts as it always did: a cue is never a verdict.
out = intake.take_facts(con, [{
    "entity_id": 1, "statement": "Utarou wears a red scarf at all times",
    "sentence_id": SIDS[0], "chapter_id": 1,
}], res=res)
assert len(out.created) == 1
assert con.execute("SELECT waived FROM facts WHERE id=?",
                   (out.created[0],)).fetchone()["waived"] == ""
print("the door holds a momentary claim with its reason, and an absent "
      "verdict changes nothing OK")

# ------------------------------------------- the door: refile, echo and fresh
con.execute("INSERT INTO events (id, story_id, chapter_id, description, "
            "status, origin, created_at) VALUES "
            "(50,1,1,'Henrek knocked Joelson out cold with a chair.',"
            "'provisional','ai','now')")
con.commit()
res = Res(fact_durability="refile", weak_facts="refuse", quote_gate="hold",
          confidence_regime="python")
out = intake.take_facts(con, [
    # Echoes event 50: the event gains the citation, no twin is minted.
    {"entity_id": 1,
     "statement": "Henrek knocked Joelson unconscious with a chair",
     "sentence_id": SIDS[1], "durability": "momentary",
     "durability_why": "told in the past tense", "echo_event_id": 50,
     "chapter_id": 1},
    # No echo: a fresh event carries the claim and its citation.
    {"entity_id": 1, "statement": "Utarou is naked in the bath",
     "sentence_id": SIDS[0], "durability": "momentary",
     "durability_why": "names a passing state", "chapter_id": 1},
], res=res)
assert not out.created and len(out.refiled) == 2, out.counts()
assert 50 in out.refiled, "the echoed event accumulates rather than twins"
n_events = con.execute("SELECT COUNT(*) n FROM events").fetchone()["n"]
assert n_events == 2, f"{n_events} events - the echo must not mint a twin"
fresh = [e for e in out.refiled if e != 50][0]
row = con.execute("SELECT * FROM events WHERE id=?", (fresh,)).fetchone()
assert row["status"] == "provisional" and row["chapter_id"] == 1
assert con.execute("SELECT 1 FROM citations WHERE target_kind='event' AND "
                   "target_id=? AND sentence_id=?",
                   (fresh, SIDS[0])).fetchone(), "the citation travelled"
assert "refiled" in out.counts() and out.counts()["refiled"] == 2
print("the door refiles a moment as an event, and an echo accumulates OK")

# --------------------------------- judge_durability keeps only what it asked
asked = []


def fake_ask(con2, task, prompt, **kw):
    asked.append(prompt)
    return ({"answers": [
        {"claim": 1, "verdict": "momentary", "sure": 0.9},
        {"claim": 2, "verdict": "lasting"},
        {"claim": 9, "verdict": "momentary"},      # never asked - dropped
    ]}, None, None)


call_mod.ask, real_ask = fake_ask, call_mod.ask
verdicts = extract.judge_durability(
    con, [{"claim": "Utarou is naked", "sentence_id": SIDS[0]},
          {"claim": "Utarou has perfect immortality", "sentence_id": SIDS[2]}],
    model="m", provider=None, res=Res(durability_batch=0), run_id=None)
call_mod.ask = real_ask
assert verdicts == ["momentary", "lasting"], verdicts
assert len(asked) == 1, "batch 0 is one call for everything"
assert "drawn from" in asked[0], "the claim is shown with its sentence"
sr = con.execute("SELECT COUNT(*) n FROM instrument_events WHERE "
                 "kind='self_report'").fetchone()["n"]
assert sr == 1, "sure is recorded (never scored) where the model offered it"
print("judge_durability: batched, checked against what was asked, "
      "sure recorded OK")

# ------------------------------------- the author refile, and its undo
fid = con.execute(
    "INSERT INTO facts (entity_id, statement, status, origin, created_at) "
    "VALUES (1,'Adam is sitting on the ground','provisional','ai','now')"
    ).lastrowid
anchors.cite(con, "fact", fid, SIDS[0], primary=True)
con.commit()
got = review.refile_fact(con, fid, world_id=1, by="author")
assert got.get("refiled") == 1, got
ev = con.execute("SELECT * FROM events WHERE id=?",
                 (got["event_id"],)).fetchone()
assert ev["status"] == "canon" and ev["protection"] == "no-destroy", \
    "his ruling carries an approval's force"
assert con.execute("SELECT 1 FROM facts WHERE id=?", (fid,)).fetchone() \
    is None, "the fact goes; its content lives on as the event"
assert con.execute("SELECT 1 FROM citations WHERE target_kind='event' AND "
                   "target_id=?", (got["event_id"],)).fetchone(), \
    "the citations moved with it"
assert con.execute("SELECT 1 FROM rejections WHERE target_kind='fact'"
                   ).fetchone(), "the claim is remembered, so it cannot " \
    "walk back in as a fact"
undone = review.undo(con, 1)
assert undone["undone"] == "refile", undone
assert con.execute("SELECT 1 FROM facts WHERE id=?", (fid,)).fetchone(), \
    "undo restores the fact"
assert con.execute("SELECT 1 FROM events WHERE id=?",
                   (got["event_id"],)).fetchone() is None, \
    "undo removes the event the ruling created"
assert con.execute("SELECT 1 FROM citations WHERE target_kind='fact' AND "
                   "target_id=?", (fid,)).fetchone(), \
    "undo restores the citation to the fact"
assert con.execute("SELECT 1 FROM rejections WHERE target_kind='fact'"
                   ).fetchone() is None, "undo unwrites the memory"
print("the author refile: canon event, moved citations, remembered, and "
      "undone cleanly OK")

# ------------------------------------- the model refile is reversible
got = review.refile_fact(con, fid, world_id=1, by="model")
assert got.get("refiled") == 1, got
frow = con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()
assert frow["status"] == "obsolete", "the machine path keeps the row"
ev = con.execute("SELECT status, protection FROM events WHERE id=?",
                 (got["event_id"],)).fetchone()
assert ev["status"] == "provisional" and ev["protection"] == "open", \
    "a model's judgement enters provisional, like any other"
assert con.execute("SELECT COUNT(*) n FROM citations WHERE "
                   "target_kind='fact' AND target_id=?",
                   (fid,)).fetchone()["n"] == 1, \
    "the fact keeps its own citations - copies moved, originals stayed"
assert con.execute(
    "SELECT COUNT(*) n FROM rejections WHERE target_kind='fact'"
    ).fetchone()["n"] == 0, "a model must not ban a claim from the record"
con.execute("UPDATE facts SET status='provisional' WHERE id=?", (fid,))
con.execute("DELETE FROM events WHERE id=?", (got["event_id"],))
con.execute("DELETE FROM citations WHERE target_kind='event' AND "
            "target_id=?", (got["event_id"],))
con.commit()
print("the model refile: fact obsoleted with citations kept, event "
      "provisional, no memory written OK")

# ------------------------------- an accepted proposal lands in the same place
secondlook._propose(con, 1, "fact", fid, "refile", "",
                    "a moment, not a lasting truth: test", None)
con.commit()
pid = con.execute("SELECT id FROM proposals WHERE action='refile'"
                  ).fetchone()["id"]
msg = authority.resolve(con, pid, "accept")
assert msg == "Proposal accepted.", msg
assert con.execute("SELECT 1 FROM facts WHERE id=?", (fid,)).fetchone() \
    is None, "accepting the proposal IS the refile"
assert con.execute("SELECT status FROM proposals WHERE id=?",
                   (pid,)).fetchone()["status"] == "accepted"
print("an accepted refile proposal goes through the one implementation OK")

# ------------------------------------------------- retired from the queue UI
for kind in ("fact", "event", "thread", "entity", "alias", "relationship", "cast"):
    assert "refile" not in [v["key"] for v in review.verbs_for(kind)], \
        f"refile should be retired from the queue UI ({kind})"
assert "refile" in review.ACTION_LABEL
assert "durability" in secondlook.JOBS
assert "durability" in secondlook.PRESETS
assert secondlook.may("reversible", "refile"), \
    "a machine refile keeps everything and can be put back"
assert not secondlook.may("queue", "refile")
print("Refile is retired from the queue UI, and the second look still knows the job OK")

con.close()
print("ALL DURABILITY PINS HOLD")
