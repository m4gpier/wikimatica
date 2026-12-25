"""Mention indexing and staleness. Pure Python; free to re-run any time.

Claude judges identity (alias lists); this module counts occurrences of those
aliases across the corpus and computes chapter-distance staleness.
"""
import re
import sqlite3

# ONE APOSTROPHE. A model writes "Hero's Guild" where the manuscript has
# "Hero’s Guild"; matched character for character, the name was never found.
_APOSTROPHE = re.compile("['‘’]")


def literal(name: str) -> str:
    """A name as a pattern, its apostrophes matching straight or curly."""
    return _APOSTROPHE.sub("['‘’]", re.escape(name))


def plain(name: str) -> str:
    """A name with straight apostrophes, for comparing one with another."""
    return _APOSTROPHE.sub("'", name)


def _alias_pattern(aliases: list[str]) -> re.Pattern | None:
    """Single-word aliases match case-sensitively ('Hope' must not match 'hope').
    Multi-word aliases match case-insensitively via an inline (?i:) group, so
    'The Church' also catches 'the Church' and 'the church'.

    Longest first across BOTH kinds, so an entity holding 'Barney' and
    'Barney Junior' matches the full form where the text gives it."""
    parts = []
    for a in sorted({a.strip() for a in aliases if len(a.strip()) >= 2},
                    key=lambda a: (-len(a), a)):
        parts.append(f"(?i:{literal(a)})" if " " in a else literal(a))
    if not parts:
        return None
    return re.compile(r"\b(?:" + "|".join(parts) + r")\b")


def _world_patterns(con: sqlite3.Connection, world_id: int):
    """`({entity id: pattern}, {entity id: lowered name}, windows)` — what a
    count needs, for every entity that is not obsolete. Situational aliases
    are left out: they apply only sometimes, so they steer extraction and
    never count."""
    alias_map: dict[int, set[str]] = {}
    for r in con.execute(
        "SELECT a.entity_id, a.alias FROM aliases a JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=? AND a.scope != 'situational'", (world_id,)).fetchall():
        alias_map.setdefault(r["entity_id"], set()).add(r["alias"])
    patterns: dict[int, re.Pattern] = {}
    names: dict[int, str] = {}
    for e in con.execute(
        "SELECT id, name FROM entities WHERE world_id=? AND status != 'obsolete'",
        (world_id,),
    ).fetchall():
        pat = _alias_pattern(list({e["name"], *alias_map.get(e["id"], set())}))
        if pat:
            patterns[e["id"]] = pat
            names[e["id"]] = plain((e["name"] or "").strip().lower())
    # Active-life windows: a name hit outside an entity's window belongs to
    # someone else — its successors after retirement (Julia after the split),
    # or whoever held the name before it debuted. Counting those would let one
    # entity hoard the whole name's mentions.
    windows = {r["id"]: r for r in con.execute(
        "SELECT id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE world_id=? AND (retired_after_chapter IS NOT NULL "
        "OR debut_chapter IS NOT NULL)", (world_id,)).fetchall()}
    return patterns, names, windows


NAME_RULINGS = """CREATE TABLE IF NOT EXISTS name_rulings (
    world_id INTEGER NOT NULL,
    surface TEXT NOT NULL,
    chapter_id INTEGER NOT NULL DEFAULT 0,
    entity_id INTEGER NOT NULL,
    ruled_at REAL,
    PRIMARY KEY (world_id, surface, chapter_id)
)"""


def name_rulings(con: sqlite3.Connection, world_id: int) -> dict:
    """The author's rulings on names several entities share:
    `{chapter id: {lowered name: entity id}}`, chapter 0 meaning everywhere.

    A NAME IS NOT AN ENTITY. "The Duchess" may be one woman in chapter 3 and
    her successor in chapter 40, and neither needs the title as an alias of
    her own for ever. A ruling says who a shared name means, in one chapter
    or in all of them; it outlives a rescan and a reset, because it is his
    decision and not something a scan produced."""
    con.execute(NAME_RULINGS)
    out: dict[int, dict[str, int]] = {}
    for r in con.execute("SELECT surface, chapter_id, entity_id FROM "
                         "name_rulings WHERE world_id=?", (world_id,)):
        out.setdefault(r["chapter_id"], {})[plain(r["surface"])] = r["entity_id"]
    return out


