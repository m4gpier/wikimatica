"""Mention indexing and staleness. Pure Python; free to re-run any time.

Claude judges identity (alias lists); this module counts occurrences of those
aliases across the corpus and computes chapter-distance staleness.
"""
import re
import sqlite3


def _alias_pattern(aliases: list[str]) -> re.Pattern | None:
    """Single-word aliases match case-sensitively ('Hope' must not match 'hope').
    Multi-word aliases match case-insensitively via an inline (?i:) group, so
    'The Church' also catches 'the Church' and 'the church'."""
    singles = [re.escape(a) for a in aliases if len(a) >= 2 and " " not in a.strip()]
    multis = [re.escape(a) for a in aliases if len(a) >= 2 and " " in a.strip()]
    parts = sorted(singles, key=len, reverse=True)
    if multis:
        parts.append("(?i:" + "|".join(sorted(multis, key=len, reverse=True)) + ")")
    if not parts:
        return None
    return re.compile(r"\b(?:" + "|".join(parts) + r")\b")


def reindex_world(con: sqlite3.Connection, world_id: int) -> None:
    """Rebuild the mention index for a world from scratch. Milliseconds, not tokens.
    Situational aliases ("Dad", "the misses") are excluded: they only apply
    sometimes, so counting every raw hit would credit the entity with scenes
    it isn't in — they steer extraction instead."""
    alias_map: dict[int, set[str]] = {}
    for r in con.execute(
        "SELECT a.entity_id, a.alias FROM aliases a JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=? AND a.scope != 'situational'", (world_id,)).fetchall():
        alias_map.setdefault(r["entity_id"], set()).add(r["alias"])
    patterns: dict[int, re.Pattern] = {}
    for e in con.execute(
        "SELECT id, name FROM entities WHERE world_id=? AND status != 'pending_approval'",
        (world_id,),
    ).fetchall():
        pat = _alias_pattern(list({e["name"], *alias_map.get(e["id"], set())}))
        if pat:
            patterns[e["id"]] = pat

    chapters = con.execute(
        "SELECT c.id, c.text FROM chapters c "
        "JOIN works w ON c.work_id = w.id JOIN stories s ON w.story_id = s.id "
        "WHERE s.world_id=?",
        (world_id,),
    ).fetchall()

    con.execute(
        "DELETE FROM mentions WHERE entity_id IN "
        "(SELECT id FROM entities WHERE world_id=?)",
        (world_id,),
    )
    # Active-life windows: a name hit outside an entity's window belongs to
    # someone else — its successors after retirement (Julia after the split),
    # or whoever held the name before it debuted. Counting those would let one
    # entity hoard the whole name's mentions.
    windows = {r["id"]: r for r in con.execute(
        "SELECT id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE world_id=? AND (retired_after_chapter IS NOT NULL "
        "OR debut_chapter IS NOT NULL)", (world_id,)).fetchall()}
    pos = ({cid: i for i, cid in enumerate(reading_order(con, world_id))}
           if windows else {})

    def counts_here(eid: int, chapter_id: int) -> bool:
        row = windows.get(eid)
        if row is None:
            return True
        from . import extraction
        return not extraction.outside_window(pos, row, chapter_id)

    rows = []
    for ch in chapters:
        text = ch["text"]
        for eid, pat in patterns.items():
            if not counts_here(eid, ch["id"]):
                continue
            n = len(pat.findall(text))
            if n:
                rows.append((eid, ch["id"], n))
    con.executemany("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, ?, ?)", rows)
    con.commit()


# The Health page's default staleness filter, in one place: the page's own
# controls start here, and the dashboard's "stale" tally counts exactly the
# rows that page shows, so the two can never disagree about what needs work.
ONE_OFF_PCT = 10        # hide entities under this share of the peak count
GRACE_CHAPTERS = 10     # ...unless they debuted this recently


