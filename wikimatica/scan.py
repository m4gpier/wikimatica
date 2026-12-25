"""One scan, on the rebuilt record — the loop, with no opinion about who calls it.

Lifted out of `scripts/scan_next.py` when the scan needed a UI as well as a
command. Two copies of this loop would drift, and the half that drifted would
be the one nobody ran that week.

WHAT A SCAN IS, in order: read a chapter, put everything the model says through
`intake`'s guarded door, stop if the review gate holds, and sweep once at the
end. Each of those lives in its own module; this is only the sequence.

THE PROFILE IS A REAL LAYER HERE. It was not, until 2026-08-30: the script
resolved every call with no profile at all, so the picker in the UI changed
nothing about a scan. Every call in this module passes `scopes`.
"""
import re
import sqlite3
import time
from pathlib import Path

from . import (anchors, call, census, confidence, db, db_next, extract,
               matrix, oversight, profiles, runlog)

_JUST_A_NUMBER = re.compile(r"^(chapter|ch\.?)\s*\d+$", re.I)


def chapters_of(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Every chapter in the world, in reading order, with what it has already
    produced — so a screen can offer them and say which are already scanned."""
    rows = con.execute(
        "SELECT c.id, c.ordinal, c.label, c.title, LENGTH(c.text) AS chars "
        "FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
        "AND c.role != 'excluded' "
        "ORDER BY c.ordinal", (world_id,)).fetchall()
    out = []
    for r in rows:
        done = con.execute(
            "SELECT COUNT(DISTINCT ct.target_id) n FROM citations ct "
            "JOIN sentences sn ON sn.id=ct.sentence_id "
            "WHERE sn.source_kind='chapter' AND sn.source_id=?",
            (r["id"],)).fetchone()["n"]
        out.append({**dict(r), "title": r["title"] or f"Chapter {db.chapter_no(r)}",
                    "rows": done})
    return out


# --------------------------------------------------------------------------
# Carrying the manuscripts across
# --------------------------------------------------------------------------
MANUSCRIPT_TABLES = ("worlds", "stories", "works", "chapters",
                     # THE WORLD'S OWN VOCABULARY IS AUTHORIAL, not model
                     # output, so it crosses over with the text. Monster Girls
                     # keeps `skill` and had 38 entities under it; without
                     # this the rebuilt record does not offer that word at
                     # all, and every skill is filed as a `concept` - which is
                     # the bucket the type check exists to empty.
                     "entity_types",
                     # WHAT HE TYPED ABOUT HIS OWN WORLD. Notes were left out
                     # of the first carry, so an updated install kept its
                     # manuscripts and lost every note written into the app
                     # (found 2026-12-25, updating a real 0.3.0 install).
                     "notes")

# Where the earlier record's portraits are moved to, inside portraits/.
EARLIER_PORTRAITS = "earlier"


def carried(new_con: sqlite3.Connection, world_id: int) -> bool:
    return bool(new_con.execute("SELECT 1 FROM chapters c "
                                "JOIN works w ON c.work_id=w.id "
                                "JOIN stories s ON w.story_id=s.id "
                                "WHERE s.world_id=? LIMIT 1",
                                (world_id,)).fetchone())


def _legacy_connect(src: Path | None = None) -> sqlite3.Connection:
    """The EARLIER database, opened READ-ONLY - it is the one file an update
    must never touch, and mode=ro makes that a guarantee rather than a habit."""
    from . import db as olddb
    path = Path(src) if src else olddb.LEGACY_DB_PATH
    if not path.exists():
        raise ValueError(f"no earlier database at {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def carry_manuscripts(world_id: int, src: Path | None = None) -> dict:
    """Copy one world's TEXT from the old database to the rebuilt one.

    THE FIRST HALF OF THE TRANSITION, and deliberately the only half that is
    mechanical. What moves is what the author wrote - worlds, stories, works,
    chapters, notes - and nothing that a model produced: no entities, no
    facts, no articles. Those are what the new scan is FOR, and copying the
    old ones across would import exactly the duplication and drift this
    rebuild exists to end.

    IDS ARE PRESERVED. The two databases then agree about which chapter is
    which, so a run against either can be compared with the other - which is
    the whole point of doing this before the numbers are tuned. It is also
    why the carry-over screen only offers this into an EMPTY record: a live
    database that has minted its own ids would collide with these, and the
    upserts below would overwrite the wrong world's text.

    THE OLD SIDE IS THE LEGACY FILE, NAMED EXPLICITLY (2026-09-09). This used
    to call `db.connect()`, which was right until the cutover repointed
    `db.DB_PATH` at the rebuilt file - after which "old" and "new" were the
    same database and the carry copied a world onto itself.

    Idempotent: re-running it refreshes the text of chapters that changed and
    leaves everything else alone. It never deletes, because the rebuilt record
    may already carry sentences and citations against these ids.
    """
    from . import db_next as dn
    old = _legacy_connect(src)
    new = dn.connect()
    moved = {t: 0 for t in MANUSCRIPT_TABLES}
    try:
        w = old.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
        if w is None:
            raise ValueError(f"no world {world_id} in the old database")
        new.execute(
            "INSERT INTO worlds (id, name, source_folder, tone, created_at) "
            "VALUES (?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
            "source_folder=excluded.source_folder, tone=excluded.tone",
            (w["id"], w["name"], w["source_folder"], w["tone"],
             w["created_at"] if "created_at" in w.keys() else time.time()))
        moved["worlds"] = 1

        # His own kinds, by KEY rather than by id: the rebuilt file may
        # already carry one he made there, and `UNIQUE(world_id, key)` is what
        # decides whether these are the same kind. The label and colour follow
        # the old record, because that is where he set them.
        for t in old.execute("SELECT key, label, color FROM entity_types "
                             "WHERE world_id=?", (world_id,)):
            new.execute(
                "INSERT INTO entity_types (world_id, key, label, color) "
                "VALUES (?,?,?,?) ON CONFLICT(world_id, key) DO UPDATE SET "
                "label=excluded.label, color=excluded.color",
                (world_id, t["key"], t["label"], t["color"]))
            moved["entity_types"] += 1

        # `time_base_chapter` points at a CHAPTER, which does not exist yet -
        # stories are inserted before the works and chapters beneath them. It
        # is set in a second pass at the end rather than by deferring the
        # foreign key, because a deferred key that fails fails at COMMIT, with
        # nothing left to say which row caused it.
        base: list[tuple] = []
        for s in old.execute("SELECT * FROM stories WHERE world_id=?",
                             (world_id,)):
            if s["time_base_chapter"]:
                base.append((s["time_base_chapter"], s["id"]))
            new.execute(
                "INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
                "ord=excluded.ord, sub=excluded.sub, timeline=excluded.timeline",
                (s["id"], s["world_id"], s["name"], s["ord"], s["sub"],
                 s["timeline"]))
            moved["stories"] += 1
            for k in old.execute("SELECT * FROM works WHERE story_id=?",
                                 (s["id"],)):
                new.execute(
                    "INSERT INTO works (id, story_id, title, source_path, ord, "
                    "content_hash) VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET title=excluded.title, "
                    "source_path=excluded.source_path, ord=excluded.ord, "
                    "content_hash=excluded.content_hash",
                    (k["id"], k["story_id"], k["title"], k["source_path"],
                     k["ord"], k["content_hash"]))
                moved["works"] += 1
                for c in old.execute("SELECT * FROM chapters WHERE work_id=?",
                                     (k["id"],)):
                    # `last_extracted_hash` is NOT carried: what the OLD
                    # pipeline extracted says nothing about what the new one
                    # has, and copying it would mark every chapter as already
                    # done on a record that has never seen them.
                    new.execute(
                        "INSERT INTO chapters (id, work_id, ordinal, title, "
                        "text, content_hash, story_day, story_day_curated) "
                        "VALUES (?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET title=excluded.title, "
                        "text=excluded.text, content_hash=excluded.content_hash, "
                        "story_day=excluded.story_day, "
                        "story_day_curated=excluded.story_day_curated",
                        (c["id"], c["work_id"], c["ordinal"], c["title"],
                         c["text"], c["content_hash"], c["story_day"],
                         c["story_day_curated"]))
                    moved["chapters"] += 1
        # Now the chapters exist, so the story clock can point at one.
        for chapter_id, story_id in base:
            if new.execute("SELECT 1 FROM chapters WHERE id=?",
                           (chapter_id,)).fetchone():
                new.execute("UPDATE stories SET time_base_chapter=? WHERE id=?",
                            (chapter_id, story_id))
        moved["notes"] = _carry_notes(old, new, world_id)
        new.commit()
    finally:
        old.close()
        new.close()
    return moved


def _carry_notes(old: sqlite3.Connection, new: sqlite3.Connection,
                 world_id: int) -> int:
    """The author's notes, across and UNFILED. Returns how many crossed.

    A note filed under an entity pointed at it by number, and that entity is
    not carried - the scan mints its own numbers from 1. Kept as it was, the
    note would attach itself to whichever new entity landed on the old
    number. So the target is cleared, and where the note does not already
    name what it was about, that name is put in front of it: "Left-handed"
    filed under Tobin Hale means nothing on its own.

    An unfiled note reaches no prompt (every reader of this table asks for
    `target_kind='entity'`), so nothing here can leak into an article before
    he files it again. A note already in the live record is never
    overwritten.
    """
    try:
        rows = old.execute("SELECT * FROM notes WHERE world_id=?",
                           (world_id,)).fetchall()
        names = {r["id"]: r["name"] for r in old.execute(
            "SELECT id, name FROM entities WHERE world_id=?", (world_id,))}
    except sqlite3.OperationalError:
        return 0                    # a file from before notes existed
    n = 0
    for r in rows:
        body = r["body"] or ""
        about = names.get(r["target_id"]) if r["target_kind"] == "entity" \
            else None
        if about and about.lower() not in body.lower():
            body = f"{about}: {body}"
        cur = new.execute(
            "INSERT INTO notes (id, world_id, type, body, created_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (r["id"], world_id, r["type"], body,
             r["created_at"] or time.time()))
        n += cur.rowcount
    return n


def earlier_portraits(con: sqlite3.Connection) -> list:
    """Portrait files the earlier record left in portraits/, oldest name first.

    TWO GUARDS, and each one alone is enough to answer "none":

      * the live record holds NO ENTITY. A portrait belongs to an entity by
        number, so once there is one, a file in that folder may be its
        portrait and is not this function's to call "earlier". A stale tab
        answering the carry question a second time finds nothing to move.
      * the portraits folder sits beside the live database - the same guard
        as `carry_pending`, for the same reason: a test on a temp database
        must never be handed the real folder to move things out of.
    """
    from . import db as olddb, web
    if con.execute("SELECT 1 FROM entities LIMIT 1").fetchone():
        return []
    folder = Path(web.PORTRAITS_DIR)
    if folder.parent != Path(olddb.DB_PATH).parent or not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file())


def set_aside_portraits(con: sqlite3.Connection) -> int:
    """Move the earlier record's portraits into portraits/earlier/.

    A PORTRAIT IS A FILE NAMED FOR ITS ENTITY'S NUMBER, and the new record
    starts numbering at 1. Left where they were, the old protagonist's face
    would appear on whichever entity the first scan happened to create first,
    in the app and on a published website. Found 2026-12-25 by updating a
    real 0.3.0 install. Nothing is deleted: the files keep their names and
    sit one folder down, and each is added to its entity again by hand.

    Called on either answer to the carry question, because a fresh start
    reuses the numbers just the same. Returns how many moved.
    """
    files = earlier_portraits(con)
    if not files:
        return 0
    dest = files[0].parent / EARLIER_PORTRAITS
    dest.mkdir(exist_ok=True)
    for p in files:
        target, n = dest / p.name, 1
        while target.exists():
            target = dest / f"{p.stem}-{n}{p.suffix}"
            n += 1
        p.rename(target)
    return len(files)


def legacy_worlds(src: Path | None = None) -> list[dict]:
    """What the earlier database holds, for the carry-over screen.

    Read-only, and shaped for the decision: what crosses (stories, chapters)
    and what stays behind (entities, facts - the model's output, rebuilt by
    scanning). An absent file is an empty list, not an error, because the
    caller's question is "is there anything to carry".
    """
    from . import db as olddb
    path = Path(src) if src else olddb.LEGACY_DB_PATH
    if not path.exists():
        return []
    old = _legacy_connect(path)
    try:
        out = []

        def notes_in(world_id) -> int:
            try:
                return old.execute("SELECT COUNT(*) FROM notes WHERE "
                                   "world_id=?", (world_id,)).fetchone()[0]
            except sqlite3.OperationalError:
                return 0

        for w in old.execute("SELECT id, name FROM worlds ORDER BY name"):
            n = lambda q, a: old.execute(q, a).fetchone()[0]  # noqa: E731
            out.append({
                "id": w["id"], "name": w["name"],
                "notes": notes_in(w["id"]),
                "stories": n("SELECT COUNT(*) FROM stories WHERE world_id=?",
                             (w["id"],)),
                "chapters": n(
                    "SELECT COUNT(*) FROM chapters c "
                    "JOIN works k ON c.work_id=k.id "
                    "JOIN stories s ON k.story_id=s.id WHERE s.world_id=?",
                    (w["id"],)),
                "entities": n("SELECT COUNT(*) FROM entities WHERE world_id=?",
                              (w["id"],)),
                "facts": n(
                    "SELECT COUNT(*) FROM facts f "
                    "JOIN entities e ON f.entity_id=e.id WHERE e.world_id=?",
                    (w["id"],)),
            })
        return out
    except sqlite3.OperationalError:
        # A file that is not a Wikimatica database (or predates these tables)
        # has nothing to carry. Saying so beats a stack trace.
        return []
    finally:
        old.close()


def carry_settings(new_con: sqlite3.Connection, src: Path | None = None) -> int:
    """Copy the earlier install's settings, the legacy value winning.

    This is the author's own configuration (backend, models, budget mode,
    `setup_done`), not model output, so it crosses like the manuscripts do:
    an updating install should not have to redo the wizard it already went
    through. THE LEGACY VALUE WINS OUTRIGHT because this only ever runs into
    a virgin record (the carry route guards it) - `db.init()` seeds every
    default as a real row there, so "only where no row exists" would copy
    nothing and every row present is init's own seeding, not an answer.
    `carry_choice` itself never crosses: it is this handover's own state."""
    old = _legacy_connect(src)
    moved = 0
    try:
        for r in old.execute("SELECT key, value FROM settings"):
            if r["key"] == "carry_choice":
                continue
            new_con.execute("INSERT INTO settings (key, value) VALUES (?,?) "
                            "ON CONFLICT(key) DO UPDATE SET "
                            "value=excluded.value", (r["key"], r["value"]))
            moved += 1
        _carry_backend_choice(old, new_con)
        new_con.commit()
    except sqlite3.OperationalError:
        # A file without a settings table is not a Wikimatica database;
        # the manuscripts (if any carried) are still worth having.
        pass
    finally:
        old.close()
    return moved


