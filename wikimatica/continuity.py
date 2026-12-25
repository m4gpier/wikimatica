"""Continuity checking: Python finds suspicious fact pairs, one cheap Haiku
call judges them, misdirection/retcon notes suppress the resulting flags.

Runs automatically at the end of every scan over the facts that scan created.
"""
import json
import re
import sqlite3

from . import budget, ai, call as call_mod, profiles

STOPWORDS = frozenset("""
the a an and but or of in on at by to from with into over under was were is are
be been had has have did does not this that these those his her its their he she
it they after before during when while chapter
""".split())

JUDGE_PROMPT = """You check story continuity for an author's private wiki.
For each numbered pair of facts about the same entity, judge whether they
genuinely CONTRADICT each other (both cannot be true in sequence; a later fact
superseding an earlier one via story events is NOT a contradiction).
Respond with ONLY a JSON array: [{{"pair": 1, "contradicts": true, "why": "<short>"}}, ...]
Include only pairs where contradicts is true.

{pairs}"""


def _keywords(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z']{4,}", text)} - STOPWORDS


# --------------------------------------------------------------------------
# PLAN 6.3: the S/P/O route in, and the one case that is NOT a contradiction
# --------------------------------------------------------------------------
_NUM = re.compile(r"\b(\d+(?:\.\d+)?)\b")
# Written words, because a manuscript writes "she was seventeen" far more often
# than "she was 17". Stopping at twenty covers ages, siblings and years of
# service, which is what this rule is actually for.
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
          "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
          "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
          "twenty": 20}


def quantity(text: str):
    """The one number this text states, or None.

    ONE number, deliberately. `he was 17 in 1420` states two and comparing
    either against another sentence's pair is guesswork — a pair the
    mechanics cannot read cleanly is a pair for the model, which is where it
    goes when this returns None.
    """
    found = [float(m) for m in _NUM.findall(text or "")]
    found += [float(v) for w, v in _WORDS.items()
              if re.search(rf"\b{w}\b", (text or "").lower())]
    return found[0] if len(found) == 1 else None


def _first_chapter(con: sqlite3.Connection, fact_id: int) -> float:
    """The earliest chapter this fact is cited from, as its place in the book.

    Reading order is what makes time passing legible: `created_at` says when
    the SCAN reached a claim, and a rescan, a second pass or a refine run all
    write in an order that has nothing to do with the story.
    """
    row = con.execute(
        "SELECT MIN(ch.ordinal) o FROM citations c "
        "JOIN sentences s ON s.id=c.sentence_id "
        "JOIN chapters ch ON ch.id=s.source_id "
        "WHERE c.target_kind='fact' AND c.target_id=? "
        "AND s.source_kind='chapter'", (fact_id,)).fetchone()
    return float(row["o"]) if row and row["o"] is not None else 1e9


def time_passing(con: sqlite3.Connection, older: sqlite3.Row,
                 newer: sqlite3.Row) -> bool:
    """Is this pair a number GROWING over the course of the book?

    HIS PLAN'S RULE, 6.3: *an age that rises with chapter order is not a
    contradiction, it is time passing.* "Utarou is 24" in chapter 3 and
    "Utarou is 25" in chapter 40 is the story working, and flagging it teaches
    a writer to ignore the flags — which costs more than the flag was worth.
    Both must state exactly one number and share a predicate, or this says no
    and the pair goes to the model like any other.

    It does NOT decide the reverse case. A number that FALLS is left to the
    judge rather than declared a contradiction here: a wound healing, a debt
    being paid and a count of survivors all fall honestly.
    """
    a, b = quantity(older["statement"]), quantity(newer["statement"])
    if a is None or b is None or b <= a:
        return False
    return _first_chapter(con, newer["id"]) > _first_chapter(con, older["id"])


def structural_pairs(con: sqlite3.Connection, world_id: int,
                     since: float, cap: int = 50) -> list[dict]:
    """Pairs found through S/P/O rather than through shared vocabulary.

    THE KEYWORD ROUTE MISSES THE CLEANEST CONTRADICTION THERE IS. "Henrek is a
    knight" and "Henrek is a peasant" share `henrek` and nothing else, so at
    `min_overlap=2` they never meet — while the structure the record already
    derived says plainly that they are the same subject and the same
    predicate with different objects. The pair is nominated here and RULED by
    the same judge; a differing object is a question, not a verdict, because
    "Hope has long white hair" and "Hope has pale yellow eyes" are that shape
    too and are both true.
    """
    from . import intake
    rows = con.execute(
        "SELECT f.id, f.entity_id, f.pred, f.obj, f.statement, e.name "
        "FROM facts f JOIN entities e ON f.entity_id=e.id "
        "WHERE e.world_id=? AND f.status='canon' AND f.created_at >= ? "
        "AND f.pred IS NOT NULL AND TRIM(f.pred) != ''",
        (world_id, since)).fetchall()
    pairs, seen = [], set()
    for nf in rows:
        olds = con.execute(
            "SELECT id, statement, obj FROM facts WHERE entity_id=? AND "
            "pred=? AND status='canon' AND id != ? AND "
            "(created_at IS NULL OR created_at < ?)",
            (nf["entity_id"], nf["pred"], nf["id"], since)).fetchall()
        for of in olds:
            if intake._obj_match(of["obj"] or "", nf["obj"] or ""):
                continue                      # the same claim, not a clash
            if time_passing(con, of, nf):
                continue                      # the story, not a mistake
            key = tuple(sorted((of["id"], nf["id"])))
            if key in seen:
                continue
            seen.add(key)
            pairs.append({"entity_id": nf["entity_id"], "entity": nf["name"],
                          "new_id": nf["id"], "new": nf["statement"],
                          "old_id": of["id"], "old": of["statement"]})
            if len(pairs) >= cap:
                return pairs
    return pairs


