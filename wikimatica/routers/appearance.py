"""Appearance: theme gallery, editor, import/export, light/dark mode."""
import json
from urllib.parse import quote_plus

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import db, notify, themes, web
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
    """The app's own preference for light and dark — kept whatever theme is on.

    AN EXPLICIT CHOICE MOVES THEME WHEN IT HAS TO (his call, 2026-08-29).
    Asking for light while a dark-only theme is active is a request the theme
    cannot answer, and leaving it on that theme meant the button appeared to
    do nothing. So the app moves to its own default theme, which can. That is
    a real answer to what was asked rather than a silent refusal.

    FOLLOWING THE SYSTEM NEVER MOVES THEME. It is not a request for a
    particular look — it is a standing instruction to track the machine — and
    a locked theme simply keeps its one look under it. Swapping someone's
    theme out from under them for that would be an overreach.
    """
    mode = mode if mode in ("light", "dark", "auto") else "light"
    moved = None
    if mode in ("light", "dark"):
        with db_conn() as con:
            active = themes.active_theme(con)
            decl = themes.clean_mode(active.get("mode"), active)
            # Only a theme locked to the OPPOSITE look is a conflict. A
            # dark-only theme and a dark preference agree.
            if decl != "both" and decl != mode:
                fallback = themes.get_theme(themes.DEFAULT_THEME_ID)
                if fallback and fallback["id"] != active["id"]:
                    db.set_setting(con, "theme", fallback["id"])
                    moved = (active["name"], fallback["name"], decl)

    target = back if back.startswith("/") else "/appearance"
    if moved:
        was, now, decl = moved
        target = notify.flash_url(
            target,
            f"“{was}” is {decl} only, so Wikimatica switched to “{now}” to "
            f"show you {mode}.", "info")
    resp = RedirectResponse(target, status_code=303)
    resp.set_cookie("theme_mode", mode, max_age=365 * 86400)
    return resp


@router.post("/appearance/save")
async def save(request: Request):
    form = await request.form()
    theme_id = str(form.get("theme_id") or "").strip() or "custom"
    data: dict = {"name": str(form.get("name") or theme_id),
                  # What the theme IS, declared by whoever made it rather than
                  # inferred from whether a dark palette happens to be present.
                  "mode": themes.clean_mode(form.get("mode")),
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
                                    "mode": t.get("mode", "light"),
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
def export_theme(request: Request, theme_id: str):
    t = themes.get_theme(theme_id)
    if not t:
        return web.notice(
            request, "error", "There is no theme with that name.",
            remedy="It may have been deleted or renamed since this page "
                   "was loaded.",
            actions=[{"href": "/appearance", "label": "Back to Appearance"}],
            status_code=404)
    body = {"name": t["name"], "mode": t.get("mode", "light"),
            "vars": t["vars"]}
    if t["dark"]:
        body["dark"] = t["dark"]
    if t["fonts"]:
        body["fonts"] = t["fonts"]
    # NAMED BY THE THEME, not by its id. The id is a slug the app made up —
    # every theme started from the + button exports as "new-theme.json"
    # regardless of what the author called it, so a folder of exports is a
    # row of identical filenames. The name is the thing they chose.
    from ..ingest import safe_filename

    stem = safe_filename(t["name"], t["id"])
    return Response(
        json.dumps(body, indent=1), media_type="application/json",
        headers={"Content-Disposition":
                 f'attachment; filename="{stem}.wikimatica-theme.json"'})


@router.post("/appearance/import")
async def import_theme(request: Request, file: UploadFile = File(...)):
    raw = await file.read()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        assert isinstance(data, dict) and isinstance(data.get("vars"), dict)
    except (ValueError, AssertionError, UnicodeDecodeError):
        return web.notice(
            request, "blocked", "That file is not a Wikimatica theme.",
            remedy='A theme is a .json file with a "vars" object inside it. '
                   "Export one from Appearance to see the shape a valid file "
                   "has.",
            actions=[{"href": "/appearance", "label": "Back to Appearance"}],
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
