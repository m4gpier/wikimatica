"""Extraction: the one step that reads manuscript text.

Python assembles the smallest context that permits the judgment: the chapter
(or its changed-paragraph excerpt), a compact roster of likely-present entities,
the new-entity candidate list, and only the notes attached to that cast.
"""
import json
import sqlite3

from . import budget, call as call_mod, candidates, ai, db, profiles

EXTRACTION_SCHEMA = """{
  "entities_present": [
    {"name": "<known entity name>", "new_aliases": ["<alias not in roster>"]}
  ],
  "new_entities": [
    {"name": "", "type": "{types}",
     "aliases": [], "summary": "<one blunt sentence>"}
  ],
  "facts": [{"entity": "<name>", "statement": "<one blunt factual sentence>"}],
  "events": [{"description": "<what happened>", "in_world_date": "<or null>"}],
  "relationships": [{"a": "<name>", "b": "<name>", "type": "<ally|family|rival|romantic|enemy|other>"}],
  "threads_opened": ["<at most 2; only a MAJOR unresolved question central to the plot>"],
  "threads_resolved": [<id numbers from the open-threads list that this chapter pays off>]
}"""


def allowed_types(con: sqlite3.Connection, world_id: int) -> list[str]:
    """Built-in entity types plus the world's custom ones."""
    return (["character", "species", "location", "faction", "concept",
             "item"]
            + [r["key"] for r in con.execute(
                "SELECT key FROM entity_types WHERE world_id=? ORDER BY key",
                (world_id,)).fetchall()])


def build_roster(con: sqlite3.Connection, world_id: int, chapter_text: str) -> tuple[list[dict], set[str]]:
    """Compact roster limited to entities plausibly present: Python pre-scans the
    chapter for known aliases and includes only hits (plus nothing else).
    Word-boundary matching, so 'Ann' is not present in 'planning'."""
    from . import mentions as mentions_mod
    alias_map: dict[int, list[tuple[str, str]]] = {}
    for r in con.execute(
        "SELECT a.entity_id, a.alias, a.scope FROM aliases a "
        "JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=?", (world_id,)).fetchall():
        alias_map.setdefault(r["entity_id"], []).append((r["alias"], r["scope"]))
    roster = []
    all_aliases: set[str] = set()
    for e in con.execute(
        "SELECT id, name, type, summary, debut_chapter, retired_after_chapter "
        "FROM entities WHERE world_id=? AND status != 'obsolete'",
            (world_id,)).fetchall():
        pairs = alias_map.get(e["id"], [])
        plain = [a for a, _ in pairs]
        names = list({e["name"], *plain})
        all_aliases.update(names)
        pat = mentions_mod._alias_pattern(names)
        if pat and pat.search(chapter_text):
            # Situational aliases ride as their OWN clause, never decorating
            # the alias token itself — a decorated token gets echoed back by
            # small models as a "new alias" ('Dad (situational)', in the field).
            roster.append({"id": e["id"], "name": e["name"], "type": e["type"],
                           "aliases": plain,
                           "situational": [a for a, s in pairs
                                           if s == "situational"],
                           "summary": e["summary"],
                           "debut_chapter": e["debut_chapter"],
                           "retired_after_chapter": e["retired_after_chapter"]})
    return roster, all_aliases


def chapter_positions(con: sqlite3.Connection, world_id: int) -> dict[int, int]:
    """Reading-order position per chapter id — the retirement cutoff's clock."""
    from . import mentions as mentions_mod
    return {cid: i for i, cid in
            enumerate(mentions_mod.reading_order(con, world_id))}


def past_retirement(pos: dict[int, int], cutoff_chapter: int | None,
                    chapter_id: int | None) -> bool:
    """Is this chapter after the entity's retirement point? Unknown chapters
    never count as past — retirement must fail safe toward attributing."""
    if cutoff_chapter is None or chapter_id is None:
        return False
    here, cut = pos.get(chapter_id), pos.get(cutoff_chapter)
    return here is not None and cut is not None and here > cut


def before_debut(pos: dict[int, int], debut_chapter: int | None,
                 chapter_id: int | None) -> bool:
    """Is this chapter before the entity first exists? The mirror of
    past_retirement, and it fails safe the same way."""
    if debut_chapter is None or chapter_id is None:
        return False
    here, start = pos.get(chapter_id), pos.get(debut_chapter)
    return here is not None and start is not None and here < start


def outside_window(pos: dict[int, int], row, chapter_id: int | None) -> bool:
    """Is this chapter outside the entity's active life entirely? `row` needs
    debut_chapter and retired_after_chapter."""
    return (before_debut(pos, row["debut_chapter"], chapter_id)
            or past_retirement(pos, row["retired_after_chapter"], chapter_id))


def relevant_notes(con: sqlite3.Connection, roster: list[dict]) -> list[dict]:
    ids = [e["id"] for e in roster]
    if not ids:
        return []
    q = ",".join("?" * len(ids))
    return [dict(r) for r in con.execute(
        f"SELECT type, body FROM notes WHERE target_kind='entity' AND target_id IN ({q}) "
        "AND type != 'inbox'", ids).fetchall()]


def shared_name_variants(con: sqlite3.Connection, world_id: int, text: str,
                         exclude_ids: set[int] | None = None) -> dict[str, list[dict]]:
    """Names/aliases claimed by 2+ entities that actually appear in this text.
    The Julia problem: 'Julia' is Julia's name AND Pinklia's alias. Owners in
    exclude_ids (retired before this chapter) don't claim anything — past the
    split, the name belongs to the successors alone."""
    owners: dict[str, dict] = {}
    for e in con.execute(
        "SELECT id, name, summary, clarifier, debut_chapter, "
        "retired_after_chapter FROM entities "
        "WHERE world_id=? AND status != 'obsolete'", (world_id,)).fetchall():
        if exclude_ids and e["id"] in exclude_ids:
            continue
        names = [(e["name"], "always")] + [
            (r["alias"], r["scope"]) for r in con.execute(
                "SELECT alias, scope FROM aliases WHERE entity_id=?",
                (e["id"],)).fetchall()]
        for n, scope in names:
            n = n.strip()
            if len(n) < 3:
                continue
            slot = owners.setdefault(n.lower(), {"display": n, "entities": {}})
            slot["entities"][e["id"]] = {
                "id": e["id"], "name": e["name"], "summary": e["summary"],
                "clarifier": e["clarifier"],
                "debut_chapter": e["debut_chapter"],
                "retired_after_chapter": e["retired_after_chapter"],
                "situational": scope == "situational",
                "is_primary": n.lower() == e["name"].lower()}
    low = text.lower()
    out = {}
    for key, slot in owners.items():
        if len(slot["entities"]) >= 2 and key in low:
            out[slot["display"]] = list(slot["entities"].values())
    return out


def mark_scenes(text: str) -> str:
    """Pre-split a chapter into numbered scenes so attribution stays per-scene."""
    from . import ingest
    scenes = ingest.split_scenes(text)
    if len(scenes) <= 1:
        return text
    return "\n\n".join(f"--- SCENE {i + 1} ---\n{s}" for i, s in enumerate(scenes))


