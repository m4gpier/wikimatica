"""Linked Google Docs: the client, the sign-in, and a world's documents.

`gdocs.py` behind forms. Read-only towards Google; no model is asked
anything.
"""
import logging
import threading

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from .. import db, gdocs, ingest, web
from ..web import db_conn, get_or_404

router = APIRouter()
log = logging.getLogger("wikimatica")


def _back(world_id: int) -> str:
    return f"/world/{world_id}/manuscripts#google"


def _redirect_uri(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/google/callback"


@router.post("/google/client")
def google_client(world_id: int = Form(...), client_id: str = Form(""),
                  client_secret: str = Form("")):
    if not client_id.strip():
        return web.flash(_back(world_id), "Give the client ID.", "warning")
    gdocs.save_client(client_id, client_secret)
    return web.flash(_back(world_id), "Google client saved.")


@router.post("/google/disconnect")
def google_disconnect(world_id: int = Form(...), forget: str = Form("")):
    if forget:
        gdocs.forget_client()
    else:
        gdocs.disconnect()
    return web.flash(_back(world_id), "Disconnected from Google.")


@router.get("/world/{world_id}/gdocs/pick")
def gdocs_pick(request: Request, world_id: int):
    """Hand him to Google: sign in, then pick documents on Google's page."""
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
    try:
        return RedirectResponse(gdocs.auth_url(world_id, _redirect_uri(request)),
                                status_code=303)
    except gdocs.GoogleError as exc:
        return web.flash(_back(world_id), str(exc), "warning")


@router.get("/google/callback")
def google_callback(code: str = "", state: str = "", picked_file_ids: str = "",
                    error: str = ""):
    if error or not code:
        return web.flash("/", "Google sign-in was cancelled.", "warning")
    try:
        world_id, ids = gdocs.finish(code, state, picked_file_ids)
    except gdocs.GoogleError as exc:
        return web.flash("/", str(exc), "warning")
    with db_conn() as con:
        world = con.execute("SELECT * FROM worlds WHERE id=?",
                            (world_id,)).fetchone()
        if world is None:
            return web.flash("/", "Connected to Google.")
        if not ids:
            return web.flash(_back(world_id), "Connected. No document was picked.")
        try:
            out = gdocs.link(con, world, ids)
        except gdocs.GoogleError as exc:
            return web.flash(_back(world_id), str(exc), "warning")
    msg = f"Linked — {len(out['added'])}"
    if out["skipped"]:
        msg += f" · {len(out['skipped'])} skipped, not Google Docs"
    return web.flash(_back(world_id), msg)


@router.post("/world/{world_id}/gdocs/refresh")
def gdocs_refresh(world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        if con.execute("SELECT 1 FROM runs WHERE world_id=? AND "
                       "status='running' LIMIT 1", (world_id,)).fetchone():
            return web.flash(_back(world_id),
                             "A run is going. Refresh when it ends.", "warning")
        try:
            out = gdocs.refresh(con, world)
        except gdocs.GoogleError as exc:
            return web.flash(_back(world_id), str(exc), "warning")
    msg = (f"Checked {out['checked']} — {len(out['updated'])} updated"
           + (f" · {len(out['failed'])} failed" if out["failed"] else ""))
    return web.flash(_back(world_id), msg, "warning" if out["failed"] else "info")


@router.post("/world/{world_id}/gdocs/reading")
async def gdocs_reading(request: Request, world_id: int):
    """Whole document or one tab to a chapter, and the tabs left out."""
    form = await request.form()
    file_id = str(form.get("file_id") or "")
    mode = str(form.get("mode") or "document")
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        if con.execute("SELECT 1 FROM runs WHERE world_id=? AND "
                       "status='running' LIMIT 1", (world_id,)).fetchone():
            return web.flash(_back(world_id),
                             "A run is going. Change it when it ends.", "warning")
        # A ticked tab is one that is READ, so leaving every box alone on the
        # first switch reads them all. `known` says which boxes were shown.
        shown = form.getlist("known")
        kept = set(form.getlist("tab"))
        try:
            out = gdocs.set_mode(con, world, file_id, mode,
                                 [t for t in shown if t not in kept])
        except gdocs.GoogleError as exc:
            return web.flash(_back(world_id), str(exc), "warning")
        except (OSError, ingest.IngestError) as exc:
            # The local copy is open in another program, or could not be
            # read back. Said, rather than left as a page of traceback.
            return web.flash(_back(world_id),
                             f"The local copy could not be replaced: {exc}",
                             "error")
    if mode == "tabs":
        return web.flash(_back(world_id),
                         f"Tabs as chapters — {out['tabs'] - out['skipped']} "
                         f"of {out['tabs']} read.")
    return web.flash(_back(world_id), "Read as one document.")


@router.post("/world/{world_id}/gdocs/unlink")
def gdocs_unlink(world_id: int, file_id: str = Form("")):
    with db_conn() as con:
        gdocs.unlink(con, world_id, file_id)
    return web.flash(_back(world_id), "Unlinked. The local copy stays.")


def check_in_background(world_id: int) -> bool:
    """The hourly automatic check, off the page's own thread. Returns
    whether one was started. Never raises into the page that asked."""
    try:
        con = db.connect()
        try:
            if not gdocs.due(con, world_id) or con.execute(
                    "SELECT 1 FROM runs WHERE world_id=? AND status='running' "
                    "LIMIT 1", (world_id,)).fetchone():
                return False
            # Stamped before the thread starts, so two page loads in the
            # same minute start one check.
            data = gdocs.links(con, world_id)
            data["checked_at"] = __import__("time").time()
            gdocs._save_links(con, world_id, data)
        finally:
            con.close()
    except Exception:                                   # noqa: BLE001
        log.exception("Google Docs check could not start")
        return False

    def work():
        c = db.connect()
        try:
            world = c.execute("SELECT * FROM worlds WHERE id=?",
                              (world_id,)).fetchone()
            if world:
                out = gdocs.refresh(c, world)
                log.info("Google Docs check, world %s: %s updated, %s failed",
                         world_id, len(out["updated"]), len(out["failed"]))
        except Exception:                               # noqa: BLE001
            log.exception("Google Docs check failed")
        finally:
            c.close()

    threading.Thread(target=work, daemon=True, name="gdocs-check").start()
    return True
