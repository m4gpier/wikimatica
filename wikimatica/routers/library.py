"""Library, dashboard, and world-level actions."""
import html as html_mod
import json
import logging
import shutil
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import (HTMLResponse, JSONResponse,
                               RedirectResponse)

from .. import (ai, authority, budget, extraction, flagcheck, ingest, mentions,
                pages, snapshots, terminology, updater, web)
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
        con.execute("INSERT INTO worlds (name, source_folder) VALUES (?, ?)",
                    (d.name, str(d)))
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
    from .. import db as db_mod
    with db_conn() as con:
        discovered = _discover_worlds(con)
        # Fresh install: hand off to the setup wizard until it's been through
        # once (or skipped) — a world existing counts as "set up".
        n_worlds = con.execute("SELECT COUNT(*) AS n FROM worlds").fetchone()["n"]
        if not n_worlds and db_mod.get_setting(con, "setup_done") != "1":
            return RedirectResponse("/setup", status_code=303)
        worlds = []
        for w in con.execute("SELECT * FROM worlds ORDER BY name").fetchall():
            stats = {
                "entities": con.execute(
                    "SELECT COUNT(*) n FROM entities WHERE world_id=? "
                    "AND status IN ('active','dormant')", (w["id"],)).fetchone()["n"],
                # The one queue count, shared with the dashboard — see
                # authority.queue_load.
                "pending": authority.queue_load(con, w["id"])["total"],
                "chapters": con.execute(
                    "SELECT COUNT(*) n FROM chapters c JOIN works k ON c.work_id=k.id "
                    "JOIN stories s ON k.story_id=s.id WHERE s.world_id=?",
                    (w["id"],)).fetchone()["n"],
                "chars": con.execute(
                    "SELECT COALESCE(SUM(LENGTH(c.text)),0) n FROM chapters c "
                    "JOIN works k ON c.work_id=k.id JOIN stories s ON k.story_id=s.id "
                    "WHERE s.world_id=?", (w["id"],)).fetchone()["n"],
                **_world_state(con, w["id"]),
            }
            worlds.append({**dict(w), "stats": stats})
        # The configured local backend is down but startable: offer one
        # prominent button (auto Ollama/LM Studio, or the author's own
        # start command when one is configured in Settings). ONLY for
        # setups that actually use the local backend — active, or routed
        # to by a task; claude/API-only users never see it.
        from .. import health
        state = health.backend_state(con)
        local_start = state["start"] if state["kind"] == "server_down" else None
        demo_dismissed = db_mod.get_setting(con, "demo_dismissed") == "1"
        upd = updater.cached_state(con)
        show_update = updater.should_banner(
            upd, db_mod.get_setting(con, "update_channel"))
    return render(request, "library.html", library=worlds, discovered=discovered,
                  upd=upd, show_update=show_update,
                  version=updater.__version__,
                  rescanned=rescanned, manuscripts_dir=str(MANUSCRIPTS_DIR),
                  local_start=local_start,
                  has_demo=any(w["name"] == DEMO_WORLD_NAME for w in worlds),
                  demo_dismissed=demo_dismissed)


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
def toggle_reader(request: Request, back: str = "/"):
    resp = RedirectResponse(back if back.startswith("/") else "/", status_code=303)
    current = request.cookies.get("reader_mode") == "1"
    resp.set_cookie("reader_mode", "0" if current else "1", max_age=365 * 86400)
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
        con.execute("INSERT INTO worlds (name, source_folder) VALUES (?, ?)", (name, folder))
        con.commit()
    return RedirectResponse("/", status_code=303)


@router.post("/worlds/{world_id}/tone")
def world_tone(world_id: int, tone: str = Form("")):
    with db_conn() as con:
        con.execute("UPDATE worlds SET tone=? WHERE id=?", (tone.strip(), world_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/admin#sources", status_code=303)


@router.post("/worlds/{world_id}/stories")
def create_story(world_id: int, name: str = Form(...), ord: int = Form(0)):
    with db_conn() as con:
        con.execute("INSERT INTO stories (world_id, name, ord) VALUES (?, ?, ?)",
                    (world_id, name.strip(), ord))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/admin#sources", status_code=303)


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
        f"/world/{row['world_id']}/admin#sources" if row else "/", status_code=303)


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
        con.execute(
            "INSERT INTO worlds (name, source_folder, tone) VALUES (?, ?, ?)",
            (DEMO_WORLD_NAME, str(folder),
             "Victorian nonsense fantasy; whimsical, dream-logic, wordplay"))
        world_id = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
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
            "WHERE s.world_id=? AND t.status='open' ORDER BY t.id", (world_id,)).fetchall()]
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
                    "SELECT 1 FROM entities WHERE world_id=? AND status IN "
                    "('active','dormant') AND LOWER(name)=LOWER(?)",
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
        "WHERE e.world_id=? AND e.status='active' "
        "AND (p.kind IS NULL OR p.kind='stub')", (world_id,)).fetchone()["n"]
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
        out.append({**dict(st), "works": works})
    return out