def build_prompt(con: sqlite3.Connection, world_id: int, chapter_title: str,
                 text: str, is_excerpt: bool, focus: list[str] | None = None,
                 story_id: int | None = None,
                 chapter_id: int | None = None) -> str:
    roster, all_aliases = build_roster(con, world_id, text)
    cands = candidates.new_entity_candidates(text, all_aliases)
    notes = relevant_notes(con, roster)
    open_threads = []
    if story_id:
        open_threads = con.execute(
            "SELECT id, description FROM threads WHERE story_id=? AND "
            "thread_state='open' AND status != 'obsolete' "
            "ORDER BY id DESC LIMIT 80", (story_id,)).fetchall()

    # Retirement: an entity whose active life ended before this chapter is
    # flagged in the roster and stops claiming shared names below — post-split
    # uses of "Julia" belong to the successors, never the original.
    window_map = {r["id"]: r for r in con.execute(
        "SELECT id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE world_id=? AND (retired_after_chapter IS NOT NULL "
        "OR debut_chapter IS NOT NULL)", (world_id,)).fetchall()}
    pos = chapter_positions(con, world_id) if window_map else {}
    # Anyone outside their active life in THIS chapter: retired already, or
    # not yet in the story at all.
    retired_now = {eid for eid, row in window_map.items()
                   if outside_window(pos, row, chapter_id)}
    unborn = {eid for eid in retired_now
              if before_debut(pos, window_map[eid]["debut_chapter"], chapter_id)}

    def _ch_label(cid):
        row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                          (cid,)).fetchone()
        return f"Ch {row['ordinal']}" if row else "an earlier chapter"

    roster_lines = [
        f"- {e['name']} ({e['type']}; aliases: {', '.join(e['aliases']) or 'none'}"
        + (f"; of those, context-only — they only SOMETIMES mean this entity: "
           f"{', '.join(e['situational'])}" if e.get("situational") else "")
        + f"): {e['summary']}"
        + (" [NOT YET IN THE STORY — this entity first appears in "
           f"{_ch_label(window_map[e['id']]['debut_chapter'])}; in this chapter "
           "the name belongs to whoever came before it, never to this entity]"
           if e["id"] in unborn else
           f" [RETIRED after {_ch_label(e['retired_after_chapter'])} — in this "
           "chapter, never attribute facts, aliases, or relationships to this "
           "entity; the name now refers to its successors]"
           if e["id"] in retired_now else "")
        for e in roster
    ] or ["(no known entities matched)"]
    note_lines = [f"- [{n['type']}] {n['body']}" for n in notes]

    tone = con.execute("SELECT tone FROM worlds WHERE id=?", (world_id,)).fetchone()["tone"]
    parts = [
        (f"The work's tone/genre: {tone}. Note register where it matters "
         "(a comedic scene's facts are recorded as comedic, including played-for-comedy "
         "motives and deaths).\n") if tone else "",
        "You are the extraction engine of an author's private wiki tool. "
        "Extract structured story data from the chapter below. Be blunt and factual. "
        "Work directly with minimal deliberation. "
        "Respond with ONLY a JSON object matching this schema (omit empty lists):",
        EXTRACTION_SCHEMA.replace("{types}", "|".join(allowed_types(con, world_id))),
        "\nKnown entities plausibly present (match these before inventing new ones). "
        "entities_present may list ONLY these known names; anyone else in the "
        "chapter — however central or obviously present — goes in new_entities:",
        "\n".join(roster_lines),
    ]
    if story_id:
        base = db.story_time_base(con, story_id)
        if base:
            parts.append(
                "\nTIME ANCHOR: in-world time moves steadily forward chapter to "
                "chapter; a relative in_world_date marker (\"N months earlier\") "
                "denotes an explicitly framed flashback and counts back from THIS "
                "chapter's own present moment (the story clock resolves it against "
                f"the chapter later; the clock's day 0 is {base['label']}). Only "
                "record a marker the text itself states (an explicit date, a stated "
                "offset, or a season/festival); an event in the ordinary "
                "forward-moving present gets null.")
    if cands:
        parts.append("\nLikely NEW entities detected mechanically (confirm, type, and alias them "
                     "or ignore if not real entities): " + ", ".join(cands))
    shared = shared_name_variants(con, world_id, text, exclude_ids=retired_now)
    for disp, variants in shared.items():
        primary = next((v for v in variants if v["is_primary"]), variants[0])
        lines = []
        for v in variants:
            # Automatic disambiguation: the cues an author would write are
            # mostly already on record — debut, retirement window, clarifier,
            # summary — so shared aliases disambiguate without hand-written
            # notes (which still come first when they exist).
            note_rows = con.execute(
                "SELECT body FROM notes WHERE target_kind='entity' AND target_id=? "
                "AND type='disambiguation'", (v["id"],)).fetchall()
            # The author's own debut ruling wins over the observed one.
            window = []
            if v["debut_chapter"]:
                window.append(f"first appears {_ch_label(v['debut_chapter'])} "
                              "(author-set)")
            else:
                debut = con.execute(
                    "SELECT MIN(c.ordinal) o FROM mentions m JOIN chapters c "
                    "ON m.chapter_id=c.id WHERE m.entity_id=?",
                    (v["id"],)).fetchone()
                if debut and debut["o"] is not None:
                    window.append(f"first appears Ch {debut['o']}")
            if v["retired_after_chapter"]:
                window.append(
                    f"retired after {_ch_label(v['retired_after_chapter'])}")
            cues = ("; ".join(n["body"] for n in note_rows)) \
                or "; ".join(c for c in (v["clarifier"], v["summary"]) if c) \
                or "no cues recorded"
            if v.get("situational"):
                window.append("situational claim — theirs only when "
                              "context says so")
            lines.append(f"- {v['name']}"
                         + (f" ({'; '.join(window)})" if window else "")
                         + f": {cues}")
        parts.append(
            f"\nDISAMBIGUATION: the name \"{disp}\" may refer to any of these SEPARATE "
            "entities. Attribute facts, aliases, and relationships to the specific one, "
            "using physical and contextual cues, the timeline windows given, and the "
            "scene's own context, scene by scene. If a mention is "
            f"genuinely ambiguous, attribute it to {primary['name']} and start the fact "
            "with \"(ambiguous)\".\n" + "\n".join(lines))
    if note_lines:
        parts.append("\nAuthorial notes in effect (do not flag contradictions these explain; "
                     "these reflect author intent):\n" + "\n".join(note_lines))
    if open_threads:
        parts.append(
            "\nOpen plot threads (id: description). If this chapter clearly pays one off, "
            "put its id in threads_resolved. NEVER open a new thread that duplicates or "
            "overlaps one of these:\n"
            + "\n".join(f"{t['id']}: {t['description'][:100]}" for t in open_threads))
    if focus:
        parts.append("\nREFINE PASS: focus exclusively on these entities, in depth: "
                     + ", ".join(focus)
                     + ". Extract only facts, aliases, relationships, and threads involving them. "
                       "The chapter is pre-split into numbered scenes; keep attribution "
                       "per-scene and never carry an identity across a scene break.")
        # Seed the re-read with what is ALREADY recorded from this chapter, so
        # it corrects and completes rather than re-deriving the same ground and
        # handing the dedup queue a pile of restatements to rule on.
        if chapter_id:
            q = ",".join("?" * len(focus)) or "''"
            known = [r["statement"] for r in con.execute(
                f"SELECT f.statement FROM facts f JOIN entities e ON f.entity_id=e.id "
                f"WHERE f.chapter_id=? AND f.status='canon' AND e.world_id=? "
                f"AND e.name COLLATE NOCASE IN ({q}) ORDER BY f.id",
                (chapter_id, world_id, *focus)).fetchall()]
            parts.append(
                "\nALREADY RECORDED FROM THIS CHAPTER"
                + (":\n" + "\n".join(f"- {s}" for s in known) if known
                   else ": nothing yet.")
                + "\nTreat these as a starting point, not as the truth. Do not "
                  "repeat one back in different words: that only makes a "
                  "duplicate to rule on. Add what is MISSING, and where the "
                  "chapter contradicts one of them, extract the correct version "
                  "and say so plainly in the statement.")
    if is_excerpt:
        parts.append("\nNOTE: this is an excerpt of only the CHANGED paragraphs of a revised "
                     "chapter ([...] marks omissions). Extract only from what you see.")
    parts.append(f"\n--- CHAPTER: {chapter_title or 'untitled'} ---\n{text}")
    return "\n".join(parts)


def same_type(con: sqlite3.Connection, a: int, b: int) -> bool:
    """A relationship only ever joins two entities of the SAME type.

    Without this a character accumulates "relationships" with every noun its
    facts mention: one protagonist ended up with fifty, of which twenty-nine
    were skills, places and concepts including the world he lives in and the
    experience-point system. A character relates to characters, a faction to
    factions. What a character DOES with a place or a skill is a fact, not a
    relationship."""
    rows = con.execute(
        "SELECT id, type FROM entities WHERE id IN (?, ?)", (a, b)).fetchall()
    return len(rows) == 2 and rows[0]["type"] == rows[1]["type"]