def rule_name(con: sqlite3.Connection, world_id: int, surface: str,
              entity_id: int | None, chapter_id: int = 0) -> None:
    """Say who a shared name means, in one chapter (or 0, everywhere).
    `entity_id=None` takes the ruling back. Recounts the world."""
    con.execute(NAME_RULINGS)
    key = plain(" ".join((surface or "").lower().split()))
    if not key:
        return
    if entity_id is None:
        con.execute("DELETE FROM name_rulings WHERE world_id=? AND surface=? "
                    "AND chapter_id=?", (world_id, key, chapter_id or 0))
    else:
        import time as _time
        con.execute("INSERT OR REPLACE INTO name_rulings VALUES (?, ?, ?, ?, ?)",
                    (world_id, key, chapter_id or 0, entity_id, _time.time()))
    con.commit()
    reindex_world(con, world_id)


def _ruled_for(rulings: dict, chapter_id: int) -> dict:
    """One chapter's rulings: its own over the world-wide ones."""
    if not rulings:
        return {}
    return {**rulings.get(0, {}), **rulings.get(chapter_id, {})}


def count_text(text: str, patterns: dict, names: dict,
               ruled: dict | None = None) -> tuple[dict, dict]:
    """`({entity id: count}, {surface: count})` for one stretch of text.

    ONE OCCURRENCE IS COUNTED ONCE. A name inside a longer recognised name
    belongs to the longer one ('Barney' in 'Barney Junior' is Barney Junior).
    Where several entities claim the very same words, the one whose NAME it
    is takes it; if that does not settle it, nobody is credited and the
    surface comes back in the second dict as unresolved. `ruled` is the
    author's say on a shared name (`{lowered name: entity id}`) and beats
    both: it is used only where that entity is one of the claimants."""
    spans = []
    for eid, pat in patterns.items():
        for m in pat.finditer(text or ""):
            spans.append((m.start(), m.end(), eid))
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    kept: dict[tuple[int, int], list[int]] = {}
    cover = (-1, -1)
    for start, end, eid in spans:
        if (start >= cover[0] and end <= cover[1]
                and end - start < cover[1] - cover[0]):
            continue                    # inside a longer recognised name
        if end > cover[1]:
            cover = (start, end)
        kept.setdefault((start, end), []).append(eid)
    counts: dict[int, int] = {}
    unresolved: dict[str, int] = {}
    for (start, end), claimants in kept.items():
        if len(claimants) > 1:
            surface = plain(text[start:end].lower())
            said = (ruled or {}).get(" ".join(surface.split()))
            named = ([said] if said in claimants else
                     [e for e in claimants if names.get(e) == surface])
            if len(named) != 1:
                unresolved[text[start:end]] = unresolved.get(text[start:end], 0) + 1
                continue
            claimants = named
        counts[claimants[0]] = counts.get(claimants[0], 0) + 1
    return counts, unresolved


def _eligible(patterns: dict, windows: dict, pos: dict, chapter_id: int) -> dict:
    if not windows:
        return patterns
    from . import extraction
    return {eid: pat for eid, pat in patterns.items()
            if eid not in windows
            or not extraction.outside_window(pos, windows[eid], chapter_id)}


def reindex_world(con: sqlite3.Connection, world_id: int) -> None:
    """Rebuild the mention index for a world from scratch. Milliseconds, not
    tokens. `count_text` is the one counting rule; `reindex_chapter` is the
    same rule over one chapter, so a scan and a reindex cannot disagree."""
    patterns, names, windows = _world_patterns(con, world_id)
    chapters = con.execute(
        "SELECT c.id, c.text FROM chapters c "
        "JOIN works w ON c.work_id = w.id JOIN stories s ON w.story_id = s.id "
        "WHERE s.world_id=? AND c.role != 'excluded'",
        (world_id,),
    ).fetchall()
    con.execute(
        "DELETE FROM mentions WHERE entity_id IN "
        "(SELECT id FROM entities WHERE world_id=?)",
        (world_id,),
    )
    pos = ({cid: i for i, cid in enumerate(reading_order(con, world_id))}
           if windows else {})
    rows = []
    rulings = name_rulings(con, world_id)
    for ch in chapters:
        counts, _ = count_text(ch["text"] or "",
                               _eligible(patterns, windows, pos, ch["id"]), names,
                               _ruled_for(rulings, ch["id"]))
        rows += [(eid, ch["id"], n) for eid, n in counts.items()]
    con.executemany("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, ?, ?)", rows)
    con.commit()


