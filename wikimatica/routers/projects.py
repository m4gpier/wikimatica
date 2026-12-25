"""Project folders: save a world as one, and choose what the next start opens.

`project.py` behind forms. Opening and closing only move a pointer; the
record changes hands when Wikimatica next starts.
"""
from fastapi import APIRouter, Form, Request

from .. import project, web
from ..web import db_conn, get_or_404

router = APIRouter()


@router.post("/world/{world_id}/project/save")
def project_save(request: Request, world_id: int, dest: str = Form("")):
    back = f"/world/{world_id}/admin#project"
    if not dest.strip():
        return web.flash(back, "Give the folder's full path.", "warning")
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        if con.execute("SELECT 1 FROM runs WHERE world_id=? AND "
                       "status='running' LIMIT 1", (world_id,)).fetchone():
            return web.flash(back, "A run is going. Save when it ends.", "warning")
        try:
            m = project.save(con, world_id, dest)
        except project.ProjectError as exc:
            return web.flash(back, str(exc), "warning")
        except OSError as exc:
            return web.flash(back, f"The folder could not be written: {exc}",
                             "warning")
    c = m["counts"]
    return web.flash(back, f"Saved to {m['path']} — {c['chapters']} chapters, "
                           f"{c['entities']} entities, {c['portraits']} portraits.")


@router.post("/projects/open")
def project_open(path: str = Form("")):
    try:
        project.set_active(path.strip().strip('"'))
    except project.ProjectError as exc:
        return web.flash("/#projects", str(exc), "warning")
    return web.flash("/#projects", "Restart Wikimatica to open the project.")


@router.post("/projects/close")
def project_close():
    project.set_active(None)
    return web.flash("/#projects", "Restart Wikimatica to return to the Library.")


@router.post("/projects/forget")
def project_forget(path: str = Form("")):
    if project.pointed() == path:
        project.set_active(None)
    project.forget(path)
    return web.flash("/#projects", "Removed from the list. The folder was not touched.")


@router.post("/projects/import")
def project_import(path: str = Form("")):
    with db_conn() as con:
        try:
            got = project.import_into_library(con, path)
        except project.ProjectError as exc:
            return web.flash("/#projects", str(exc), "warning")
        except OSError as exc:
            return web.flash("/#projects", f"Could not import: {exc}", "warning")
    return web.flash(
        f"/world/{got['world_id']}",
        f"Imported {got['world']} — {got['chapters']} chapters, "
        f"{got['entities']} entities, {got['facts']} facts.")


@router.post("/projects/strip_keys")
def project_strip_keys(path: str = Form("")):
    try:
        n = project.strip_keys(path)
    except project.ProjectError as exc:
        return web.flash("/#projects", str(exc), "warning")
    except OSError as exc:
        return web.flash("/#projects", f"Could not clean keys: {exc}", "warning")
    msg = (f"Removed {n} backend setting{'s' if n != 1 else ''} from the project."
           if n else "No backend settings or keys were in that project.")
    return web.flash("/#projects", msg)