def prune_cross_type_relationships(con: sqlite3.Connection, world_id: int) -> int:
    """Refile AI relationships whose ends the TIE TABLE refuses, as `other`.
    Author-made rows are left alone: if the author deliberately linked a
    character to a place, that is their call to unmake.

    REWRITTEN 2026-09-06, and the old rule was eating the door's work. This
    predates `ties.py`: it deleted any AI edge whose ends differed in TYPE,
    exempting only `has` (the 2026-08-31 patch) - while P4a's table admits
    cross-type ties BY DESIGN: `pet` joins a character to a species,
    `member_of` a character to a faction, `is_from` a character to a place.
    The door placed them; this deleted them, 29 on his first full Cydonia
    run, and not one `member_of`, `is_from` or `lives_in` row survived in a
    book about a duke, factions and provinces. THE TABLE IS THE ONE
    AUTHORITY on which ends fit: this now asks `ties.place`, exactly as the
    door does, so the two cannot disagree.

    AND IT REFILES RATHER THAN DELETES (rule 4): a tie the table cannot
    place becomes `other` carrying the why, which is what the door would
    have done with it - the model committed to a real relationship, and
    losing it is worse than filing it imprecisely. Rows already `other` are
    the door's own catch-all decisions and are never touched; a directed
    tie stored the wrong way round is left for the door's swap and the
    consolidation pass, whose job duplicates are.
    """
    from . import ties
    changed = 0
    for r in con.execute(
            "SELECT r.id, r.type, ea.type AS ta, eb.type AS tb "
            "FROM relationships r "
            "JOIN entities ea ON r.entity_a = ea.id "
            "JOIN entities eb ON r.entity_b = eb.id "
            "WHERE ea.world_id = ? AND r.authority = 'ai' "
            "AND r.type != 'other'", (world_id,)).fetchall():
        name = ties.clean(r["type"])
        if name == "other":
            continue        # a legacy spelling the table maps to its catch-all
        placed, _swap, why = ties.place(name, r["ta"] or "", r["tb"] or "")
        if placed == "other":
            con.execute(
                "UPDATE relationships SET type='other', "
                "note=COALESCE(NULLIF(note, ''), ?) WHERE id=?",
                (why[:200], r["id"]))
            changed += 1
    con.commit()
    return changed


def find_entity(con: sqlite3.Connection, world_id: int, name: str) -> int | None:
    """Resolve a name or alias to an entity id, case-insensitively. When a name
    is shared (one entity's primary name is another's alias), the primary-name
    owner wins: 'Julia' resolves to Julia even though Pinklia lists it as alias."""
    row = con.execute(
        "SELECT e.id FROM entities e LEFT JOIN aliases a ON a.entity_id=e.id "
        "WHERE e.world_id=? AND (e.name=? COLLATE NOCASE OR a.alias=? COLLATE NOCASE) "
        "ORDER BY (e.name=? COLLATE NOCASE) DESC LIMIT 1",
        (world_id, name, name, name)).fetchone()
    return row["id"] if row else None


import re as _re

_FACT_STOP = frozenset("the a an and but or of in on at by to from with was were "
                       "is are has have had his her its their".split())


def _fact_words(s: str) -> set[str]:
    return {w for w in _re.findall(r"[a-z']{3,}", s.lower())} - _FACT_STOP


_SUFFIXES = ("ations", "ation", "ingly", "ings", "ing", "edly", "ied", "ies",
             "ed", "es", "s", "ly")


def _stem(w: str) -> str:
    """Light mechanical stem: quote marks and possessives off first ("julia's"
    counts as "julia", a 'quoted' term as itself), then one common suffix when
    a real stem stays — 'unlocked'/'unlocks'/'unlocking' all land on 'unlock'."""
    w = w.strip("'")
    if w.endswith("'s"):
        w = w[:-2]
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[:-len(suf)]
    return w


def _words_match(a: str, b: str) -> bool:
    """Same stem, or a long shared prefix — 'regeneration' and 'regenerative'
    agree without a real stemmer. The 7-char floor keeps short look-alikes
    ('count' / 'country') apart; short inflections are the stemmer's job."""
    if a == b:
        return True
    n = 0
    for ca, cb in zip(a, b):
        if ca != cb:
            break
        n += 1
    return n >= max(7, min(len(a), len(b)) - 3)


def fact_similarity(a: str, b: str) -> float:
    """Mechanical rewording score in [0, 1]. Local models restate the same
    information with different filler, so plain set-overlap misses them:
    stems are matched fuzzily and the score is the matched share of the
    SHORTER fact's content words."""
    aw = [_stem(w) for w in _fact_words(a)]
    bw = [_stem(w) for w in _fact_words(b)]
    if not aw or not bw:
        return 0.0
    short, long_ = (aw, list(bw)) if len(aw) <= len(bw) else (bw, list(aw))
    hits = 0
    for w in short:
        for i, o in enumerate(long_):
            if _words_match(w, o):
                hits += 1
                del long_[i]
                break
    return hits / len(short)


# Two facts from the SAME chapter that mostly restate each other are the same
# event twice (a rerun reworded it); across chapters the bar is higher, since
# a later chapter may legitimately restate an earlier fact's consequence.
# INSERT-time gates stay conservative — a false positive there silently drops
# a real fact. The SWEEP runs looser — its findings are Queue proposals the
# author rules on, so an occasional wrong pair costs one click, not data.
# (Calibrated 2026-08-27 on the live Julia cluster: 0.5/0.62 caught 25 real
# pairs with one arguable false positive; 0.55/0.7 caught 16 with none.)
DUP_SAME_CH = 0.55
DUP_CROSS_CH = 0.7
SWEEP_SAME_CH = 0.5
SWEEP_CROSS_CH = 0.62


def _is_dup_fact(con, entity_id: int, statement: str,
                 chapter_id: int | None = None) -> bool:
    """Would this statement duplicate an existing canon fact of the entity?"""
    nw = _fact_words(statement)
    if not nw:
        return True
    for f in con.execute(
        "SELECT statement, chapter_id FROM facts WHERE entity_id=? AND status='canon'",
        (entity_id,)).fetchall():
        same_ch = chapter_id is not None and f["chapter_id"] == chapter_id
        if fact_similarity(statement, f["statement"]) >= \
                (DUP_SAME_CH if same_ch else DUP_CROSS_CH):
            return True
    return False


def strip_alias_qualifier(alias: str, known: set[str]) -> str | None:
    """Mechanical de-echo for small models: 'Dad (situational)' or
    'Pinklia (not yet)' when Dad / Pinklia is already a known name is the
    model decorating what it was told, not a new alias — drop it (None).
    A trailing parenthetical over an UNKNOWN base keeps the raw string:
    'Perfection (Skill)' can be a real spelling in system-message prose."""
    base = _re.sub(r"\s*[(\[][^()\[\]]*[)\]]\s*$", "", alias).strip()
    if base and base != alias and base.lower() in known:
        return None
    return alias


def _tombstoned(con, world_id: int, kind: str, value: str,
                entity_id: int | None = None) -> bool:
    if kind == "entity":
        return con.execute(
            "SELECT 1 FROM tombstones WHERE world_id=? AND kind='entity' "
            "AND value=? COLLATE NOCASE", (world_id, value)).fetchone() is not None
    return con.execute(
        "SELECT 1 FROM tombstones WHERE world_id=? AND kind='alias' AND entity_id=? "
        "AND value=? COLLATE NOCASE", (world_id, entity_id, value)).fetchone() is not None


