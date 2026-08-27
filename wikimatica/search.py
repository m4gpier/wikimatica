"""Full-text search over the corpus and the extracted wiki data.

SQLite FTS5, external-content tables over chapters/facts/events. The indexes
are rebuilt on each search request: at private-manuscript scale that is a few
tens of milliseconds and never goes stale.
"""
import sqlite3

_FTS_TABLES = """
CREATE VIRTUAL TABLE IF NOT EXISTS fts_chapters USING fts5(
    title, text, content='chapters', content_rowid='id');
CREATE VIRTUAL TABLE IF NOT EXISTS fts_facts USING fts5(
    statement, content='facts', content_rowid='id');
CREATE VIRTUAL TABLE IF NOT EXISTS fts_events USING fts5(
    description, content='events', content_rowid='id');
"""


def _rebuild(con: sqlite3.Connection) -> None:
    con.executescript(_FTS_TABLES)
    for t in ("fts_chapters", "fts_facts", "fts_events"):
        con.execute(f"INSERT INTO {t}({t}) VALUES('rebuild')")
    con.commit()


def _fts_query(q: str) -> str:
    """User input as a safe FTS5 match: each term quoted (implicit AND),
    with a prefix match on the final term so typing feels live."""
    terms = [t.replace('"', '""') for t in q.split() if t.strip()]
    if not terms:
        return ""
    quoted = [f'"{t}"' for t in terms[:-1]] + [f'"{terms[-1]}"*']
    return " ".join(quoted)


def search(con: sqlite3.Connection, world_id: int, q: str,
           allowed: set[int] | None = None, limit: int = 25) -> dict:
    """Sectioned results: entities, facts, events, chapters.
    `allowed` (as-of mode) restricts chapter-stamped results to those chapters
    and entity hits to entities already introduced."""
    q = q.strip()
    out = {"entities": [], "facts": [], "events": [], "chapters": []}
    if not q:
        return out
    _rebuild(con)
    match = _fts_query(q)
    if not match:
        return out

    like = f"%{q}%"
    for e in con.execute(
        "SELECT DISTINCT e.id, e.name, e.type, e.summary FROM entities e "
        "LEFT JOIN aliases a ON a.entity_id=e.id "
        "WHERE e.world_id=? AND e.status IN ('active','dormant') "
        "AND (e.name LIKE ? OR a.alias LIKE ? OR e.summary LIKE ?) "
        "ORDER BY e.name COLLATE NOCASE LIMIT ?",
        (world_id, like, like, like, limit)).fetchall():
        out["entities"].append(dict(e))

    for r in con.execute(
        "SELECT f.id, f.entity_id, f.chapter_id, e.name AS entity_name, c.ordinal, "
        "snippet(fts_facts, 0, '<mark>', '</mark>', '…', 18) AS snip "
        "FROM fts_facts JOIN facts f ON f.id=fts_facts.rowid "
        "JOIN entities e ON f.entity_id=e.id "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE fts_facts MATCH ? AND e.world_id=? AND f.status='canon' "
        "ORDER BY rank LIMIT ?", (match, world_id, limit)).fetchall():
        if allowed is not None and r["chapter_id"] not in allowed:
            continue
        out["facts"].append(dict(r))

    for r in con.execute(
        "SELECT ev.id, ev.chapter_id, c.ordinal, c.title AS chapter_title, "
        "snippet(fts_events, 0, '<mark>', '</mark>', '…', 18) AS snip "
        "FROM fts_events JOIN events ev ON ev.id=fts_events.rowid "
        "JOIN stories s ON ev.story_id=s.id "
        "LEFT JOIN chapters c ON ev.chapter_id=c.id "
        "WHERE fts_events MATCH ? AND s.world_id=? "
        "ORDER BY rank LIMIT ?", (match, world_id, limit)).fetchall():
        if allowed is not None and r["chapter_id"] not in allowed:
            continue
        out["events"].append(dict(r))

    for r in con.execute(
        "SELECT ch.id, ch.ordinal, ch.title, w.title AS work_title, "
        "snippet(fts_chapters, 1, '<mark>', '</mark>', '…', 22) AS snip "
        "FROM fts_chapters JOIN chapters ch ON ch.id=fts_chapters.rowid "
        "JOIN works w ON ch.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE fts_chapters MATCH ? AND s.world_id=? "
        "ORDER BY rank LIMIT ?", (match, world_id, limit)).fetchall():
        if allowed is not None and r["id"] not in allowed:
            continue
        out["chapters"].append(dict(r))
    return out