@router.get("/world/{world_id}/admin", response_class=HTMLResponse)
def world_admin(request: Request, world_id: int):
    """Configuration and destructive operations, off the working surfaces."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        stories = _world_sources(con, world_id)
    return render(request, "admin.html", world=dict(world), stories=stories)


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
            "WHERE e.world_id=? AND e.status='active' "
            "AND (p.kind IS NULL OR p.kind='stub') "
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
                "WHERE e.world_id=? AND e.status='active' "
                "AND (p.kind IS NULL OR p.kind='stub') "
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
            "WHERE e.world_id=? AND e.status='active' AND (p.kind IS NULL OR p.kind='stub')",
            (world_id,)).fetchone()["n"]
        needs["outdated_total"] = len(outdated)
        # Recently touched: newest fact, article, or the entity itself.
        needs["recent"] = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type, MAX(COALESCE(e.created_at, 0), "
            "  COALESCE((SELECT MAX(f.created_at) FROM facts f WHERE f.entity_id=e.id), 0), "
            "  COALESCE((SELECT MAX(p.generated_at) FROM pages p WHERE p.entity_id=e.id), 0)"
            ") AS touched FROM entities e "
            "WHERE e.world_id=? AND e.status IN ('active','dormant') "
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
                "AND status IN ('active','dormant')", (world_id,)).fetchone()["n"],
            "articles": con.execute(
                "SELECT COUNT(*) n FROM pages p JOIN entities e ON p.entity_id=e.id "
                "WHERE e.world_id=? AND p.kind IN ('prose','manual')",
                (world_id,)).fetchone()["n"],
            "facts": con.execute(
                "SELECT COUNT(*) n FROM facts f JOIN entities e ON f.entity_id=e.id "
                "WHERE e.world_id=? AND f.status='canon'", (world_id,)).fetchone()["n"],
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
        threads_n = con.execute(
            "SELECT COUNT(*) n FROM threads t JOIN stories s ON t.story_id=s.id "
            "WHERE s.world_id=? AND t.status='open'", (world_id,)).fetchone()["n"]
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
            "WHERE world_id=? AND status='pending_approval' ORDER BY id LIMIT 8",
            (world_id,)).fetchall()]
        needs["proposals"] = queue["proposal_rows"][:8]
        needs["aliases"] = [dict(r) for r in con.execute(
            "SELECT a.alias, e.name FROM aliases a JOIN entities e ON a.entity_id=e.id "
            "WHERE e.world_id=? AND a.approved=0 AND e.status != 'pending_approval' "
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
    return render(request, "dashboard.html", world=dict(world), needs=needs,
                  pending=pending, running=running, todo=todo,
                  tiles=tiles, activity=activity)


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
    con.execute("DELETE FROM entities WHERE world_id=?", (world_id,))
    sids = [r["id"] for r in con.execute(
        "SELECT id FROM stories WHERE world_id=?", (world_id,)).fetchall()]
    sq = ",".join("?" * len(sids)) or "0"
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
        con.commit()
        # The FTS tables mirror chapters/facts/events, so they have to be told.
        search_mod._rebuild(con)
    # Portraits are named by entity id; those ids are gone now.
    gone = 0
    for eid in eids:
        pf = portrait_file(eid)
        if pf:
            try:
                pf.unlink()
                gone += 1
            except OSError:
                pass
    _logger.info("world %s deleted (%s portraits, backup: %s)", world["name"],
                 gone, bak.name if bak else "none")
    msg = (f"Deleted {world['name']}. Manuscript files on disk were not touched"
           + (f"; backup saved: {bak.name}" if bak else "") + ".")
    return RedirectResponse(f"/?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/reset")
def world_reset(request: Request, world_id: int,
                confirm_name: str = Form("")):
    """True blank slate: delete every piece of extracted and curated wiki data
    for this world. Manuscripts/chapters, settings, token history, and runs
    survive; chapters are un-stamped so the next scan re-offers everything.
    A backup is taken first."""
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
        con.execute(
            "UPDATE chapters SET last_extracted_hash=NULL WHERE work_id IN "
            "(SELECT w.id FROM works w JOIN stories s ON w.story_id=s.id "
            "WHERE s.world_id=?)", (world_id,))
        con.commit()
    _logger.info("world %s reset to blank slate (backup: %s)", world["name"],
                 bak.name if bak else "none")
    msg = ("World reset to a blank slate"
           + (f" (backup saved: {bak.name})" if bak else "") + ".")
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/types")
def type_add(world_id: int, label: str = Form(...), color: str = Form("#888888")):
    """Add a custom entity type (species, spell, ship…). The key is the
    slugged label; extraction offers it, the wiki groups by it, the graph
    colors it."""
    label = label.strip()
    key = ingest.safe_filename(label, "").lower().replace(" ", "-").replace("'", "")
    builtin = {"character", "location", "faction", "concept", "item"}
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
               model: str = Form(""), override: bool = Form(False)):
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
            "status IN ('active','dormant') AND type != ?",
            (world_id, row["key"])).fetchone()["n"]
        raw = 400 * n
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.eta_seconds(con, model, raw, max(1, -(-n // 30)))
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/admin",
                            "Back to World settings")
    run_id = runner.start_type_sweep(world_id, row["key"], model, override)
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
            "SELECT id, name FROM entities WHERE world_id=? AND status IN "
            "('active','dormant') AND LOWER(name)=LOWER(?)",
            (world_id, v.strip())).fetchone()
        if row:
            return row
    for v in spellings:
        row = con.execute(
            "SELECT e.id, e.name FROM entities e JOIN aliases a ON a.entity_id=e.id "
            "WHERE e.world_id=? AND e.status IN ('active','dormant') "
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
                "SELECT id, name FROM entities WHERE world_id=? AND status IN "
                "('active','dormant') AND LOWER(name)=LOWER(?)",
                (world_id, keep)).fetchone()
            if not ent:
                # The canonical spelling isn't an entity name: attach the
                # variants to whichever clustered spelling IS one.
                for v in variants:
                    ent = con.execute(
                        "SELECT id, name FROM entities WHERE world_id=? AND status IN "
                        "('active','dormant') AND LOWER(name)=LOWER(?)",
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
                "SELECT id, name FROM entities WHERE world_id=? AND status IN "
                "('active','dormant') AND LOWER(name)=LOWER(?)",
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
                        "SELECT id FROM entities WHERE world_id=? AND status IN "
                        "('active','dormant') AND LOWER(name)=LOWER(?)",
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
