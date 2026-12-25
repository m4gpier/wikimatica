"""Scan a world into the REBUILT database.

    python scripts/scan_next.py --fake              # no model, no GPU time
    python scripts/scan_next.py --chapters 1-2      # real, against your backend

TWO MODES, and the fake one is not a toy.

  --fake   a mechanical stand-in for a model: it reads the numbered sentences
           and emits facts, events and threads from them, deliberately including
           the mess a real weak model produces - restatements, an unanchored
           claim, an inference, a duplicate thread, a fabricated citation. It
           costs nothing and it fills the review queue with realistic volume, so
           the queue can be judged before a minute of GPU time is spent.

  real     the actual pipeline. Provider configuration is read from the OLD
           database, because that is where the backends are already set up and
           reconfiguring them twice would be silly; everything it WRITES goes to
           `wikimatica-next.db`.

Nothing here touches the old record. It reads settings from it and writes
nowhere near it.
"""
import argparse
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import (anchors, call, db_next as dn, extract, instrument,  # noqa: E402
                        intake, matrix, nlp, oversight, profiles, scan)
from import_alice_next import DEMO, chapters  # noqa: E402


# --------------------------------------------------------------------------
# The fake model
# --------------------------------------------------------------------------
class FakeModel:
    """A stand-in that behaves the way a weak model behaves.

    It is deterministic (seeded) so a queue can be looked at, changed and looked
    at again without the ground moving. The faults are deliberate and in fixed
    proportions, so the confidence spread on screen resembles a real scan rather
    than a best case.
    """

    supports_schema = True

    def __init__(self, con, chapter_id, seed=7):
        self.con, self.chapter_id = con, chapter_id
        self.rng = random.Random(seed + chapter_id)
        self.sents = con.execute(
            "SELECT id, idx, start_char, end_char FROM sentences WHERE "
            "source_kind='chapter' AND source_id=? ORDER BY idx",
            (chapter_id,)).fetchall()
        self.text = anchors.source_text(con, "chapter", chapter_id)
        self.names = [r["name"] for r in con.execute(
            "SELECT name FROM entities")] or ["Alice"]

    def _text(self, s):
        return self.text[s["start_char"]:s["end_char"]]

    def complete(self, prompt, model, timeout=600, run_id=None,
                 schema=None, sample=None, think=None):
        # `sample` is decode settings for a retry. The stand-in has no
        # decoder, so it accepts and ignores them - the same contract
        # a backend that cannot express them keeps.
        kinds = [k for k in extract.KINDS if f"Report {k}:" in prompt]
        out = {}
        for k in kinds:
            out[k] = getattr(self, f"_{k}")()
        import json
        return {"text": json.dumps(out), "input_tokens": len(prompt) // 4,
                "output_tokens": 200, "estimated": True, "log_name": "fake"}

    # -- output kinds ------------------------------------------------------
    def _entities(self):
        found = []
        for s in self.sents:
            for m in re.finditer(r"\b([A-Z][a-z]{3,})\b", self._text(s)):
                w = m.group(1)
                if w not in self.names and w not in [e["name"] for e in found]:
                    found.append({"name": w, "type": "character",
                                  "sentence": s["idx"]})
        return found[:4]

    def _facts(self):
        out = []
        for s in self.sents:
            body = self._text(s)
            who = next((n for n in self.names
                        if re.search(rf"\b{re.escape(n)}\b", body)), None)
            if not who:
                continue
            claim = body.strip().rstrip(".") + "."
            out.append({"entity": who, "statement": claim,
                        "sentence": s["idx"], "stated": True})
            r = self.rng.random()
            if r < 0.18:            # a restatement, reworded
                out.append({"entity": who, "sentence": s["idx"], "stated": True,
                            "statement": claim.replace(" was ", " had been ")})
            elif r < 0.28:          # an inference it cannot point at
                out.append({"entity": who, "sentence": s["idx"], "stated": False,
                            "statement": f"{who} is a cautious sort of person."})
            elif r < 0.33:          # a fabricated citation
                out.append({"entity": who, "sentence": 9999, "stated": True,
                            "statement": f"{who} once ruled a distant province."})
        return out

    def _events(self):
        return [{"description": self._text(s).strip()[:90], "sentence": s["idx"]}
                for s in self.sents if self.rng.random() < 0.25]

    def _relationships(self):
        return []

    def _aliases(self):
        # The stand-in proposes none: an alias it invented would be refused by
        # the door anyway, which now checks the name appears in the chapter.
        return []

    def _threads(self):
        picks = [s for s in self.sents if "?" in self._text(s)][:2]
        out = [{"description": f"What is the answer to: {self._text(s).strip()[:70]}",
                "sentence": s["idx"]} for s in picks]
        if out:      # the monster-girls case: the same question, said again
            out.append({"description": out[0]["description"].replace(
                "What is the answer to", "What will resolve"),
                "sentence": out[0]["sentence"]})
        return out


def real_provider():
    """The backend the OLD database is already configured with."""
    from wikimatica import ai, db as olddb
    old = olddb.connect()
    try:
        pid = ai.active_provider_id(old)
        cfg = ai.provider_config(old, pid)
        model = ""
        try:
            model = (cfg.get("models") or [""])[0]
        except Exception:
            pass
        return ai.PROVIDERS[pid](cfg), pid, model
    finally:
        old.close()


