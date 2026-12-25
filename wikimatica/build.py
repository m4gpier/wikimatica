"""Build wiki: one workflow from manuscripts to a finished wiki.

Scanning, organising, writing and publishing were four screens an author had
to understand and run in order. This is the order, run as one job:

    read      scan every chapter that needs it
    organise  recount mentions, give every entity its mechanical article
    review    stop here if the trust setting says to
    write     write an article for every entity at or above the cutoff
    publish   rebuild the website, where the world has one switched on

It owns no pipeline of its own. Read and write are the ordinary scan and
generate runs, booked and stopped like any other; this only decides what runs
next and when to wait for the author. One model does the whole build.

The mechanical article is written before any model is asked for prose, so a
build that stops after `organise` still leaves a complete, browsable wiki.

TRUST is the one question asked of the author: when should it pause?
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from . import db

STAGES = (("read", "Read"), ("organise", "Organise"), ("review", "Review"),
          ("write", "Write"), ("verify", "Verify"), ("preview", "Preview"),
          ("publish", "Publish"))
ORDER = tuple(k for k, _ in STAGES)

# key, label, what it does.
TRUST = (
    ("automatic", "Automatic",
     "Runs to the end. Anything uncertain goes to the Queue."),
    ("exceptions", "Exceptions",
     "Pauses before writing when the Queue holds anything."),
    ("stage", "By stage",
     "Pauses after entities are organised and after articles are written."),
)
TRUST_KEYS = tuple(k for k, _, _ in TRUST)
DEFAULT_TRUST = "automatic"
DEFAULT_CUTOFF = 20

# Builds with a live thread in THIS process. A stored `running` with no entry
# here is a build the app was closed on, and is reported as stopped.
_ACTIVE: set[int] = set()
_LOCK = threading.Lock()


def _key(world_id: int) -> str:
    return f"build:{world_id}"


def state(con: sqlite3.Connection, world_id: int) -> dict:
    """The world's build settings and how its last build ended."""
    out = {"trust": DEFAULT_TRUST, "cutoff": DEFAULT_CUTOFF, "model": "",
           "status": "idle", "stage": "", "resume": "", "note": "",
           "runs": {}, "done": {}, "started": None, "finished": None}
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_key(world_id),)).fetchone()
    if row:
        try:
            stored = json.loads(row["value"])
            if isinstance(stored, dict):
                out.update(stored)
        except (TypeError, ValueError):
            pass
    if out["trust"] not in TRUST_KEYS:
        out["trust"] = DEFAULT_TRUST
    try:
        out["cutoff"] = max(0, int(out["cutoff"]))
    except (TypeError, ValueError):
        out["cutoff"] = DEFAULT_CUTOFF
    if out["status"] == "running" and world_id not in _ACTIVE:
        out["status"] = "stopped"
        out["note"] = "The app closed during this build."
    return out


def save(con: sqlite3.Connection, world_id: int, **changes) -> dict:
    st = state(con, world_id)
    st.update(changes)
    con.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (_key(world_id), json.dumps(st)))
    con.commit()
    return st


def article_candidates(con: sqlite3.Connection, world_id: int,
                       cutoff: int) -> list[int]:
    """Entities a build writes an article for: active, still on a mechanical
    article, and mentioned at least `cutoff` times. A written or hand-made
    article is never in the list."""
    return [r["id"] for r in con.execute(
        "SELECT e.id, COALESCE(SUM(m.count),0) n FROM entities e "
        "LEFT JOIN mentions m ON m.entity_id=e.id "
        "LEFT JOIN pages p ON p.entity_id=e.id "
        "WHERE e.world_id=? AND e.entity_state='active' "
        "AND e.status NOT IN ('obsolete','flagged') "
        "AND (p.kind IS NULL OR p.kind='stub') "
        "GROUP BY e.id HAVING n >= ? ORDER BY n DESC, e.id",
        (world_id, max(0, int(cutoff)))).fetchall()]


# How many fact changes make a written article worth rewriting. The wiki's
# own Regenerate outdated uses the same number.
UPDATE_AT = 3


def article_updates(con: sqlite3.Connection, world_id: int) -> list[int]:
    """Written articles whose facts have moved since they were written, so a
    rebuild after one new chapter rewrites those and no others. A hand-written
    page is never in the list."""
    from . import pages
    drift = pages.outdated_counts(con, world_id)
    if not drift:
        return []
    prose = {r["entity_id"] for r in con.execute(
        "SELECT p.entity_id FROM pages p JOIN entities e ON p.entity_id=e.id "
        "WHERE e.world_id=? AND p.kind='prose' AND e.entity_state='active'",
        (world_id,))}
    return sorted(e for e, n in drift.items() if n >= UPDATE_AT and e in prose)


def waiting(con: sqlite3.Connection, world_id: int) -> int:
    """How many decisions the Queue holds for this world."""
    from . import authority
    try:
        return int(authority.queue_load(con, world_id)["total"])
    except Exception:           # a count that cannot be made is not a pause
        return 0