def reindex_chapter(con: sqlite3.Connection, world_id: int,
                    chapter_id: int) -> int:
    """Recount one chapter under the world's rule. Returns how many entities
    it names."""
    row = con.execute("SELECT text FROM chapters WHERE id=? "
                      "AND role != 'excluded'", (chapter_id,)).fetchone()
    con.execute("DELETE FROM mentions WHERE chapter_id=?", (chapter_id,))
    if row is None or not row["text"]:
        con.commit()
        return 0
    patterns, names, windows = _world_patterns(con, world_id)
    pos = ({cid: i for i, cid in enumerate(reading_order(con, world_id))}
           if windows else {})
    counts, _ = count_text(row["text"],
                           _eligible(patterns, windows, pos, chapter_id), names,
                           _ruled_for(name_rulings(con, world_id), chapter_id))
    con.executemany(
        "INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, ?, ?)",
        [(eid, chapter_id, n) for eid, n in counts.items()])
    con.commit()
    return len(counts)


def ruled_names(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Every ruling on a shared name, for the screen that lists them:
    `[{surface, chapter_id, chapter, entity_id, entity}]`."""
    con.execute(NAME_RULINGS)
    return _rows(con,
                 "SELECT n.surface, n.chapter_id, n.entity_id, e.name AS entity, "
                 "c.title AS chapter, c.ordinal, c.label FROM name_rulings n "
                 "JOIN entities e ON e.id=n.entity_id "
                 "LEFT JOIN chapters c ON c.id=n.chapter_id "
                 "WHERE n.world_id=? ORDER BY n.surface, n.chapter_id",
                 (world_id,))


def unresolved(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Names several entities claim equally, with how often the text uses
    them: `[{surface, count, entities}]`, commonest first. These occurrences
    are credited to nobody."""
    patterns, names, windows = _world_patterns(con, world_id)
    pos = ({cid: i for i, cid in enumerate(reading_order(con, world_id))}
           if windows else {})
    total: dict[str, int] = {}
    rulings = name_rulings(con, world_id)
    for ch in con.execute(
            "SELECT c.id, c.text FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
            "AND c.role != 'excluded'",
            (world_id,)).fetchall():
        _, un = count_text(ch["text"] or "",
                           _eligible(patterns, windows, pos, ch["id"]), names,
                           _ruled_for(rulings, ch["id"]))
        for surface, n in un.items():
            total[surface.lower()] = total.get(surface.lower(), 0) + n
    out = []
    for surface, n in sorted(total.items(), key=lambda kv: (-kv[1], kv[0])):
        out.append({"surface": surface, "count": n, "entities": sorted(
            eid for eid, pat in patterns.items() if pat.fullmatch(surface)
            or pat.fullmatch(surface.title()))})
    return out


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
        "AND c.role = 'manuscript' "
        "ORDER BY s.ord, s.sub, w.ord, c.ordinal",
        (world_id,),
    ).fetchall()]


