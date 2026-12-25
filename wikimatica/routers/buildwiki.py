"""Build wiki: the screen for `build.py`'s one workflow.

GET shows what a build would do and how the last one ended. The settings
post saves trust, cutoff and model without starting anything; the build post
starts or continues a build.
"""
import json
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import ai, build, lab, labkey, web
from ..web import db_conn, get_or_404, render

router = APIRouter()


def _counts(con, world_id: int) -> list[int]:
    """Mention totals of every entity a build could write for, high to low:
    what the cutoff chooses between."""
    return sorted((r["n"] for r in con.execute(
        "SELECT COALESCE(SUM(m.count),0) n FROM entities e "
        "LEFT JOIN mentions m ON m.entity_id=e.id "
        "LEFT JOIN pages p ON p.entity_id=e.id "
        "WHERE e.world_id=? AND e.entity_state='active' "
        "AND e.status NOT IN ('obsolete','flagged') "
        "AND (p.kind IS NULL OR p.kind='stub') GROUP BY e.id",
        (world_id,)).fetchall()), reverse=True)


@router.get("/world/{world_id}/build", response_class=HTMLResponse)
def build_screen(request: Request, world_id: int):
    with db_conn() as con:
        world = dict(get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world"))
        st = build.state(con, world_id)
        plan = build.plan(con, world_id, st["cutoff"])
        counts = _counts(con, world_id)
        model = st["model"] or ai.scan_model(con)
    return render(request, "build.html", world=world, st=st, plan=plan,
                  stages=build.STAGES, model=model, cutoff_counts=counts,
                  update_at=build.UPDATE_AT,
                  trust_options=[{"id": k, "label": label}
                                 for k, label, _ in build.TRUST],
                  trust_label={k: label for k, label, _ in build.TRUST},
                  trust_help={k: note for k, _, note in build.TRUST})


@router.get("/world/{world_id}/build.json")
def build_status(world_id: int):
    with db_conn() as con:
        st = build.state(con, world_id)
    return JSONResponse({"status": st["status"], "stage": st["stage"],
                         "note": st["note"]})


def _save(con, world_id: int, trust: str, cutoff: str, model: str) -> dict:
    changes = {}
    if trust in build.TRUST_KEYS:
        changes["trust"] = trust
    if str(cutoff).strip().isdigit():
        changes["cutoff"] = int(cutoff)
    if model.strip():
        changes["model"] = model.strip()
    return build.save(con, world_id, **changes)


@router.post("/world/{world_id}/build/settings")
def build_settings(world_id: int, trust: str = Form(""), cutoff: str = Form(""),
                   model: str = Form("")):
    with db_conn() as con:
        get_or_404(con.execute("SELECT 1 FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        _save(con, world_id, trust, cutoff, model)
    return web.flash(f"/world/{world_id}/build", "Saved.", "success")


@router.post("/world/{world_id}/build")
def build_start(world_id: int, trust: str = Form(""), cutoff: str = Form(""),
                model: str = Form(""), resume: str = Form("")):
    back = f"/world/{world_id}/build"
    with db_conn() as con:
        get_or_404(con.execute("SELECT 1 FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        st = _save(con, world_id, trust, cutoff, model)
        if not st["model"]:
            st = build.save(con, world_id, model=ai.scan_model(con))
        going = con.execute(
            "SELECT 1 FROM runs WHERE world_id=? AND status IN "
            "('running','stopping')", (world_id,)).fetchone()
    if going or build.running(world_id):
        return web.flash(back, "A run is going in this world.", "blocked")
    if resume not in build.ORDER:
        resume = ""
    build.start(world_id, resume=resume)
    return web.flash(back, "Continuing." if resume else "Build started.")


@router.get("/world/{world_id}/lab", response_class=HTMLResponse)
def model_lab(request: Request, world_id: int):
    """Model Lab: each model's recorded work on this world, side by side.
    Read-only; no model is called."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        rows = lab.models(con, world_id)
        key = labkey.load(con, world_id)
        if key:
            for m in rows:
                m["score"] = labkey.score(con, world_id, key, m["model"])
        runs = labkey.samples(con, world_id)
        for s in runs:
            s["score"] = (labkey.score(con, s["sandbox"], key)
                          if key and s["status"] not in ("running", "stopping",
                                                         "not started") else None)
        book = len(labkey.sample_chapters(con, world_id, 0))
        installed = challenge_world(con)
    return render(request, "lab.html", world=dict(world), models=rows, key=key,
                  challenge=dict(installed) if installed else None,
                  challenge_name=CHALLENGE_NAME,
                  samples=runs, book_chapters=book,
                  sections=(("entities", "Entities"), ("names", "Other names"),
                            ("facts", "Facts"),
                            ("relationships", "Relationships")))


CHALLENGE_DIR = web.ROOT / "challenge"
CHALLENGE_NAME = "The Drowned Coast"
CHALLENGE_KEY = "drowned_coast_key.json"
CHALLENGE_TONE = "Low fantasy mystery; dry, plain, told partly by a liar"


def challenge_world(con):
    """The installed challenge world's row, or None."""
    return con.execute("SELECT * FROM worlds WHERE name=?",
                       (CHALLENGE_NAME,)).fetchone()


@router.post("/lab/challenge")
def lab_challenge(request: Request):
    """Install the challenge manuscript as a world of its own, with its
    answer key. The key is read here and nowhere else: it lives beside the
    manuscript folder, never in it."""
    import shutil
    import time as _time
    from .. import db, ingest
    src = CHALLENGE_DIR / CHALLENGE_NAME
    with db_conn() as con:
        have = challenge_world(con)
        if have:
            return web.flash(_lab(have["id"]), "Already installed.")
        try:
            key = labkey.clean(json.loads(
                (CHALLENGE_DIR / CHALLENGE_KEY).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            key = None
        if not src.is_dir() or not any(src.glob("*.md")) or not key \
                or not key["entities"]:
            return web.notice(
                request, "error",
                "The challenge manuscript is missing from this copy of Wikimatica.",
                remedy="The `challenge/` folder ships with the download. "
                       "Re-downloading restores it.",
                actions=[{"href": "/", "label": "Library"}], status_code=404)
        folder = web.MANUSCRIPTS_DIR / CHALLENGE_NAME
        folder.mkdir(parents=True, exist_ok=True)
        for p in sorted(src.glob("*.md")):
            shutil.copy(p, folder / p.name)
        cur = con.execute(
            "INSERT INTO worlds (name, source_folder, tone, created_at) "
            "VALUES (?, ?, ?, ?)",
            (CHALLENGE_NAME, str(folder), CHALLENGE_TONE, _time.time()))
        world_id = cur.lastrowid
        db.new_world_defaults(con, world_id)
        ingest.discover_world(con, world_id, folder)
        for w in con.execute(
                "SELECT k.id, k.source_path FROM works k JOIN stories s ON "
                "s.id=k.story_id WHERE s.world_id=?", (world_id,)).fetchall():
            if w["source_path"] and not con.execute(
                    "SELECT 1 FROM chapters WHERE work_id=? LIMIT 1",
                    (w["id"],)).fetchone():
                ingest.sync_work(con, w["id"], Path(w["source_path"]))
        labkey.save(con, world_id, key)
        con.commit()
    return web.flash(_lab(world_id), "The Drowned Coast installed, with its "
                     f"answer key — {len(key['entities'])} entities, "
                     f"{len(key['facts'])} facts.")


def _lab(world_id: int) -> str:
    return f"/world/{world_id}/lab"


@router.post("/world/{world_id}/lab/key/draft")
def lab_key_draft(world_id: int, chapters: int = Form(0)):
    """The key, from the rows approved in the opening chapters."""
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        key = labkey.from_record(con, world_id, max(0, chapters))
        if not key["entities"]:
            return web.flash(_lab(world_id), "Nothing approved in those "
                             "chapters yet. Approve rows in the Queue first.",
                             "warning")
        labkey.save(con, world_id, key)
    return web.flash(_lab(world_id), f"Answer key — {len(key['entities'])} "
                     f"entities, {len(key['facts'])} facts, "
                     f"{len(key['relationships'])} relationships.")


@router.get("/world/{world_id}/lab/key.json")
def lab_key_export(world_id: int):
    with db_conn() as con:
        key = get_or_404(labkey.load(con, world_id), "answer key")
    return Response(json.dumps(key, indent=1, ensure_ascii=False),
                    media_type="application/json",
                    headers={"Content-Disposition":
                             f'attachment; filename="answer-key-{world_id}.json"'})


@router.post("/world/{world_id}/lab/key/import")
async def lab_key_import(world_id: int, keyfile: UploadFile = File(...)):
    raw = await keyfile.read()
    try:
        key = labkey.clean(json.loads(raw.decode("utf-8")))
    except (ValueError, UnicodeDecodeError):
        return web.flash(_lab(world_id), "That file is not an answer key.", "warning")
    if not key["entities"]:
        return web.flash(_lab(world_id), "That file holds no entities.", "warning")
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        labkey.save(con, world_id, key)
    return web.flash(_lab(world_id), f"Answer key imported — "
                     f"{len(key['entities'])} entities, {len(key['facts'])} facts.")


@router.post("/world/{world_id}/lab/key/delete")
def lab_key_delete(world_id: int):
    with db_conn() as con:
        labkey.remove(con, world_id)
    return web.flash(_lab(world_id), "Answer key removed.")


@router.post("/world/{world_id}/lab/sample")
def lab_sample(world_id: int, chapters: int = Form(0), model: str = Form(""),
               confirm: str = Form("")):
    """Read the opening chapters with one model, in a sandbox world."""
    from .. import runner
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        chosen = model.strip() or ai.scan_model(con)

        def launch(sandbox: int, deltas: list) -> int:
            return runner.start_scan_next(sandbox, deltas, chosen, False,
                                          confirmed=bool(confirm))
        try:
            made = labkey.start_sample(con, world_id, max(0, chapters), chosen,
                                       launch)
        except ValueError as exc:
            return web.flash(_lab(world_id), str(exc), "warning")
    return web.flash(f"/world/{made['sandbox']}/runs", "Sample run started.")


@router.post("/world/{world_id}/lab/sample/{sandbox}/delete")
def lab_sample_delete(world_id: int, sandbox: int):
    with db_conn() as con:
        ok = labkey.delete_sample(con, world_id, sandbox)
    return web.flash(_lab(world_id), "Sample run removed." if ok
                     else "Not removed: its run is still going.",
                     "info" if ok else "warning")
