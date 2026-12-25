"""Library, dashboard, and world-level actions."""
import html as html_mod
import json
import logging
import shutil
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import (HTMLResponse, JSONResponse,
                               RedirectResponse)

from .. import db as _db
from .. import (ai, authority, budget, extraction, flagcheck, ingest, mentions,
                pages, snapshots, terminology, updater, web)
from .. import project as _project
from ..web import (MANUSCRIPTS_DIR, ROOT, db_conn, drift_spellings, get_or_404,
                   portrait_file, render, world_folder)

router = APIRouter()
_logger = logging.getLogger("wikimatica")

UPLOAD_MAX_BYTES = 40 * 1024 * 1024
DEMO_DIR = ROOT / "demo"
DEMO_WORLD_NAME = "Wonderland (demo)"


def _discover_worlds(con) -> list[str]:
    """Folders dropped into manuscripts/ become worlds automatically.
    Folders starting with _ or . are ignored (templates, notes).
    Returns log lines of everything newly registered."""
    added: list[str] = []
    if not MANUSCRIPTS_DIR.is_dir():
        return added
    known = {r["name"].lower() for r in con.execute("SELECT name FROM worlds").fetchall()}
    for d in sorted(MANUSCRIPTS_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        if d.name.lower() in known:
            continue
        cur = con.execute("INSERT INTO worlds (name, source_folder, created_at) "
                          "VALUES (?, ?, ?)", (d.name, str(d), time.time()))
        _db.new_world_defaults(con, cur.lastrowid)
        added.append(f"world: {d.name}")
    con.commit()
    # Register each world's stories/works from its folder layout (free, no tokens).
    for w in con.execute("SELECT id, name, source_folder FROM worlds").fetchall():
        if w["source_folder"]:
            for line in ingest.discover_world(con, w["id"], Path(w["source_folder"])):
                added.append(f"{w['name']} · {line}")
    return added


@router.get("/", response_class=HTMLResponse)
def library(request: Request, rescanned: int = 0):
    from .. import db as db_mod, scan
    with db_conn() as con:
        # An updated 0.3 install opens on an EMPTY new-format record with its
        # whole library sitting in the old file - hand off to the carry-over
        # screen before anything else runs. Before `_discover_worlds`
        # especially: that would mint fresh ids from the manuscript folders,
        # and the carry preserves the old ones.
        if scan.carry_pending(con):
            return RedirectResponse("/carry", status_code=303)
        discovered = _discover_worlds(con)
        # THE APP ALWAYS OPENS ON THE LIBRARY (2026-12-19). A fresh install
        # used to be handed to a five-step wizard; the Library now says what
        # an empty one needs, and Setup is a button on it.
        n_worlds = con.execute("SELECT COUNT(*) AS n FROM worlds").fetchone()["n"]
        fresh = not n_worlds and db_mod.get_setting(con, "setup_done") != "1"
        # THE SHELF DESCRIBES THE REBUILT RECORD, because that is what its
        # Scan button now writes to. It described the old one for a few hours
        # after the scan crossed over, which meant the card said "134 entities"
        # beside a button that would produce them from zero - a page arguing
        # with the control on it.
        worlds = _shelf(con)
        # The configured local backend is down but startable: offer one
        # prominent button (auto Ollama/LM Studio, or the author's own
        # start command when one is configured in Settings). ONLY for
        # setups that actually use the local backend — active, or routed
        # to by a task; claude/API-only users never see it.
        from .. import health
        # probe=False: if the answer is not already cached this returns
        # `probing` INSTEAD of holding the page open for the better part of a
        # second. The banner then arrives from /backend.json a moment later.
        state = health.backend_state(con, probe=False)
        local_start = state["start"] if state["kind"] == "server_down" else None
        backend_probing = state["kind"] == "probing"
        demo_dismissed = db_mod.get_setting(con, "demo_dismissed") == "1"
        upd = updater.cached_state(con)
        show_update = updater.should_banner(
            upd, db_mod.get_setting(con, "update_channel"))
    return render(request, "library.html", library=worlds, discovered=discovered,
                  upd=upd, show_update=show_update,
                  version=updater.__version__,
                  rescanned=rescanned, manuscripts_dir=str(MANUSCRIPTS_DIR),
                  local_start=local_start, backend_probing=backend_probing,
                  fresh=fresh,
                  projects=_project.registered(),
                  project_open=str(_project.ACTIVE or ""),
                  project_pending=_project.pending(),
                  project_missing=_project.MISSING,
                  has_demo=any(w["name"] == DEMO_WORLD_NAME for w in worlds),
                  demo_dismissed=demo_dismissed)


@router.get("/carry", response_class=HTMLResponse)
def carry_screen(request: Request):
    """The 0.3 -> 0.4 handover. This version keeps its records in a new
    database file; an updated install lands here before anything has written
    to it, and chooses once. Only offered into an EMPTY record - the carry
    preserves the earlier file's ids, so a record that has minted its own
    would collide with them."""
    from .. import db as db_mod, scan
    worlds = scan.legacy_worlds()
    if not worlds:
        return web.notice(
            request, "info", "There is nothing to carry across.",
            remedy="No earlier database with manuscripts in it was found "
                   "beside this one.",
            actions=[{"href": "/", "label": "Library"}])
    with db_conn() as con:
        live = con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"]
        portraits = len(scan.earlier_portraits(con))
    if live:
        return web.notice(
            request, "blocked",
            "Carrying across is only offered into an empty record.",
            remedy="This database already holds worlds of its own, and the "
                   "carry keeps the earlier file's numbering - the two would "
                   "collide. The earlier file is untouched at "
                   f"{db_mod.LEGACY_DB_PATH}.",
            actions=[{"href": "/", "label": "Library"}])
    # `earlier`, not `worlds`: the shell's sidebar lists whatever is passed
    # as `worlds`, so the earlier file's worlds appeared there as links to
    # pages that do not exist until they are carried.
    return render(request, "carry.html", earlier=worlds,
                  portraits=portraits,
                  portraits_to=f"portraits/{scan.EARLIER_PORTRAITS}",
                  legacy_path=str(db_mod.LEGACY_DB_PATH))


@router.post("/carry")
def carry_choose(request: Request, choice: str = Form(...)):
    from .. import db as db_mod, scan
    with db_conn() as con:
        if choice != "across":
            db_mod.set_setting(con, "carry_choice", "fresh")
            # Either answer starts entity numbers at 1, and a portrait is
            # named for its entity's number.
            aside = scan.set_aside_portraits(con)
            return web.flash("/", "Starting fresh. The earlier file is "
                                  "untouched." + _portraits_moved(aside))
        if con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"]:
            return web.notice(
                request, "blocked",
                "Carrying across is only offered into an empty record.",
                remedy="A world was created here since the screen was opened.",
                actions=[{"href": "/", "label": "Library"}], status_code=409)
        # BEFORE anything is carried, while the record is certainly empty.
        aside = scan.set_aside_portraits(con)
        worlds = scan.legacy_worlds()
        chapters = notes = 0
        for w in worlds:
            moved = scan.carry_manuscripts(w["id"])
            chapters += moved["chapters"]
            notes += moved["notes"]
        scan.carry_settings(con)
        db_mod.set_setting(con, "carry_choice", "carried")
        n = len(worlds)
        return web.flash("/", f"Carried {n} world{'s' if n != 1 else ''} · "
                              f"{chapters} chapters"
                              + (f" · {notes} note{'s' if notes != 1 else ''}"
                                 if notes else "")
                              + ". Scanning rebuilds the wiki."
                              + _portraits_moved(aside))


def _portraits_moved(n: int) -> str:
    from .. import scan
    if not n:
        return ""
    return (f" {n} portrait{'s' if n != 1 else ''} moved to "
            f"portraits/{scan.EARLIER_PORTRAITS}.")


@router.get("/backup.zip")
def backup_zip():
    """Everything worth saving, one download: a consistent DB snapshot plus
    portraits and custom themes. Manuscripts are the author's own files and
    stay where they are."""
    import io
    import sqlite3
    import tempfile
    import time as _time
    import zipfile
    from fastapi.responses import Response

    from .. import db as db_mod

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        tmp = Path(tempfile.mkdtemp()) / "wikimatica.db"
        src = sqlite3.connect(db_mod.DB_PATH)
        dst = sqlite3.connect(tmp)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        z.write(tmp, "wikimatica.db")
        tmp.unlink(missing_ok=True)
        for folder in ("portraits", "themes"):
            p = db_mod.DB_PATH.parent / folder
            if p.is_dir():
                for f in sorted(p.rglob("*")):
                    if f.is_file():
                        z.write(f, f"{folder}/{f.relative_to(p)}")
    stamp = _time.strftime("%Y%m%d-%H%M")
    return Response(
        buf.getvalue(), media_type="application/zip",
        headers={"Content-Disposition":
                 f'attachment; filename="wikimatica-backup-{stamp}.zip"'})


@router.get("/toggle_reader")
def toggle_reader(back: str = "/"):
    """Where the tray's square pointed until 1.0.0, kept for a page left open
    across the update. Reader view was a mode of the app that this switched
    with a year-long cookie; it is the built website now
    (routers/website.py), nothing reads the cookie, and this takes it away."""
    resp = RedirectResponse(back if back.startswith("/") else "/", status_code=303)
    resp.delete_cookie("reader_mode")
    return resp


@router.post("/demo/dismiss")
def demo_dismiss():
    """Hide the shelf's demo offer for good. A DB setting, not a cookie: the
    author said no once; another browser should not re-ask. The Setup wizard
    keeps offering it regardless — that is where the option lives on."""
    from .. import db as db_mod
    with db_conn() as con:
        db_mod.set_setting(con, "demo_dismissed", "1")
    return RedirectResponse("/", status_code=303)


@router.post("/worlds")
def create_world(name: str = Form(...), source_folder: str = Form("")):
    name = name.strip()
    folder = source_folder.strip() or str(MANUSCRIPTS_DIR / name)
    Path(folder).mkdir(parents=True, exist_ok=True)
    with db_conn() as con:
        cur = con.execute("INSERT INTO worlds (name, source_folder, created_at) "
                          "VALUES (?, ?, ?)", (name, folder, time.time()))
        _db.new_world_defaults(con, cur.lastrowid)
        con.commit()
    return RedirectResponse("/", status_code=303)


@router.post("/worlds/{world_id}/tone")
def world_tone(world_id: int, tone: str = Form("")):
    with db_conn() as con:
        con.execute("UPDATE worlds SET tone=? WHERE id=?", (tone.strip(), world_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/manuscripts", status_code=303)


@router.post("/worlds/{world_id}/stories")
def create_story(world_id: int, name: str = Form(...), ord: int = Form(0)):
    with db_conn() as con:
        con.execute("INSERT INTO stories (world_id, name, ord) VALUES (?, ?, ?)",
                    (world_id, name.strip(), ord))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/manuscripts", status_code=303)


@router.post("/stories/{story_id}/works")
def create_work(story_id: int, title: str = Form(...), source_path: str = Form(...),
                ord: int = Form(0)):
    with db_conn() as con:
        con.execute("INSERT INTO works (story_id, title, source_path, ord) VALUES (?, ?, ?, ?)",
                    (story_id, title.strip(), source_path.strip(), ord))
        row = con.execute(
            "SELECT world_id FROM stories WHERE id=?", (story_id,)).fetchone()
        con.commit()
    return RedirectResponse(
        f"/world/{row['world_id']}/manuscripts" if row else "/", status_code=303)


def _story_dir(con, world, story_id: str, new_story: str) -> tuple[Path, str]:
    """Where an added manuscript should land on disk, creating the story folder
    if needed. Returns (directory, story label for the flash message)."""
    base = world_folder(con, world)
    base.mkdir(parents=True, exist_ok=True)
    if story_id.strip().isdigit():
        story = con.execute("SELECT * FROM stories WHERE id=? AND world_id=?",
                            (int(story_id), world["id"])).fetchone()
        if story:
            if story["name"].lower() == "main":
                return base, story["name"]
            for d in base.iterdir():
                if d.is_dir() and not d.name.startswith(("_", ".")) \
                        and ingest.parse_story_prefix(d.name, 0)["name"].lower() \
                        == story["name"].lower():
                    return d, story["name"]
            prefix = (f"{story['ord']}{story['sub']}" if story["sub"]
                      else f"{story['ord']:02d}")
            d = base / f"{prefix} - {ingest.safe_filename(story['name'], 'Story')}"
            d.mkdir(exist_ok=True)
            return d, story["name"]
    name = ingest.safe_filename(new_story, "").strip()
    if not name:
        return base, "Main"
    next_ord = (con.execute(
        "SELECT COALESCE(MAX(ord), 0) AS m FROM stories WHERE world_id=? "
        "AND timeline='main'", (world["id"],)).fetchone()["m"] or 0) + 1
    d = base / f"{next_ord:02d} - {name}"
    d.mkdir(exist_ok=True)
    return d, name


def _work_filename(con, dest: Path, stem: str, ext: str) -> str:
    """Keep an existing NN prefix; otherwise prefix by arrival order so the
    reading order stays deterministic."""
    stem = ingest.safe_filename(stem, "Untitled")
    if not ingest.ORDER_PREFIX.match(stem):
        existing = len(ingest._manuscript_files(dest)) if dest.is_dir() else 0
        stem = f"{existing + 1:02d} - {stem}"
    return stem + ext


@router.post("/world/{world_id}/upload")
async def upload_work(request: Request, world_id: int,
                      file: UploadFile = File(...),
                      story_id: str = Form(""), new_story: str = Form("")):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ingest.MANUSCRIPT_EXTS:
        return web.notice(
            request, "blocked", "Wikimatica cannot read that kind of file.",
            remedy="Manuscripts must be "
                   f"{', '.join(ingest.MANUSCRIPT_EXTS)}. Most writing "
                   "software can export one of those.",
            actions=[{"href": f"/world/{world_id}", "label": "Back to the world"}],
            status_code=400)
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        dest_dir, story_label = _story_dir(con, world, story_id, new_story)
        dest = dest_dir / _work_filename(
            con, dest_dir, Path(file.filename or "upload").stem, suffix)
        written = 0
        with dest.open("wb") as out:
            while chunk := await file.read(1 << 20):
                written += len(chunk)
                if written > UPLOAD_MAX_BYTES:
                    out.close()
                    dest.unlink(missing_ok=True)
                    return web.notice(
                        request, "blocked",
                        "That file is over the 40 MB limit.",
                        remedy="A manuscript that large is usually a document "
                               "with images embedded in it. Split it by story "
                               "or export the text without the pictures.",
                        actions=[{"href": f"/world/{world_id}",
                                  "label": "Back to the world"}],
                        status_code=413)
                out.write(chunk)
        ingest.discover_world(con, world_id, world_folder(con, world))
    msg = quote(f"{dest.name} added to {story_label}. Preview what a scan would read below.")
    return RedirectResponse(f"/world/{world_id}/scan?msg={msg}", status_code=303)


@router.post("/world/{world_id}/paste")
def paste_work(world_id: int, title: str = Form(...), text: str = Form(...),
               story_id: str = Form(""), new_story: str = Form("")):
    """Paste manuscript text straight into the world: saved as a .md work file,
    registered, and offered to the next scan — no file manager required."""
    if not text.strip():
        return RedirectResponse("/", status_code=303)
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        dest_dir, story_label = _story_dir(con, world, story_id, new_story)
        dest = dest_dir / _work_filename(con, dest_dir, title, ".md")
        dest.write_text(text.strip() + "\n", encoding="utf-8")
        ingest.discover_world(con, world_id, world_folder(con, world))
    msg = quote(f"{dest.name} added to {story_label}. Preview what a scan would read below.")
    return RedirectResponse(f"/world/{world_id}/scan?msg={msg}", status_code=303)


@router.post("/demo")
def create_demo_world(request: Request):
    """Copy the bundled public-domain demo manuscript into manuscripts/ and
    register it, so the first scan has something real to read."""
    with db_conn() as con:
        row = con.execute("SELECT id FROM worlds WHERE name=?",
                          (DEMO_WORLD_NAME,)).fetchone()
        if row:
            return RedirectResponse(f"/world/{row['id']}/scan", status_code=303)
        if not DEMO_DIR.is_dir() or not any(DEMO_DIR.glob("*.md")):
            return web.notice(
                request, "error",
                "The demo world is missing from this copy of Wikimatica.",
                remedy="The `demo/` folder ships with the download and holds "
                       "Alice in Wonderland. Re-downloading restores it. You "
                       "can still add a world of your own.",
                actions=[{"href": "/", "label": "Back to the Library"}],
                status_code=404)
        folder = MANUSCRIPTS_DIR / DEMO_WORLD_NAME
        folder.mkdir(parents=True, exist_ok=True)
        for p in sorted(DEMO_DIR.glob("*.md")):
            shutil.copy(p, folder / p.name)
        cur = con.execute(
            "INSERT INTO worlds (name, source_folder, tone, created_at) "
            "VALUES (?, ?, ?, ?)",
            (DEMO_WORLD_NAME, str(folder),
             "Victorian nonsense fantasy; whimsical, dream-logic, wordplay",
             time.time()))
        # The id comes from the INSERT itself: the defaults below write a
        # settings row, after which last_insert_rowid() is that row's.
        world_id = cur.lastrowid
        _db.new_world_defaults(con, world_id)
        ingest.discover_world(con, world_id, folder)
    msg = quote("Demo world ready. This preview shows exactly what a scan would "
                "send to your LLM backend — nothing is sent until you confirm.")
    return RedirectResponse(f"/world/{world_id}/scan?msg={msg}", status_code=303)


@router.get("/world/{world_id}/health", response_class=HTMLResponse)
def world_health(request: Request, world_id: int):
    """What needs attention: staleness, open threads, continuity flags. Split
    off the dashboard so that page can be about authoring, not triage."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        # Flags are conditions: verify them before showing them, so one you
        # just fixed is gone when you get here rather than at the next cleanup.
        flagcheck.recheck(con, world_id)
        stale = mentions.staleness(con, world_id)
        threads = [dict(r) for r in con.execute(
            "SELECT t.*, s.name AS story_name FROM threads t JOIN stories s ON t.story_id=s.id "
            # `open` IS A `thread_state`, NOT A STATUS. Written as
            # `status='open'` this matched nothing at all, so the Health
            # page's thread list has been empty for as long as it has
            # existed - the two-column split exists precisely to stop this
            # and the column names are close enough to walk into anyway.
            "WHERE s.world_id=? AND t.thread_state='open' "
            "AND t.status != 'obsolete' ORDER BY t.id", (world_id,)).fetchall()]
        # Quick-close pays a thread off at the latest chapter of ITS OWN story
        # (a payoff can't live in another story) — tell the page which one.
        last_by_story: dict = {}
        for t in threads:
            sid = t["story_id"]
            if sid not in last_by_story:
                row = con.execute(
                    "SELECT c.ordinal FROM chapters c JOIN works w ON c.work_id=w.id "
                    "WHERE w.story_id=? ORDER BY w.ord DESC, c.ordinal DESC LIMIT 1",
                    (sid,)).fetchone()
                last_by_story[sid] = row["ordinal"] if row else None
            t["last_ordinal"] = last_by_story[sid]
        flags = [dict(r) for r in con.execute(
            "SELECT f.*, e.name AS entity_name FROM flags f LEFT JOIN entities e ON f.entity_id=e.id "
            "WHERE f.status IN ('open','suppressed_by_note') "
            "AND f.world_id=? ORDER BY f.status='open' DESC, f.id DESC",
            (world_id,)).fetchall()]
        # Drift clusters: which spellings are themselves entities — the ✎ modal
        # offers a merge ruling only when two of them are.
        for f in flags:
            if f["kind"] != "terminology":
                continue
            f["sp_entities"] = [
                sp for sp in drift_spellings(f["detail"])
                if con.execute(
                    "SELECT 1 FROM entities WHERE world_id=? AND status != "
                    "'obsolete' AND LOWER(name)=LOWER(?)",
                    (world_id, sp)).fetchone()]
        # Reading position: the one-off filter gives entities introduced in
        # the last chapters a grace period, so new cast isn't culled.
        order = mentions.reading_order(con, world_id)
        peak = max((s["total_mentions"] for s in stale), default=0)
    return render(request, "health.html", world=dict(world), stale=stale,
                  threads=threads, flags=flags, peak_mentions=peak,
                  n_chapters=len(order), one_off_pct=mentions.ONE_OFF_PCT,
                  grace_chapters=mentions.GRACE_CHAPTERS)


@router.post("/world/{world_id}/cleanup")
def world_cleanup_run(world_id: int):
    """Health's one-button mechanical sweep: alias hygiene, relationship
    consolidation, the duplicate-fact sweep, retirement-stray routing, the
    terminology check, and the em-dash rewrite — pure Python, judgments to
    the Queue/Health, index and stubs rebuilt."""
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        s = extraction.world_cleanup(con, world_id)
    bits = []
    if s["dup_pairs"]:
        bits.append(f"{s['dup_pairs']} duplicate fact pair(s) queued")
    if s["strays_queued"]:
        bits.append(f"{s['strays_queued']} stray fact(s) queued as guesses")
    if s["strays_flagged"]:
        bits.append(f"{s['strays_flagged']} stray fact(s) flagged")
    if s["rel_merged"]:
        bits.append(f"{s['rel_merged']} relationship row(s) merged")
    if s["groups_merged"]:
        bits.append(f"{s['groups_merged']} duplicate group(s) folded together")
    if s["groups_dropped"]:
        bits.append(f"{s['groups_dropped']} empty group(s) removed")
    if s["aliases_auto"]:
        bits.append(f"{s['aliases_auto']} safe alias(es) auto-approved")
    if s["alias_dupes"]:
        bits.append(f"{s['alias_dupes']} duplicate alias(es) removed")
    if s["drift_flags"]:
        bits.append(f"{s['drift_flags']} spelling-drift flag(s) raised")
    if s["dashes_fixed"]:
        bits.append(f"{s['dashes_fixed']} em-dash rewrite(s) applied")
    if s.get("extraction_holes"):
        bits.append(f"{s['extraction_holes']} under-scanned chapter(s) flagged")
    if s.get("orphans_cleared"):
        bits.append(f"{s['orphans_cleared']} orphaned row(s) cleared")
    if s["flags_resolved"]:
        bits.append(f"{s['flags_resolved']} stale flag(s) cleared")
    if s["moot_proposals"]:
        bits.append(f"{s['moot_proposals']} stale proposal(s) cleared")
    msg = ("Cleanup finished: " + "; ".join(bits)
           if bits else "Cleanup finished: nothing needed cleaning") \
        + ". Mentions reindexed, stubs refreshed."
    return RedirectResponse(f"/world/{world_id}/health?msg={quote(msg)}",
                            status_code=303)


def _shelf(rec) -> list[dict]:
    """Build the Library from the same connection and world as its links."""
    out = []
    for w in rec.execute("SELECT * FROM worlds ORDER BY name").fetchall():
        wid = w["id"]
        ch = rec.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(WM_WORDS(c.text)),0) words, "
            "SUM(CASE WHEN c.last_extracted_hash IS NOT NULL AND "
            "c.last_extracted_hash = c.content_hash THEN 1 ELSE 0 END) scanned "
            "FROM chapters c JOIN works k ON c.work_id=k.id "
            "JOIN stories s ON k.story_id=s.id WHERE s.world_id=?",
            (wid,)).fetchone()
        ents = rec.execute(
            "SELECT COUNT(*) n FROM entities WHERE world_id=? "
            "AND status != 'obsolete'",
            (wid,)).fetchone()["n"]
        stubs = rec.execute(
            "SELECT COUNT(*) n FROM entities e "
            "LEFT JOIN pages p ON p.entity_id=e.id WHERE e.world_id=? "
            "AND e.status != 'obsolete' AND (p.kind IS NULL OR p.kind='stub')", (wid,)).fetchone()["n"]
        waiting = authority.queue_load(rec, wid)["total"]
        touched = rec.execute(
            "SELECT MAX(t) FROM (SELECT MAX(e.created_at) t FROM entities e WHERE e.world_id=? "
            "UNION ALL SELECT MAX(f.created_at) FROM facts f JOIN entities e ON e.id=f.entity_id "
            "WHERE e.world_id=? UNION ALL SELECT MAX(p.generated_at) FROM pages p "
            "JOIN entities e ON e.id=p.entity_id WHERE e.world_id=?)", (wid, wid, wid)
        ).fetchone()[0]
        out.append({**dict(w), **web.world_identity(rec, w), "touched": touched, "stats": {
            "entities": ents, "pending": waiting,
            "chapters": ch["n"] or 0, "words": ch["words"] or 0,
            "scanned": ch["scanned"] or 0, "stubs": stubs,
            "articles": ents - stubs,
            "outdated": len(pages.outdated_counts(rec, wid))}})
    return out


def _world_state(con, world_id: int) -> dict:
    """What a world needs from you, in the numbers its shelf card shows. One
    place, so the card and anything that follows it agree on what "stale"
    means — the same discipline authority.queue_load enforces for the queue."""
    chapters = con.execute(
        "SELECT COUNT(*) n, SUM(CASE WHEN c.last_extracted_hash IS NOT NULL "
        "AND c.last_extracted_hash = c.content_hash THEN 1 ELSE 0 END) scanned "
        "FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (world_id,)).fetchone()
    stubs = con.execute(
        "SELECT COUNT(*) n FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
        "WHERE e.world_id=? AND e.entity_state='active' "
        "AND e.status != 'obsolete' AND (p.kind IS NULL OR p.kind='stub')", (world_id,)).fetchone()["n"]
    return {"chapters": chapters["n"] or 0, "scanned": chapters["scanned"] or 0,
            "stubs": stubs, "outdated": len(pages.outdated_counts(con, world_id))}


def _world_sources(con, world_id: int) -> list[dict]:
    """Stories with their works — the structure that used to be folded into
    the Library for every world at once, now shown on the world it describes."""
    out = []
    for st in con.execute("SELECT * FROM stories WHERE world_id=? ORDER BY ord, sub",
                          (world_id,)).fetchall():
        works = [dict(r) for r in con.execute(
            "SELECT w.*, (SELECT COUNT(*) FROM chapters c WHERE c.work_id=w.id) "
            "AS n_chapters FROM works w WHERE story_id=? ORDER BY ord",
            (st["id"],)).fetchall()]
        for w in works:
            # One classification for the whole manuscript where its chapters
            # agree; '' where they do not, which the screen reads as Mixed.
            roles = {r["role"] for r in con.execute(
                "SELECT DISTINCT role FROM chapters WHERE work_id=?",
                (w["id"],))}
            w["role"] = roles.pop() if len(roles) == 1 else ""
            # The row shows the FILE'S name; the full path rides on hover.
            w["source_name"] = Path(w["source_path"]).name \
                if w["source_path"] else ""
        out.append({**dict(st), "works": works})
    return out


@router.get("/world/{world_id}/admin", response_class=HTMLResponse)
def world_admin(request: Request, world_id: int):
    """Configuration and destructive operations, off the working surfaces."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        stories = _world_sources(con, world_id)
        ignored = sorted(ingest.work_ignores(con, world_id))
        species_on = "species" not in _db.kinds_off(con, world_id)
        from .. import properties as props
        prop_cfg = props.world_config(con, world_id)
        enabled_props = [{"key": k, "label": props.label_of(k)}
                         for k in prop_cfg["enabled"]]
        discovered_props = props.discover(con, world_id)
    others = [{"id": w["id"], "label": w["title"] or "Untitled"}
              for st in stories for w in st["works"]]
    return render(request, "admin.html", world=dict(world), stories=stories,
                  species_on=species_on, work_options=others,
                  work_relations=[{"id": k, "label": v}
                                  for k, v in _db.WORK_RELATIONS],
                  type_labels_all=web.type_labels(world_id),
                  enabled_props=enabled_props,
                  discovered_props=discovered_props,
                  ignored=ignored)


@router.post("/world/{world_id}/properties/enable")
def property_enable(request: Request, world_id: int, name: str = Form("")):
    """Enable a world-specific infobox property (discovered or typed)."""
    from .. import properties as props
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        key = props.enable_property(con, world_id, name)
        con.commit()
    msg = (f"Enabled property {props.label_of(key)}." if key
           else "Already built in or blank.")
    return web.flash(f"/world/{world_id}/admin#properties", msg,
                     "success" if key else "info")


@router.post("/world/{world_id}/properties/disable")
def property_disable(request: Request, world_id: int, key: str = Form("")):
    from .. import properties as props
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        props.disable_property(con, world_id, key)
        con.commit()
    return web.flash(f"/world/{world_id}/admin#properties",
                     "Property removed.", "info")


@router.post("/world/{world_id}/properties/dismiss")
def property_dismiss(request: Request, world_id: int, key: str = Form("")):
    from .. import properties as props
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        props.dismiss_property(con, world_id, key)
        con.commit()
    return web.flash(f"/world/{world_id}/admin#properties",
                     "Suggestion dismissed.", "info")


@router.get("/world/{world_id}/manuscripts", response_class=HTMLResponse)
def manuscripts_page(request: Request, world_id: int):
    """Manuscripts: the files a world is built from, their order, what each
    is for and how they stand to one another."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        stories = _world_sources(con, world_id)
        ignored = sorted(ingest.work_ignores(con, world_id))
        from .. import gdocs
        google_docs = gdocs.links(con, world_id)
        google = gdocs.status()
    others = [{"id": w["id"], "label": w["title"] or "Untitled"}
              for st in stories for w in st["works"]]
    return render(request, "manuscripts.html", world=dict(world),
                  stories=stories, ignored=ignored, work_options=others,
                  google=google, google_docs=google_docs,
                  google_redirect=str(request.base_url).rstrip("/")
                  + "/google/callback",
                  work_relations=[{"id": k, "label": v}
                                  for k, v in _db.WORK_RELATIONS])


def _work_world(con, work_id: int):
    """(work row, world_id) or (None, None) — a work reaches its world
    through its story."""
    row = con.execute(
        "SELECT w.*, s.world_id AS world_id FROM works w "
        "JOIN stories s ON w.story_id=s.id WHERE w.id=?",
        (work_id,)).fetchone()
    return (row, row["world_id"]) if row else (None, None)


def _run_going(con, world_id: int) -> bool:
    return bool(con.execute(
        "SELECT 1 FROM runs WHERE world_id=? AND status='running' LIMIT 1",
        (world_id,)).fetchone())


@router.post("/works/{work_id}/edit")
def work_edit(request: Request, work_id: int, title: str = Form(...),
              order: int = Form(0), story_id: int = Form(...),
              role: str = Form(""), relation: str = Form(""),
              relation_to: str = Form(""), relation_at: str = Form("")):
    """Rename, reorder, or move a manuscript to another story (2026-09-09,
    his ruling: metadata only — the text stays the file's, or the paste's).
    The folder sync matches a file by PATH, so a renamed or moved work is
    not re-registered beside itself."""
    with db_conn() as con:
        wk, world_id = _work_world(con, work_id)
        if wk is None:
            return web.notice(
                request, "error", "There is no manuscript with that id.",
                remedy="It may have been removed since this page was loaded.",
                actions=[{"href": "/", "label": "Library"}], status_code=404)
        if _run_going(con, world_id):
            return web.notice(
                request, "blocked", "A run is reading this world right now.",
                remedy="Wait for it to finish, or stop it from the Runs page.",
                actions=[{"href": f"/world/{world_id}/manuscripts",
                          "label": "Back to the world"}], status_code=409)
        title = title.strip()
        if not title:
            return web.flash(f"/world/{world_id}/manuscripts",
                             "A manuscript needs a title.", "error")
        dest = con.execute("SELECT 1 FROM stories WHERE id=? AND world_id=?",
                           (story_id, world_id)).fetchone()
        con.execute("UPDATE works SET title=?, ord=?, story_id=? WHERE id=?",
                    (title, order, story_id if dest else wk["story_id"],
                     work_id))
        # HOW IT STANDS TO ANOTHER MANUSCRIPT. The other manuscript must be
        # one of this world's and not this one; anything else stores no
        # relationship rather than a pointer at nothing.
        other = con.execute(
            "SELECT w.id FROM works w JOIN stories s ON s.id=w.story_id "
            "WHERE w.id=? AND s.world_id=? AND w.id != ?",
            (int(relation_to) if relation_to.strip().isdigit() else 0,
             world_id, work_id)).fetchone()
        needs = relation in ("continuation", "prequel", "parallel")
        if relation not in dict(_db.WORK_RELATIONS) or (needs and not other):
            relation = ""
        con.execute(
            "UPDATE works SET relation=?, relation_to=?, relation_at=? "
            "WHERE id=?",
            (relation, other["id"] if needs and relation else None,
             relation_at.strip()[:12] if relation == "parallel" else "",
             work_id))
        # A classification set here applies to every chapter of the
        # manuscript. Blank (a Mixed manuscript left alone) changes none.
        from .. import db as db_mod
        if role in dict(db_mod.CHAPTER_ROLES):
            changed = con.execute(
                "UPDATE chapters SET role=? WHERE work_id=? AND role != ?",
                (role, work_id, role)).rowcount
            if changed:
                mentions.reindex_world(con, world_id)
        con.commit()
    return web.flash(f"/world/{world_id}/manuscripts", f"Saved {title}.")


@router.post("/world/{world_id}/chapter/{chapter_id}/role")
def chapter_role(request: Request, world_id: int, chapter_id: int,
                 role: str = Form(...)):
    """Classify one chapter: manuscript, reference material or excluded.
    Reference is read for the record and left out of the story's order;
    excluded is not read or counted at all. Nothing already recorded is
    deleted: the classification decides what is read from here on."""
    back = f"/world/{world_id}/chapter/{chapter_id}"
    from .. import db as db_mod
    labels = dict(db_mod.CHAPTER_ROLES)
    if role not in labels:
        return web.flash(back, "Unknown classification.", "error")
    with db_conn() as con:
        row = con.execute(
            "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE c.id=? AND s.world_id=?",
            (chapter_id, world_id)).fetchone()
        get_or_404(row, "chapter")
        if _run_going(con, world_id):
            return web.flash(back, "A run is reading this world right now.",
                             "blocked")
        con.execute("UPDATE chapters SET role=? WHERE id=?", (role, chapter_id))
        mentions.reindex_world(con, world_id)
        con.commit()
    return web.flash(back, f"{labels[role]}.")


@router.post("/works/{work_id}/delete")
def work_delete(request: Request, work_id: int):
    """Remove a manuscript from the wiki (2026-09-09, his ruling: delete +
    remember). The FILE IS NEVER TOUCHED; a file-backed path goes on the
    world's ignore list so the folder sync does not bring it straight back,
    with Restore on the admin page as the way back."""
    with db_conn() as con:
        wk, world_id = _work_world(con, work_id)
        if wk is None:
            return web.notice(
                request, "error", "There is no manuscript with that id.",
                remedy="It may have been removed since this page was loaded.",
                actions=[{"href": "/", "label": "Library"}], status_code=404)
        if _run_going(con, world_id):
            return web.notice(
                request, "blocked", "A run is reading this world right now.",
                remedy="Wait for it to finish, or stop it from the Runs page.",
                actions=[{"href": f"/world/{world_id}/manuscripts",
                          "label": "Back to the world"}], status_code=409)
        out = ingest.delete_work(con, work_id)
        if wk["source_path"]:
            ingest.ignore_work(con, world_id, wk["source_path"])
    n = out["chapters"]
    kept = " The file stays on disk and will not be re-registered." \
        if wk["source_path"] else ""
    return web.flash(
        f"/world/{world_id}/manuscripts",
        f"Removed {wk['title']} · {n} chapter{'' if n == 1 else 's'}.{kept}")


@router.post("/world/{world_id}/works/restore")
def work_restore(request: Request, world_id: int,
                 source_path: str = Form(...)):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        ingest.unignore_work(con, world_id, source_path)
        # Re-register it now rather than on some later visit — the press
        # should be the thing that brings it back.
        if world["source_folder"]:
            ingest.discover_world(con, world_id, Path(world["source_folder"]))
    return web.flash(f"/world/{world_id}/manuscripts",
                     "Restored. Its chapters return on the next scan.")


@router.get("/features", response_class=HTMLResponse)
def app_features(request: Request):
    """The directory with no world open: the app's own pages.

    The tray carries Settings, All features and Help at ALL times (his note
    2026-09-03), and two of those three were world-scoped paths. A square
    that vanishes on the Library is a square that has to be learned twice.
    """
    return render(request, "features.html", world=None)


@router.get("/world/{world_id}/features", response_class=HTMLResponse)
def world_features(request: Request, world_id: int):
    """The feature directory, its own page (the dashboard keeps a slim
    collapsed strip that links here)."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
    return render(request, "features.html", world=dict(world))


@router.get("/world/{world_id}/todo", response_class=HTMLResponse)
def world_todo(request: Request, world_id: int):
    """What needs RUNNING, in full: the dashboard's "to run" tally opened up.
    Stubs and out-of-date articles list completely here (the dashboard shows
    only the busiest few) with per-row selection, so a generation run is
    picked from the actual work rather than a blind threshold."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        stubs = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type, COALESCE(SUM(m.count),0) mentions "
            "FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
            "LEFT JOIN mentions m ON m.entity_id=e.id "
            "WHERE e.world_id=? AND e.entity_state='active' "
            "AND e.status != 'obsolete' AND (p.kind IS NULL OR p.kind='stub') "
            "GROUP BY e.id ORDER BY mentions DESC, e.name COLLATE NOCASE",
            (world_id,)).fetchall()]
        counts = pages.outdated_counts(con, world_id)
        outdated = []
        if counts:
            q = ",".join("?" * len(counts))
            outdated = sorted(
                ({**dict(r), "new_facts": counts[r["id"]]} for r in con.execute(
                    f"SELECT id, name, type FROM entities WHERE id IN ({q})",
                    list(counts)).fetchall()),
                key=lambda r: -r["new_facts"])
        unscanned = con.execute(
            "SELECT COUNT(*) n FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? AND "
            "(c.last_extracted_hash IS NULL OR c.last_extracted_hash != c.content_hash)",
            (world_id,)).fetchone()["n"]
        running = [dict(r) for r in con.execute(
            "SELECT id, kind FROM runs WHERE world_id=? AND status='running' "
            "ORDER BY id DESC", (world_id,)).fetchall()]
        prose_model = ai.prose_model(con)
        # One estimate per section, so the cost of "generate all of these" is
        # visible before anything is clicked.
        est_stub = budget.estimate_run(
            con, [], task="prose", calls=len(stubs),
            raw_tokens=sum(budget.prose_estimate(con, e["id"]) for e in stubs)) \
            if stubs else None
        est_outdated = budget.estimate_run(
            con, [], task="prose", calls=len(outdated),
            raw_tokens=sum(budget.prose_estimate(con, e["id"]) for e in outdated)) \
            if outdated else None
    return render(request, "todo.html", world=dict(world), stubs=stubs,
                  outdated=outdated, unscanned=unscanned, running=running,
                  prose_model=prose_model, est_stub=est_stub,
                  est_outdated=est_outdated)


@router.get("/world/{world_id}", response_class=HTMLResponse)
def dashboard(request: Request, world_id: int):
    # Linked Google Docs are checked when a world is opened, once an hour at
    # most, off this thread. A world with none never contacts Google.
    from . import gdrive
    gdrive.check_in_background(world_id)
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        # The dashboard is the authoring surface: what needs work, not the
        # whole cast (Browse has that) and not triage (Health has that).
        needs = {
            "stubs": [dict(r) for r in con.execute(
                "SELECT e.id, e.name, e.type, COALESCE(SUM(m.count),0) mentions "
                "FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
                "LEFT JOIN mentions m ON m.entity_id=e.id "
                "WHERE e.world_id=? AND e.entity_state='active' "
                "AND e.status != 'obsolete' AND (p.kind IS NULL OR p.kind='stub') "
                "GROUP BY e.id ORDER BY mentions DESC LIMIT 12",
                (world_id,)).fetchall()],
            "outdated": [], "recent": [],
        }
        outdated = pages.outdated_counts(con, world_id)
        if outdated:
            q = ",".join("?" * len(outdated))
            rows = con.execute(
                f"SELECT id, name, type FROM entities WHERE id IN ({q})",
                list(outdated)).fetchall()
            needs["outdated"] = sorted(
                ({**dict(r), "new_facts": outdated[r["id"]]} for r in rows),
                key=lambda r: -r["new_facts"])[:12]
        needs["stub_total"] = con.execute(
            "SELECT COUNT(*) n FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
            "WHERE e.world_id=? AND e.entity_state='active' AND e.status != 'obsolete' AND (p.kind IS NULL OR p.kind='stub')",
            (world_id,)).fetchone()["n"]
        needs["outdated_total"] = len(outdated)
        # Recently touched: newest fact, article, or the entity itself.
        needs["recent"] = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type, MAX(COALESCE(e.created_at, 0), "
            "  COALESCE((SELECT MAX(f.created_at) FROM facts f WHERE f.entity_id=e.id), 0), "
            "  COALESCE((SELECT MAX(p.generated_at) FROM pages p WHERE p.entity_id=e.id), 0)"
            ") AS touched FROM entities e "
            "WHERE e.world_id=? AND e.status != 'obsolete' "
            "AND touched > 0 ORDER BY touched DESC LIMIT 10", (world_id,)).fetchall()]
        # THE queue count, shared with the library cards.
        queue = authority.queue_load(con, world_id)
        pending = queue["entities"]
        running = [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else {}}
                   for r in con.execute(
            "SELECT * FROM runs WHERE world_id=? AND status='running' ORDER BY id DESC",
            (world_id,)).fetchall()]
        tiles = {
            "entities": con.execute(
                "SELECT COUNT(*) n FROM entities WHERE world_id=? "
                "AND status != 'obsolete'", (world_id,)).fetchone()["n"],
            "articles": con.execute(
                "SELECT COUNT(*) n FROM pages p JOIN entities e ON p.entity_id=e.id "
                "WHERE e.world_id=? AND e.status!='obsolete' AND p.kind IN ('prose','manual')",
                (world_id,)).fetchone()["n"],
            "facts": con.execute(
                "SELECT COUNT(*) n FROM facts f JOIN entities e ON f.entity_id=e.id "
                "WHERE e.world_id=? AND f.status != 'obsolete'", (world_id,)).fetchone()["n"],
            "chapters": con.execute(
                "SELECT COUNT(*) n FROM chapters c JOIN works k ON c.work_id=k.id "
                "JOIN stories s ON k.story_id=s.id WHERE s.world_id=?",
                (world_id,)).fetchone()["n"],
            "unscanned": con.execute(
                "SELECT COUNT(*) n FROM chapters c JOIN works k ON c.work_id=k.id "
                "JOIN stories s ON k.story_id=s.id WHERE s.world_id=? AND "
                "(c.last_extracted_hash IS NULL OR c.last_extracted_hash != c.content_hash)",
                (world_id,)).fetchone()["n"],
        }
        # Activity: canon facts recorded per day over the last four weeks —
        # the wiki growing, which is what a scan actually produces.
        import time as _time
        now = _time.time()
        days = 28
        buckets = [0] * days
        for r in con.execute(
                "SELECT CAST((? - f.created_at) / 86400 AS INT) AS ago, COUNT(*) n "
                "FROM facts f JOIN entities e ON f.entity_id=e.id "
                "WHERE e.world_id=? AND f.created_at IS NOT NULL AND f.created_at >= ? "
                "GROUP BY ago", (now, world_id, now - days * 86400)).fetchall():
            if 0 <= r["ago"] < days:
                buckets[days - 1 - r["ago"]] += r["n"]
        activity = {"days": buckets, "total": sum(buckets), "window": days}

        # What's outstanding, split the way the work splits: decisions only
        # you can make, and runs the LLM can do. Health's own numbers ride
        # along as a breakdown so the authoring page shows the drift too.
        flag_kinds = {r["kind"]: r["n"] for r in con.execute(
            "SELECT kind, COUNT(*) n FROM flags WHERE world_id=? "
            "AND status IN ('open','suppressed_by_note') GROUP BY kind",
            (world_id,)).fetchall()}
        # THE SAME COLUMN CONFUSION, and the same silent zero: this tile has
        # never shown a thread. One function answers "how many are open" now.
        from .. import threadcheck as _tc
        threads_n = _tc.counts(con, world_id)["open"]
        # Stale: exactly the rows the Health staleness list puts on screen —
        # the tile matches that page's own "N shown" counter, one for one.
        # Everything else there is a thin one-off the filter hides.
        stale_rows = mentions.staleness(con, world_id)
        stale_peak = max((s["total_mentions"] for s in stale_rows), default=0)
        n_ch = len(mentions.reading_order(con, world_id))
        quiet_n = sum(1 for s in stale_rows
                      if mentions.shown_by_default(s, stale_peak, n_ch))
        # The ruling side gets the same treatment the run side always had:
        # what is actually waiting, not just how much of it.
        needs["queue"] = [dict(r) for r in con.execute(
            "SELECT id, name, type, dup_hint_entity_id FROM entities "
            "WHERE world_id=? AND status='provisional' AND origin='ai' ORDER BY id LIMIT 8",
            (world_id,)).fetchall()]
        needs["proposals"] = queue["proposal_rows"][:8]
        needs["aliases"] = [dict(r) for r in con.execute(
            "SELECT a.alias, e.name FROM aliases a JOIN entities e ON a.entity_id=e.id "
            "WHERE e.world_id=? AND a.status='provisional' AND a.origin='ai' "
            "ORDER BY e.name COLLATE NOCASE LIMIT 6", (world_id,)).fetchall()]
        todo = {
            # Straight from authority.queue_load — the same total the library
            # card shows. Flags are Health's and get their own tiles per kind.
            "decisions": queue["total"],
            "run": needs["stub_total"] + needs["outdated_total"] + tiles["unscanned"],
            "parts": {"queue": queue["entities"], "proposals": queue["proposals"],
                      "flags": sum(flag_kinds.values()), "aliases": queue["aliases"],
                      "stubs": needs["stub_total"],
                      "outdated": needs["outdated_total"],
                      "unscanned": tiles["unscanned"]},
            "health": {"kinds": flag_kinds, "threads": threads_n, "quiet": quiet_n},
        }
        # THE OVERVIEW (2026-12-19): the notice board, the manuscripts as
        # chapter segments, categories, the website, and a calendar. Counted
        # in `overview`, from the numbers above where they already exist.
        from .. import build as build_mod, overview
        sources = overview.manuscripts(con, world_id)
        site = overview.website(con, dict(world))
        board = overview.notices(
            con, dict(world), decisions=queue["total"],
            outdated=needs["outdated_total"], sources=sources, site=site)
        tiles["words"] = overview.words(con, world_id)
        over = {"notices": board, "groups": overview.GROUPS,
                "sources": sources, "site": site,
                "categories": overview.categories(con, world_id),
                "calendar": overview.calendar(con, world_id),
                "build": build_mod.state(con, world_id)}
    return render(request, "dashboard.html", world=dict(world), needs=needs,
                  pending=pending, running=running, todo=todo,
                  tiles=tiles, activity=activity, over=over)


def _wipe_world_history(con, world_id: int) -> None:
    """Everything ABOUT the world that is not the manuscript and not the
    record: its runs and all their traces, its custom types, its dials.

    A reset that leaves these behind does not produce a new world - it
    produces a world with a past. Its Runs page still lists work that wrote
    nothing that still exists, the type list still holds categories the cast
    no longer uses, and a dial he set for a previous experiment silently
    steers the next one.
    """
    rids = [r["id"] for r in con.execute(
        "SELECT id FROM runs WHERE world_id=?", (world_id,)).fetchall()]
    rq = ",".join("?" * len(rids)) or "0"
    con.execute(f"DELETE FROM run_events WHERE run_id IN ({rq})", rids)
    con.execute(f"DELETE FROM instrument_events WHERE run_id IN ({rq})", rids)
    con.execute(f"DELETE FROM call_resolutions WHERE run_id IN ({rq})", rids)
    con.execute("DELETE FROM token_log WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM runs WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM entity_types WHERE world_id=?", (world_id,))
    # Dials are keyed (layer, scope); the world's own scope is its id as text.
    con.execute("DELETE FROM dials WHERE scope=?", (str(world_id),))


def _wipe_wiki_data(con, world_id: int) -> None:
    """Everything the LLM and the author BUILT for a world: entities and all
    that hangs off them, plus the world-scoped rulings. Manuscripts, stories
    and works are untouched — this is what a reset means, and the first half
    of what a delete means. Caller commits.

    Proposals and spin-off proposals used to survive a reset pointing at
    entities that no longer existed; they go here too.
    """
    eids = [r["id"] for r in con.execute(
        "SELECT id FROM entities WHERE world_id=?", (world_id,)).fetchall()]
    q = ",".join("?" * len(eids)) or "0"
    con.execute(f"DELETE FROM aliases WHERE entity_id IN ({q})", eids)
    con.execute(f"DELETE FROM mentions WHERE entity_id IN ({q})", eids)
    # WHAT HANGS OFF A FACT GOES BEFORE THE FACT. `dedup_ok` and `derivations`
    # both reference `facts(id)` with NO ACTION, and `db.connect` runs with
    # `PRAGMA foreign_keys = ON`, so deleting a fact either points at RAISES.
    # Both were cleared at the END of this function as orphan sweeps
    # ("delete rows whose fact is gone") — which can never run, because the
    # delete they were written to follow is the one that fails.
    #
    # It stayed invisible while both tables were empty, and a reset is exactly
    # when they are not: `dedup_ok` holds his "these are not duplicates"
    # rulings from the queue, so working the queue and then resetting is the
    # ordinary path into it. Four rows was all it took.
    fids = [r["id"] for r in con.execute(
        f"SELECT id FROM facts WHERE entity_id IN ({q})", eids).fetchall()]
    fq = ",".join("?" * len(fids)) or "0"
    con.execute(f"DELETE FROM dedup_ok WHERE fact_a IN ({fq}) OR fact_b IN ({fq})",
                (*fids, *fids))
    con.execute(f"DELETE FROM derivations WHERE fact_id IN ({fq})", fids)
    con.execute(f"DELETE FROM facts WHERE entity_id IN ({q})", eids)
    con.execute(f"DELETE FROM relationships WHERE entity_a IN ({q}) OR entity_b IN ({q})",
                (*eids, *eids))
    con.execute(f"DELETE FROM pages WHERE entity_id IN ({q})", eids)
    con.execute(f"DELETE FROM scene_digests WHERE entity_id IN ({q})", eids)
    con.execute(f"DELETE FROM fact_digests WHERE entity_id IN ({q})", eids)
    con.execute(f"DELETE FROM spinoff_proposals WHERE entity_id IN ({q}) "
                f"OR source_entity_id IN ({q})", (*eids, *eids))
    con.execute("DELETE FROM proposals WHERE world_id=?", (world_id,))
    con.execute(f"DELETE FROM flags WHERE world_id=? OR entity_id IN ({q})",
                (world_id, *eids))
    con.execute(f"DELETE FROM notes WHERE world_id=? "
                f"OR (target_kind='entity' AND target_id IN ({q}))",
                (world_id, *eids))
    con.execute("DELETE FROM group_members WHERE group_id IN "
                "(SELECT id FROM groups WHERE world_id=?)", (world_id,))
    con.execute("DELETE FROM groups WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM tombstones WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM term_ignores WHERE world_id=?", (world_id,))
    # THE REJECTION MEMORY, which outlived every reset until 2026-08-31 and
    # made a rescan quietly thinner than the one before it.
    #
    # `intake.refused_before` matches on the FINGERPRINT alone - deliberately,
    # because a claim re-proposed against a different sentence is the same
    # claim - so a rejection ruled in one cycle suppresses that claim in every
    # later scan of the world. Nothing here cleared it, and the one thing that
    # can, `anchors._lapse_rejections`, is reached only through `reanchor`,
    # which `scan` calls only for a REVISED chapter. A reset un-stamps its
    # chapters, so they come back as NEW and take `build` instead - and the
    # memory is never even looked at, let alone lapsed.
    #
    # The effect on a tuning loop is the bad kind: each reset-and-rescan can
    # produce strictly fewer facts than the last, the cause is invisible, and
    # it reads as the model or the profile having changed something it did
    # not. It is world-scoped and it suppresses future proposals, which is
    # exactly the two rulings above - it belongs beside them.
    con.execute("DELETE FROM rejections WHERE world_id=?", (world_id,))
    for lazy, sql, params in (
        ("section_owned", f"DELETE FROM section_owned WHERE entity_id IN ({q})", eids),
        ("infobox_views", f"DELETE FROM infobox_views WHERE entity_id IN ({q})", eids),
        ("name_rulings", "DELETE FROM name_rulings WHERE world_id=?", (world_id,)),
        ("entity_merges", "DELETE FROM entity_merges WHERE world_id=?", (world_id,)),
        ("entity_separate", "DELETE FROM entity_separate WHERE world_id=?", (world_id,)),
    ):
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                       "AND name=?", (lazy,)).fetchone():
            con.execute(sql, params)
    con.execute("DELETE FROM entities WHERE world_id=?", (world_id,))
    sids = [r["id"] for r in con.execute(
        "SELECT id FROM stories WHERE world_id=?", (world_id,)).fetchall()]
    sq = ",".join("?" * len(sids)) or "0"
    # THE REBUILT RECORD, which this function predates. Without it a reset
    # left every citation behind: `scan.deltas` calls a chapter NEW only when
    # nothing cites it, so the orphans made a freshly reset chapter read as
    # CHANGED instead - and the next fact to take a freed id inherited a dead
    # one's evidence. His words: a reset must leave nothing lingering.
    cids = [r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (world_id,)).fetchall()]
    cq = ",".join("?" * len(cids)) or "0"
    con.execute(f"DELETE FROM citations WHERE source_kind='chapter' "
                f"AND source_id IN ({cq})", cids)
    con.execute(f"DELETE FROM sentences WHERE source_kind='chapter' "
                f"AND source_id IN ({cq})", cids)
    con.execute(f"UPDATE chapters SET sentences_built_at=NULL, "
                f"splitter_version=NULL WHERE id IN ({cq})", cids)
    con.execute("DELETE FROM derivations WHERE fact_id NOT IN "
                "(SELECT id FROM facts)")
    con.execute(f"DELETE FROM page_sections WHERE entity_id IN ({q})", eids)
    con.execute("DELETE FROM review_actions WHERE world_id=?", (world_id,))
    # PER KIND, because `review_skips` keys on (target_kind, target_id) and
    # the kinds are DIFFERENT ID SPACES (finding 18). The old sweep matched
    # `target_id NOT IN (SELECT id FROM facts)` with no kind at all, so a
    # reset also deleted the skip on a PROPOSAL - or an event, or a thread -
    # whose id merely collided with a deleted fact's. No foreign key backs
    # this table, so it failed silently (finding 20, the half left unfixed).
    # A skip whose own target is gone is the orphan; nothing else is.
    from .. import review as _review
    for kind, table in list(_review.TABLE.items()) + [("proposal",
                                                       "proposals")]:
        # `sqlite_master` first, as `review._release_facts` does (finding
        # 21b): neither schema is a superset of the other, and a database one
        # `init()` built may hold `review_skips` without `cast_candidates`.
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name=?", (table,)).fetchone():
            continue
        con.execute(
            f"DELETE FROM review_skips WHERE target_kind=? AND "
            f"target_id NOT IN (SELECT id FROM {table})", (kind,))
    con.execute("DELETE FROM dedup_ok WHERE fact_a NOT IN "
                "(SELECT id FROM facts) OR fact_b NOT IN "
                "(SELECT id FROM facts)")
    con.execute(f"DELETE FROM threads WHERE story_id IN ({sq})", sids)
    con.execute(f"DELETE FROM events WHERE story_id IN ({sq})", sids)
    con.execute(f"DELETE FROM reader_model WHERE story_id IN ({sq})", sids)


@router.get("/world/{world_id}/restore", response_class=HTMLResponse)
def restore_view(request: Request, world_id: int, snapshot: str = ""):
    """The snapshots, and — once one is chosen — exactly what restoring it
    would replace. His rule: a restore says what it will do BEFORE it does it,
    so the button that performs one only exists next to a plan."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        rows = snapshots.listing()
        chosen = plan = None
        if snapshot:
            # Match by NAME against the listing rather than trusting the query
            # string as a path: a snapshot is a file, and a file name off a
            # request must never be joined onto a directory.
            chosen = next((r for r in rows if r["name"] == snapshot), None)
            if chosen and chosen["readable"]:
                plan = snapshots.preview(con, Path(chosen["path"]), world_id)
    return render(request, "restore.html", world=dict(world), snapshots=rows,
                  chosen=chosen, plan=plan)


@router.post("/world/{world_id}/restore")
def restore_do(request: Request, world_id: int, snapshot: str = Form(...)):
    """Put the world's record back. The confirm has already happened."""
    with db_conn() as con:
        rows = snapshots.listing()
        chosen = next((r for r in rows if r["name"] == snapshot), None)
        if not chosen or not chosen["readable"]:
            return web.flash(f"/world/{world_id}/restore",
                             "That snapshot is not there any more.", "error")
        result = snapshots.restore_world(con, Path(chosen["path"]), world_id)
    if not result["ok"]:
        return web.flash(f"/world/{world_id}/restore?snapshot={snapshot}",
                         result["blockers"][0], "blocked")
    back = sum(v for v in result["copied"].values())
    said = (f"{world_id and ''}Restored from {chosen['name']}: "
            f"{result['copied'].get('facts', 0)} facts and "
            f"{result['copied'].get('entities', 0)} entities are back "
            f"({back} rows in all).")
    if result.get("orphan_facts"):
        said += (f" {result['orphan_facts']} fact(s) came back without a "
                 "chapter stamp, because their chapter has been re-scanned "
                 "since.")
    if result.get("safety"):
        said += f" A snapshot was taken first: {result['safety']}."
    return web.flash(f"/world/{world_id}/admin", said, "success")


def remove_world_rows(con, world_id: int) -> None:
    """Every row a world owns, the world row included. No commit, no files.
    The delete route calls it on the live record; `project.save` calls it on
    a COPY, once per world that is not the one being saved."""
    _wipe_wiki_data(con, world_id)
    con.execute(
        "DELETE FROM chapters WHERE work_id IN (SELECT w.id FROM works w "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?)", (world_id,))
    con.execute(
        "DELETE FROM works WHERE story_id IN "
        "(SELECT id FROM stories WHERE world_id=?)", (world_id,))
    con.execute("DELETE FROM stories WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM entity_types WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM run_events WHERE run_id IN "
                "(SELECT id FROM runs WHERE world_id=?)", (world_id,))
    # token_log references runs(id), so it must go BEFORE runs — deleting
    # runs first trips the FK (field-found on the demo world). The OR
    # covers rows logged against this world's runs under another/no
    # world_id, which would strand the same constraint.
    con.execute("DELETE FROM token_log WHERE world_id=? OR run_id IN "
                "(SELECT id FROM runs WHERE world_id=?)",
                (world_id, world_id))
    con.execute("DELETE FROM runs WHERE world_id=?", (world_id,))
    con.execute("DELETE FROM worlds WHERE id=?", (world_id,))
    # SETTINGS KEYED ON THE WORLD'S ID go with it. An id is reused once
    # the newest world is deleted, and the next world would otherwise
    # open with this one's website, build and kinds.
    con.execute("DELETE FROM settings WHERE key IN (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"site:{world_id}", f"build:{world_id}",
                 f"kinds_off:{world_id}", f"article:{world_id}",
                 f"lab:{world_id}", f"drive:{world_id}",
                 f"labrun:{world_id}", f"props:{world_id}",
                 f"words:{world_id}"))
    for table in ("entity_merges", "entity_separate", "name_rulings"):
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                       "AND name=?", (table,)).fetchone():
            con.execute(f"DELETE FROM {table} WHERE world_id=?", (world_id,))


@router.post("/world/{world_id}/delete")
def world_delete(request: Request, world_id: int,
                 confirm_name: str = Form("")):
    """Remove a world outright: its wiki data, its chapters, works and
    stories, its custom types and its run history — then the world itself.

    What is NOT touched: the manuscript FILES on disk. Wikimatica registered
    them; it did not write them, and deleting a world must never delete an
    author's writing. A folder still sitting in manuscripts/ will re-register
    on the next rescan, which is the honest outcome — the wiki is gone, the
    writing is not.
    """
    from .. import db as db_mod
    from .. import search as search_mod
    with db_conn() as con:
        world = con.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
        if not world or confirm_name.strip() != world["name"]:
            return web.notice(
                request, "blocked",
                "Nothing was deleted: the name typed did not match.",
                remedy="Deleting a world is permanent, so it asks you to type "
                       "the world's name exactly. Your world is untouched.",
                actions=[{"href": f"/world/{world_id}/admin",
                          "label": "Back to World settings"}],
                status_code=400)
        bak = db_mod.backup()
        eids = [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=?", (world_id,)).fetchall()]
        remove_world_rows(con, world_id)
        con.commit()
        # The FTS tables mirror chapters/facts/events, so they have to be told.
        search_mod._rebuild(con)
    # Portraits are named by entity id; those ids are gone now.
    gone = 0
    from .. import infobox as _infobox
    for eid in eids:
        gone += _infobox.remove_portraits(eid)
    _logger.info("world %s deleted (%s portraits, backup: %s)", world["name"],
                 gone, bak.name if bak else "none")
    msg = (f"Deleted {world['name']}. Manuscript files on disk were not touched"
           + (f"; backup saved: {bak.name}" if bak else "") + ".")
    return RedirectResponse(f"/?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/reset")
def world_reset(request: Request, world_id: int,
                confirm_name: str = Form("")):
    """FULLY BLANK, his ruling 2026-08-30: as if the world had just been
    made, without having to touch the manuscripts.

    WHAT SURVIVES, and only this: the world row's name and source folder, its
    stories, works and chapters, and the chapter TEXT. Everything else about
    the world goes - the extracted record, the citations and the sentence
    numbering, the custom entity types, the run history and everything hanging
    off it, the world-scoped dials and the tone.

    It used to keep runs, types, dials and tone, which is why a reset world
    did not behave like a new one. A backup is taken first."""
    from .. import db as db_mod
    with db_conn() as con:
        world = con.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
        if not world or confirm_name.strip() != world["name"]:
            return web.notice(
                request, "blocked",
                "Nothing was reset: the name typed did not match.",
                remedy="Resetting clears the wiki data, so it asks you to type "
                       "the world's name exactly. Your world is untouched, and "
                       "your manuscripts are never affected either way.",
                actions=[{"href": f"/world/{world_id}",
                          "label": "Back to the world"}],
                status_code=400)
        bak = db_mod.backup()
        _wipe_wiki_data(con, world_id)
        _wipe_world_history(con, world_id)
        con.execute(
            "UPDATE chapters SET last_extracted_hash=NULL, "
            "splitter_version=NULL, sentences_built_at=NULL, "
            "story_day=NULL, story_day_curated=0 WHERE work_id IN "
            "(SELECT w.id FROM works w JOIN stories s ON w.story_id=s.id "
            "WHERE s.world_id=?)", (world_id,))
        # `timeline` is NOT NULL; back to its shipped default, not to null.
        con.execute("UPDATE stories SET time_base_chapter=NULL, "
                    "timeline='main' WHERE world_id=?", (world_id,))
        con.execute("UPDATE worlds SET tone='' WHERE id=?", (world_id,))
        con.commit()
    _logger.info("world %s reset to blank slate (backup: %s)", world["name"],
                 bak.name if bak else "none")
    msg = ("World reset to a blank slate"
           + (f" (backup saved: {bak.name})" if bak else "") + ".")
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/kinds/species")
def kind_toggle(world_id: int, on: str = Form(""), kind: str = "species"):
    """Switch an optional built-in kind on or off for this world. Off only
    takes it out of what a scan may file under and what the wiki lists; a
    world that already holds an entity of the kind keeps it."""
    back = f"/world/{world_id}/admin#types"
    if kind not in _db.OPTIONAL_KINDS:
        return web.flash(back, "That kind cannot be switched off.", "error")
    with db_conn() as con:
        get_or_404(con.execute("SELECT 1 FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        _db.set_kind(con, world_id, kind, on == "1")
        con.commit()
        held = on != "1" and kind not in _db.kinds_off(con, world_id)
    if held:
        return web.flash(back, "Entities of that kind exist, so it stays on.",
                         "warning")
    return web.flash(back, "Saved.", "success")


@router.post("/world/{world_id}/types")
def type_add(world_id: int, label: str = Form(...), color: str = Form("#888888")):
    """Add a custom entity type (species, spell, ship…). The key is the
    slugged label; extraction offers it, the wiki groups by it, the graph
    colors it."""
    label = label.strip()
    key = ingest.safe_filename(label, "").lower().replace(" ", "-").replace("'", "")
    builtin = {"character", "species", "location", "faction", "concept",
               "item"}
    if not key or key in builtin:
        return RedirectResponse(f"/world/{world_id}?msg="
                                + quote("That type name is taken or empty."),
                                status_code=303)
    if not (color.startswith("#") and len(color) in (4, 7)):
        color = "#888888"
    with db_conn() as con:
        con.execute("INSERT OR IGNORE INTO entity_types (world_id, key, label, color) "
                    "VALUES (?, ?, ?, ?)", (world_id, key, label, color))
        con.commit()
    return RedirectResponse(
        f"/world/{world_id}?msg="
        + quote(f"Type added: {label}. Sweep the existing cast for it below?")
        + "#types", status_code=303)


@router.post("/world/{world_id}/types/{type_id}/sweep")
def type_sweep(request: Request, world_id: int, type_id: int,
               model: str = Form(""), override: bool = Form(False),
                 confirm: bool = Form(False)):
    """Ask a utility model which existing entities belong in this category.
    Nothing is retyped: every hit lands in the Queue as a proposal."""
    from .. import ai as ai_mod, budget, runner
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        row = con.execute("SELECT key, label FROM entity_types WHERE id=? AND world_id=?",
                          (type_id, world_id)).fetchone()
        if not row:
            msg = "That type is gone."
            if wants_json:
                return JSONResponse({"error": msg}, status_code=409)
            return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}",
                                    status_code=303)
        model = model or ai_mod.utility_model(con)
        n = con.execute(
            "SELECT COUNT(*) n FROM entities WHERE world_id=? AND "
            "status != 'obsolete' AND type != ?",
            (world_id, row["key"])).fetchone()["n"]
        raw = 400 * n
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.eta_seconds(con, model, raw, max(1, -(-n // 30)))
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/admin",
                            "Back to World settings")
    run_id = runner.start_type_sweep(world_id, row["key"], model, override, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/queue", status_code=303)


@router.post("/world/{world_id}/types/{type_id}/edit")
def type_edit(world_id: int, type_id: int, label: str = Form(...),
              color: str = Form("")):
    """Rename or recolour a type. The KEY never changes: it is what every
    entity's type column holds, so a rename here is a display change and
    can't strand a single entity."""
    label = label.strip()
    if not label:
        return RedirectResponse(f"/world/{world_id}?msg="
                                + quote("A type needs a name.") + "#types",
                                status_code=303)
    if not (color.startswith("#") and len(color) in (4, 7)):
        color = None
    with db_conn() as con:
        if color:
            con.execute("UPDATE entity_types SET label=?, color=? "
                        "WHERE id=? AND world_id=?",
                        (label, color, type_id, world_id))
        else:
            con.execute("UPDATE entity_types SET label=? WHERE id=? AND world_id=?",
                        (label, type_id, world_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}?msg="
                            + quote(f"Type updated: {label}.") + "#types",
                            status_code=303)


@router.post("/world/{world_id}/types/{type_id}/delete")
def type_delete(world_id: int, type_id: int):
    with db_conn() as con:
        row = con.execute("SELECT key FROM entity_types WHERE id=? AND world_id=?",
                          (type_id, world_id)).fetchone()
        if not row:
            return RedirectResponse(f"/world/{world_id}", status_code=303)
        used = con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=? AND type=?",
                           (world_id, row["key"])).fetchone()["n"]
        if used:
            msg = (f"Can't delete: {used} entities are typed {row['key']} — "
                   f"retype them first.")
        else:
            con.execute("DELETE FROM entity_types WHERE id=?", (type_id,))
            con.commit()
            msg = f"Type {row['key']} deleted."
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/terminology")
def terminology_check(world_id: int):
    with db_conn() as con:
        n = terminology.flag_drift(con, world_id)
    msg = (f"Terminology check finished: {n} spelling-drift flag(s) raised below."
           if n else "Terminology check finished: no spelling drift found.")
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)


def _cluster_entity(con, world_id: int, spellings: list[str]):
    """The entity a spelling cluster belongs to: a name match first (in the
    cluster's most-used-first order), then an existing alias."""
    for v in spellings:
        row = con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND status != "
            "'obsolete' AND LOWER(name)=LOWER(?)",
            (world_id, v.strip())).fetchone()
        if row:
            return row
    for v in spellings:
        row = con.execute(
            "SELECT e.id, e.name FROM entities e JOIN aliases a ON a.entity_id=e.id "
            "WHERE e.world_id=? AND e.status != 'obsolete' "
            "AND LOWER(a.alias)=LOWER(?)", (world_id, v.strip())).fetchone()
        if row:
            return row
    return None


@router.post("/world/{world_id}/flags/{flag_id}")
def flag_action(request: Request, world_id: int, flag_id: int,
                action: str = Form(...), canonical: str = Form(""),
                variants: list[str] = Form([])):
    """The Health page's ✎ ruling menu. dismiss / reopen, plus the
    spelling-drift rulings: 'canonical' (chosen spelling stays the name,
    the rest become red misspelling aliases — still matched during scans,
    shown as a manuscript-fix reminder), 'make_aliases' (all spellings are
    deliberate: plain approved aliases, no red), 'merge' (variants that are
    entities fold into the chosen one), and 'ignore' (never flag this
    cluster again). Answers JSON so the Health page can resolve a flag
    without reloading and losing your place."""
    wants_json = "application/json" in request.headers.get("accept", "")
    msg = ""
    with db_conn() as con:
        if action == "dismiss":
            con.execute("UPDATE flags SET status='dismissed' WHERE id=?", (flag_id,))
            msg = "Flag dismissed."
        elif action == "reopen":
            con.execute("UPDATE flags SET status='open' WHERE id=?", (flag_id,))
            msg = "Flag reopened."
        elif action == "canonical" and canonical.strip():
            keep = canonical.strip()
            ent = con.execute(
                "SELECT id, name FROM entities WHERE world_id=? AND status != "
                "'obsolete' AND LOWER(name)=LOWER(?)",
                (world_id, keep)).fetchone()
            if not ent:
                # The canonical spelling isn't an entity name: attach the
                # variants to whichever clustered spelling IS one.
                for v in variants:
                    ent = con.execute(
                        "SELECT id, name FROM entities WHERE world_id=? AND status != "
                        "'obsolete' AND LOWER(name)=LOWER(?)",
                        (world_id, v.strip())).fetchone()
                    if ent:
                        break
            if not ent:
                msg = f"No entity is named {keep}; rename one first."
            else:
                con.execute("UPDATE entities SET name=? WHERE id=?", (keep, ent["id"]))
                n = 0
                for v in variants:
                    v = v.strip()
                    if not v or v.lower() == keep.lower():
                        continue
                    con.execute(
                        "INSERT OR IGNORE INTO aliases (entity_id, alias, approved, "
                        "misspelling) VALUES (?, ?, 1, 1)", (ent["id"], v))
                    con.execute(
                        "UPDATE aliases SET misspelling=1, approved=1 "
                        "WHERE entity_id=? AND alias=? COLLATE NOCASE",
                        (ent["id"], v))
                    n += 1
                con.execute("UPDATE flags SET status='dismissed' WHERE id=?", (flag_id,))
                msg = (f"{keep} is canonical; {n} variant{'' if n == 1 else 's'} "
                       "marked as misspellings.")
        elif action == "make_aliases":
            # The opposite ruling to canonical: every spelling is deliberate.
            # They become plain approved aliases (no red misspelling mark) of
            # whichever entity the cluster belongs to; the name stays put.
            ent = _cluster_entity(con, world_id, variants)
            if not ent:
                msg = ("No entity carries any of these spellings; "
                       "create or rename one first.")
            else:
                n = 0
                for v in variants:
                    v = v.strip()
                    if not v or v.lower() == ent["name"].lower():
                        continue
                    con.execute(
                        "INSERT OR IGNORE INTO aliases (entity_id, alias, approved, "
                        "misspelling) VALUES (?, ?, 1, 0)", (ent["id"], v))
                    con.execute(
                        "UPDATE aliases SET misspelling=0, approved=1 "
                        "WHERE entity_id=? AND alias=? COLLATE NOCASE",
                        (ent["id"], v))
                    n += 1
                con.execute("UPDATE flags SET status='dismissed' WHERE id=?", (flag_id,))
                msg = (f"{n} spelling{'' if n == 1 else 's'} recorded as "
                       f"deliberate aliases of {ent['name']}.")
        elif action == "ignore":
            # Never raise this cluster again (term_ignores) — until a NEW
            # spelling joins it, which the scan still surfaces.
            for v in variants:
                v = v.strip().lower()
                if v:
                    con.execute("INSERT OR IGNORE INTO term_ignores (world_id, term) "
                                "VALUES (?, ?)", (world_id, v))
            con.execute("UPDATE flags SET status='dismissed' WHERE id=?", (flag_id,))
            msg = "Cluster ignored — the terminology check won't raise these spellings again."
        elif action == "merge" and canonical.strip():
            # Two spellings became two ENTITIES: fold every variant that is an
            # entity into the chosen one (its name survives).
            keep = canonical.strip()
            target = con.execute(
                "SELECT id, name FROM entities WHERE world_id=? AND status != "
                "'obsolete' AND LOWER(name)=LOWER(?)",
                (world_id, keep)).fetchone()
            if not target:
                msg = f"No entity is named {keep}; rename one first."
            else:
                n = 0
                for v in variants:
                    v = v.strip()
                    if not v or v.lower() == keep.lower():
                        continue
                    src = con.execute(
                        "SELECT id FROM entities WHERE world_id=? AND status != "
                        "'obsolete' AND LOWER(name)=LOWER(?)",
                        (world_id, v)).fetchone()
                    if src:
                        mentions.merge_entities(con, world_id, src["id"], target["id"])
                        n += 1
                if n:
                    # Refresh the survivor's page unless it is prose/manual.
                    row = con.execute("SELECT kind FROM pages WHERE entity_id=?",
                                      (target["id"],)).fetchone()
                    if not row or row["kind"] == "stub":
                        pages.save_page(con, target["id"],
                                        pages.render_stub(con, target["id"]), "stub")
                con.execute("UPDATE flags SET status='dismissed' WHERE id=?", (flag_id,))
                msg = (f"Merged {n} entit{'y' if n == 1 else 'ies'} "
                       f"into {target['name']}.")
        con.commit()
    if wants_json:
        return JSONResponse({"ok": bool(msg) and "No entity" not in msg,
                             "detail": msg})
    return RedirectResponse(f"/world/{world_id}/health?msg={quote(msg)}#flags",
                            status_code=303)


@router.post("/world/{world_id}/reindex")
def reindex(world_id: int):
    with db_conn() as con:
        mentions.reindex_world(con, world_id)
        pages.refresh_stubs(con, world_id)
    msg = "Mention index rebuilt and stubs refreshed."
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)