def _carry_backend_choice(old: sqlite3.Connection,
                          new_con: sqlite3.Connection) -> None:
    """What the earlier install's Claude CLI setting means in this version.

    0.3.0 planted the Claude CLI as its active backend on every install and
    listed its models everywhere, whether or not anybody had picked it. From
    1.0.0 the default is the local server and that backend is listed only once
    chosen. So the carried word is read against what the earlier install DID:

      * it served a call there, or Setup's check was run against it: it was
        picked. It stays the active backend if it was, and stays listed.
      * neither: nobody picked it. An active `claude_cli` is the planted
        default and becomes this version's; it leaves the lists.

    A task routed to it is a pick too, which `db.adopt_chosen_backends` reads
    off the carried settings."""
    import json

    def _has(sql: str) -> bool:
        try:
            return old.execute(sql).fetchone() is not None
        except sqlite3.OperationalError:
            return False

    served = _has("SELECT 1 FROM token_log WHERE provider='claude_cli' LIMIT 1")
    if not served:
        try:
            cols = {r[1] for r in old.execute("PRAGMA table_info(token_log)")}
        except sqlite3.OperationalError:
            cols = set()
        # A ledger with no provider column is from before there were
        # backends: every call in it was the Claude CLI's.
        if cols and "provider" not in cols:
            served = _has("SELECT 1 FROM token_log LIMIT 1")
    probed = False
    try:
        row = old.execute("SELECT value FROM settings WHERE "
                          "key='model_probe_cache'").fetchone()
        cache = json.loads(row[0] or "{}") if row else {}
        probed = isinstance(cache, dict) and any(
            str(k).startswith("claude_cli:") for k in cache)
    except (sqlite3.OperationalError, ValueError, TypeError):
        probed = False
    picked = served or probed

    def _live(key: str) -> str:
        r = new_con.execute("SELECT value FROM settings WHERE key=?",
                            (key,)).fetchone()
        return (r[0] if r else "") or ""

    if _live("ai_provider") == "claude_cli" and not picked:
        new_con.execute("UPDATE settings SET value=? WHERE key='ai_provider'",
                        (db.DEFAULT_SETTINGS["ai_provider"],))
    try:
        blob = json.loads(_live("provider_claude_cli") or "{}")
    except ValueError:
        blob = None
    if isinstance(blob, dict) and blob and "enabled" not in blob and picked:
        blob["enabled"] = True
        new_con.execute("UPDATE settings SET value=? WHERE "
                        "key='provider_claude_cli'", (json.dumps(blob),))
    db.adopt_chosen_backends(new_con)


