"""The Website screen: whether a world is published, and what its site says.

Publishing is off for every world until the author turns it on here. The
build itself is `publish.build`, reached through `POST /world/{id}/export`;
this screen only stores settings and shows what the last build made.

READER VIEW IS THAT BUILD (his ruling 2026-12-26: "Reader View = The HTML
website that's built in full from now on"). It was a mode of the app, switched
by a cookie, that hid the authoring controls and showed the workbench's own
pages. Now the tray's square opens the website itself, served from the build
folder by `site_file`, and asks to build it where publishing is off or nothing
has been built. The app could not open the built site at all before: the
Website screen showed the folder's path and no more.
"""
import html
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .. import mentions, publish, symbols, themes, web
from ..web import db_conn, get_or_404, render

router = APIRouter()

# The page a build always has, and where Reader view lands.
SITE_HOME = "index.html"


def _last_build(world: dict) -> dict | None:
    """What the build on disk says about itself, or None."""
    path = publish.output_dir(world) / "site.json"
    try:
        out = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return out if isinstance(out, dict) else None


@router.get("/world/{world_id}/website", response_class=HTMLResponse)
def website(request: Request, world_id: int):
    with db_conn() as con:
        world = dict(get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world"))
        cfg = publish.settings(con, world_id)
        cutoff_error = ""
        try:
            data = publish.gather(con, world_id, cfg)
        except publish.PublishError as exc:
            cutoff_error = str(exc)
            data = publish.gather(con, world_id, {**cfg, "cutoff_chapter_id": None})
        full = data if data["cutoff"] is None else publish.gather(
            con, world_id, {**cfg, "cutoff_chapter_id": None})
        cutoff = None
        if cfg["cutoff_chapter_id"] is not None:
            cutoff = next((c for c in full["chapters"]
                           if c["id"] == cfg["cutoff_chapter_id"]), None)
        names = {e["id"]: e["name"] for e in full["entities"]}
        pinned = [{"id": i, "name": names[i]} for i in cfg["pinned"]
                  if i in names]
    labels = {**web.type_labels(world_id), **cfg["category_labels"]}
    order = [t for t in cfg["category_order"] if t in labels]
    order += [t for t in web.type_order(world_id) if t not in order]
    counts: dict[str, int] = {}
    for e in data["entities"]:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    order += sorted(set(counts) - set(order))
    categories = [{
        "key": t, "label": labels.get(t, t.title()),
        "own": cfg["category_labels"].get(t, ""),
        "symbol": symbols.for_type(t, cfg["category_symbols"].get(t)),
        "chosen": cfg["category_symbols"].get(t, ""),
        "count": counts.get(t, 0)} for t in order]
    stubs = sum(1 for e in data["entities"] if e["kind"] == "stub")
    theme_list = themes.list_themes()
    return render(
        request, "website.html", world=world, cfg=cfg, categories=categories,
        cutoff=cutoff, cutoff_error=cutoff_error, pinned=pinned, articles=len(data["entities"]) - stubs,
        stubs=stubs, held=len(full["entities"]) - len(data["entities"]),
        last=_last_build(world), out_dir=str(publish.output_dir(world)),
        search_template=publish.search_template(cfg),
        symbol_options=[{"id": "", "label": "Default"}] + [
            {"id": k, "label": symbols.LABELS.get(k, k.title())}
            for k in symbols.SHAPES],
        symbol_label={k: symbols.LABELS.get(k, k.title())
                      for k in symbols.SHAPES},
        theme_options=[{"id": "", "label": "App theme"}] + [
            {"id": t["id"], "label": t["name"]} for t in theme_list],
        theme_label={t["id"]: t["name"] for t in theme_list},
        sym=symbols.svg)


# --------------------------------------------------------------------------
# Reader view
# --------------------------------------------------------------------------

def reader_state(con, world: dict) -> dict:
    """What Reader view would find for one world: `enabled` (publishing is
    on), `built` (a build is on disk) and `last` (what that build says about
    itself). It opens only where the first two are both true."""
    cfg = publish.settings(con, world["id"])
    return {"enabled": bool(cfg["enabled"]),
            "built": (publish.output_dir(world) / SITE_HOME).is_file(),
            "last": _last_build(world)}


def _site_url(world_id: int, page: str = SITE_HOME) -> str:
    return f"/world/{int(world_id)}/site/{page}"


@router.get("/reader-view", response_class=HTMLResponse)
def reader_view_home(request: Request):
    """Reader view where no world is open: every world and its website.

    The tray's square is on the Library too, and a square that vanished
    there would have to be learned twice. One world, and there is nothing to
    choose between."""
    with db_conn() as con:
        rows = [{"world": dict(w), **reader_state(con, dict(w))}
                for w in con.execute(
                    "SELECT * FROM worlds ORDER BY name COLLATE NOCASE")]
    if len(rows) == 1:
        return RedirectResponse(f"/world/{rows[0]['world']['id']}/reader-view",
                                status_code=303)
    return render(request, "reader_view.html", rows=rows)


@router.get("/world/{world_id}/reader-view", response_class=HTMLResponse)
def reader_view(request: Request, world_id: int):
    """Open the world's website, or ask to build it.

    NOTHING IS BUILT ON A GET. Publishing is off for every world until the
    author turns it on, and a build writes several hundred files: both wait
    for the button on the page this renders."""
    with db_conn() as con:
        world = dict(get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world"))
        state = reader_state(con, world)
    if state["enabled"] and state["built"]:
        return RedirectResponse(_site_url(world_id), status_code=303)
    return render(request, "reader_view.html", world=world, state=state,
                  out_dir=str(publish.output_dir(world)))


@router.post("/world/{world_id}/reader-view")
def reader_view_build(world_id: int):
    """The yes to the question above: publishing on, the website built, and
    straight into it. A refused build says why on the Website screen, where
    what it objects to can be changed."""
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        publish.save(con, world_id, {"enabled": True})
        try:
            publish.build(con, world_id)
        except publish.PublishError as exc:
            return web.flash(f"/world/{world_id}/website", str(exc), "error")
    return RedirectResponse(_site_url(world_id), status_code=303)


@router.get("/world/{world_id}/site")
def site_root(world_id: int):
    """Without the page name the site's own links, which are all relative,
    would resolve one folder too high."""
    return RedirectResponse(_site_url(world_id), status_code=307)


@router.get("/world/{world_id}/site/{path:path}")
def site_file(world_id: int, path: str = ""):
    """One file of the built website, exactly as it is on disk.

    The build is a folder of plain pages that link to each other relatively,
    so serving it under this prefix is the site a reader gets from a web
    host. ONLY FILES INSIDE THE BUILD FOLDER: the path is resolved first and
    then has to sit under it, which refuses `..`, an absolute path and a
    drive letter alike."""
    with db_conn() as con:
        world = dict(get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world"))
    root = publish.output_dir(world).resolve()
    target = (root / path).resolve() if path else root
    if target == root or target.is_dir():
        target = target / SITE_HOME
    if root not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="No such page in this "
                            "world's website.")
    # Revalidated each time: a rebuild replaces these files under the same
    # addresses, and a page from the build before is the wrong page.
    return FileResponse(target, headers={"Cache-Control": "no-cache"})


@router.get("/world/{world_id}/entity/{entity_id}/reader-preview")
def reader_preview(world_id: int, entity_id: int):
    with db_conn() as con:
        try:
            page = publish.preview_article(con, world_id, entity_id)
        except publish.PublishError as exc:
            page = ('<meta charset="utf-8"><style>body{font:16px system-ui;'
                    'padding:2rem;text-align:center;color:#475569;background:#fff}</style>'
                    + html.escape(str(exc)))
    return HTMLResponse(page, headers={"Cache-Control": "no-store",
                                       "Content-Security-Policy": "sandbox allow-scripts"})


@router.post("/world/{world_id}/website")
async def website_save(request: Request, world_id: int):
    form = await request.form()
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        if form.get("only") == "enabled":
            # The switch is its own form, so turning publishing on or off
            # never depends on what else is typed into the page.
            publish.save(con, world_id, {"enabled": form.get("enabled") == "1"})
            return web.flash(f"/world/{world_id}/website",
                             "Publishing on." if form.get("enabled") == "1"
                             else "Publishing off.", "success")

        def text(name: str, limit: int) -> str:
            return str(form.get(name) or "").strip()[:limit]

        def number(name: str) -> int | None:
            try:
                return int(str(form.get(name) or "").strip())
            except ValueError:
                return None

        cutoff = number("cutoff_chapter_id")
        if form.get("cutoff_clear"):
            cutoff = None
        elif cutoff is None and not text("cutoff_chapter_id", 80):
            cutoff = publish.settings(con, world_id)["cutoff_chapter_id"]
        elif cutoff is None:
            return web.flash(f"/world/{world_id}/website", "Invalid cutoff.", "error")
        if cutoff is not None and cutoff not in mentions.reading_order(con, world_id):
            return web.flash(f"/world/{world_id}/website",
                             "Choose a manuscript chapter or publish all chapters.", "error")
        pinned = []
        for raw in form.getlist("pinned"):
            try:
                eid = int(raw)
            except (TypeError, ValueError):
                continue
            if eid not in pinned and con.execute(
                    "SELECT 1 FROM entities WHERE id=? AND world_id=?",
                    (eid, world_id)).fetchone():
                pinned.append(eid)
        nav = [{"kind": k, "label": l, "url": u} for k, l, u in zip(
            form.getlist("nav_kind"), form.getlist("nav_label"),
            form.getlist("nav_url"))]
        typed = len([n for n in nav if n["label"].strip() or n["url"].strip()])
        nav = publish.clean_nav(nav)
        clashes = publish.nav_collisions(nav)

        known = set(web.type_order(world_id)) | {
            r["type"] for r in con.execute(
                "SELECT DISTINCT type FROM entities WHERE world_id=?",
                (world_id,)).fetchall() if r["type"]}
        rows = []
        for key, label, symbol, ordv in zip(
                form.getlist("cat_key"), form.getlist("cat_label"),
                form.getlist("cat_symbol"), form.getlist("cat_ord")):
            if key not in known:
                continue
            try:
                ordn = float(ordv)
            except ValueError:
                ordn = 999.0
            rows.append((ordn, len(rows), key, " ".join(label.split())[:40],
                         symbol if symbol in symbols.SHAPES else ""))
        rows.sort()
        theme = text("theme", 80)
        if theme and not themes.get_theme(theme):
            theme = ""
        values = {
            "symbol": text("symbol", 40) if text("symbol", 40) in symbols.SHAPES else "",
            "title": text("title", 120), "welcome": text("welcome", 2000),
            "corner": text("corner", 4000), "cutoff_chapter_id": cutoff,
            "spotlight_count": number("spotlight_count")
            if number("spotlight_count") is not None else 3,
            "pinned": pinned, "nav": nav,
            "custom_css": str(form.get("custom_css") or "")[:200_000],
            "base_url": publish.safe_url(text("base_url", 300)),
            "theme": theme,
        }
        if rows:
            values["category_order"] = [r[2] for r in rows]
            values["category_labels"] = {r[2]: r[3] for r in rows if r[3]}
            values["category_symbols"] = {r[2]: r[4] for r in rows if r[4]}
        publish.save(con, world_id, values)
    if clashes:
        return web.flash(f"/world/{world_id}/website",
                         "Saved. Two pages claim the same address: "
                         + ", ".join(clashes) + ". Rename one before building.",
                         "warning")
    if typed > len(nav):
        return web.flash(
            f"/world/{world_id}/website",
            f"Saved. {typed - len(nav)} page"
            f"{'' if typed - len(nav) == 1 else 's'} dropped: each needs a "
            "label and an http or https address.", "warning")
    return web.flash(f"/world/{world_id}/website", "Saved.", "success")