def ensure_world(con):
    row = con.execute("SELECT id FROM worlds LIMIT 1").fetchone()
    if row:
        return row["id"]
    con.execute("INSERT INTO worlds (name, created_at) VALUES (?,?)",
                ("Wonderland (demo)", dn.now()))
    world = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
    con.execute("INSERT INTO stories (world_id, name) VALUES (?,?)",
                (world, "Alice's Adventures in Wonderland"))
    story = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
    con.execute("INSERT INTO works (story_id, title, source_path) "
                "VALUES (?,?,?)", (story, "Alice", str(DEMO)))
    work = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
    con.commit()
    for ordinal, (title, body) in enumerate(
            chapters(DEMO.read_text(encoding="utf-8")), start=1):
        con.execute("INSERT INTO chapters (work_id, ordinal, title, text, "
                    "content_hash) VALUES (?,?,?,?,?)",
                    (work, ordinal, title, body, nlp.sentence_hash(body)))
        cid = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
        con.commit()
        anchors.build(con, "chapter", cid)
    con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
                "VALUES (?,?,?,'canon','author')", (world, "Alice", "character"))
    con.commit()
    return world


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true",
                    help="mechanical stand-in; no model, no GPU time")
    ap.add_argument("--chapters", default="", help="e.g. 1-3 or 2")
    ap.add_argument("--tier", default="", choices=["", *matrix.TIERS])
    ap.add_argument("--model", default="")
    ap.add_argument("--oversight", default="",
                    choices=["", *oversight.LEVELS],
                    help="how much reaches you for a ruling")
    ap.add_argument("--gate", action="store_true",
                    help="stop after any chapter that leaves rows unruled")
    ap.add_argument("--profile", default="",
                    help="run as this profile instead of the world's own "
                         "(strict | medium | fast) — for comparing two "
                         "configurations without clicking between them")
    ap.add_argument("--db", default="",
                    help="scan into this database file instead of the real "
                         "one. Two configurations compared in one database "
                         "contaminate each other: the second run's intake sees "
                         "the first run's rows and merges into them.")
    args = ap.parse_args()

    # BEFORE init(), or it creates the real one and then points elsewhere.
    if args.db:
        dn.DB_PATH = Path(args.db).expanduser().resolve()
        print(f"  scanning into {dn.DB_PATH}")

    dn.init()
    con = dn.connect()
    matrix.seed_calls(con)
    world = ensure_world(con)
    story = con.execute("SELECT id FROM stories LIMIT 1").fetchone()["id"]

    ids = [r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c ORDER BY c.ordinal")]
    if args.chapters:
        lo, _, hi = args.chapters.partition("-")
        lo, hi = int(lo), int(hi or lo)
        ids = ids[lo - 1:hi]

    run = {"tier": args.tier} if args.tier else {}
    if args.oversight:
        run["oversight"] = args.oversight
    if args.gate:
        run["review_gate"] = "on"

    # THE PROFILE LAYER. Without this the matrix resolved every call with no
    # profile at all, so the picker in the UI changed nothing about a scan -
    # the one layer a scan most obviously ought to read. `--profile` overrides
    # it for comparing two configurations back to back.
    profile = args.profile or profiles.active(con, world)
    scopes = {"profile": profile}
    prof = profiles.get(profile)
    if args.fake:
        provider, pid, model = None, "fake", args.model or "fake-model"
    else:
        provider, pid, model = real_provider()
        model = args.model or model

    print()
    print(f"  {'FAKE' if args.fake else pid}  model {model or '(unset)'}  "
          f"chapters {len(ids)}")
    # Joined on its own line: an expression that runs over a line break inside
    # an f-string only compiles from Python 3.12, and the installer accepts
    # 3.11. Six tests import this file, so on 3.11 they could not start.
    dials = ", ".join(f"{k} {v}" for k, v in sorted(
        (prof["dials"] if prof else {}).items()))
    print(f"  profile {prof['name'] if prof else profile}  ({dials})")
    print(call.preflight(con, ["extract"], run=run, model=model))
    print()

    # THE LOOP LIVES IN `wikimatica.scan`, so the screen and the command run
    # the same scan rather than two that agree until one is edited.
    out = scan.run(con, world, ids, model=model,
                   provider=None if args.fake else provider,
                   provider_for=(lambda cid: FakeModel(con, cid))
                   if args.fake else None,
                   profile=profile, overrides=run,
                   # The command shows everything: a terminal has no tick,
                   # and the level is still stamped on every stored line.
                   progress=lambda m, lv="detail": print("  " + m))
    run_id, totals, swept = out["run_id"], out["totals"], out["sweep"]

    print()
    print("  TOTALS")
    for k in sorted(totals):
        print(f"    {k:<24} {totals[k]}")

    print()
    print(f"  OVERSIGHT  {swept['level']}")
    print(f"    promoted               {swept['promoted']} "
          f"({swept['protected']} protected)")
    print(f"    held, below the bar    {swept['held_low']}")
    print(f"    held, sampled audit    {swept['held_audit']}")

    waiting = con.execute(
        "SELECT COUNT(*) c FROM facts WHERE status='provisional'").fetchone()["c"]
    print(f"\n  {waiting} facts waiting in the review queue")
    card = instrument.scorecard(con, world, run_id=run_id)
    print()
    print(instrument.render(card))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