def similar_entity(con: sqlite3.Connection, world_id: int, name: str,
                   exclude_id: int | None = None) -> int | None:
    """Fuzzy 'does this belong to someone we already know?' check against EVERY
    entity in the world (not just the chapter roster): name similarity or
    containment against all names and aliases. Returns the best candidate id."""
    from difflib import SequenceMatcher
    low = name.strip().lower()
    if len(low) < 4:
        return None
    best_id, best_score = None, 0.0
    for e in con.execute(
        "SELECT e.id, e.name, a.alias FROM entities e "
        "LEFT JOIN aliases a ON a.entity_id=e.id WHERE e.world_id=?",
        (world_id,)).fetchall():
        if e["id"] == exclude_id:
            continue
        for cand in (e["name"], e["alias"]):
            if not cand:
                continue
            cl = cand.lower()
            if len(cl) < 4:
                continue
            if cl in low or low in cl:
                score = 0.95
            else:
                score = SequenceMatcher(a=low, b=cl).ratio()
            if score >= 0.75 and score > best_score:
                best_id, best_score = e["id"], score
    return best_id


def apply_extraction(con: sqlite3.Connection, world_id: int, story_id: int,
                     chapter_id: int, data: dict, model: str) -> dict:
    """Reconcile one chapter's extraction into the database. Returns counts."""
    stats = {"new_entities": 0, "facts": 0, "aliases": 0, "threads": 0, "flagged": 0,
             "dup_facts_skipped": 0, "retired_skips": 0}

    def find_entity_(name: str) -> int | None:
        return find_entity(con, world_id, name)

    # The active window is enforced HERE, not only in the prompt: whatever the
    # model writes, an entity accepts nothing from chapters before it exists
    # or after it retires.
    window_map = {r["id"]: r for r in con.execute(
        "SELECT id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE world_id=? AND (retired_after_chapter IS NOT NULL "
        "OR debut_chapter IS NOT NULL)", (world_id,)).fetchall()}
    pos = chapter_positions(con, world_id) if window_map else {}

    def _retired(eid: int | None) -> bool:
        if eid is None or eid not in window_map:
            return False
        if outside_window(pos, window_map[eid], chapter_id):
            stats["retired_skips"] += 1
            return True
        return False

    for ent in data.get("entities_present", []):
        name = (ent.get("name") or "").strip()
        eid = find_entity_(name)
        if _retired(eid):
            continue
        if eid is None:
            # Models file an unknown protagonist under entities_present
            # ("obviously she's present") instead of new_entities — seen in
            # the field with Alice in the demo's chapter 1. An entry that
            # matches nothing we know IS a new entity: route it through the
            # pending-approval path below, aliases and all.
            if name:
                data.setdefault("new_entities", []).append(
                    {"name": name, "type": "character",
                     "aliases": ent.get("new_aliases") or [], "summary": ""})
            continue
        known = {name.lower()} | {r["alias"].lower() for r in con.execute(
            "SELECT alias FROM aliases WHERE entity_id=?", (eid,)).fetchall()}
        known.add((con.execute("SELECT name FROM entities WHERE id=?",
                               (eid,)).fetchone()["name"]).lower())
        for alias in ent.get("new_aliases", []):
            alias = strip_alias_qualifier((alias or "").strip(), known)
            # Case variants of a known name (and the name itself) never
            # re-enter — the nocase DB index backstops this belt.
            if not alias or alias.lower() in known \
                    or _tombstoned(con, world_id, "alias", alias, eid):
                continue
            cur = con.execute(
                "INSERT OR IGNORE INTO aliases (entity_id, alias, approved) VALUES (?, ?, 0)",
                (eid, alias))
            stats["aliases"] += cur.rowcount
            known.add(alias.lower())

    for ent in data.get("new_entities", []):
        name = (ent.get("name") or "").strip()
        if not name or find_entity_(name) is not None:
            continue
        if _tombstoned(con, world_id, "entity", name):
            continue  # the author already rejected this one; stay rejected
        etype = ent.get("type") if ent.get("type") in allowed_types(con, world_id) \
            else "character"
        # "Does this belong to someone we already know?" — fuzzy check against
        # the whole world; a hit becomes a merge suggestion in the queue.
        hint = similar_entity(con, world_id, name)
        import time as _time
        cur = con.execute(
            "INSERT INTO entities (world_id, type, name, status, summary, "
            "dup_hint_entity_id, created_at) VALUES (?, ?, ?, 'provisional', ?, ?, ?)",
            (world_id, etype, name, ent.get("summary", ""), hint, _time.time()))
        eid = cur.lastrowid
        known_new = {name.lower()}
        for alias in ent.get("aliases", []):
            alias = strip_alias_qualifier((alias or "").strip(), known_new)
            if not alias or alias.lower() in known_new:
                continue
            con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias) VALUES (?, ?)",
                        (eid, alias))
            known_new.add(alias.lower())
        stats["new_entities"] += 1

    fact_owners: dict[int, int] = {}
    for fact in data.get("facts", []):
        eid = find_entity_(fact.get("entity", ""))
        statement = (fact.get("statement") or "").strip()
        if eid is None or not statement or _retired(eid):
            continue
        # Fuzzy dedupe: reruns reword the same information; near-duplicates skip.
        if _is_dup_fact(con, eid, statement, chapter_id):
            stats["dup_facts_skipped"] += 1
            continue
        import time as _time
        # `status` IS EXPLICIT NOW, and must be. Both pipelines write to one
        # `facts` table whose default changed to `provisional` when the
        # records merged - so this one, which has NO review step and never
        # had one, silently started producing rows its own surfaces could not
        # see. The OLD pipeline's output is canon by its own design; the new
        # one's is provisional until oversight promotes it. Neither may lean
        # on a column default to say which it is.
        con.execute(
            "INSERT INTO facts (entity_id, chapter_id, statement, model, "
            "status, created_at) VALUES (?, ?, ?, ?, 'canon', ?)",
            (eid, chapter_id, statement, model, _time.time()))
        stats["facts"] += 1
        fact_owners[eid] = fact_owners.get(eid, 0) + 1
    # Who the facts landed on, by RESOLVED name — the run log shows this so a
    # focused refine reveals misattribution while it is still running.
    stats["facts_by_entity"] = {
        con.execute("SELECT name FROM entities WHERE id=?", (eid,)).fetchone()["name"]: n
        for eid, n in fact_owners.items()}

    for ev in data.get("events", []):
        desc = (ev.get("description") or "").strip()
        if desc:
            con.execute(
                "INSERT INTO events (story_id, chapter_id, description, in_world_date) "
                "VALUES (?, ?, ?, ?)", (story_id, chapter_id, desc, ev.get("in_world_date")))

    for rel in data.get("relationships", []):
        a, b = find_entity_(rel.get("a", "")), find_entity_(rel.get("b", ""))
        if _retired(a) or _retired(b):
            continue
        if a and b and a != b and same_type(con, a, b):
            # ONE row per pair, mechanically: a scan may plant a relationship
            # but never restate an existing one — every reworded type used to
            # become a fresh row (seven for one pair, in the field). Type
            # evolution is the refinement pass's job; it rebuilds the row.
            if con.execute("SELECT 1 FROM relationships WHERE entity_a=? AND "
                           "entity_b=?", (min(a, b), max(a, b))).fetchone():
                continue
            rtype, leftover = normalize_rel_type(rel.get("type", ""))
            con.execute(
                "INSERT INTO relationships (entity_a, entity_b, type, note, "
                "first_seen_chapter) VALUES (?, ?, ?, ?, ?)",
                (min(a, b), max(a, b), rtype, leftover, chapter_id))

    for desc in data.get("threads_opened", []):
        if desc.strip():
            con.execute(
                "INSERT INTO threads (story_id, description, planted_chapter) VALUES (?, ?, ?)",
                (story_id, desc.strip(), chapter_id))
            stats["threads"] += 1

    from . import authority as authority_mod

    def _resolve_thread(thread_id: int) -> None:
        """Pay off an open thread, honouring its authority: guarded threads
        get a Queue proposal, authorial ones stay untouched."""
        row = con.execute(
            "SELECT authority FROM threads WHERE id=? AND story_id=? "
            "AND thread_state='open'", (thread_id, story_id)).fetchone()
        if not row:
            return
        if row["authority"] == "ai":
            con.execute(
                "UPDATE threads SET thread_state='paid_off', resolved_chapter=? WHERE id=?",
                (chapter_id, thread_id))
        elif row["authority"] == "semi":
            authority_mod.propose(
                con, world_id, "thread", thread_id, "update",
                proposed=json.dumps({"thread_state": "paid_off",
                                     "resolved_chapter": chapter_id}),
                reason="a scan judged this thread paid off")

    for item in data.get("threads_resolved", []):
        # Preferred: a thread id straight from the open-threads list in the prompt.
        if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
            _resolve_thread(int(item))
            continue
        row = con.execute(
            "SELECT id FROM threads WHERE story_id=? AND thread_state='open' AND description LIKE ? "
            "LIMIT 1", (story_id, f"%{str(item).strip()[:40]}%")).fetchone()
        if row:
            _resolve_thread(row["id"])

    con.commit()
    return stats