def chronological_order(con: sqlite3.Connection, world_id: int) -> list[int]:
    """Chapter ids in STORY-TIME order: the reading order, with each related
    manuscript moved to where its relationship puts it.

    A continuation follows the manuscript it continues, a prequel precedes
    its own, and a parallel story starts alongside the named chapter of its
    own (or its first). An independent or unrelated manuscript stays where it
    is read. A relationship that points at nothing, at itself or round in a
    circle is ignored, so a bad row can never lose a chapter."""
    order = reading_order(con, world_id)
    if not order:
        return order
    work_of, label = {}, {}
    marks = ",".join("?" * len(order))
    for r in con.execute(
            f"SELECT id, work_id, ordinal, label FROM chapters "
            f"WHERE id IN ({marks})", order):
        work_of[r["id"]] = r["work_id"]
        label[r["id"]] = (r["label"] or "").strip() or str(r["ordinal"])
    blocks: dict[int, list[int]] = {}
    for cid in order:
        blocks.setdefault(work_of[cid], []).append(cid)
    rels = {r["id"]: r for r in con.execute(
        "SELECT w.id, w.relation, w.relation_to, w.relation_at FROM works w "
        "JOIN stories s ON s.id = w.story_id WHERE s.world_id=? "
        "AND w.relation IN ('continuation','prequel','parallel')", (world_id,))}

    def chained(wid: int) -> bool:
        seen = set()
        while wid in rels:
            if wid in seen:
                return True
            seen.add(wid)
            wid = rels[wid]["relation_to"]
        return False

    sequence = list(blocks)                 # works, in reading order
    placed: list[int] = []
    for wid in sequence:
        rel = rels.get(wid)
        target = rel["relation_to"] if rel else None
        if not rel or target == wid or target not in blocks or chained(wid):
            placed.extend(blocks[wid])
    # Two passes, so a manuscript related to another RELATED manuscript finds
    # its target already placed whatever order they are read in.
    waiting = [w for w in sequence if blocks[w] and blocks[w][0] not in placed]
    for _ in range(len(waiting) + 1):
        for wid in list(waiting):
            rel = rels[wid]
            theirs = [c for c in blocks[rel["relation_to"]] if c in placed]
            if not theirs:
                continue
            at = placed.index(theirs[0])
            if rel["relation"] == "continuation":
                at = placed.index(theirs[-1]) + 1
            elif rel["relation"] == "parallel" and rel["relation_at"].strip():
                named = [c for c in theirs
                         if label[c] == rel["relation_at"].strip()]
                if named:
                    at = placed.index(named[0])
            placed[at:at] = blocks[wid]
            waiting.remove(wid)
    for wid in waiting:                      # never lose a chapter
        placed.extend(blocks[wid])
    return placed


