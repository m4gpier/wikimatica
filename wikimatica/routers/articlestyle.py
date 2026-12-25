"""Article style: how a world's articles are written and laid out.

`sectionwriter.style` behind a form: the writing mode, trivia, and each
kind's own section order and headings. No model is asked anything.
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .. import pages, sectionwriter, web
from ..web import db_conn, get_or_404, render

router = APIRouter()


@router.get("/world/{world_id}/articles/style", response_class=HTMLResponse)
def article_style(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        st = sectionwriter.style(con, world_id)
        labels = web.type_labels(world_id)
        kinds = []
        for key in web.type_order(world_id):
            kinds.append({
                "key": key, "label": labels.get(key, key.title()),
                "own": key in st["templates"],
                "rows": pages.section_template(key, st["templates"])})
    return render(request, "article_style.html", world=world, style=st,
                  kinds=kinds, modes=sectionwriter.MODES)


def _rows(form, key: str) -> list[tuple[str, str]]:
    """The posted section rows for one key, in the order typed."""
    groupings = form.getlist(f"g_{key}")
    headings = form.getlist(f"h_{key}")
    orders = form.getlist(f"o_{key}")
    rows = []
    for i, (g, h) in enumerate(zip(groupings, headings)):
        try:
            order = float(orders[i])
        except (IndexError, ValueError):
            order = float(i + 1)
        rows.append((order, i, g, h))
    rows.sort()
    return [(g, " ".join(h.split())) for _, _, g, h in rows]


@router.get("/world/{world_id}/entity/{entity_id}/sections",
            response_class=HTMLResponse)
def article_sections(request: Request, world_id: int, entity_id: int):
    """One article's own section order and headings."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        entity = get_or_404(con.execute(
            "SELECT * FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        st = sectionwriter.style(con, world_id)
        rows = sectionwriter.template_for(con, world_id, entity["type"],
                                          entity_id)
        used = {g["category"]: len(g["facts"])
                for g in pages.fact_appendix(con, entity_id, world_id)}
    return render(request, "article_sections.html", world=world,
                  entity=dict(entity), rows=rows, used=used,
                  own=str(entity_id) in st["articles"],
                  kind_label=web.type_labels(world_id).get(
                      entity["type"], entity["type"].title()))


@router.post("/world/{world_id}/entity/{entity_id}/sections")
async def article_sections_save(request: Request, world_id: int,
                                entity_id: int):
    form = await request.form()
    with db_conn() as con:
        entity = get_or_404(con.execute(
            "SELECT * FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        if form.get("reset"):
            sectionwriter.set_article_template(con, world_id, entity_id, None)
        else:
            base = dict(sectionwriter.template_for(con, world_id, entity["type"]))
            rows = [(g, h or base.get(g, g)) for g, h in _rows(form, "a")]
            sectionwriter.set_article_template(con, world_id, entity_id, rows)
    return web.flash(f"/world/{world_id}/entity/{entity_id}/sections",
                     "Sections saved.")


@router.post("/world/{world_id}/articles/style")
async def article_style_save(request: Request, world_id: int):
    form = await request.form()
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM worlds WHERE id=?",
                               (world_id,)).fetchone(), "world")
        templates = {}
        for key in web.type_order(world_id):
            if form.get(f"reset_{key}"):
                continue
            chosen = _rows(form, key)
            # Stored only where it departs from the built-in, so a kind he
            # never touched follows the built-in if that changes.
            built_in = pages.section_template(key)
            filled = [(g, h or dict(built_in).get(g, g)) for g, h in chosen]
            if filled and filled != built_in:
                templates[key] = filled
        sectionwriter.save_style(
            con, world_id, mode=str(form.get("mode") or "whole"),
            trivia=bool(form.get("trivia")), templates=templates)
    return web.flash(f"/world/{world_id}/articles/style", "Article style saved.")
