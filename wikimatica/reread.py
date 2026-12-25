"""Reset one kind of the record and read it again.

HIS ASK, 2026-09-04: *"We need a 'reset and reread everything' button in the
UI, so Clean slate accessible from UI for any specific set of features that
can be reread (so you can do a new model to test)."*

WHY THIS IS NOT A RESCAN. A scan reads a chapter for all six kinds at once
and skips chapters it has already read. Tuning one thing - a new model, a
changed ask, a new door guard - needs the opposite: throw away ONE kind
across the whole book and ask again, leaving everything else exactly where it
is. On his record the thread ask changed four times in a day and the only way
to see the difference was a three-hour rescan of everything.

THE COST IS ONE CALL PER CHAPTER PER KIND, because `_pack` groups by kind and
a single-kind read is a single call. Fifty chapters of threads is fifty calls
and about eight minutes on his own machine, against 198 minutes for the scan
that produced them.

ENTITIES ARE NOT ON THE LIST, and that is a ruling rather than an omission.
Every other kind hangs off an entity by foreign key - facts, aliases,
relationships, mentions, pages - so "reset the entities" is not a kind being
re-read, it is the world being emptied. That button exists already, on the
world screen, with the confirmations such a thing needs.
"""
import sqlite3

from . import db_next, runlog

NL = chr(10)

# WHAT CAN BE THROWN AWAY AND ASKED AGAIN, in his words.
#
# `scope` is how the kind reaches a world - each one differs, and getting it
# wrong empties another book on the same shelf, so they are written out per
# kind rather than inferred. `cite` is the `citations.target_kind` its
# evidence is filed under; a kind whose rows go and whose citations stay
# leaves the record pointing at nothing.
RESETTABLE = {
    "facts": {
        "label": "Facts",
        "help": "Every fact the model recorded, and the citations behind them.",
        "table": "facts",
        "cite": "fact",
        "scope": ("SELECT id FROM facts WHERE entity_id IN "
                  "(SELECT id FROM entities WHERE world_id=?)"),
    },
    "events": {
        "label": "Events",
        "help": "Everything the record says HAPPENED, chapter by chapter.",
        "table": "events",
        "cite": "event",
        "scope": ("SELECT ev.id FROM events ev JOIN stories s "
                  "ON ev.story_id=s.id WHERE s.world_id=?"),
    },
    "relationships": {
        "label": "Relationships",
        "help": "How the cast stand to each other.",
        "table": "relationships",
        "cite": "relationship",
        "scope": ("SELECT r.id FROM relationships r JOIN entities e "
                  "ON r.entity_a=e.id WHERE e.world_id=?"),
    },
    "threads": {
        "label": "Plot threads",
        "help": "The open questions, and what the book answered.",
        "table": "threads",
        "cite": "thread",
        "scope": ("SELECT t.id FROM threads t JOIN stories s "
                  "ON t.story_id=s.id WHERE s.world_id=?"),
    },
    "aliases": {
        "label": "Other names",
        "help": "Nicknames, titles, shortenings and misspellings.",
        "table": "aliases",
        "cite": "",
        "scope": ("SELECT id FROM aliases WHERE entity_id IN "
                  "(SELECT id FROM entities WHERE world_id=?)"),
    },
}


def offered() -> list[tuple]:
    """`[(key, label, help)]` for the screen, in the order they are read."""
    return [(k, v["label"], v["help"]) for k, v in RESETTABLE.items()]


def clean(kinds) -> list[str]:
    """The kinds in this request that are real, in declaration order.

    Never raises: a form is untrusted, and a name nothing declares is a
    missing feature rather than an error.
    """
    want = {str(k).strip() for k in (kinds or [])}
    return [k for k in RESETTABLE if k in want]


def counts(con: sqlite3.Connection, world_id: int) -> dict[str, int]:
    """How many rows of each kind this world holds, for the screen.

    His rule: a button that throws something away says how much.
    """
    out = {}
    for key, spec in RESETTABLE.items():
        try:
            out[key] = con.execute(
                f"SELECT COUNT(*) n FROM ({spec['scope']})",
                (world_id,)).fetchone()["n"]
        except sqlite3.Error:
            out[key] = 0
    return out