def shown_by_default(row: dict, peak: int, n_chapters: int,
                     pct: int = ONE_OFF_PCT, grace: int = GRACE_CHAPTERS) -> bool:
    """Would the Health page's one-off filter keep this staleness row? Thin
    entities are hidden, except cast introduced inside the grace window — it
    hasn't had time to earn mentions yet."""
    first = row.get("first_pos")
    if first is not None and n_chapters - first <= grace:
        return True
    return row["total_mentions"] >= peak * pct / 100


def reading_order(con: sqlite3.Connection, world_id: int) -> list[int]:
    """Chapter ids in world timeline order: mainline story N, then its side
    stories (NA, NB...), then N+1. Supplemental stories have no timeline
    position and are excluded; their mentions never reset staleness."""
    return [r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c "
        "JOIN works w ON c.work_id = w.id JOIN stories s ON w.story_id = s.id "
        "WHERE s.world_id=? AND s.timeline != 'supplemental' "
        "ORDER BY s.ord, s.sub, w.ord, c.ordinal",
        (world_id,),
    ).fetchall()]


def staleness(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Entities sorted most-forgotten first. Distance is chapters from the end
    of the world's reading order; None means never mentioned."""
    order = reading_order(con, world_id)
    pos = {cid: i for i, cid in enumerate(order)}
    total = len(order)
    out = []
    for e in con.execute(
        "SELECT id, name, type, status FROM entities "
        "WHERE world_id=? AND status='active'", (world_id,)).fetchall():
        last = first = None
        count = 0
        for m in con.execute(
            "SELECT chapter_id, count FROM mentions WHERE entity_id=?", (e["id"],)).fetchall():
            count += m["count"]
            p = pos.get(m["chapter_id"])
            if p is None:
                continue
            if last is None or p > last:
                last = p
            if first is None or p < first:
                first = p
        chapter_meta = None
        if last is not None:
            chapter_meta = con.execute(
                "SELECT c.title, c.ordinal, w.title AS work_title FROM chapters c "
                "JOIN works w ON c.work_id=w.id WHERE c.id=?",
                (order[last],),
            ).fetchone()
        out.append({
            "entity_id": e["id"], "name": e["name"], "type": e["type"],
            "total_mentions": count,
            "chapters_ago": (total - 1 - last) if last is not None else None,
            # Reading-order index of the DEBUT: lets a view give recently
            # introduced cast a grace period before judging them.
            "first_pos": first,
            "last_chapter": dict(chapter_meta) if chapter_meta else None,
        })
    out.sort(key=lambda r: (r["chapters_ago"] is None, r["chapters_ago"] or 0), reverse=True)
    return out


def sparkline(con: sqlite3.Connection, entity_id: int, world_id: int) -> list[int]:
    """Mention count per chapter across the world's reading order."""
    order = reading_order(con, world_id)
    counts = {m["chapter_id"]: m["count"] for m in con.execute(
        "SELECT chapter_id, count FROM mentions WHERE entity_id=?", (entity_id,)).fetchall()}
    return [counts.get(cid, 0) for cid in order]


def chapters_with_entity(con: sqlite3.Connection, entity_id: int) -> list[int]:
    return [r["chapter_id"] for r in con.execute(
        "SELECT chapter_id FROM mentions WHERE entity_id=? ORDER BY chapter_id",
        (entity_id,)).fetchall()]


def merge_entities(con: sqlite3.Connection, world_id: int,
                   source_id: int, target_id: int,
                   as_misspelling: bool = False) -> None:
    """Fold source into target: source's name and aliases become target aliases;
    facts, relationships, notes, and flags move over; source disappears.
    The mention index is rebuilt so target picks up source's appearances.
    as_misspelling marks the absorbed name as a spelling error: it still
    matches mentions but shows red as a manuscript-fix reminder."""
    if source_id == target_id:
        return
    # Both entities must live in this world; a cross-world merge is always a
    # mistake (a stale form, a forged id) and would entangle two libraries.
    rows = con.execute("SELECT id, world_id FROM entities WHERE id IN (?, ?)",
                       (source_id, target_id)).fetchall()
    if len(rows) != 2 or any(r["world_id"] != world_id for r in rows):
        return
    src = con.execute("SELECT name FROM entities WHERE id=?", (source_id,)).fetchone()
    if not src:
        return
    tgt_name = con.execute("SELECT name FROM entities WHERE id=?",
                           (target_id,)).fetchone()["name"].strip().lower()
    # Never a self-alias on the survivor; case duplicates die on the index.
    if src["name"].strip().lower() != tgt_name:
        con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias, approved, misspelling) "
                    "VALUES (?, ?, 1, ?)", (target_id, src["name"], int(as_misspelling)))
    for a in con.execute("SELECT alias FROM aliases WHERE entity_id=?", (source_id,)).fetchall():
        if a["alias"].strip().lower() == tgt_name:
            continue
        con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias, approved) VALUES (?, ?, 1)",
                    (target_id, a["alias"]))
    con.execute("DELETE FROM aliases WHERE entity_id=?", (source_id,))
    con.execute("UPDATE facts SET entity_id=? WHERE entity_id=?", (target_id, source_id))
    # Relationships keep the (min, max) normalization, remap direction, and
    # drop self-links/dupes.
    rels = con.execute("SELECT * FROM relationships WHERE entity_a=? OR entity_b=?",
                       (source_id, source_id)).fetchall()
    con.execute("DELETE FROM relationships WHERE entity_a=? OR entity_b=?",
                (source_id, source_id))
    for r in rels:
        a = target_id if r["entity_a"] == source_id else r["entity_a"]
        b = target_id if r["entity_b"] == source_id else r["entity_b"]
        if a == b:
            continue
        directed = r["directed_from"]
        if directed == source_id:
            directed = target_id
        if directed not in (a, b):
            directed = None
        con.execute(
            "INSERT OR IGNORE INTO relationships (entity_a, entity_b, type, note, "
            "directed_from, first_seen_chapter) VALUES (?, ?, ?, ?, ?, ?)",
            (min(a, b), max(a, b), r["type"], r["note"], directed,
             r["first_seen_chapter"]))
    con.execute("UPDATE notes SET target_id=? WHERE target_kind='entity' AND target_id=?",
                (target_id, source_id))
    con.execute("UPDATE flags SET entity_id=? WHERE entity_id=?", (target_id, source_id))
    # Group membership moves to the target (dupes collapse via the PK).
    for g in con.execute("SELECT group_id FROM group_members WHERE entity_id=?",
                         (source_id,)).fetchall():
        con.execute("INSERT OR IGNORE INTO group_members (group_id, entity_id) VALUES (?, ?)",
                    (g["group_id"], target_id))
    con.execute("DELETE FROM group_members WHERE entity_id=?", (source_id,))
    # Spin-off bookkeeping: proposals sourced from the merged entity retarget;
    # a proposal FOR the merged entity dies with it.
    con.execute("UPDATE spinoff_proposals SET source_entity_id=? WHERE source_entity_id=?",
                (target_id, source_id))
    con.execute("DELETE FROM spinoff_proposals WHERE entity_id=?", (source_id,))
    # Duplicate hints pointing at the merged entity now point at its new home.
    con.execute("UPDATE entities SET dup_hint_entity_id=? WHERE dup_hint_entity_id=?",
                (target_id, source_id))
    con.execute("DELETE FROM mentions WHERE entity_id=?", (source_id,))
    con.execute("DELETE FROM pages WHERE entity_id=?", (source_id,))
    con.execute("DELETE FROM scene_digests WHERE entity_id=?", (source_id,))
    con.execute("DELETE FROM fact_digests WHERE entity_id=?", (source_id,))
    con.execute("DELETE FROM entities WHERE id=?", (source_id,))
    con.commit()
    reindex_world(con, world_id)


