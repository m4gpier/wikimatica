"""Spoiler-safe "as of chapter N" view state.

The cap is a chapter id stored in a per-world cookie (asof_<world_id>). When
set, wiki-facing routes filter what they show to what a reader knows at that
point in the world's reading order: facts, events, and thread plantings from
later chapters disappear; entities not yet introduced are hidden; resolved
threads past the cap show as still open.

Deliberate strictness: facts with no chapter stamp and relationships with no
first_seen_chapter are HIDDEN in as-of mode, because their spoiler status is
unknowable. Entity summaries and narrative status are also hidden (they are
written from the full corpus).
"""
import sqlite3

from . import mentions


def cookie_name(world_id: int) -> str:
    return f"asof_{world_id}"


def get(request, con: sqlite3.Connection, world_id: int) -> dict | None:
    """The active as-of state for this world, or None for the full view.

    Returns {chapter_id, position, allowed, order, label} where `allowed` is
    the set of chapter ids at or before the cap in reading order."""
    raw = request.cookies.get(cookie_name(world_id), "")
    if not raw.isdigit():
        return None
    cap_id = int(raw)
    order = mentions.reading_order(con, world_id)
    if cap_id not in order:
        return None
    i = order.index(cap_id)
    ch = con.execute(
        "SELECT c.ordinal, w.title FROM chapters c JOIN works w ON c.work_id=w.id "
        "WHERE c.id=?", (cap_id,)).fetchone()
    label = f"Ch {ch['ordinal']} · {ch['title'] or 'untitled'}" if ch else f"chapter {cap_id}"
    return {"chapter_id": cap_id, "position": i, "allowed": set(order[:i + 1]),
            "order": order[:i + 1], "label": label}


def visible_entities(con: sqlite3.Connection, world_id: int,
                     allowed: set[int]) -> set[int]:
    """Entity ids with at least one mention in an allowed chapter."""
    return {r["entity_id"] for r in con.execute(
        "SELECT DISTINCT m.entity_id, m.chapter_id FROM mentions m "
        "JOIN entities e ON m.entity_id=e.id WHERE e.world_id=?",
        (world_id,)).fetchall() if r["chapter_id"] in allowed}


def chapter_options(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """All chapters in reading order, for the as-of picker."""
    out = []
    for cid in mentions.reading_order(con, world_id):
        ch = con.execute(
            "SELECT c.ordinal, c.title, w.title AS work_title FROM chapters c "
            "JOIN works w ON c.work_id=w.id WHERE c.id=?", (cid,)).fetchone()
        out.append({"id": cid, "label": f"Ch {ch['ordinal']} · "
                    f"{ch['title'] or ch['work_title']}"})
    return out
