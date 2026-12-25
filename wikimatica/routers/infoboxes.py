"""Infobox views: the editor, and the portraits a view may show.

Everything here is `infobox.py` behind a form. No model is asked anything.
"""
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from .. import infobox, pages, pictures, properties, web
from ..web import db_conn, get_or_404, render

router = APIRouter()


def _entity(con, world_id: int, entity_id: int):
    return get_or_404(con.execute(
        "SELECT * FROM entities WHERE id=? AND world_id=?",
        (entity_id, world_id)).fetchone(), "entity")


def _back(world_id: int, entity_id: int, view: str = "") -> str:
    return (f"/world/{world_id}/entity/{entity_id}/infobox"
            + (f"?view={view}" if view else ""))


@router.get("/world/{world_id}/entity/{entity_id}/infobox",
            response_class=HTMLResponse)
def infobox_editor(request: Request, world_id: int, entity_id: int,
                   view: str = ""):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        entity = _entity(con, world_id, entity_id)
        data = infobox.load(con, entity_id)
        current = next((v for v in data["views"] if v["id"] == view),
                       data["views"][0])
        base = properties.infobox(con, entity_id)
        rels = infobox.relationships(con, entity_id)
        # The preview is the resolved view, opening portrait fixed rather
        # than random so the page does not change under him as he edits.
        shown = infobox.resolve(con, entity_id, pick=lambda xs: xs[0])
        preview = next(v for v in shown["views"] if v["id"] == current["id"])
        portraits = [{"id": p, "caption": data["captions"].get(p, ""),
                      "at": data["placed"].get(p, {})}
                     for p in infobox.portrait_ids(entity_id)]
        # Where a portrait can stand in the article, and any section named
        # for one that the article no longer has.
        sections = pictures.sections(pages.ensure_page(con, entity_id)) + [pictures.GALLERY]
        sections += sorted({p["at"]["section"] for p in portraits if p["at"]}
                           - set(sections))
    fields = []
    for p in base:
        mine = current["fields"].get(p["key"], {})
        fields.append({**p, "hide": mine.get("hide", False),
                       "over": mine.get("value", ""),
                       "relabel": mine.get("label", "")})
    return render(request, "infobox.html", world=dict(world),
                  entity=dict(entity), views=data["views"], current=current,
                  fields=fields, rels=rels, portraits=portraits,
                  sections=sections,
                  preview=preview, key_limit=infobox.KEY_RELATIONSHIPS,
                  exts=", ".join(web.PORTRAIT_EXTS))


@router.post("/world/{world_id}/entity/{entity_id}/infobox/save")
async def infobox_save(request: Request, world_id: int, entity_id: int):
    form = await request.form()
    vid = str(form.get("view") or "")
    with db_conn() as con:
        _entity(con, world_id, entity_id)
        data = infobox.load(con, entity_id)
        v = next((x for x in data["views"] if x["id"] == vid), None)
        if v is None:
            return web.flash(_back(world_id, entity_id),
                             "That view no longer exists.", "blocked")
        v["name"] = str(form.get("name") or "")
        if form.get("first"):
            for other in data["views"]:
                other["first"] = other is v
        v["fields"] = {}
        for p in properties.infobox(con, entity_id):
            key = p["key"]
            v["fields"][key] = {
                # An unticked box sends nothing, so read it explicitly.
                "hide": form.get(f"hide_{key}") is not None,
                "value": str(form.get(f"value_{key}") or ""),
                "label": str(form.get(f"label_{key}") or "")}
        v["custom"] = [{"label": a, "value": b} for a, b in zip(
            form.getlist("custom_label"), form.getlist("custom_value"))]
        have = infobox.portrait_ids(entity_id)
        ticked = [p for p in have if form.get(f"portrait_{p}") is not None]
        # Every portrait ticked is the same as none chosen: the view shows
        # them all, including one uploaded later.
        v["portraits"] = [] if len(ticked) == len(have) else ticked
        v["default_portrait"] = str(form.get("default_portrait") or "")
        v["relationships"] = [r for r in form.getlist("rel")
                              if str(r).isdigit()][:infobox.KEY_RELATIONSHIPS]
        for p in have:
            where = str(form.get(f"section_{p}") or "").strip()
            if where:
                data["placed"][p] = {"section": where,
                                     "paragraph": form.get(f"paragraph_{p}")}
            else:
                data["placed"].pop(p, None)
            cap = str(form.get(f"caption_{p}") or "").strip()
            if cap:
                data["captions"][p] = cap
            else:
                data["captions"].pop(p, None)
        infobox.save(con, entity_id, data)
    return web.flash(_back(world_id, entity_id, vid), "View saved.")