def wipe(con: sqlite3.Connection, world_id: int, kinds) -> dict[str, int]:
    """Throw away every row of these kinds in this world. Returns the counts.

    FOUR THINGS GO, not one. A kind's rows are the obvious half; its
    CITATIONS, the PROPOSALS waiting on it and the progress marks that would
    make a re-read skip the chapter are the half that turns a clean slate
    into a haunted one - the record would point at deleted rows, the queue
    would offer cards about them, and the reader would be asked nothing
    because a chapter still said it had answered.
    """
    done: dict[str, int] = {}
    for key in clean(kinds):
        spec = RESETTABLE[key]
        ids = [r["id"] for r in con.execute(spec["scope"], (world_id,))]
        done[key] = len(ids)
        if not ids:
            continue
        marks = ",".join("?" * len(ids))
        if spec["cite"]:
            con.execute(
                f"DELETE FROM citations WHERE target_kind=? AND target_id IN "
                f"({marks})", (spec["cite"], *ids))
        con.execute(
            f"DELETE FROM proposals WHERE target_kind=? AND target_id IN "
            f"({marks})", (spec["cite"] or key, *ids))
        con.execute(f"DELETE FROM {spec['table']} WHERE id IN ({marks})", ids)
    if done:
        # THE PROGRESS MARKS, so the re-read actually asks. `_resume_from`
        # reads `kinds_done` off a partial chapter and skips whatever is
        # listed - which after a wipe is a chapter saying it has already
        # answered for rows that no longer exist.
        _forget_progress(con, world_id, list(done))
    con.commit()
    return done


def _forget_progress(con: sqlite3.Connection, world_id: int,
                     kinds: list[str]) -> None:
    """Drop these kinds from every partial chapter mark in this world."""
    rows = con.execute(
        "SELECT cp.rowid AS rid, cp.kinds_done FROM chapter_progress cp "
        "JOIN chapters c ON c.id=cp.chapter_id JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (world_id,)).fetchall()
    drop = set(kinds)
    for r in rows:
        left = [k for k in (r["kinds_done"] or "").split(",")
                if k and k not in drop]
        con.execute("UPDATE chapter_progress SET kinds_done=? WHERE rowid=?",
                    (",".join(left), r["rid"]))


def chapters_to_read(con: sqlite3.Connection, world_id: int) -> list[int]:
    """Every chapter this world has ALREADY READ, in reading order.

    A re-read re-reads what was read. A chapter the scan never reached is not
    part of this - offering it here would turn a tuning pass into a scan of
    the rest of the book at the same button, which is a different decision
    with a different cost.
    """
    return [r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? AND "
        "c.last_extracted_hash IS NOT NULL AND c.text IS NOT NULL AND "
        "c.text != '' ORDER BY w.ord, c.ordinal", (world_id,))]


def run(con: sqlite3.Connection, world_id: int, kinds, *, model: str = "",
        provider=None, profile: str = "", overrides: dict | None = None,
        run_id: int | None = None, stop=None, say=None,
        progress=None) -> dict:
    """Wipe these kinds, then read every already-read chapter for them alone.

    ONE JOB, TWO HALVES, and the wipe commits before the first call so a run
    stopped halfway leaves a partly-rebuilt kind rather than the old rows and
    the new ones side by side.
    """
    from . import scan

    say = say or (lambda *a, **k: None)
    picked = clean(kinds)
    if not picked:
        return {"wiped": {}, "chapters": 0}
    names = ", ".join(RESETTABLE[k]["label"].lower() for k in picked)
    gone = wipe(con, world_id, picked)
    cleared = ", ".join(f"{n} {RESETTABLE[k]['label'].lower()}"
                        for k, n in gone.items())
    say(f"Cleared {cleared or 'nothing'}.", runlog.HEADLINE)
    ids = chapters_to_read(con, world_id)
    say(f"Reading {len(ids)} chapter(s) again for {names} alone.",
        runlog.HEADLINE)
    out = scan.run(con, world_id, ids, model=model, provider=provider,
                   profile=profile, overrides=overrides, run_id=run_id,
                   stop=stop, progress=progress, kinds=tuple(picked))
    out["wiped"] = gone
    return out
