"""Continuity checking: Python finds suspicious fact pairs, one cheap Haiku
call judges them, misdirection/retcon notes suppress the resulting flags.

Runs automatically at the end of every scan over the facts that scan created.
"""
import json
import re
import sqlite3

from . import budget, ai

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
    if not pairs:
        return {"pairs": 0, "flagged": 0, "suppressed": 0}
    listing = "\n".join(
        f"{i + 1}. [{p['entity']}] EARLIER: {p['old']} | NEW: {p['new']}"
        for i, p in enumerate(pairs))
    model = ai.utility_model(con)
    try:
        data, usage = ai.call_json(
            JUDGE_PROMPT.format(pairs=listing), model, timeout=300,
            run_id=run_id, task="continuity")
        budget.record(con, run_id, "continuity", model, world_id,
                      usage["input_tokens"], usage["output_tokens"], overridden)
    except ai.ClaudeError:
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
            detail = (f"{p['entity']}: \"{p['old']}\" vs \"{p['new']}\""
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