OWNERSHIP_PROMPT = """You are auditing FACT OWNERSHIP on an author's private
story wiki. The entities below share names or aliases: one identity that became
several (split-off selves, variants, an entity and what it turned into). Facts
were extracted before the split settled, so some sit on the wrong entity.

ENTITIES (identity cues; trust these):
{identities}

FACTS (id [current owner] (chapter) statement):
{facts}

Respond with ONLY this JSON:
{{"moves": [{{"fact_id": <id>, "to": "<entity name exactly as listed>",
             "why": "<short reason>"}}]}}

Rules:
- THE NAME IN A STATEMENT DOES NOT DECIDE OWNERSHIP. Split-selves usually
  self-identify by the original's name, so the text calls them ALL by it and
  many statements say the original's name while describing a split-off. Judge
  by the identity cues (colour, form, location, behaviour) and by chapter: a
  fact from before a split-off first appears belongs to the original; a fact
  matching one split-off's distinguishing cues belongs to that split-off,
  whatever name the statement uses.
- List ONLY facts that clearly belong to a DIFFERENT listed entity than the one
  holding them. When ownership is genuinely unclear, leave the fact alone and
  do not list it — EXCEPT facts marked [OUTSIDE ITS OWNER'S LIFE]: that
  chapter falls before their holder first appears or after it retires, so
  they CANNOT stay. Assign each to whichever listed entity was actually
  present then; anything you skip goes to the author to rule on.
- "to" must be one of the entity names above, spelled exactly.
- A fact describing the moment one became another (a transformation, a split)
  belongs to whichever entity the statement is ABOUT, usually the original.
- Do not rewrite statements; only reassign. Authority rules are enforced
  downstream, so judge every fact honestly regardless of who wrote it."""


def name_cluster(con: sqlite3.Connection, world_id: int, entity_id: int,
                 cap: int = 8) -> list[int]:
    """Entities linked to this one by shared names or aliases, transitively —
    Julia plus every split-off that still answers to 'Julia'. Capped so one
    hub entity with junk aliases can't drag half the world in."""
    def names_of(eid: int) -> set[str]:
        row = con.execute("SELECT name FROM entities WHERE id=?", (eid,)).fetchone()
        ns = {row["name"].strip().lower()} if row else set()
        ns |= {r["alias"].strip().lower() for r in con.execute(
            "SELECT alias FROM aliases WHERE entity_id=?", (eid,)).fetchall()}
        return {n for n in ns if len(n) >= 3}

    seen, frontier = {entity_id}, [entity_id]
    while frontier and len(seen) < cap:
        eid = frontier.pop()
        for n in names_of(eid):
            for r in con.execute(
                "SELECT DISTINCT e.id FROM entities e "
                "LEFT JOIN aliases a ON a.entity_id=e.id "
                "WHERE e.world_id=? AND e.status != 'obsolete' "
                "AND (e.name=? COLLATE NOCASE OR a.alias=? COLLATE NOCASE)",
                    (world_id, n, n)).fetchall():
                if r["id"] not in seen and len(seen) < cap:
                    seen.add(r["id"])
                    frontier.append(r["id"])
    return sorted(seen)