def carry_pending(con: sqlite3.Connection) -> bool:
    """Should the Library hand off to the carry-over screen first?

    Yes only while ALL of: no choice recorded, the legacy file exists with at
    least one chapter in it, and the live record holds NO worlds. The last
    condition is the safety, not a nicety - `carry_manuscripts` preserves ids,
    so it is only offered before this database has minted any of its own. It
    is checked BEFORE the Library's folder auto-register runs, because that
    would mint them.

    THE TWO FILES MUST BE SIBLINGS - `adopt_legacy_db`'s guard, same reason:
    a test redirecting `db.DB_PATH` to a temp directory must never have its
    empty database read the REPO'S real `wikimatica.db` and bounce every
    landing to the carry screen.
    """
    from . import db as olddb
    if olddb.LEGACY_DB_PATH.parent != Path(olddb.DB_PATH).parent:
        return False
    if olddb.get_setting(con, "carry_choice"):
        return False
    if con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"]:
        return False
    for w in legacy_worlds():
        if w["chapters"]:
            return True
    return False


def deltas(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Chapters that need scanning, and why — the old preview's idea, asked of
    the rebuilt record.

    NEW means nothing has ever cited it. CHANGED means the text moved since it
    was last extracted. Everything else is up to date and costs nothing, which
    is the whole point of showing this before a run rather than after.
    """
    out = []
    # ORDERED BY STORY FIRST (2026-09-09). `k.ord` alone interleaved chapters
    # of same-ord works from different stories, which shattered the scan
    # screen's per-manuscript grouping into repeated headings; `work_id` rides
    # along so that grouping can key on the id instead of a title two works
    # may share.
    for c in con.execute(
            "SELECT c.id, c.ordinal, c.label, c.title, c.text, c.content_hash, "
            "c.last_extracted_hash, k.id AS work_id, k.title AS work_title "
            "FROM chapters c JOIN works k ON c.work_id=k.id "
            "JOIN stories s ON k.story_id=s.id WHERE s.world_id=? "
            "AND c.role != 'excluded' "
            "ORDER BY s.ord, k.ord, c.ordinal", (world_id,)):
        cited = con.execute(
            "SELECT COUNT(DISTINCT ct.target_id) n FROM citations ct "
            "JOIN sentences sn ON sn.id=ct.sentence_id "
            "WHERE sn.source_kind='chapter' AND sn.source_id=?",
            (c["id"],)).fetchone()["n"]
        if not cited:
            kind = "new"
        elif c["content_hash"] and c["content_hash"] != c["last_extracted_hash"]:
            kind = "changed"
        else:
            kind = "done"
        out.append({"chapter_id": c["id"], "ordinal": c["ordinal"],
                    "label": c["label"],
                    "title": c["title"] or f"Chapter {db.chapter_no(c)}",
                    "work_id": c["work_id"],
                    "work_title": c["work_title"] or "",
                    "text": c["text"] or "", "kind": kind, "rows": cited,
                    "chars": len(c["text"] or ""),
                    # WORDS, COUNTED, not characters divided by six. The scan
                    # screen showed `chars` under a `Words` heading, so a
                    # 5,000-word chapter read as 28,000 (his report,
                    # 2026-09-03). The text is already loaded here, so this
                    # costs nothing and is exact. The aggregate screens count
                    # too now, through `WM_WORDS` (db.word_count).
                    "words": len((c["text"] or "").split())})
    return out


def backend(model: str = ""):
    """The provider and BARE model to call with, from the OLD database's
    backend settings.

    The rebuilt record has no backend settings of its own and should not grow
    a second copy of them: which model to call is a fact about the machine, not
    about which schema a run writes to. Cutover moves this, not before.

    `model` is the SELECTOR the screen picked, e.g. `openai_compat:hf.co/…`.
    IT decides the provider — not whichever one happens to be active. Ignoring
    it is how a model picked from an OpenAI-compatible server was posted to
    Ollama. With no selector, fall back to the active provider's first model,
    which is what a scan launched without a picker gets.
    """
    from . import ai, db as olddb
    old = olddb.connect()
    try:
        if model:
            provider, bare = ai.resolve(model, task="extract", con=old)
            pid, _ = ai.parse_selector(model)
            return provider, pid or ai.active_provider_id(old), bare
        pid = ai.active_provider_id(old)
        cfg = ai.provider_config(old, pid)
        bare = (cfg.get("models") or [""])[0] if cfg.get("models") else ""
        return ai.PROVIDERS[pid](cfg), pid, bare
    finally:
        old.close()


def preflight(con: sqlite3.Connection, world_id: int, *, model: str = "",
              profile: str = "", run: dict | None = None) -> dict:
    """What this scan WOULD run as, before it spends anything.

    The same object the screen renders and the run records, so "why did it
    behave that way" is answered from what was shown rather than reconstructed.
    """
    name = profile or profiles.active(con, world_id)
    prof = profiles.get(name)
    try:
        res = matrix.resolve(con, "extract", model=model, profile=name,
                             run=run or {})
        tier, granularity = res.tier, res.get("granularity", 3)
        text = call.preflight(con, ["extract"], run=run or {}, model=model)
        # EVERY RESOLVED DIAL, and where each came from. His note 2026-09-03:
        # the run configuration shows ALL of the information, with a line of
        # summary for a naive user and the rest a toggle away. Seven of them
        # were on the screen and the other fifty-odd were not, so "what will
        # this run actually do" could only be answered by reading the profile
        # file — and a per-run override did not show at all.
        resolved, won = dict(res.dials), dict(res.won)
    except matrix.UnassignedTask as e:
        # A PREVIEW is exactly where a missing configuration should be
        # reported rather than raised: the page's whole job is to say what
        # would happen, and "nothing, because this call has no strength
        # assigned" is a true and useful answer.
        tier, granularity, text = "unassigned", 0, str(e)
        resolved, won = {}, {}
    return {
        "profile": name,
        "profile_label": prof["name"] if prof else name,
        "dials": dict(prof["dials"]) if prof else {},
        "tier": tier,
        "granularity": granularity,
        "oversight": oversight.dials(con, profile=name, run=run or {}),
        "gate": oversight.gate_on(con, profile=name, run=run or {}),
        "resolved": resolved,
        "won": won,
        "text": text,
    }


def _dial_on(con: sqlite3.Connection, dial: str, **scopes) -> bool:
    """Is this end-of-run pass switched on for the resolved profile?

    Each has its own dial rather than riding on another: both are whole-corpus
    passes, so a profile that wants coverage should buy them deliberately and
    a cheap one should never pay for them by accident.
    """
    value, _ = matrix.layered(con, dial, **scopes)
    return str(value or "off").lower() == "on"


def _dial_value(con: sqlite3.Connection, dial: str, **scopes) -> str:
    """The resolved value, for a pass whose dial has more than two positions.

    `_dial_on` answers on/off, and the groups pass has three — `off`, `queue`
    and `auto` — because his ruling on question 10 is that a group ruling is
    per profile in the same way a thread ruling is: applied on Everything and
    Quick, waiting for him on Exacting and Balanced.
    """
    value, _ = matrix.layered(con, dial, **scopes)
    return str(value or "")


def res_threads(con: sqlite3.Connection, **scopes) -> bool:
    return _dial_on(con, "thread_check", **scopes)




def finish(con: sqlite3.Connection, world_id: int, *, story_id=None,
           model: str = "", provider=None, run_id=None, over=None, say=None,
           out=None, stopped: bool = False, **scopes) -> dict:
    """The end-of-run passes, as ONE job (plan 5.3).

    THE BOOK PASS, THE THREAD REREAD, THE PAYOFF QUESTION, the derived scores,
    the oversight sweep and the mechanical cleanups. They were six blocks at
    the bottom of `run`, and every one of them was gated on the run not having
    been stopped — so on his record, where runs 1, 2 and 4 were all stopped by
    hand, **the payoff pass had never executed once**. Twenty-three threads
    open, one closed, and the pass that closes them had never run.

    Making it a function is what makes it reachable: a scan that completes
    chains it, and a scan he STOPPED offers it as a button. The gates are gone
    from inside, because a pass reached from Finish runs BECAUSE he asked for
    it — `stopped` is carried only so the narration can say which it was.

    Every pass is guarded on its own, as before: one dead pass must not cost
    the other five.
    """
    over = dict(over or {})
    out = out if out is not None else {"totals": {}, "chapters": []}
    say = say or (lambda *a, **k: None)
    say("Finishing: the passes that read the whole book rather than one "
        "chapter." + (" This run was stopped, so they are running now at "
                      "your ask." if stopped else ""), runlog.HEADLINE)
    # THE BOOK PASS, for what no single chapter was ever ABOUT. Nugenesis is
    # named three times across forty-eight chapters, so it never reached the
    # per-chapter candidate threshold anywhere and never became an entity at
    # all - the name of his world, invisible to every mechanism the pipeline
    # had. Runs once, over the accumulated text, after the chapters.
    if _dial_on(con, "book_pass", **scopes):
        try:
            res_b = matrix.resolve(con, "extract", model=model, **scopes,
                                   run=over)
            got = extract.book_sweep(con, world_id, model=model,
                                     provider=provider, res=res_b,
                                     run_id=run_id, say=say)
            out["book"] = got
        except Exception as e:                                # noqa: BLE001
            say(f"Book pass did not run ({type(e).__name__}: {str(e)[:120]})",
                runlog.PROBLEM)

    # ARE THESE CLUSTERS REAL GROUPS? (plan 9.1). `grouping.py` finds that a
    # set of people belong together, for free and rather well. What it cannot
    # say is whether the book would RECOGNISE them as a group, what it is
    # called, or whether the cluster and the `faction` entity three rows away
    # are the same thing — three judgements about a story, with the evidence
    # for all of them already on the record and nothing reading it.
    #
    # ONE CALL PER WORLD. The comparison is the point: a model shown seven
    # clusters and the world's factions at once can say "these two are the
    # Avoisan Church" in a way it cannot when shown either alone.
    if str(_dial_value(con, "groups_pass", **scopes)).lower() != "off":
        try:
            from . import grouppass, grouping
            grouping.sync_groups(con, world_id)
            res_g = matrix.resolve(con, "extract", model=model, **scopes,
                                   run=over)
            out["groups"] = grouppass.run(
                con, world_id, model=model, provider=provider, res=res_g,
                run_id=run_id, say=say,
                auto=str(_dial_value(con, "groups_pass",
                                     **scopes)).lower() == "auto")
        except Exception as e:                                # noqa: BLE001
            say(f"Groups pass did not run ({type(e).__name__}: "
                f"{str(e)[:120]})", runlog.PROBLEM)

    # IS ANY OF THIS ONE NAME OVER TWO PEOPLE? (plan 4.6). FREE — no call, no
    # token, the same shape as the census and the windows pass: the record
    # already knows a man is from two different places and that an age has
    # gone backwards, and nothing was reading it. It writes FLAGS and never
    # acts, because splitting moves facts off a row and `secondlook.may`
    # counts that as destructive.
    #
    # Ungated on purpose. Every other pass here is a dial because it spends a
    # call; this one spends nothing, and a nomination he can ignore costs
    # less than a book where two people quietly share a page.
    try:
        from . import splits
        n = splits.flag(con, world_id)
        out["splits"] = n
        if n:
            say(f"{n} entity(ies) may be two things — flagged, not touched",
                runlog.HEADLINE)
    except Exception as e:                                    # noqa: BLE001
        say(f"Split check did not run ({type(e).__name__}: {str(e)[:120]})",
            runlog.PROBLEM)

    # THE THREAD REREAD, ONCE, AT THE END: is each thread real, sharply
    # worded, and not a duplicate of another. `threadcheck` was written for
    # this, tested, and called by nothing in the application - the same shape
    # `refresh_derived` was in.
    #
    # IT DOES NOT CLOSE ANYTHING, and an earlier version of this comment said
    # it did. Every question it asks is answered from the sentences a thread
    # was DRAWN from, which are all earlier than any payoff. Closing is the
    # `thread_close` block below.
    if story_id and res_threads(con, **scopes):
        try:
            from . import threadcheck
            got = threadcheck.check_story(
                con, story_id, world_id=world_id, model=model,
                provider=provider, run_id=run_id, run=over,
                # It batches twelve threads a call and narrates each batch as
                # it STARTS (§4.11); without a `say` it did all of that into
                # nothing, which is the silence that got reported as a hang.
                say=lambda m, lv=runlog.DETAIL: say(m, lv), **scopes)
            if got["checked"]:
                # WHAT LANDED AND WHAT IS WAITING, not just what was proposed.
                # The headline read "33 invalid" on a run where all 33 had
                # already been applied unread, and the word for that is
                # retired, not proposed.
                waiting = got.get("queued") or 0
                say(f"Thread check over {got['checked']} thread(s): "
                    + (", ".join(f"{v} {k}" for k, v in
                                 sorted(got["proposed"].items()))
                       or "nothing to change")
                    + (f" — {waiting} waiting on the Queue" if waiting else ""),
                    runlog.HEADLINE)
        except Exception as e:                                # noqa: BLE001
            say(f"Thread check did not run ({type(e).__name__}: "
                f"{str(e)[:120]})", runlog.PROBLEM)

    # THE ONE QUESTION THE REREAD NEVER ASKED: has the story ANSWERED this?
    # `threadcheck.check` judges a thread against the sentences it was DRAWN
    # from, and every one of those is earlier than any payoff - so it could
    # never close a thread, and a 48-chapter run left all of them open. This
    # pass finds the later text mechanically first, then asks one small
    # question per thread. ITS OWN DIAL, not `thread_check`'s: rereading a
    # thread for wording and asking whether the book answered it are different
    # questions with different costs, and a profile may want either alone.
    if story_id and str(
            matrix.layered(con, "thread_close", **scopes)[0]
            or "off").lower() in ("pass", "both"):
        try:
            from . import threadcheck as _tc
            still_open = [r["id"] for r in con.execute(
                "SELECT id FROM threads WHERE story_id=? AND "
                "thread_state='open' AND status != 'obsolete' ORDER BY id",
                (story_id,))]
            paid = _tc.check_payoff(
                con, still_open, world_id=world_id, model=model,
                provider=provider, run_id=run_id, run=over,
                # THE LEVEL IS THE CALLEE'S TO CHOOSE. `check_payoff` narrates
                # its headline and each question at HEADLINE and its failures
                # plain, so a one-argument lambda here raised TypeError on the
                # FIRST line it tried to say — swallowed by the guard below as
                # "Payoff check did not run", once, in a 256-line log. That is
                # the whole reason 63 threads were open: the pass never ran a
                # single time. `scan_chapter`'s own `say` had this right.
                say=lambda m, lv=runlog.DETAIL: say(m, lv), **scopes)
            out["payoff"] = paid
            # NO SUMMARY HERE. `check_payoff` narrates its own, at headline,
            # and it is the only one that knows whether `thread_apply` let it
            # apply: this line said "proposed closed - rule on them in the
            # Queue" on a run that had CLOSED the thread automatically, which
            # is what made him ask for a behaviour he already had.
        except Exception as e:                                # noqa: BLE001
            say(f"Payoff check did not run ({type(e).__name__}: "
                f"{str(e)[:120]})", runlog.PROBLEM)

    # ENTITY AND ALIAS SCORES ARE DERIVED FROM THE ROWS THIS RUN JUST WROTE,
    # so they are computed here and BEFORE the sweep - an entity is the median
    # of its facts, and the facts only exist now.
    #
    # Nothing called this. `refresh_derived` was written, tested and reachable
    # only from its own test, so on a real five-chapter run every one of the
    # fourteen entities carried `confidence = NULL`. No score is no band, and
    # no band means an entity can never appear in a banded queue at all - the
    # mention fallback included, which is the whole answer to "this entity
    # earned nothing".
    derived = confidence.refresh_derived(con, world_id)
    if derived["entities"] or derived["aliases"]:
        say(f"Scored {derived['entities']} entities and "
            f"{derived['aliases']} aliases from what this run wrote.",
            runlog.DETAIL)

    # THE SWEEP RUNS AFTER THE RUN, not row by row: the sampled audit needs a
    # population to sample from, and a run killed halfway then promotes nothing
    # rather than an arbitrary prefix of itself.
    out["sweep"] = oversight.sweep(con, world_id, run_id=run_id, run=over,
                                   **scopes)
    sw = out["sweep"]
    # THE BAR, NOT THE LEVEL NAME. A profile may override the bar and keep the
    # level, so a MAX run reported "Oversight medium" while promoting at 0.65
    # - the one number he set, and the one the line did not show.
    bars = sorted({round(v, 2) for v in sw["bars"].values()})
    at = (f"at {bars[0]:.2f}" if len(bars) == 1
          else f"at {bars[0]:.2f}-{bars[-1]:.2f}")
    say(f"Oversight {sw['level']} {at}: {sw['promoted']} promoted, "
        f"{sw['held_low']} below the bar, {sw['held_audit']} sampled "
        f"for audit, {sw['protected']} protected"
        + (f", {sw['thrown']} thrown out" if sw.get("thrown") else "")
        + (f" ({sw['held_waived']} of those held because a guard was waived "
           "and only you may rule on them)" if sw.get("held_waived") else "")
        + ".",
        runlog.HEADLINE)
    # THE MECHANICAL CLEANUPS, which the new path was not running at all.
    # They lived on `runner` (the old do-everything) and on the manual
    # /cleanup route, so a scan launched from the rebuilt screen left every
    # one of them undone. His ruling of 2026-08-31: per profile, with
    # relationship consolidation universal - the cheapest of them, and the one
    # that stops the same tie accumulating an edge per chapter.
    #
    # LEVELS, each a superset of the one before:
    #   rels     consolidate + prune cross-type. Always, whatever the dial
    #            says - an unknown value lands here.
    #   route    + retirement strays, routed to the Queue as move proposals
    #   aliases  + alias dedup and the safe-alias auto-approval. NOTE that
    #            the new pipeline writes aliases `provisional` FOR the queue,
    #            so this level rules on some of them without him
    #   full     `extraction.world_cleanup` entire - grouping, duplicate-fact
    #            proposals, drift flags, the linter sweep, per-entity sort-out,
    #            flag recheck, mention reindex, stub refresh
    #
    # All pure Python: not one of these spends a call.
    if True:
        # `layered`, not `resolve`: this pass belongs to the run, not to a
        # call, and it must still happen on a run whose model was never
        # assigned a strength.
        level = str(over.get("cleanup")
                    or matrix.layered(con, "cleanup", **scopes)[0]
                    or "rels").lower()
        try:
            from . import extraction
            stats = {}
            if level == "full":
                stats = extraction.world_cleanup(con, world_id)
            else:
                stats["rel_merged"] = extraction.consolidate_relationships(
                    con, world_id)
                stats["cross_type_rels"] =                     extraction.prune_cross_type_relationships(con, world_id)
                if level in ("route", "aliases"):
                    q, fl = extraction.route_retirement_strays(con, world_id)
                    stats["strays_queued"], stats["strays_flagged"] = q, fl
                if level == "aliases":
                    stats["alias_dupes"] = db.dedupe_aliases(con)
                    stats["aliases_auto"] = extraction.approve_safe_aliases(
                        con, world_id)
            out["cleanup"] = {"level": level, **stats}
            did = ", ".join(f"{v} {k.replace('_', ' ')}"
                            for k, v in sorted(stats.items()) if v)
            say(f"Cleanup ({level}): " + (did or "nothing to tidy"),
                runlog.DETAIL)
        except Exception as e:                                # noqa: BLE001
            say(f"Cleanup did not run ({type(e).__name__}: {str(e)[:120]})",
                runlog.PROBLEM)

    return out


def run(con: sqlite3.Connection, world_id: int, chapter_ids: list, *,
        model: str = "", provider=None, provider_for=None, profile: str = "",
        overrides: dict | None = None, progress=None,
        stop=None, run_id: int | None = None, on_chapter=None,
        kinds: tuple | None = None) -> dict:
    """Scan these chapters. Returns what happened, per chapter and in total.

    `provider_for(chapter_id)` exists for the stand-in, which needs a different
    fake per chapter; a real provider is the same object throughout and comes
    in as `provider`.

    `stop` is an optional `threading.Event`: a scan started from a screen has
    to be abandonable, and the only safe place to check is between chapters,
    where the record is consistent.
    """
    def say(msg: str, level: str = runlog.DETAIL) -> None:
        """Every line states its own level as it is written - see `runlog`.
        DETAIL by default, so a line has to ASK to survive the simple view
        and a new one added in passing cannot quietly join the headlines."""
        if progress:
            progress(msg, level)

    name = profile or profiles.active(con, world_id)
    scopes = {"profile": name}
    over = dict(overrides or {})
    story = con.execute("SELECT s.id FROM stories s WHERE s.world_id=? LIMIT 1",
                        (world_id,)).fetchone()
    story_id = story["id"] if story else None

    # ONE ROW PER RUN. Booking its own made sense while the rebuilt record was
    # a separate file; now both schemas share one `runs` table, and a scan
    # launched from the screen booked a SECOND row - two entries in the run
    # indicator for one scan, the bookkeeping one counting chapters and the
    # other blank. The caller's id is also the better provenance: every fact
    # this writes then points at the run he actually watched.
    booked_here = run_id is None
    if booked_here:
        con.execute("INSERT INTO runs (kind, model, world_id, status, created_at) "
                    "VALUES ('scan',?,?,'running',?)",
                    (model, world_id, db_next.now()))
        run_id = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
        con.commit()

    def label(cid: int) -> tuple[str, str]:
        """(full, short). The full name heads the chapter; the short one
        prefixes its steps, because repeating a 40-character title on every
        line of narration buries the narration."""
        r = con.execute("SELECT ordinal, title FROM chapters WHERE id=?",
                        (cid,)).fetchone()
        if not r:
            return f"Chapter {cid}", f"Ch {cid}"
        short = f"Ch {r['ordinal']}"
        t = (r["title"] or "").strip()
        # A title that is only "Chapter 4" adds nothing to "Ch 4".
        if t and not _JUST_A_NUMBER.match(t):
            return f"{short} · {t[:40]}", short
        return short, short

    # ORPHANED CITATIONS ARE INHERITED BY ID REUSE, and the startup purge is
    # not enough: clearing a world and rescanning happens INSIDE one session,
    # SQLite hands the next fact the id just freed, and it silently adopts the
    # dead one's evidence. On a real five-chapter run every wrong citation on
    # the page came from this - the run's own citations were all correct. A
    # scan is exactly the moment ids get reused, so it is the moment to sweep.
    gone = anchors.purge_orphans(con)
    if gone:
        say(f"Cleared {gone} citation(s) left behind by deleted rows.",
            runlog.PROBLEM)

    # THE FAN-OUT IS SAID UP FRONT (his ask, 2026-09-06). The pool announced
    # itself only in a per-chapter DETAIL line, so a run going three at a
    # time looked exactly like a serial one. Serial says nothing - the
    # signal is the exception.
    par = extract.parallel_of(provider)
    say(f"Profile {name} · {len(chapter_ids)} chapter"
        f"{'' if len(chapter_ids) == 1 else 's'} to read."
        + (f" · citation reads {par} at a time" if par > 1 else ""),
        runlog.HEADLINE)
    out = {"run_id": run_id, "profile": name, "chapters": [], "totals": {},
           "held": None, "refused": [], "stopped": False}

    # THE CENSUS, BEFORE ANY MODEL RUNS (plan 4.1, his rulings on questions
    # 10 to 13). Python reads the WHOLE world - not just the chapters this
    # scan covers - counts every capitalised name, and rules what a count can
    # rule. It costs seconds and no tokens, and it is what lets chapter one's
    # roster carry a name that does not turn up until chapter 39.
    #
    # NON-BLOCKING ON EVERY PROFILE, and guarded like the book pass: a census
    # that cannot run leaves the scan exactly as it was before there was one.
    # It rules; it never creates. The door does that, as chapters are read.
    try:
        out["census"] = census.take(con, world_id, say=say, **scopes)
    except Exception as e:                                    # noqa: BLE001
        say(f"Census did not run ({type(e).__name__}: {str(e)[:120]}); the "
            "scan carries on without it", runlog.PROBLEM)

    # AND THE MODEL'S RULING ON WHAT THE COUNT WOULD NOT CALL, where the
    # profile buys it. The same code the cast list's button runs, so a name
    # settled here and a name settled there are settled the same way.
    if out.get("census", {}).get("pending") and _dial_on(
            con, "census_rule", **scopes):
        try:
            res_c = matrix.resolve(con, "census", model=model, **scopes,
                                   run=over)
            out["census_ruled"] = census.rule(
                con, world_id, model=model, provider=provider, res=res_c,
                run_id=run_id, say=say, **scopes)
        except Exception as e:                                # noqa: BLE001
            say(f"Census ruling did not run ({type(e).__name__}: "
                f"{str(e)[:120]}); those names stay pending", runlog.PROBLEM)

    for i, cid in enumerate(chapter_ids, 1):
        if stop is not None and stop.is_set():
            out["stopped"] = True
            say("Stopped between chapters — the record is consistent.",
                runlog.HEADLINE)
            break
        p = provider_for(cid) if provider_for else provider
        # NUMBER THE CHAPTER IF NOBODY HAS. `anchors.build` was called by a
        # one-off backfill script and by nothing in the app, so a chapter added
        # afterwards - or one whose sentences a reset cleared - had no sentence
        # index at all. `numbered()` then handed the model an EMPTY chapter and
        # every citation it offered pointed at nothing. Rebuilt when the text
        # has moved too, which is what `changed` means.
        ch = con.execute("SELECT content_hash, last_extracted_hash, "
                         "sentences_built_at, splitter_version "
                         "FROM chapters WHERE id=?", (cid,)).fetchone()
        have = con.execute("SELECT COUNT(*) n FROM sentences WHERE "
                           "source_kind='chapter' AND source_id=?",
                           (cid,)).fetchone()["n"]
        if not have or (ch and ch["splitter_version"] != db_next.SPLITTER_VERSION):
            n_sent = anchors.build(con, "chapter", cid)
            say(f"  {label(cid)[1]}: numbered {n_sent} sentences")

        # A REVISED CHAPTER IS RE-NUMBERED, NOT RE-BUILT. The condition above
        # never fired for one - the sentences existed and the splitter had not
        # moved - so a chapter the author edited kept the OLD split while
        # `numbered` sliced the NEW text at those offsets: every line shown to
        # the model cut in the wrong place, and every existing citation
        # silently pointed at prose that had moved. `anchors.reanchor` was
        # written for exactly this, tested, and called by nothing - the same
        # shape `threadcheck` and `refresh_derived` were both in.
        only = None
        revised = bool(ch and ch["content_hash"]
                       and ch["content_hash"] != ch["last_extracted_hash"]
                       and ch["last_extracted_hash"])
        if revised and have:
            before = {r["id"]: r["hash"] for r in con.execute(
                "SELECT id, hash FROM sentences WHERE source_kind='chapter' "
                "AND source_id=?", (cid,))}
            moved = anchors.reanchor(con, "chapter", cid)
            say(f"  {label(cid)[1]}: re-numbered after an edit — "
                f"{moved['rebased']} rebased, {moved['drifted']} drifted, "
                f"{moved['broken']} broken, {moved['added']} new",
                runlog.DETAIL if not moved["broken"] else runlog.PROBLEM)

            # ONLY WHAT MOVED, when the profile says so. A sentence is
            # unchanged when the row that carries it still carries the same
            # hash; everything else - edited, added, or renumbered onto new
            # words - is what this chapter is being re-read FOR. Two sentences
            # of context either side, as the old paragraph diff had.
            if _dial_on(con, "rescan_excerpt", **scopes):
                rows = list(con.execute(
                    "SELECT id, idx, hash FROM sentences WHERE "
                    "source_kind='chapter' AND source_id=? AND idx > 0 "
                    "ORDER BY idx", (cid,)))
                changed = {r["idx"] for r in rows
                           if before.get(r["id"]) != r["hash"]}
                if changed and len(changed) < 0.7 * max(1, len(rows)):
                    only = {i for c in changed
                            for i in range(c - 2, c + 3)}
                    only &= {r["idx"] for r in rows}
                    say(f"  {label(cid)[1]}: reading only what changed — "
                        f"{len(only)} of {len(rows)} sentences")
                elif changed:
                    # Most of the chapter moved: an excerpt would be the
                    # chapter with holes in it, which is worse than the
                    # chapter. The old diff drew the line in the same place.
                    say(f"  {label(cid)[1]}: too much changed for an "
                        "excerpt — reading it whole")

        who, short = label(cid)
        t_ch = time.time()
        say(f"{who} — starting ({i} of {len(chapter_ids)})", runlog.HEADLINE)
        try:
            rep = extract.scan_chapter(con, cid, world_id=world_id,
                                       story_id=story_id, model=model,
                                       provider=p, run_id=run_id, run=over,
                                       only=only, kinds=kinds,
                                       say=lambda m, lv=runlog.DETAIL, w=short:
                                           say(f"  {w}: {m}", lv),
                                       **scopes)
        except call.CallRefused as e:
            out["refused"].append({"chapter_id": cid, "why": str(e)})
            say(f"{who} — REFUSED: {e}", runlog.PROBLEM)
            if on_chapter:
                on_chapter(cid, who, None, time.time() - t_ch, str(e))
            continue
        for kind, counts in rep["kinds"].items():
            for k, v in (counts or {}).items():
                out["totals"][f"{kind}.{k}"] = \
                    out["totals"].get(f"{kind}.{k}", 0) + v
        out["chapters"].append({"chapter_id": cid, **rep})
        if on_chapter:
            on_chapter(cid, who, rep, time.time() - t_ch, None)
        say(f"{who} — done in {time.time() - t_ch:.0f}s: "
            + (", ".join(f"{(v or {}).get('created', 0)} {k}"
                         for k, v in rep["kinds"].items()
                         if (v or {}).get("created")) or "nothing new"),
            runlog.HEADLINE)

        # THE REVIEW GATE PAUSES EXTRACTION, his ruling. Not "read everything
        # and hold the prose" - the run stops here and nothing further is read,
        # so a bad model or a bad config costs one chapter instead of seventy.
        g = oversight.gate_holds(con, world_id, cid, run=over, **scopes)
        if g["holds"]:
            out["held"] = g
            say(f"GATE HELD after {who}: {g['reason']}. Rule on them, then "
                "run again to carry on.", runlog.HEADLINE)
            break

    # `complete`/`finished_at` are the rebuilt record's own columns and are
    # stamped either way. `status` belongs to whoever owns the row: the runner
    # sets it, and it alone knows about failure and stopping.
    if booked_here:
        con.execute("UPDATE runs SET status='done', complete=1, finished_at=? "
                    "WHERE id=?", (db_next.now(), run_id))
    else:
        con.execute("UPDATE runs SET complete=1, finished_at=? WHERE id=?",
                    (db_next.now(), run_id))
    con.commit()

    # THE END-OF-RUN PASSES ARE ONE JOB NOW (plan 5.3): book pass, thread
    # reread, payoff, scoring, the oversight sweep and the mechanical
    # cleanups. A scan that completes chains it; a scan he STOPPED offers it
    # as a button, because every one of those passes is gated on the run not
    # having been stopped and runs 1, 2 and 4 were all stopped - so on his
    # record the payoff pass had never executed once.
    # A SCAN THAT COMPLETES CHAINS IT; a stopped one does NOT, and offers the
    # button instead. That is the difference between "the run finished, so
    # finish it" and "he stopped it, so stop" - and running the whole-book
    # passes over a half-read book is exactly what would make a stop cost more
    # than it saves.
    if not out["stopped"]:
        finish(con, world_id, story_id=story_id, model=model,
               provider=provider, run_id=run_id, over=over, say=say, out=out,
               **scopes)
    else:
        out["finish_offered"] = True
        say("The whole-book passes have NOT run — press Finish on the run "
            "page when you want them.", runlog.HEADLINE)

    totals = ", ".join(f"{v} {k.replace('.', ' ')}"
                       for k, v in sorted(out["totals"].items()) if v)
    say(f"FINISHED — {len(out['chapters'])} chapter"
        f"{'' if len(out['chapters']) == 1 else 's'} read"
        + (f", {len(out['refused'])} refused" if out["refused"] else "")
        + (f". {totals}." if totals else ". Nothing was admitted."),
        runlog.HEADLINE)
    return out
