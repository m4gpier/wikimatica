"""Mechanical flag re-verification.

Flags were write-once: raised when a condition was true, then left standing
forever even after the author (or a later pass) fixed the thing. Julia kept a
continuity flag reading "still holds 17 facts from later chapters" long after
the ownership pass had moved every one of them, and the terminology list was
full of possessive pairs the scanner stopped raising once it learned to strip
them.

Every flag this app raises mechanically can be checked mechanically, so here
each kind gets a predicate that answers one question: is the condition STILL
true? A flag whose condition is provably gone is deleted — not dismissed,
because dismissal is the author's memory and because a condition that returns
deserves to be raised again. Author-dismissed flags are never touched, and a
flag we cannot check (an LLM judgement with nothing left to compare) is kept.
"""
import re
import sqlite3

_STRAY = re.compile(r"still holds \d+ facts? from outside that window"
                    r"|retired after Ch \d+ but still holds")
_QUOTED = re.compile(r'"([^"]{6,})"')


def _canon_statements(con: sqlite3.Connection, entity_id: int) -> list[str]:
    return [r["statement"] for r in con.execute(
        "SELECT statement FROM facts WHERE entity_id=? AND status='canon'",
        (entity_id,)).fetchall()]


def _quoted_gone(con: sqlite3.Connection, flag) -> bool:
    """A flag comparing quoted statements is settled once any of them stops
    being a canon fact of its entity — moved, retired, or rewritten."""
    quotes = _QUOTED.findall(flag["detail"] or "")
    if not quotes or not flag["entity_id"]:
        return False
    live = _canon_statements(con, flag["entity_id"])
    for q in quotes:
        if not any(q[:60] in s for s in live):
            return True
    return False


def _stray_gone(con: sqlite3.Connection, flag) -> bool:
    """Our own retirement-stray flag: recount what the entity actually holds."""
    from . import extraction
    row = con.execute(
        "SELECT id, world_id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE id=?", (flag["entity_id"],)).fetchone()
    if row is None:
        return True
    if not row["retired_after_chapter"] and not row["debut_chapter"]:
        return True             # the window was lifted; the flag is moot
    pos = extraction.chapter_positions(con, row["world_id"])
    for f in con.execute(
        "SELECT chapter_id FROM facts WHERE entity_id=? AND status='canon'",
            (flag["entity_id"],)).fetchall():
        if extraction.outside_window(pos, row, f["chapter_id"]):
            return False        # still holds at least one stray
    return True


def _style_gone(con: sqlite3.Connection, flag) -> bool:
    """A lint flag is settled once the page it complains about lints clean."""
    from . import linter
    if not flag["entity_id"]:
        return False
    row = con.execute("SELECT html FROM pages WHERE entity_id=?",
                      (flag["entity_id"],)).fetchone()
    if row is None:
        return True             # the page is gone; so is the complaint
    return not linter.lint(con, row["html"] or "")


_CH_IN_DETAIL = re.compile(r"^Ch (\d+) \(")


def _extraction_gone(con: sqlite3.Connection, flag) -> bool:
    """An under-extraction flag is settled once that chapter has been re-read
    and actually yielded facts. Recomputed from the same rule that raised it,
    so a re-scan clears it without the author touching anything."""
    from . import consolidate
    m = _CH_IN_DETAIL.match(flag["detail"] or "")
    if not m or not flag["entity_id"]:
        return False
    row = con.execute(
        "SELECT m.count, (SELECT COUNT(*) FROM facts f WHERE f.entity_id=m.entity_id "
        "  AND f.chapter_id=c.id AND f.status='canon') AS facts "
        "FROM mentions m JOIN chapters c ON m.chapter_id=c.id "
        "WHERE m.entity_id=? AND c.ordinal=?",
        (flag["entity_id"], int(m.group(1)))).fetchone()
    if row is None:
        return True                 # the chapter or the mention is gone
    return not consolidate.is_hole(row["count"], row["facts"])


def recheck(con: sqlite3.Connection, world_id: int) -> dict:
    """Delete every open flag whose condition no longer holds. Returns counts
    per kind, e.g. {"terminology": 12, "continuity": 1}."""
    from . import terminology
    from .web import drift_spellings

    resolved: dict[str, int] = {}
    flags = [dict(r) for r in con.execute(
        "SELECT id, kind, detail, entity_id FROM flags WHERE world_id=? "
        "AND status IN ('open','suppressed_by_note')", (world_id,)).fetchall()]
    if not flags:
        return resolved

    # One term census serves every terminology flag. Deliberately the raw
    # counts rather than find_drift: that also filters out clusters whose
    # spellings have all BECOME entities, and those are the ones whose merge
    # ruling still matters (Grendel vs Grendal). A drift flag is settled only
    # when the spellings stopped competing in the text — which is what the
    # possessive guard did to 'Utarou' vs "Utarou's".
    counted: set[str] = set()
    ignored: set[str] = set()
    if any(f["kind"] == "terminology" for f in flags):
        counted = {t.lower() for t in terminology.term_counts(con, world_id)}
        ignored = {r["term"] for r in con.execute(
            "SELECT term FROM term_ignores WHERE world_id=?", (world_id,)).fetchall()}

    for f in flags:
        gone = False
        if f["kind"] == "terminology":
            spellings = {s.lower() for s in drift_spellings(f["detail"])}
            if spellings:
                still = spellings & counted
                gone = len(still) < 2 or spellings <= ignored
        elif f["kind"] == "style":
            gone = _style_gone(con, f)
        elif f["kind"] == "extraction":
            gone = _extraction_gone(con, f)
        elif f["kind"] == "continuity" and _STRAY.search(f["detail"] or ""):
            gone = _stray_gone(con, f)
        elif f["kind"] in ("continuity", "audit", "curated-fact"):
            gone = _quoted_gone(con, f)
        if gone:
            con.execute("DELETE FROM flags WHERE id=?", (f["id"],))
            resolved[f["kind"]] = resolved.get(f["kind"], 0) + 1
    con.commit()
    return resolved