def redistribute_facts(con: sqlite3.Connection, run_id: int | None, world_id: int,
                       focus_names: list[str], model: str,
                       overridden: bool) -> dict:
    """The refine run's ownership stage: for each focus entity's name-cluster,
    one LLM call rules on which entity each existing fact belongs to. Applies
    by authority — ai facts move, guarded ones become Queue proposals
    (action 'move'), authorial ones raise a flag; never touches a fact whose
    content already exists on the target (that is a duplicate, not a move).
    Returns {"clusters": [{label, moved, proposed, flagged, skipped}, ...],
    "moved": n, "proposed": n, "flagged": n, "skipped": n, "blocked": reason}."""
    from . import authority as authority_mod
    from . import pages as pages_mod
    totals = {"clusters": [], "moved": 0, "proposed": 0, "flagged": 0,
              "skipped": 0, "unplaced": 0, "blocked": ""}

    # Focus entities collapse into distinct clusters (the three -lias all
    # resolve to the one Julia cluster; run it once).
    clusters: list[list[int]] = []
    for name in focus_names:
        eid = find_entity(con, world_id, name)
        if eid is None:
            continue
        members = name_cluster(con, world_id, eid)
        if len(members) < 2:
            continue
        for existing in clusters:
            if set(existing) & set(members):
                existing[:] = sorted(set(existing) | set(members))
                break
        else:
            clusters.append(members)

    pos = chapter_positions(con, world_id)

    def _ord_of(chapter_id):
        row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                          (chapter_id,)).fetchone()
        return row["ordinal"] if row else None

    for members in clusters:
        ents = {r["id"]: dict(r) for r in con.execute(
            "SELECT id, name, type, summary, clarifier, debut_chapter, "
            "retired_after_chapter FROM entities WHERE id IN (%s)"
            % ",".join("?" * len(members)), members).fetchall()}
        by_name = {e["name"].strip().lower(): e["id"] for e in ents.values()}
        label = " + ".join(e["name"] for e in ents.values())
        id_lines = []
        for e in ents.values():
            aliases = [r["alias"] for r in con.execute(
                "SELECT alias FROM aliases WHERE entity_id=?", (e["id"],)).fetchall()]
            cues = [c for c in (e["summary"], e["clarifier"]) if c]
            cues += [r["body"] for r in con.execute(
                "SELECT body FROM notes WHERE target_kind='entity' AND target_id=? "
                "AND type='disambiguation'", (e["id"],)).fetchall()]
            # The debut anchors the timeline rule: a fact from before this
            # entity first appears cannot be about it; retirement anchors the
            # converse — after the cutoff, nothing new is theirs.
            debut = con.execute(
                "SELECT MIN(c.ordinal) o FROM mentions m JOIN chapters c "
                "ON m.chapter_id=c.id WHERE m.entity_id=?", (e["id"],)).fetchone()
            window = [f"FIRST APPEARS {_ch_label(e['debut_chapter'])}"
                      if e["debut_chapter"] else
                      f"first appears Ch {debut['o']}"
                      if debut and debut["o"] is not None else "never mentioned yet"]
            if e["retired_after_chapter"]:
                o = _ord_of(e["retired_after_chapter"])
                window.append(f"RETIRED after Ch {o}" if o is not None
                              else "RETIRED")
            id_lines.append(f"- {e['name']} ({e['type']}; aliases: "
                            f"{', '.join(aliases) or 'none'}; {'; '.join(window)}): "
                            + (" | ".join(cues) or "no cues recorded"))
        facts = [dict(r) for r in con.execute(
            "SELECT f.id, f.entity_id, f.statement, f.authority, f.chapter_id, "
            "c.ordinal FROM facts f LEFT JOIN chapters c ON f.chapter_id=c.id "
            "WHERE f.status='canon' AND f.entity_id IN (%s) "
            "ORDER BY c.ordinal, f.id" % ",".join("?" * len(members)),
            members).fetchall()]
        if not facts:
            continue
        # A fact held by a retired entity from past its cutoff is mechanically
        # misfiled — the model must place it, and whatever it skips gets
        # flagged below so nothing stays wrong silently.
        violating = {f["id"] for f in facts
                     if outside_window(pos, ents[f["entity_id"]], f["chapter_id"])}
        fact_lines = [
            f"- {f['id']} [{ents[f['entity_id']]['name']}] "
            f"({'Ch %s' % f['ordinal'] if f['ordinal'] is not None else 'no chapter'}) "
            + ("[OUTSIDE ITS OWNER'S LIFE — must be reassigned] "
               if f["id"] in violating else "")
            + f["statement"] for f in facts]
        prompt = OWNERSHIP_PROMPT.format(identities="\n".join(id_lines),
                                         facts="\n".join(fact_lines))
        est = budget.estimate_tokens(prompt) + 400
        allowed, reason = budget.check(con, est, model, overridden)
        if not allowed:
            totals["blocked"] = reason
            break
        # THROUGH THE MATRIX, since 2026-09-05. `ownership` floors at STRICT
        # in `matrix.CALLS` — it moves facts between entities — and that
        # floor had never been applied, because this call resolved nothing.
        data, _res, usage = call_mod.ask(
            con, "ownership", prompt, model=model, run_id=run_id,
            profile=profiles.active(con, world_id))
        by_id = {f["id"]: f for f in facts}
        c = {"label": label, "moved": 0, "proposed": 0, "flagged": 0,
             "skipped": 0, "unplaced": 0}
        touched: set[int] = set()
        handled: set[int] = set()
        for mv in (data.get("moves") or []) if isinstance(data, dict) else []:
            try:
                fid = int(mv.get("fact_id"))
            except (TypeError, ValueError):
                continue
            fact = by_id.get(fid)
            to_id = by_name.get((mv.get("to") or "").strip().lower())
            # Only rulings inside the cluster count; anything else is noise.
            if not fact or not to_id or to_id == fact["entity_id"]:
                continue
            handled.add(fid)
            why = (mv.get("why") or "").strip()[:200] \
                or f"refine judged it belongs to {ents[to_id]['name']}"
            if fact["authority"] == "authorial":
                con.execute(
                    "INSERT INTO flags (kind, detail, entity_id, world_id) "
                    "VALUES ('curated-fact', ?, ?, ?)",
                    (f"Refine judged your authorial fact belongs to "
                     f"{ents[to_id]['name']}: \"{fact['statement'][:140]}\"",
                     fact["entity_id"], world_id))
                c["flagged"] += 1
            elif fact["authority"] == "semi":
                authority_mod.propose(con, world_id, "fact", fid, "move",
                                      proposed=str(to_id), reason=why,
                                      run_id=run_id)
                c["proposed"] += 1
            elif _is_dup_fact(con, to_id, fact["statement"], fact["chapter_id"]):
                # The target already knows this — the source copy is redundant,
                # so propose retiring it instead of leaving it misfiled.
                authority_mod.propose(
                    con, world_id, "fact", fid, "obsolete",
                    reason=f"already recorded on {ents[to_id]['name']}; "
                           f"a duplicate, not a move", run_id=run_id)
                c["skipped"] += 1
            else:
                con.execute("UPDATE facts SET entity_id=? WHERE id=?", (to_id, fid))
                touched.update((fact["entity_id"], to_id))
                c["moved"] += 1
        # Whatever the model skipped among the MUST-move facts still gets a
        # ruling path: a retired entity holding a post-cutoff fact is wrong by
        # definition, and silence must never leave it wrong. Last resort is
        # the Queue with a shared-alias guess; only guess-less or authorial
        # strays fall back to a flag.
        strays = [by_id[fid] for fid in sorted(violating - handled)]
        if strays:
            c["unplaced"] += len(strays)
            _route_unplaced(con, world_id, ents, strays, _ord_of, pos, run_id)
        for eid in touched:
            row = con.execute("SELECT kind FROM pages WHERE entity_id=?",
                              (eid,)).fetchone()
            if not row or row["kind"] == "stub":
                pages_mod.save_page(con, eid, pages_mod.render_stub(con, eid), "stub")
        con.commit()
        c["entity_ids"] = members
        totals["clusters"].append(c)
        for k in ("moved", "proposed", "flagged", "skipped", "unplaced"):
            totals[k] += c[k]

    # A retired FOCUS entity with no name-sharing cluster still must not keep
    # post-cutoff facts — no LLM can place them (there is nowhere obvious to
    # look), so they go straight to the author as a flag.
    clustered = {eid for members in clusters for eid in members}
    for name in focus_names:
        eid = find_entity(con, world_id, name)
        if eid is None or eid in clustered:
            continue
        row = con.execute(
            "SELECT id, name, retired_after_chapter FROM entities WHERE id=?",
            (eid,)).fetchone()
        if not row or not row["retired_after_chapter"]:
            continue
        strays = [dict(f) for f in con.execute(
            "SELECT f.id, f.entity_id, f.statement, f.chapter_id FROM facts f "
            "WHERE f.entity_id=? AND f.status='canon'", (eid,)).fetchall()
            if past_retirement(pos, row["retired_after_chapter"], f["chapter_id"])]
        if strays:
            totals["unplaced"] += len(strays)
            _flag_unplaced(con, world_id, {eid: dict(row)}, strays, _ord_of)
            con.commit()
    return totals


def _route_unplaced(con: sqlite3.Connection, world_id: int, ents: dict,
                    strays: list[dict], ord_of, pos: dict,
                    run_id: int | None) -> None:
    """Last resort for past-retirement strays the model skipped: file a Queue
    MOVE proposal aimed at the best shared-alias guess ("potentially
    Pinklia"), so manual sorting is one Accept/Reject per fact. The guess is
    the cluster-mate present in the fact's own chapter (most mentions there),
    falling back to overall mention weight; successors already retired before
    that chapter don't qualify. Authorial strays and guess-less cases keep
    the flag path — a proposal against locked data would break the authority
    contract, and a proposal needs a destination."""
    from . import authority as authority_mod
    queued = 0
    flags = []
    for f in strays:
        owner = ents[f["entity_id"]]
        guess, best = None, (-1, -1)
        if f.get("authority", "ai") != "authorial":
            for eid, s in ents.items():
                # Only a candidate that was actually alive in that chapter.
                if eid == f["entity_id"] or outside_window(pos, s, f["chapter_id"]):
                    continue
                here = con.execute(
                    "SELECT count FROM mentions WHERE entity_id=? AND chapter_id=?",
                    (eid, f["chapter_id"])).fetchone() if f["chapter_id"] else None
                total = con.execute(
                    "SELECT COALESCE(SUM(count),0) n FROM mentions WHERE entity_id=?",
                    (eid,)).fetchone()["n"]
                key = ((here["count"] if here else 0), total)
                if key > best:
                    best, guess = key, s
        if guess is None:
            flags.append(f)
            continue
        if con.execute("SELECT 1 FROM proposals WHERE target_kind='fact' AND "
                       "target_id=? AND action='move' AND status='pending'",
                       (f["id"],)).fetchone():
            continue   # already waiting on the author; don't reset or recount
        why = (f"refine could not place this fact left on retired "
               f"{owner['name']}; potentially {guess['name']} — shares the name"
               + (" and appears in that chapter" if best[0] > 0 else ""))
        authority_mod.propose(con, world_id, "fact", f["id"], "move",
                              proposed=str(guess["id"]), reason=why[:300],
                              run_id=run_id)
        queued += 1
    if flags:
        _flag_unplaced(con, world_id, ents, flags, ord_of)
    return queued, len(flags)