def candidate_pairs(con: sqlite3.Connection, world_id: int, since: float,
                    min_overlap: int = 2, cap: int = 50) -> list[dict]:
    """New facts vs older canon facts of the same entity, keyword-overlapped.
    Pure Python; only survivors go to the judge."""
    new_facts = con.execute(
        "SELECT f.id, f.entity_id, f.statement, e.name FROM facts f "
        "JOIN entities e ON f.entity_id=e.id "
        "WHERE e.world_id=? AND f.status='canon' AND f.created_at >= ?",
        (world_id, since)).fetchall()
    pairs = []
    for nf in new_facts:
        nk = _keywords(nf["statement"])
        if not nk:
            continue
        olds = con.execute(
            "SELECT id, statement FROM facts WHERE entity_id=? AND status='canon' "
            "AND id != ? AND (created_at IS NULL OR created_at < ?)",
            (nf["entity_id"], nf["id"], since)).fetchall()
        for of in olds:
            overlap = nk & _keywords(of["statement"])
            if len(overlap) >= min_overlap:
                pairs.append({"entity_id": nf["entity_id"], "entity": nf["name"],
                              "new_id": nf["id"], "new": nf["statement"],
                              "old_id": of["id"], "old": of["statement"]})
                if len(pairs) >= cap:
                    return pairs
    return pairs


def _suppressed(con: sqlite3.Connection, entity_id: int) -> bool:
    """A misdirection or retcon note on the entity covers its contradictions."""
    return con.execute(
        "SELECT 1 FROM notes WHERE target_kind='entity' AND target_id=? "
        "AND type IN ('misdirection','retcon') LIMIT 1", (entity_id,)).fetchone() is not None


def check_run(con: sqlite3.Connection, run_id: int | None, world_id: int,
              since: float, overridden: bool = False) -> dict:
    """Judge candidate pairs with one Haiku call; write flags. Returns stats."""
    pairs = candidate_pairs(con, world_id, since)
    # THE SECOND ROUTE IN (plan 6.3). Shared vocabulary finds a rewording;
    # shared structure finds a clash that shares no vocabulary at all, which
    # is the commoner and worse kind. Both land in one list and one call.
    known = {tuple(sorted((p["old_id"], p["new_id"]))) for p in pairs}
    for p in structural_pairs(con, world_id, since):
        if tuple(sorted((p["old_id"], p["new_id"]))) not in known:
            pairs.append(p)
    if not pairs:
        return {"pairs": 0, "flagged": 0, "suppressed": 0}
    listing = "\n".join(
        f"{i + 1}. [{p['entity']}] EARLIER: {p['old']} | NEW: {p['new']}"
        for i, p in enumerate(pairs))
    model = ai.utility_model(con)
    try:
        data, _res, _usage = call_mod.ask(
            con, "continuity", JUDGE_PROMPT.format(pairs=listing),
            timeout=300, model=model, run_id=run_id,
            profile=profiles.active(con, world_id))
    except (ai.ClaudeError, call_mod.CallRefused):
        return {"pairs": len(pairs), "flagged": 0, "suppressed": 0, "error": True}

    flagged = suppressed = 0
    if isinstance(data, list):
        for v in data:
            try:
                p = pairs[int(v.get("pair", 0)) - 1]
            except (ValueError, IndexError, TypeError):
                continue
            if not v.get("contradicts"):
                continue
            status = "suppressed_by_note" if _suppressed(con, p["entity_id"]) else "open"
            # THE FLAG NAMES BOTH ROWS, and until now it named neither.
            # `confidence.signals` scores `uncontradicted` by looking for
            # `fact:<id>` in a flag's detail — so a contradiction this pass
            # found could never reach the score of either fact it was about,
            # and every flagged row went on scoring 1.0 for "does not fight
            # anything". The pass ran, wrote its flags, and the number that
            # exists to read them read nothing.
            detail = (f"[fact:{p['old_id']} fact:{p['new_id']}] "
                      f"{p['entity']}: \"{p['old']}\" vs \"{p['new']}\""
                      + (f" — {v.get('why', '')}" if v.get("why") else ""))
            dup = con.execute(
                "SELECT 1 FROM flags WHERE kind='continuity' AND world_id=? AND detail=?",
                (world_id, detail)).fetchone()
            if dup:
                continue
            con.execute(
                "INSERT INTO flags (kind, detail, entity_id, status, world_id) "
                "VALUES ('continuity', ?, ?, ?, ?)",
                (detail, p["entity_id"], status, world_id))
            if status == "open":
                flagged += 1
            else:
                suppressed += 1
    con.commit()
    return {"pairs": len(pairs), "flagged": flagged, "suppressed": suppressed}