def lifeline_data(con: sqlite3.Connection, world_id: int,
                  entity_ids=None, min_mentions: int = 0,
                  allowed: set[int] | None = None) -> dict:
    """Barcode-chart data for cast lifelines: per-entity mention counts keyed
    by reading-order position, plus axis ticks and hover labels. Rows sort by
    first appearance, busiest first on ties. `entity_ids` limits the cast
    (e.g. a group's members); `allowed` truncates to an as-of chapter set."""
    order = reading_order(con, world_id)
    if allowed is not None:
        order = [cid for cid in order if cid in allowed]
    pos = {cid: i for i, cid in enumerate(order)}
    n = len(order)
    chmeta = {r["id"]: dict(r) for r in con.execute(
        "SELECT c.id, c.ordinal, c.title FROM chapters c "
        "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=?", (world_id,)).fetchall()}
    counts: dict[int, dict[int, int]] = {}
    for m in con.execute(
        "SELECT m.entity_id, m.chapter_id, m.count FROM mentions m "
        "JOIN entities e ON m.entity_id=e.id "
        "WHERE e.world_id=? AND e.status='active'", (world_id,)).fetchall():
        p = pos.get(m["chapter_id"])
        if p is not None:
            counts.setdefault(m["entity_id"], {})[p] = m["count"]
    wanted = set(entity_ids) if entity_ids is not None else None
    rows, gmax = [], 1
    for e in con.execute(
        "SELECT id, name, type FROM entities WHERE world_id=? AND status='active'",
        (world_id,)).fetchall():
        if wanted is not None and e["id"] not in wanted:
            continue
        by_pos = counts.get(e["id"], {})
        total = sum(by_pos.values())
        if not by_pos or total < min_mentions:
            continue
        gmax = max(gmax, max(by_pos.values()))
        rows.append({"id": e["id"], "name": e["name"], "type": e["type"],
                     "cells": sorted(by_pos.items()), "total": total,
                     "first": min(by_pos), "last": max(by_pos),
                     "chapters_n": len(by_pos)})
    rows.sort(key=lambda r: (r["first"], -r["total"]))
    step = max(1, round(n / 10) or 1)
    ticks = [{"pct": 100 * i / n, "label": f"Ch {chmeta[order[i]]['ordinal']}"}
             for i in range(0, n, step)] if n else []
    ch_labels = [f"Ch {chmeta[cid]['ordinal']}"
                 + (f" · {chmeta[cid]['title']}" if chmeta[cid]["title"] else "")
                 for cid in order]
    return {"rows": rows, "n": n, "gmax": gmax, "ticks": ticks,
            "ch_labels": ch_labels}