def route_retirement_strays(con: sqlite3.Connection,
                            world_id: int) -> tuple[int, int]:
    """The refine ownership stage's last-resort routing, run mechanically over
    the WHOLE world — no LLM: every retired entity's post-cutoff facts become
    Queue move proposals aimed at the shared-alias guess, or flags when there
    is no guess. Returns (queued, flagged)."""
    pos = chapter_positions(con, world_id)

    def _ord_of(cid):
        row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                          (cid,)).fetchone()
        return row["ordinal"] if row else None

    queued = flagged = 0
    for r in con.execute(
        "SELECT id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE world_id=? AND (retired_after_chapter IS NOT NULL "
        "OR debut_chapter IS NOT NULL) AND status != 'obsolete'",
            (world_id,)).fetchall():
        strays = [dict(f) for f in con.execute(
            "SELECT id, entity_id, statement, authority, chapter_id FROM facts "
            "WHERE entity_id=? AND status='canon'", (r["id"],)).fetchall()
            if outside_window(pos, r, f["chapter_id"])]
        if not strays:
            continue
        members = name_cluster(con, world_id, r["id"])
        ents = {e["id"]: dict(e) for e in con.execute(
            "SELECT id, name, type, summary, clarifier, debut_chapter, "
            "retired_after_chapter FROM entities WHERE id IN (%s)"
            % ",".join("?" * len(members)), members).fetchall()}
        q, fl = _route_unplaced(con, world_id, ents, strays, _ord_of, pos, None)
        queued += q
        flagged += fl
    con.commit()
    return queued, flagged


def world_cleanup(con: sqlite3.Connection, world_id: int) -> dict:
    """Every MECHANICAL cleanup in one pass — pure Python, zero LLM calls,
    and nothing destructive happens without the Queue: duplicate facts and
    retirement strays become proposals; only alias hygiene and relationship
    consolidation (both reversible bookkeeping with authority-safe keepers)
    apply directly. Alias hygiene runs first so everything downstream sees
    clean names; the mention index and stubs rebuild last."""
    from . import authority as authority_mod
    from . import grouping as grouping_mod
    from . import linter as linter_mod
    from . import mentions as mentions_mod
    from . import pages as pages_mod
    from . import terminology as terminology_mod
    stats = {}
    # Before anything proposes: rulings made before the memory existed still
    # count, so the sweep below never re-asks a settled question.
    authority_mod.remember_resolved_dedups(con, world_id)
    stats["alias_dupes"] = db.dedupe_aliases(con)
    stats["aliases_auto"] = approve_safe_aliases(con, world_id)
    stats["rel_merged"] = consolidate_relationships(con, world_id)
    stats["cross_type_rels"] = prune_cross_type_relationships(con, world_id)
    gstats = grouping_mod.consolidate_groups(con, world_id)
    stats["groups_merged"] = gstats["merged"]
    stats["groups_dropped"] = gstats["dropped"]
    entity_ids = [r["id"] for r in con.execute(
        "SELECT id FROM entities WHERE world_id=? AND status != "
        "'obsolete'", (world_id,)).fetchall()]
    stats["dup_pairs"] = file_duplicate_proposals(con, world_id, entity_ids)
    stats["strays_queued"], stats["strays_flagged"] = \
        route_retirement_strays(con, world_id)
    stats["drift_flags"] = terminology_mod.flag_drift(con, world_id)
    # House style on text this app wrote: dashes are mechanical, so pages
    # written before the generator started fixing them get fixed here. Runs
    # before the flag recheck so the 'page failed lint' flags it settles are
    # cleared in the same sweep.
    stats["dashes_fixed"] = linter_mod.sweep(con, world_id)
    # The same per-entity routine the Sort out button uses, with ask=False so a
    # world sweep stays mechanical and free: no call per duplicate candidate
    # across a hundred entities. The button is where the judged checks live.
    from . import consolidate as consolidate_mod
    holes = orphans = 0
    for eid in entity_ids:
        s = consolidate_mod.sort_out_entity(con, None, eid, "", False, ask=False)
        holes += s.get("extraction_holes", 0) + s.get("stale_chapters", 0)
        orphans += s.get("orphans", 0)
    stats["extraction_holes"] = holes
    stats["orphans_cleared"] = orphans
    # Flags are conditions, not history: drop the ones whose condition the
    # passes above (or the author) already settled.
    from . import flagcheck
    stats["flags_resolved"] = sum(flagcheck.recheck(con, world_id).values())
    # Last: proposals whose target the passes above just retired can never be
    # ruled on, so they stop counting against the author.
    stats["moot_proposals"] = authority_mod.prune_moot(con, world_id)
    mentions_mod.reindex_world(con, world_id)
    pages_mod.refresh_stubs(con, world_id)
    return stats


def _flag_unplaced(con: sqlite3.Connection, world_id: int, ents: dict,
                   strays: list[dict], ord_of) -> None:
    """One flag per retired owner summarizing its unplaceable post-cutoff
    facts. Deduped on detail, like the terminology flags."""
    by_owner: dict[int, list[dict]] = {}
    for f in strays:
        by_owner.setdefault(f["entity_id"], []).append(f)
    for owner_id, fs in by_owner.items():
        owner = ents[owner_id]
        window = []
        if owner.get("debut_chapter"):
            window.append(f"first appears Ch {ord_of(owner['debut_chapter'])}")
        if owner.get("retired_after_chapter"):
            window.append(f"retired after Ch {ord_of(owner['retired_after_chapter'])}")
        detail = (f"{owner['name']} ({', '.join(window)}) still holds "
                  f"{len(fs)} fact{'' if len(fs) == 1 else 's'} from outside "
                  f"that window which refine could not place — rule on their "
                  f"owners (first: \"{fs[0]['statement'][:100]}\")")
        if con.execute("SELECT 1 FROM flags WHERE world_id=? AND kind='continuity' "
                       "AND detail=? AND status='open'",
                       (world_id, detail)).fetchone():
            continue
        con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) "
                    "VALUES ('continuity', ?, ?, ?)", (detail, owner_id, world_id))


_AUTH_RANK = {"authorial": 2, "semi": 1, "ai": 0}

def safe_alias(entity_name: str, alias: str) -> bool:
    """Mechanically-safe alias: a case, possessive, or token-subset variant of
    the entity's own name ("Barney Junior" ← "Junior", "Julia's" → "Julia").
    Anything else is a genuinely new name and needs the author's ruling."""
    def toks(s: str) -> set[str]:
        return {_stem(w) for w in _re.findall(r"[a-z']+", s.lower())} - {""}

    a, n = toks(alias), toks(entity_name)
    if not a or not n:
        return False
    return a <= n or n <= a


def approve_safe_aliases(con: sqlite3.Connection, world_id: int) -> int:
    """Auto-approve the mechanical variants; everything else stays pending for
    the Queue's alias triage. Returns how many were approved."""
    n = 0
    for r in con.execute(
        "SELECT a.id AS rid, a.alias, e.name FROM aliases a "
        "JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=? AND a.approved=0", (world_id,)).fetchall():
        if safe_alias(r["name"], r["alias"]):
            con.execute("UPDATE aliases SET approved=1 WHERE id=?", (r["rid"],))
            n += 1
    con.commit()
    return n


# The one relationship vocabulary. Free-text types from small local models
# ("uneasy ally", "watcher/restrictor") are what multiplied relationship rows:
# UNIQUE(a, b, type) treats every rewording as a brand-new relationship.
REL_TYPES = ("romantic", "family", "enemy", "rival", "ally")


def normalize_rel_type(raw: str) -> tuple[str, str]:
    """Map a model's free-text relationship type onto the fixed vocabulary.
    Returns (type, leftover): "uneasy ally" -> ("ally", "uneasy ally"),
    "family" -> ("family", ""), "watcher/restrictor" -> ("other",
    "watcher/restrictor") — the flavor survives as a note, never as a type."""
    low = (raw or "").strip().lower()
    for t in REL_TYPES:
        if t in low:
            return t, ("" if low == t else low[:60])
    return "other", ("" if low in ("", "other") else low[:60])