def staleness(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Entities sorted most-forgotten first. Distance is chapters from the end
    of the world's reading order; None means never mentioned."""
    order = reading_order(con, world_id)
    pos = {cid: i for i, cid in enumerate(order)}
    total = len(order)
    out = []
    for e in con.execute(
        "SELECT id, name, type, status FROM entities "
        "WHERE world_id=? AND entity_state='active'", (world_id,)).fetchall():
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


MERGE_LOG = """CREATE TABLE IF NOT EXISTS entity_merges (
    id          INTEGER PRIMARY KEY,
    world_id    INTEGER NOT NULL,
    source_id   INTEGER NOT NULL,
    source_name TEXT NOT NULL,
    target_id   INTEGER NOT NULL,
    snapshot    TEXT NOT NULL,
    created_at  REAL NOT NULL,
    undone_at   REAL
)"""
# Pairs he ruled are NOT the same thing. `a < b`, so a pair is stored once.
SEPARATE = """CREATE TABLE IF NOT EXISTS entity_separate (
    world_id   INTEGER NOT NULL,
    a          INTEGER NOT NULL,
    b          INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (a, b)
)"""


def _rows(con, sql: str, args=()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def _put(con, table: str, row: dict) -> None:
    cols = ", ".join(row)
    con.execute(f"INSERT OR REPLACE INTO {table} ({cols}) "
                f"VALUES ({', '.join('?' * len(row))})", list(row.values()))


def merge_entities(con: sqlite3.Connection, world_id: int,
                   source_id: int, target_id: int,
                   as_misspelling: bool = False) -> int | None:
    """Fold source into target: source's name and aliases become target aliases;
    facts, relationships, notes, and flags move over; source disappears.
    The mention index is rebuilt so target picks up source's appearances.
    as_misspelling marks the absorbed name as a spelling error: it still
    matches mentions but shows red as a manuscript-fix reminder.

    Returns the id of the merge's log row, which `unmerge` takes, or None
    when nothing was merged. Three things hold that did not before
    (2026-12-19): an alias keeps its scope (a situational 'Mother' used to
    become a name that always meant the survivor), a written page is never
    dropped, and the whole merge can be put back."""
    import json
    import time
    if source_id == target_id:
        return None
    # Both entities must live in this world; a cross-world merge is always a
    # mistake (a stale form, a forged id) and would entangle two libraries.
    rows = con.execute("SELECT id, world_id FROM entities WHERE id IN (?, ?)",
                       (source_id, target_id)).fetchall()
    if len(rows) != 2 or any(r["world_id"] != world_id for r in rows):
        return None
    src = con.execute("SELECT * FROM entities WHERE id=?", (source_id,)).fetchone()
    if not src:
        return None
    con.execute(MERGE_LOG)
    snap: dict = {
        "entity": dict(src),
        "aliases": _rows(con, "SELECT * FROM aliases WHERE entity_id=?", (source_id,)),
        "facts": [r["id"] for r in con.execute(
            "SELECT id FROM facts WHERE entity_id=?", (source_id,))],
        "relationships": _rows(con, "SELECT * FROM relationships WHERE "
                               "entity_a=? OR entity_b=?", (source_id, source_id)),
        "notes": [r["id"] for r in con.execute(
            "SELECT id FROM notes WHERE target_kind='entity' AND target_id=?",
            (source_id,))],
        "flags": [r["id"] for r in con.execute(
            "SELECT id FROM flags WHERE entity_id=?", (source_id,))],
        "groups": [r["group_id"] for r in con.execute(
            "SELECT group_id FROM group_members WHERE entity_id=?", (source_id,))],
        "spinoffs_moved": [r["entity_id"] for r in con.execute(
            "SELECT entity_id FROM spinoff_proposals WHERE source_entity_id=?",
            (source_id,))],
        "spinoffs_dropped": _rows(con, "SELECT * FROM spinoff_proposals "
                                  "WHERE entity_id=?", (source_id,)),
        "hints": [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE dup_hint_entity_id=?", (source_id,))],
        "page": _rows(con, "SELECT * FROM pages WHERE entity_id=?", (source_id,)),
        "target_page": _rows(con, "SELECT * FROM pages WHERE entity_id=?",
                             (target_id,)),
        "aliases_added": [], "relationships_added": [], "groups_added": [],
    }
    tgt_name = con.execute("SELECT name FROM entities WHERE id=?",
                           (target_id,)).fetchone()["name"].strip().lower()

    def add_alias(alias: str, misspelling: int, scope: str) -> None:
        cur = con.execute(
            "INSERT OR IGNORE INTO aliases (entity_id, alias, approved, "
            "misspelling, scope, status) VALUES (?, ?, 1, ?, ?, 'canon')",
            (target_id, alias, misspelling, scope))
        if cur.rowcount:
            snap["aliases_added"].append(alias)

    # Never a self-alias on the survivor; case duplicates die on the index.
    if src["name"].strip().lower() != tgt_name:
        add_alias(src["name"], int(as_misspelling), "always")
    for a in snap["aliases"]:
        if a["alias"].strip().lower() == tgt_name:
            continue
        add_alias(a["alias"], int(a.get("misspelling") or 0),
                  a.get("scope") or "always")
    con.execute("DELETE FROM aliases WHERE entity_id=?", (source_id,))
    con.execute("UPDATE facts SET entity_id=? WHERE entity_id=?", (target_id, source_id))
    # Relationships keep the (min, max) normalization, remap direction, and
    # drop self-links/dupes.
    con.execute("DELETE FROM relationships WHERE entity_a=? OR entity_b=?",
                (source_id, source_id))
    for r in snap["relationships"]:
        a = target_id if r["entity_a"] == source_id else r["entity_a"]
        b = target_id if r["entity_b"] == source_id else r["entity_b"]
        if a == b:
            continue
        directed = r["directed_from"]
        if directed == source_id:
            directed = target_id
        if directed not in (a, b):
            directed = None
        cur = con.execute(
            "INSERT OR IGNORE INTO relationships (entity_a, entity_b, type, note, "
            "directed_from, first_seen_chapter) VALUES (?, ?, ?, ?, ?, ?)",
            (min(a, b), max(a, b), r["type"], r["note"], directed,
             r["first_seen_chapter"]))
        if cur.rowcount:
            snap["relationships_added"].append(cur.lastrowid)
    con.execute("UPDATE notes SET target_id=? WHERE target_kind='entity' AND target_id=?",
                (target_id, source_id))
    con.execute("UPDATE flags SET entity_id=? WHERE entity_id=?", (target_id, source_id))
    # Group membership moves to the target (dupes collapse via the PK).
    for gid in snap["groups"]:
        cur = con.execute("INSERT OR IGNORE INTO group_members (group_id, entity_id) "
                          "VALUES (?, ?)", (gid, target_id))
        if cur.rowcount:
            snap["groups_added"].append(gid)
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
    # A WRITTEN PAGE IS NEVER DROPPED. It moves to a survivor that has only
    # a stub; where the survivor has its own, a hand-written one is appended
    # under a heading, and a generated one waits in the log for an undo.
    written = [p for p in snap["page"] if p["kind"] in ("prose", "manual")
               and (p["html"] or "").strip()]
    theirs = snap["target_page"][0] if snap["target_page"] else None
    con.execute("DELETE FROM pages WHERE entity_id=?", (source_id,))
    if written:
        page = written[0]
        if theirs is None or theirs["kind"] == "stub":
            _put(con, "pages", {**page, "entity_id": target_id})
        elif page["kind"] == "manual":
            from html import escape
            con.execute(
                "UPDATE pages SET html = html || ? WHERE entity_id=?",
                (f"\n<h2>Merged from {escape(src['name'])}</h2>\n{page['html']}",
                 target_id))
    con.execute("DELETE FROM scene_digests WHERE entity_id=?", (source_id,))
    con.execute("DELETE FROM fact_digests WHERE entity_id=?", (source_id,))
    # A ruling that a shared name means the absorbed entity now means the
    # survivor.
    con.execute(NAME_RULINGS)
    con.execute("UPDATE name_rulings SET entity_id=? WHERE entity_id=?",
                (target_id, source_id))
    con.execute("DELETE FROM entities WHERE id=?", (source_id,))
    con.execute(SEPARATE)
    con.execute("DELETE FROM entity_separate WHERE a=? OR b=?",
                (source_id, source_id))
    cur = con.execute(
        "INSERT INTO entity_merges (world_id, source_id, source_name, "
        "target_id, snapshot, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (world_id, source_id, src["name"], target_id, json.dumps(snap),
         time.time()))
    merge_id = cur.lastrowid
    con.commit()
    reindex_world(con, world_id)
    return merge_id


def merges(con: sqlite3.Connection, world_id: int, limit: int = 20) -> list[dict]:
    """Merges that can still be put back, newest first."""
    con.execute(MERGE_LOG)
    return _rows(con,
                 "SELECT m.id, m.source_id, m.source_name, m.target_id, "
                 "m.created_at, e.name AS target_name FROM entity_merges m "
                 "JOIN entities e ON e.id=m.target_id "
                 "WHERE m.world_id=? AND m.undone_at IS NULL "
                 "ORDER BY m.id DESC LIMIT ?", (world_id, limit))


def unmerge(con: sqlite3.Connection, world_id: int,
            merge_id: int) -> tuple[bool, str]:
    """Put one merge back: the absorbed entity returns under its own id with
    its aliases, facts, relationships, notes, flags, groups and page.
    `(ok, what happened)`. Facts added to the survivor since stay with it."""
    import json
    import time
    con.execute(MERGE_LOG)
    row = con.execute("SELECT * FROM entity_merges WHERE id=? AND world_id=?",
                      (merge_id, world_id)).fetchone()
    if row is None or row["undone_at"] is not None:
        return False, "That merge is not on record, or is already undone."
    snap = json.loads(row["snapshot"])
    src, target_id, source_id = snap["entity"], row["target_id"], row["source_id"]
    if con.execute("SELECT 1 FROM entities WHERE id=?", (target_id,)).fetchone() is None:
        return False, "The entity it was merged into no longer exists."
    if con.execute("SELECT 1 FROM entities WHERE id=?", (source_id,)).fetchone():
        return False, "Its place has been taken by another entity."
    later = con.execute(
        "SELECT 1 FROM entity_merges WHERE world_id=? AND undone_at IS NULL "
        "AND id>? AND source_id=?", (world_id, merge_id, target_id)).fetchone()
    if later:
        return False, "The entity it was merged into was itself merged later."
    if src.get("dup_hint_entity_id") and con.execute(
            "SELECT 1 FROM entities WHERE id=?",
            (src["dup_hint_entity_id"],)).fetchone() is None:
        src["dup_hint_entity_id"] = None
    _put(con, "entities", src)
    for alias in snap["aliases_added"]:
        con.execute("DELETE FROM aliases WHERE entity_id=? AND alias=?",
                    (target_id, alias))
    for a in snap["aliases"]:
        _put(con, "aliases", a)
    marks = ",".join("?" * len(snap["facts"])) or "NULL"
    con.execute(f"UPDATE facts SET entity_id=? WHERE entity_id=? AND id IN ({marks})",
                [source_id, target_id, *snap["facts"]])
    for rid in snap["relationships_added"]:
        con.execute("DELETE FROM relationships WHERE id=?", (rid,))
    for r in snap["relationships"]:
        ends = {r["entity_a"], r["entity_b"]} - {source_id}
        if all(con.execute("SELECT 1 FROM entities WHERE id=?", (e,)).fetchone()
               for e in ends):
            _put(con, "relationships", r)
    for nid in snap["notes"]:
        con.execute("UPDATE notes SET target_id=? WHERE id=? AND "
                    "target_kind='entity' AND target_id=?",
                    (source_id, nid, target_id))
    for fid in snap["flags"]:
        con.execute("UPDATE flags SET entity_id=? WHERE id=? AND entity_id=?",
                    (source_id, fid, target_id))
    for gid in snap["groups_added"]:
        con.execute("DELETE FROM group_members WHERE group_id=? AND entity_id=?",
                    (gid, target_id))
    for gid in snap["groups"]:
        if con.execute("SELECT 1 FROM groups WHERE id=?", (gid,)).fetchone():
            con.execute("INSERT OR IGNORE INTO group_members (group_id, entity_id) "
                        "VALUES (?, ?)", (gid, source_id))
    for sid in snap["spinoffs_moved"]:
        con.execute("UPDATE spinoff_proposals SET source_entity_id=? "
                    "WHERE entity_id=?", (source_id, sid))
    for sp in snap["spinoffs_dropped"]:
        _put(con, "spinoff_proposals", sp)
    for eid in snap["hints"]:
        con.execute("UPDATE entities SET dup_hint_entity_id=? WHERE id=? AND "
                    "dup_hint_entity_id=?", (source_id, eid, target_id))
    for page in snap["page"]:
        _put(con, "pages", page)
    written = [p for p in snap["page"] if p["kind"] in ("prose", "manual")]
    if written:
        # The survivor's page goes back to what it was before the merge.
        con.execute("DELETE FROM pages WHERE entity_id=?", (target_id,))
        for page in snap["target_page"]:
            _put(con, "pages", page)
    con.execute("UPDATE entity_merges SET undone_at=? WHERE id=?",
                (time.time(), merge_id))
    con.commit()
    reindex_world(con, world_id)
    return True, f"{src['name']} is separate again."


# ---------------------------------------------------------------- duplicates

def keep_separate(con: sqlite3.Connection, world_id: int, a: int, b: int) -> None:
    """Remember that these two are not the same thing."""
    import time
    if a == b:
        return
    con.execute(SEPARATE)
    con.execute("INSERT OR IGNORE INTO entity_separate (world_id, a, b, "
                "created_at) VALUES (?, ?, ?, ?)",
                (world_id, min(a, b), max(a, b), time.time()))
    con.commit()


_NAME_NOISE = re.compile(r"[^a-z0-9 ]+")
_LEAD = re.compile(r"^(?:the|a|an|sir|lady|lord|dame|mr|mrs|ms|miss|dr|"
                   r"captain|king|queen|prince|princess|duke|duchess)\s+")


def _name_key(name: str) -> str:
    key = _NAME_NOISE.sub(" ", (name or "").lower())
    key = " ".join(key.split())
    return _LEAD.sub("", key)


def _singular(key: str) -> str:
    if key.endswith("ies") and len(key) > 4:
        return key[:-3] + "y"
    if key.endswith("es") and len(key) > 4 and key[-3] in "sxz":
        return key[:-2]
    if key.endswith("s") and not key.endswith("ss") and len(key) > 3:
        return key[:-1]
    return key


def _near(a: str, b: str) -> bool:
    """One edit apart, for names long enough that it means something."""
    if abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 6 or a == b:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:]
    return a[i:] == b[i + 1:]


def find_duplicates(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Pairs of entities that may be one thing. No model, and nothing is
    merged: `[{a, b, why}]`, each of `a` and `b` an entity row with its
    mention total, the more mentioned first.

    A pair is offered when the two share a name once titles, articles, case
    and punctuation are set aside; when one is the other's plural; when one
    holds the other's name as an alias; or when same-kind names are one
    letter apart. A pair he ruled separate is never offered again."""
    con.execute(SEPARATE)
    apart = {(r["a"], r["b"]) for r in con.execute(
        "SELECT a, b FROM entity_separate WHERE world_id=?", (world_id,))}
    # Two articles kept apart on purpose are not duplicates of one another.
    from . import ties
    marks = ",".join("?" * len(ties.IDENTITY_TYPES))
    apart |= {(r["entity_a"], r["entity_b"]) for r in con.execute(
        f"SELECT r.entity_a, r.entity_b FROM relationships r JOIN entities e "
        f"ON e.id=r.entity_a WHERE e.world_id=? AND r.type IN ({marks})",
        (world_id, *ties.IDENTITY_TYPES))}
    ents = _rows(con,
                 "SELECT e.id, e.name, e.type, e.status, "
                 "COALESCE((SELECT SUM(count) FROM mentions m "
                 "WHERE m.entity_id=e.id), 0) AS mentions "
                 "FROM entities e WHERE e.world_id=? AND e.status != 'obsolete' "
                 "ORDER BY e.id", (world_id,))
    by_id = {e["id"]: e for e in ents}
    found: dict[tuple[int, int], str] = {}

    def offer(x: int, y: int, why: str) -> None:
        pair = (min(x, y), max(x, y))
        if x != y and pair not in apart and pair not in found:
            found[pair] = why

    by_key: dict[str, list[int]] = {}
    by_stem: dict[str, list[int]] = {}
    for e in ents:
        e["key"] = _name_key(e["name"])
        if e["key"]:
            by_key.setdefault(e["key"], []).append(e["id"])
            by_stem.setdefault(_singular(e["key"]), []).append(e["id"])
    for ids in by_key.values():
        for i, x in enumerate(ids):
            for y in ids[i + 1:]:
                offer(x, y, "Same name")
    for ids in by_stem.values():
        for i, x in enumerate(ids):
            for y in ids[i + 1:]:
                offer(x, y, "Singular and plural")
    for r in con.execute(
            "SELECT a.entity_id, a.alias FROM aliases a JOIN entities e "
            "ON e.id=a.entity_id WHERE e.world_id=? AND a.scope='always' "
            "AND a.misspelling=0", (world_id,)).fetchall():
        for other in by_key.get(_name_key(r["alias"]), []):
            if r["entity_id"] in by_id:
                offer(r["entity_id"], other, "Alias of one, name of the other")
    # One letter apart, within a kind. Bucketed by length so this stays far
    # from quadratic on a large cast.
    by_len: dict[tuple[str, int], list[dict]] = {}
    for e in ents:
        if len(e["key"]) >= 6:
            by_len.setdefault((e["type"], len(e["key"])), []).append(e)
    for (kind, n), group in by_len.items():
        longer = by_len.get((kind, n + 1), [])
        for i, e in enumerate(group):
            for f in group[i + 1:] + longer:
                if _near(e["key"], f["key"]):
                    offer(e["id"], f["id"], "One letter apart")
    out = []
    for (x, y), why in found.items():
        a, b = by_id[x], by_id[y]
        if (b["mentions"], -b["id"]) > (a["mentions"], -a["id"]):
            a, b = b, a
        out.append({"a": a, "b": b, "why": why})
    out.sort(key=lambda p: (-(p["a"]["mentions"] + p["b"]["mentions"]),
                            p["a"]["name"].lower()))
    return out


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
        "WHERE e.world_id=? AND e.entity_state='active'", (world_id,)).fetchall():
        p = pos.get(m["chapter_id"])
        if p is not None:
            counts.setdefault(m["entity_id"], {})[p] = m["count"]
    wanted = set(entity_ids) if entity_ids is not None else None
    rows, gmax = [], 1
    for e in con.execute(
        "SELECT id, name, type FROM entities WHERE world_id=? AND entity_state='active'",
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