def backfill_rel_first_seen(con: sqlite3.Connection, world_id: int) -> int:
    """Fill relationships.first_seen_chapter where scans left it NULL, from the
    mention index: the first chapter (reading order) where both parties appear
    together, else the first where both have been introduced. Idempotent and
    milliseconds; never overwrites a recorded value. Returns rows updated."""
    order = reading_order(con, world_id)
    pos = {cid: i for i, cid in enumerate(order)}
    appears: dict[int, set[int]] = {}
    for m in con.execute(
        "SELECT m.entity_id, m.chapter_id FROM mentions m "
        "JOIN entities e ON m.entity_id=e.id WHERE e.world_id=?",
        (world_id,)).fetchall():
        p = pos.get(m["chapter_id"])
        if p is not None:
            appears.setdefault(m["entity_id"], set()).add(p)
    updated = 0
    for r in con.execute(
        "SELECT r.id, r.entity_a, r.entity_b FROM relationships r "
        "JOIN entities ea ON r.entity_a=ea.id "
        "WHERE ea.world_id=? AND r.first_seen_chapter IS NULL",
        (world_id,)).fetchall():
        a = appears.get(r["entity_a"])
        b = appears.get(r["entity_b"])
        if not a or not b:
            continue
        both = a & b
        p = min(both) if both else max(min(a), min(b))
        con.execute("UPDATE relationships SET first_seen_chapter=? WHERE id=?",
                    (order[p], r["id"]))
        updated += 1
    if updated:
        con.commit()
    return updated