def consolidate_relationships(con: sqlite3.Connection, world_id: int) -> int:
    """Mechanical one-row-per-pair-PER-TYPE enforcement over EXISTING data:
    scans used to add a fresh row per reworded type, so a pair could hold
    seven. Keeps the best row of each group (authority first, then a
    refinement-written overview, then age), folds the losers' distinct types
    into its note, and deletes only ai-authored losers — an author-curated row
    is never removed. Returns how many rows were merged away.

    PER TYPE, since 2026-08-31, his ruling: the group is the pair plus the
    CANONICAL type, not the pair alone. The rewordings this was written for
    ("uneasy ally", "ally", "watcher/restrictor") all normalise to the same
    canonical type and still collapse to one row. What no longer collapses is
    a pair genuinely holding two DIFFERENT ties - `ally` and `family` - which
    the rebuilt schema allows on purpose: its uniqueness is
    UNIQUE(entity_a, entity_b, type). This pass runs at the end of every scan
    now, so the old rule would have quietly deleted one of the two each time.
    """
    pairs: dict[tuple, list[dict]] = {}
    for r in con.execute(
        "SELECT r.* FROM relationships r JOIN entities e ON r.entity_a=e.id "
        "WHERE e.world_id=?", (world_id,)).fetchall():
        key = (r["entity_a"], r["entity_b"], normalize_rel_type(r["type"])[0])
        pairs.setdefault(key, []).append(dict(r))
    merged = 0
    for rows in pairs.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r: (-_AUTH_RANK.get(r["authority"], 0),
                                 0 if r["overview"] else 1, r["id"]))
        keeper = rows[0]
        extras, gone = [], []
        for loser in rows[1:]:
            if loser["authority"] != "ai":
                continue
            t, leftover = normalize_rel_type(loser["type"])
            for flavor in (t if t != "other" else "", leftover):
                if flavor and flavor != keeper["type"] \
                        and flavor not in (keeper["note"] or "") \
                        and flavor not in extras:
                    extras.append(flavor)
            gone.append(loser["id"])
        if not gone:
            continue
        if extras:
            addon = "also recorded: " + ", ".join(extras[:4])
            note = (keeper["note"] + "; " + addon) if keeper["note"] else addon
            con.execute("UPDATE relationships SET note=? WHERE id=?",
                        (note[:200], keeper["id"]))
        con.execute("DELETE FROM relationships WHERE id IN (%s)"
                    % ",".join("?" * len(gone)), gone)
        merged += len(gone)
    con.commit()
    return merged


def find_duplicate_facts(con: sqlite3.Connection,
                         entity_ids: list[int],
                         include_unruled: bool = False) -> list[dict]:
    """Mechanical duplicate detection, no LLM: GROUP canon facts of the SAME
    entity that restate each other (fact_similarity with the same-chapter
    leniency). Greedy over (authority, age): the best-established fact anchors
    a group and every later restatement joins it, so three-plus repeats stay
    ONE group with one ruling rather than several two-way pairs that fight
    over the same keeper. Members that are authorial never join — the author
    wrote those on purpose.
    Returns [{keeper, members: [ids, keeper first], statements: {id: text},
    score, entity_id}] for groups of two or more."""
    groups = []
    for eid in entity_ids:
        # CANON ONLY BY DEFAULT, because the world sweep is tidying a settled
        # record and a provisional row is already on its way to him.
        #
        # `include_unruled` exists for the one caller that needs the opposite:
        # a REFINE has just written ninety provisional facts, and the whole
        # point of its duplicate stage is to say which of them restate what is
        # already there. Canon-only made that stage blind to every fact the run
        # had just created -- measured on his run 11, which produced 90 new
        # facts, 19 real duplicate groups on the entity, and filed NOTHING.
        # His report: "repeating facts that already exist ... not properly
        # judging and combining them itself before suggesting them".
        facts = [dict(r) for r in con.execute(
            "SELECT id, statement, authority, chapter_id FROM facts "
            "WHERE entity_id=? AND (status='canon' OR (? AND "
            "status='provisional'))", (eid, 1 if include_unruled else 0)
        ).fetchall()]
        facts.sort(key=lambda f: (-_AUTH_RANK.get(f["authority"], 0), f["id"]))
        # Pairs the author has already ruled can coexist never regroup — a
        # ruling has to stick, or every cleanup re-asks the same question.
        ok_pairs: set[tuple[int, int]] = set()
        if facts:
            q = ",".join("?" * len(facts))
            fids = [f["id"] for f in facts]
            ok_pairs = {(r["fact_a"], r["fact_b"]) for r in con.execute(
                f"SELECT fact_a, fact_b FROM dedup_ok WHERE fact_a IN ({q})",
                fids).fetchall()}
        anchors: list[dict] = []
        joined: dict[int, list[dict]] = {}
        best: dict[int, float] = {}
        for f in facts:
            hit = None
            for k in anchors:
                if (min(f["id"], k["id"]), max(f["id"], k["id"])) in ok_pairs:
                    continue
                same_ch = (f["chapter_id"] is not None
                           and f["chapter_id"] == k["chapter_id"])
                score = fact_similarity(f["statement"], k["statement"])
                if score >= (SWEEP_SAME_CH if same_ch else SWEEP_CROSS_CH):
                    hit = (k, score)
                    break
            if hit is None:
                anchors.append(f)
            elif f["authority"] != "authorial":
                joined.setdefault(hit[0]["id"], []).append(f)
                best[hit[0]["id"]] = max(best.get(hit[0]["id"], 0), hit[1])
        for anchor in anchors:
            mates = joined.get(anchor["id"])
            if not mates:
                continue
            members = [anchor] + mates
            groups.append({
                "keeper": anchor["id"],
                "members": [m["id"] for m in members],
                "statements": {m["id"]: m["statement"] for m in members},
                "score": round(best[anchor["id"]], 2), "entity_id": eid})
    return groups


def file_duplicate_proposals(con: sqlite3.Connection, world_id: int,
                             entity_ids: list[int],
                             run_id: int | None = None,
                             include_unruled: bool = False) -> int:
    """The approval path for duplicates: every detected GROUP becomes one
    Queue 'dedup' proposal (target = the computed keeper, proposed = every
    member id), so the author picks which wording survives — two or ten — and
    accepting retires the rest. Nothing is deleted without a ruling.
    Returns the number filed."""
    from . import authority as authority_mod
    filed = 0
    for g in find_duplicate_facts(con, entity_ids,
                                  include_unruled=include_unruled):
        # A group already waiting in the Queue stays as it is — re-filing
        # would reset it and make every rerun report old work as new.
        q = ",".join("?" * len(g["members"]))
        if con.execute(
            f"SELECT 1 FROM proposals WHERE target_kind='fact' AND "
            f"action='dedup' AND status='pending' AND target_id IN ({q})",
                g["members"]).fetchone():
            continue
        n = len(g["members"])
        authority_mod.propose(
            con, world_id, "fact", g["keeper"], "dedup",
            proposed=",".join(str(i) for i in g["members"]),
            reason=(f"mechanical duplicate — {n} facts restate each other "
                    f"({int(g['score'] * 100)}% closest match)"),
            run_id=run_id)
        filed += 1
    con.commit()
    return filed


def extract_chapter(con: sqlite3.Connection, run_id: int, world_id: int, story_id: int,
                    chapter_id: int, chapter_title: str, text: str, is_excerpt: bool,
                    model: str, overridden: bool, focus: list[str] | None = None) -> dict:
    """One chapter, one call. Records real token usage; returns apply stats."""
    # Scene markers always: attribution stays per-scene (the Ch 36 problem),
    # and the token cost of the markers is negligible.
    if not is_excerpt:
        text = mark_scenes(text)
    prompt = build_prompt(con, world_id, chapter_title, text, is_excerpt, focus,
                          story_id=story_id, chapter_id=chapter_id)
    data, _res, usage = call_mod.ask(
        con, "extract", prompt, model=model, run_id=run_id,
        chapter_id=chapter_id, profile=profiles.active(con, world_id))
    if not isinstance(data, dict):
        raise ai.ClaudeError("extraction returned a non-object")
    stats = apply_extraction(con, world_id, story_id, chapter_id, data, model)
    con.execute("UPDATE chapters SET last_extracted_hash=content_hash WHERE id=?", (chapter_id,))
    con.commit()
    return {"stats": stats, "input_tokens": usage["input_tokens"],
            "output_tokens": usage["output_tokens"],
            "log_name": usage.get("log_name")}
