"""Model Lab: what each model has done on this world, side by side.

The Lab decides nothing. It reads what is already recorded: the token ledger
(calls, re-asks, time), the rows each model made and what became of them, and
the hand corrections logged against them. No model is called and nothing is
written.

What it does NOT have yet is a reference answer key, so it cannot say what a
model MISSED. Every figure here is about what a model produced.
"""
from __future__ import annotations

import sqlite3

# The record kinds a model makes, and the table each lives in. Every one
# carries `model` and `status`; how it reaches a world differs.
_KINDS = (
    ("entities", "Entities",
     "SELECT status, COUNT(*) n, AVG(confidence) c FROM entities "
     "WHERE world_id=:w AND model=:m AND origin='ai' GROUP BY status"),
    ("facts", "Facts",
     "SELECT f.status, COUNT(*) n, AVG(f.confidence) c FROM facts f "
     "JOIN entities e ON e.id=f.entity_id "
     "WHERE e.world_id=:w AND f.model=:m AND f.origin='ai' GROUP BY f.status"),
    ("relationships", "Relationships",
     "SELECT r.status, COUNT(*) n, AVG(r.confidence) c FROM relationships r "
     "JOIN entities e ON e.id=r.entity_a "
     "WHERE e.world_id=:w AND r.model=:m AND r.origin='ai' GROUP BY r.status"),
)


def _has(con: sqlite3.Connection, table: str, *cols: str) -> bool:
    have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    return bool(have) and all(c in have for c in cols)


def _duration(seconds: float) -> str:
    seconds = int(seconds or 0)
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def models(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """One entry per model the ledger holds for this world, busiest first."""
    book = con.execute(
        "SELECT COUNT(*) n FROM chapters c JOIN works w ON w.id=c.work_id "
        "JOIN stories s ON s.id=w.story_id WHERE s.world_id=? "
        "AND c.role != 'excluded'", (world_id,)).fetchone()["n"]
    out = []
    for r in con.execute(
            "SELECT model, COUNT(*) calls, "
            "SUM(CASE WHEN attempt > 1 THEN 1 ELSE 0 END) reasks, "
            "SUM(input_tokens) tin, SUM(output_tokens) tout, "
            "SUM(COALESCE(seconds, 0)) secs, "
            "SUM(CASE WHEN seconds IS NOT NULL THEN output_tokens ELSE 0 END) "
            "timed_out, "
            "COUNT(DISTINCT CASE WHEN task='extract' THEN chapter_id END) chapters, "
            "SUM(CASE WHEN task='extract' THEN COALESCE(seconds, 0) ELSE 0 END) "
            "read_secs, COUNT(DISTINCT run_id) runs "
            "FROM token_log WHERE world_id=? GROUP BY model "
            "ORDER BY calls DESC", (world_id,)):
        m = dict(r)
        m["reask_pct"] = round(100 * m["reasks"] / m["calls"]) if m["calls"] else 0
        m["speed"] = round(m["timed_out"] / m["secs"], 1) if m["secs"] else None
        per = m["read_secs"] / m["chapters"] if m["chapters"] else None
        m["per_chapter"] = _duration(per) if per else ""
        m["whole_book"] = _duration(per * book) if per and book else ""
        m["time"] = _duration(m["secs"])
        m["book_chapters"] = book
        m["kinds"], made, kept, removed = [], 0, 0, 0
        for key, label, sql in _KINDS:
            if not _has(con, key, "model", "status", "origin"):
                continue
            by = {x["status"]: x for x in con.execute(
                sql, {"w": world_id, "m": m["model"]})}
            total = sum(x["n"] for x in by.values())
            if not total:
                continue
            scored = [(x["c"], x["n"]) for x in by.values() if x["c"] is not None]
            row = {"key": key, "label": label, "total": total,
                   "canon": by["canon"]["n"] if "canon" in by else 0,
                   "provisional": by["provisional"]["n"]
                   if "provisional" in by else 0,
                   "obsolete": sum(by[s]["n"] for s in ("obsolete", "flagged")
                                   if s in by),
                   "confidence": round(
                       sum(c * n for c, n in scored)
                       / sum(n for _, n in scored), 2) if scored else None}
            m["kinds"].append(row)
            made += total
            kept += row["canon"]
            removed += row["obsolete"]
        m["made"], m["kept"], m["removed"] = made, kept, removed
        # Hand corrections of this model's rows: a retype, rename or fact
        # edit of something it made. Logged by `instrument.correction`.
        m["corrected"] = 0
        if _has(con, "instrument_events", "kind", "target_kind", "target_id"):
            m["corrected"] = con.execute(
                "SELECT COUNT(*) n FROM instrument_events i WHERE i.kind="
                "'corrected' AND ((i.target_kind='fact' AND i.target_id IN "
                "(SELECT f.id FROM facts f JOIN entities e ON e.id=f.entity_id "
                " WHERE e.world_id=:w AND f.model=:m)) OR "
                "(i.target_kind='entity' AND i.target_id IN "
                "(SELECT id FROM entities WHERE world_id=:w AND model=:m)))",
                {"w": world_id, "m": m["model"]}).fetchone()["n"]
        out.append(m)
    return out