def unread(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Chapters a build still has to read: never scanned, or changed since.

    `scan.deltas` calls a chapter new until something cites it, so a chapter
    that was read and yielded nothing would be read again by every build. A
    chapter stamped as read at its current text is done, whatever it gave."""
    from . import scan
    stamped = {r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
        "AND c.content_hash IS NOT NULL "
        "AND c.content_hash = c.last_extracted_hash", (world_id,))}
    return [d for d in scan.deltas(con, world_id)
            if d["kind"] != "done" and d["chapter_id"] not in stamped]


def problems(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """What Verify finds, counted mechanically: `[{label, n, href}]`, only
    the kinds that have any. No model is asked; these are things already on
    the record that a published wiki should not carry unseen."""
    out = []

    def add(label, n, href):
        if n:
            out.append({"label": label, "n": n,
                        "href": f"/world/{world_id}{href}"})

    flags = {r["kind"]: r["n"] for r in con.execute(
        "SELECT kind, COUNT(*) n FROM flags WHERE world_id=? AND status='open' "
        "GROUP BY kind", (world_id,))}
    add("Unsupported sections", flags.get("unverified", 0), "/health")
    add("Contradictions", flags.get("continuity", 0)
        + flags.get("contradiction", 0), "/health")
    add("Broken citations", con.execute(
        "SELECT COUNT(*) n FROM citations ct JOIN facts f ON f.id=ct.target_id "
        "JOIN entities e ON e.id=f.entity_id WHERE ct.target_kind='fact' "
        "AND ct.anchor_state='broken' AND f.status='canon' AND e.world_id=?",
        (world_id,)).fetchone()["n"], "/health")
    add("Empty articles", con.execute(
        "SELECT COUNT(*) n FROM pages p JOIN entities e ON e.id=p.entity_id "
        "WHERE e.world_id=? AND p.kind IN ('prose','manual') "
        "AND LENGTH(TRIM(p.html)) < 40", (world_id,)).fetchone()["n"], "/wiki")
    return out


def preview_dir(world: dict):
    """Where Preview builds the website: beside the published folder, never
    in it."""
    from . import publish
    out = publish.output_dir(world)
    return out.parent / f"{out.name}.preview"


def plan(con: sqlite3.Connection, world_id: int, cutoff: int) -> dict:
    """What a build would do, counted before anything is spent."""
    from . import publish
    unread_ = unread(con, world_id)
    entities = con.execute(
        "SELECT COUNT(*) n FROM entities WHERE world_id=? "
        "AND entity_state='active' AND status NOT IN ('obsolete','flagged')",
        (world_id,)).fetchone()["n"]
    written = con.execute(
        "SELECT COUNT(*) n FROM pages p JOIN entities e ON p.entity_id=e.id "
        "WHERE e.world_id=? AND p.kind IN ('prose','manual')",
        (world_id,)).fetchone()["n"]
    return {"problems": sum(p["n"] for p in problems(con, world_id)),
            "read": len(unread_), "entities": entities, "written": written,
            "write": len(article_candidates(con, world_id, cutoff)),
            "update": len(article_updates(con, world_id)),
            "waiting": waiting(con, world_id),
            "publish": bool(publish.settings(con, world_id)["enabled"])}


# --------------------------------------------------------------------------
# The stages
# --------------------------------------------------------------------------
class Hooks:
    """How a build reaches the rest of the app. A test hands in its own."""

    def scan(self, world_id: int, deltas: list[dict], model: str) -> int:
        from . import runner
        return runner.start_scan_next(world_id, deltas, model, False,
                                      confirmed=True)

    def generate(self, world_id: int, ids: list[int], model: str) -> int:
        from . import runner
        return runner.start_generate(world_id, ids, model, False,
                                     confirmed=True)

    def wait(self, run_id: int) -> str:
        """Block until the run ends; its final status."""
        while True:
            con = db.connect()
            try:
                row = con.execute("SELECT status FROM runs WHERE id=?",
                                  (run_id,)).fetchone()
            finally:
                con.close()
            if row is None:
                return "failed"
            if row["status"] not in ("running", "stopping"):
                return row["status"]
            time.sleep(1.0)

    def allowed(self, con, model: str, tokens: int) -> tuple[bool, str]:
        from . import budget
        return budget.check(con, tokens, model, False)


def _read(con, world_id, st, hooks):
    from . import budget
    deltas = unread(con, world_id)
    if not deltas:
        return "ok", "Nothing to read.", None
    tokens = budget.with_output(
        sum(budget.estimate_tokens(d.get("text") or "") + 700 for d in deltas))
    ok, why = hooks.allowed(con, st["model"], tokens)
    if not ok:
        return "failed", why, None
    run_id = hooks.scan(world_id, deltas, st["model"])
    ended = hooks.wait(run_id)
    if ended != "done":
        return ("stopped" if ended == "stopped" else "failed",
                f"The scan ended {ended}.", run_id)
    return "ok", f"{len(deltas)} chapters read.", run_id


def _organise(con, world_id, st, hooks):
    from . import mentions, pages
    mentions.reindex_world(con, world_id)
    n = pages.refresh_stubs(con, world_id)
    con.commit()
    return "ok", f"{n} mechanical articles.", None


def _review(con, world_id, st, hooks):
    if st["trust"] == "stage":
        return "pause", "Entities organised. Review them, then continue.", None
    if st["trust"] == "exceptions":
        n = waiting(con, world_id)
        if n:
            return "pause", f"{n} waiting in the Queue.", None
    return "ok", "", None


def _write(con, world_id, st, hooks):
    from . import budget
    new = article_candidates(con, world_id, st["cutoff"])
    old = [e for e in article_updates(con, world_id) if e not in new]
    ids = new + old
    if not ids:
        return "ok", "No articles to write.", None
    tokens = budget.with_output(
        sum(budget.prose_estimate(con, e) for e in ids))
    ok, why = hooks.allowed(con, st["model"], tokens)
    if not ok:
        return "failed", why, None
    run_id = hooks.generate(world_id, ids, st["model"])
    ended = hooks.wait(run_id)
    if ended != "done":
        return ("stopped" if ended == "stopped" else "failed",
                f"Writing ended {ended}.", run_id)
    return "ok", f"{len(new)} written · {len(old)} updated.", run_id


def _verify(con, world_id, st, hooks):
    found = problems(con, world_id)
    if not found:
        return "ok", "Nothing found.", None
    note = " · ".join(f"{p['label']} {p['n']}" for p in found)
    # Verify always runs. Trust only decides whether the build waits for
    # the author to look at what it found.
    return ("ok" if st["trust"] == "automatic" else "pause"), note, None


def _preview(con, world_id, st, hooks):
    import shutil
    from . import publish
    if not publish.settings(con, world_id)["enabled"]:
        return "ok", "Website off.", None
    world = dict(con.execute("SELECT * FROM worlds WHERE id=?",
                             (world_id,)).fetchone())
    out = preview_dir(world)
    try:
        report = publish.build(con, world_id, out=out)
    except publish.PublishError as exc:
        return "failed", str(exc), None
    # A preview keeps no previous version of itself.
    shutil.rmtree(out.parent / f"{out.name}.previous", ignore_errors=True)
    note = f"{report['pages']} pages in {out}"
    return ("pause" if st["trust"] == "stage" else "ok"), note, None


def _publish(con, world_id, st, hooks):
    from . import publish
    if not publish.settings(con, world_id)["enabled"]:
        return "ok", "Website off.", None
    try:
        out = publish.build(con, world_id)
    except publish.PublishError as exc:
        return "failed", str(exc), None
    return "ok", f"{out['pages']} pages built.", None


STEP = {"read": _read, "organise": _organise, "review": _review,
        "write": _write, "verify": _verify, "preview": _preview,
        "publish": _publish}


def run(world_id: int, *, resume: str = "", hooks: Hooks | None = None) -> dict:
    """Run the build from `resume` (or the start) until it ends or pauses.
    Synchronous: `start` puts it on a thread."""
    hooks = hooks or Hooks()
    with _LOCK:
        _ACTIVE.add(world_id)
    con = db.connect()
    try:
        first = ORDER.index(resume) if resume in ORDER else 0
        st = save(con, world_id, status="running", note="", resume="",
                  started=time.time(), finished=None,
                  **({} if first else {"done": {}, "runs": {}}))
        for stage in ORDER[first:]:
            st = save(con, world_id, stage=stage)
            try:
                outcome, note, run_id = STEP[stage](con, world_id, st, hooks)
            except Exception as exc:        # a stage that broke ends the build
                outcome, note, run_id = "failed", f"{type(exc).__name__}: {exc}", None
            runs = dict(st["runs"])
            if run_id:
                runs[stage] = run_id
            done = dict(st["done"])
            if outcome in ("ok", "pause"):
                done[stage] = note
            st = save(con, world_id, runs=runs, done=done)
            if outcome == "pause":
                nxt = ORDER[ORDER.index(stage) + 1]
                return save(con, world_id, status="paused", note=note,
                            resume=nxt, finished=time.time())
            if outcome != "ok":
                return save(con, world_id, status=outcome, note=note,
                            resume=stage, finished=time.time())
        return save(con, world_id, status="done", stage="", note="",
                    finished=time.time())
    finally:
        con.close()
        with _LOCK:
            _ACTIVE.discard(world_id)


def start(world_id: int, *, resume: str = "",
          hooks: Hooks | None = None) -> bool:
    """Begin a build on a worker thread. False when one is already going."""
    with _LOCK:
        if world_id in _ACTIVE:
            return False
        _ACTIVE.add(world_id)

    def work():
        try:
            run(world_id, resume=resume, hooks=hooks)
        finally:
            with _LOCK:
                _ACTIVE.discard(world_id)

    threading.Thread(target=work, daemon=True).start()
    return True


def running(world_id: int) -> bool:
    return world_id in _ACTIVE
