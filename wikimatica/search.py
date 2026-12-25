"""Full-text search over the corpus and the extracted wiki data.

SQLite FTS5, external-content tables over chapters/facts/events. The indexes
are rebuilt on each search request: at private-manuscript scale that is a few
tens of milliseconds and never goes stale.
"""
import sqlite3

# HYPHENS ARE PART OF A WORD (plan 12.1). The default unicode61 tokenizer
# splits on `-`, so `Dryholm-Watch` indexed as two words and `half-elf` as
# two, and a search for either matched the halves of every other hyphenated
# name in the book. `tokenchars '-'` keeps them whole.
TOKENIZE = "tokenize=\"unicode61 tokenchars '-'\""

_FTS_TABLES = f"""
CREATE VIRTUAL TABLE IF NOT EXISTS fts_chapters USING fts5(
    title, text, content='chapters', content_rowid='id', {TOKENIZE});
CREATE VIRTUAL TABLE IF NOT EXISTS fts_facts USING fts5(
    statement, content='facts', content_rowid='id', {TOKENIZE});
CREATE VIRTUAL TABLE IF NOT EXISTS fts_events USING fts5(
    description, content='events', content_rowid='id', {TOKENIZE});
CREATE VIRTUAL TABLE IF NOT EXISTS fts_relationships USING fts5(
    note, overview, content='relationships', content_rowid='id', {TOKENIZE});
CREATE VIRTUAL TABLE IF NOT EXISTS fts_threads USING fts5(
    description, content='threads', content_rowid='id', {TOKENIZE});
"""

FTS = ("fts_chapters", "fts_facts", "fts_events", "fts_relationships",
       "fts_threads")


def _retokenize(con: sqlite3.Connection) -> int:
    """Drop any index built with the OLD tokenizer so the next rebuild makes it
    again with the new one. Returns how many were dropped.

    `CREATE VIRTUAL TABLE IF NOT EXISTS` will not alter an existing table, so
    without this a database made before this change keeps splitting on hyphens
    forever and nothing says why. Free to do: these are external-content
    indexes rebuilt from the record on every request, so dropping one costs
    the twenty milliseconds the next rebuild was going to cost anyway.
    """
    dropped = 0
    for name in FTS:
        row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                          "AND name=?", (name,)).fetchone()
        if row and "tokenchars" not in (row["sql"] or ""):
            con.execute(f"DROP TABLE {name}")
            dropped += 1
    if dropped:
        con.commit()
    return dropped

# Measured 2026-09-01 on his own record (16,655 sentences, 95 chapters, 669
# facts): a full rebuild of all five is ~20 ms and a whole `search()` ~22 ms.
# That is why this stays rebuild-on-request rather than growing triggers --
# never stale, nothing to keep in step, and well inside the page-speed rule.


def _rebuild(con: sqlite3.Connection) -> None:
    _retokenize(con)
    con.executescript(_FTS_TABLES)
    for t in FTS:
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
        "WHERE e.world_id=? AND e.status != 'obsolete' "
        "AND (e.name LIKE ? OR a.alias LIKE ? OR e.summary LIKE ?) "
        "ORDER BY e.name COLLATE NOCASE LIMIT ?",
        (world_id, like, like, like, limit)).fetchall():
        out["entities"].append(dict(e))

    for r in con.execute(
        # A VIEW SHOWS UNRULED CLAIMS, MARKED -- his ruling, 2026-08-31.
        # Searching is looking, not building: hiding a provisional fact here
        # means the one claim he is hunting for is missing with no sign that
        # anything was withheld. `status` rides along so the row can say so.
        # (Obsolete is still out: it has been ruled on, and the ruling was no.)
        "SELECT f.id, f.entity_id, f.chapter_id, f.status, e.name AS entity_name, "
        "c.ordinal, "
        "snippet(fts_facts, 0, '<mark>', '</mark>', '…', 18) AS snip "
        "FROM fts_facts JOIN facts f ON f.id=fts_facts.rowid "
        "JOIN entities e ON f.entity_id=e.id "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE fts_facts MATCH ? AND e.world_id=? AND f.status != 'obsolete' "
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
