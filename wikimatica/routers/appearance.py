"""Appearance: theme gallery, editor, import/export, light/dark mode."""
import json
from urllib.parse import quote_plus

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import db, themes
from ..web import db_conn, render

router = APIRouter()

# Swatch keys shown on theme cards, in order.
SWATCH = ["paper", "surface", "ink", "accent", "stale", "danger"]

FONT_SUGGESTIONS = [
    "Spectral, Georgia, serif",
    '"Source Sans 3", system-ui, sans-serif',
    '"IBM Plex Mono", ui-monospace, Consolas, monospace',
    "Georgia, 'Times New Roman', serif",
    "system-ui, sans-serif",
    "'Courier New', ui-monospace, monospace",
]


def _spec_palettes() -> list[tuple]:
    """The three multi-colour palettes, as (label, prefix, suffixes), so the
    specimen draws its chart rows from the theme's own variables rather than
    from a hand-copied list that drifts the next time one is added."""
    out = []
    for label, keys in themes.VAR_GROUPS:
        prefix = keys[0].split("-")[0] + "-" if "-" in keys[0] else ""
        if prefix in ("type-", "rel-", "evc-"):
            out.append((label.split(" (")[0], prefix,
                        [k[len(prefix):] for k in keys]))
    return out


@router.get("/appearance", response_class=HTMLResponse)
def appearance_view(request: Request, edit: str = ""):
    with db_conn() as con:
        active_id = db.get_setting(con, "theme")
        all_themes = themes.list_themes()
    editing = themes.get_theme(edit) if edit else None
    return render(request, "appearance.html", themes=all_themes,
                  active_id=active_id, editing=editing, swatch=SWATCH,
                  var_groups=themes.VAR_GROUPS, font_keys=themes.FONT_KEYS,
                  font_suggestions=FONT_SUGGESTIONS,
                  spec_palettes=_spec_palettes())


@router.post("/appearance/activate")
def activate(theme: str = Form(...)):
    with db_conn() as con:
        if themes.get_theme(theme):
            db.set_setting(con, "theme", theme)
            themes._CACHE.clear()
    return RedirectResponse(
        f"/appearance?msg={quote_plus('Theme applied.')}", status_code=303)


@router.post("/appearance/mode")
def set_mode(request: Request, mode: str = Form(...), back: str = Form("/appearance")):
    """auto follows the OS; light/dark force it — same cookie mechanism as
    reader mode."""
    resp = RedirectResponse(back if back.startswith("/") else "/appearance",
                            status_code=303)
    resp.set_cookie("theme_mode", mode if mode in ("light", "dark") else "auto",
                    max_age=365 * 86400)
    return resp


@router.post("/appearance/save")
async def save(request: Request):
    form = await request.form()
    theme_id = str(form.get("theme_id") or "").strip() or "custom"
    data: dict = {"name": str(form.get("name") or theme_id),
                  "vars": {}, "dark": {}, "fonts": {}}
    for key, value in form.multi_items():
        v = str(value).strip()
        if not v:
            continue
        if key.startswith("var-"):
            data["vars"][key[4:]] = v
        elif key.startswith("dark-"):
            data["dark"][key[5:]] = v
        elif key.startswith("font-"):
            data["fonts"][key[5:]] = v
    path = themes.save_user_theme(theme_id, data)
    saved_id = path.stem
    if form.get("activate"):
        with db_conn() as con:
            db.set_setting(con, "theme", saved_id)
    return RedirectResponse(
        f"/appearance?edit={saved_id}&msg={quote_plus('Theme saved.')}",
        status_code=303)


@router.post("/appearance/new")
def new_theme():
    """Start a theme from nothing. Duplicate was the only way in, so every
    custom theme began as somebody else's palette."""
    tid = themes.new_theme_id()
    themes.save_user_theme(tid, {"name": "New theme", **themes.BLANK})
    return RedirectResponse(f"/appearance?edit={tid}#editor", status_code=303)


@router.post("/appearance/duplicate")
def duplicate(source: str = Form(...)):
    t = themes.get_theme(source)
    if not t:
        return RedirectResponse("/appearance", status_code=303)
    new_id = f"{t['id']}-custom"
    themes.save_user_theme(new_id, {"name": f"{t['name']} (custom)",
                                    "vars": t["vars"], "dark": t["dark"],
                                    "fonts": t["fonts"]})
    return RedirectResponse(f"/appearance?edit={new_id}", status_code=303)


@router.post("/appearance/darken")
def darken(theme_id: str = Form(...)):
    """Generate a mechanical dark variant as a starting point."""
    t = themes.get_theme(theme_id)
    if not t or t["source"] != "user":
        return RedirectResponse("/appearance", status_code=303)
    t["dark"] = themes.derive_dark(t["vars"])
    themes.save_user_theme(t["id"], t)
    msg = quote_plus("Dark variant generated — tune it below.")
    return RedirectResponse(f"/appearance?edit={t['id']}&msg={msg}",
                            status_code=303)


@router.get("/appearance/export/{theme_id}")
def export_theme(theme_id: str):
    t = themes.get_theme(theme_id)
    if not t:
        return HTMLResponse("<p>No such theme.</p>", status_code=404)
    body = {"name": t["name"], "vars": t["vars"]}
    if t["dark"]:
        body["dark"] = t["dark"]
    if t["fonts"]:
        body["fonts"] = t["fonts"]
    return Response(
        json.dumps(body, indent=1), media_type="application/json",
        headers={"Content-Disposition":
                 f'attachment; filename="{t["id"]}.wikimatica-theme.json"'})


@router.post("/appearance/import")
async def import_theme(file: UploadFile = File(...)):
    raw = await file.read()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        assert isinstance(data, dict) and isinstance(data.get("vars"), dict)
    except (ValueError, AssertionError, UnicodeDecodeError):
        return HTMLResponse("<p>Not a valid theme file (expected JSON with a "
                            "\"vars\" object). <a href='/appearance'>Back</a></p>",
                            status_code=400)
    stem = (file.filename or "imported").split(".")[0]
    path = themes.save_user_theme(str(data.get("name") or stem), data)
    msg = quote_plus(f"Imported as {path.stem}.")
    return RedirectResponse(f"/appearance?edit={path.stem}&msg={msg}",
                            status_code=303)


@router.post("/appearance/delete")
def delete(theme_id: str = Form(...)):
    with db_conn() as con:
        if db.get_setting(con, "theme") == theme_id:
            db.set_setting(con, "theme", "parchment")
    ok = themes.delete_user_theme(theme_id)
    msg = quote_plus("Theme deleted." if ok else "Only custom themes can be deleted.")
    return RedirectResponse(f"/appearance?msg={msg}", status_code=303)