@router.post("/world/{world_id}/entity/{entity_id}/infobox/view/add")
def infobox_view_add(world_id: int, entity_id: int, name: str = Form(""),
                     copy_of: str = Form("")):
    with db_conn() as con:
        _entity(con, world_id, entity_id)
        vid = infobox.add_view(con, entity_id, name, copy_of)
    if vid is None:
        return web.flash(_back(world_id, entity_id),
                         f"An entity has at most {infobox.MAX_VIEWS} views.",
                         "blocked")
    return web.flash(_back(world_id, entity_id, vid), "View added.")


@router.post("/world/{world_id}/entity/{entity_id}/infobox/view/remove")
def infobox_view_remove(world_id: int, entity_id: int, view: str = Form(...)):
    with db_conn() as con:
        _entity(con, world_id, entity_id)
        gone = infobox.remove_view(con, entity_id, view)
    return web.flash(_back(world_id, entity_id),
                     "View removed." if gone
                     else "An entity keeps at least one view.",
                     "success" if gone else "blocked")


@router.post("/world/{world_id}/entity/{entity_id}/infobox/portrait")
async def infobox_portrait_add(request: Request, world_id: int, entity_id: int,
                               view: str = Form(""), caption: str = Form(""),
                               portrait: UploadFile = File(...)):
    ext = ("." + portrait.filename.rsplit(".", 1)[-1].lower()
           if portrait.filename and "." in portrait.filename else "")
    if ext not in web.PORTRAIT_EXTS:
        return web.flash(_back(world_id, entity_id, view),
                         f"Use one of {', '.join(web.PORTRAIT_EXTS)}.", "blocked")
    blob = await portrait.read()
    with db_conn() as con:
        _entity(con, world_id, entity_id)
        pid = infobox.add_portrait(entity_id, ext, blob)
        if pid is None:
            return web.flash(_back(world_id, entity_id, view),
                             f"An entity has at most {infobox.MAX_PORTRAITS} "
                             "portraits.", "blocked")
        if caption.strip():
            data = infobox.load(con, entity_id)
            data["captions"][pid] = caption
            infobox.save(con, entity_id, data)
    return web.flash(_back(world_id, entity_id, view), "Portrait added.")


@router.post("/world/{world_id}/entity/{entity_id}/infobox/portrait/delete")
def infobox_portrait_delete(world_id: int, entity_id: int,
                            pid: str = Form(...), view: str = Form("")):
    with db_conn() as con:
        _entity(con, world_id, entity_id)
        gone = infobox.remove_portraits(entity_id, pid) if pid.isdigit() else 0
        if gone:
            infobox.forget_portrait(con, entity_id, pid)
    return web.flash(_back(world_id, entity_id, view),
                     "Portrait removed." if gone else "No such portrait.",
                     "success" if gone else "info")


@router.get("/portraits/{entity_id}/{pid}")
def portrait_serve_one(entity_id: int, pid: str):
    """One of an entity's portraits. An <img> src: bytes or a 404."""
    p = infobox.portrait_path(entity_id, pid)
    if not p:
        return HTMLResponse("not found", status_code=404)
    return FileResponse(p)
