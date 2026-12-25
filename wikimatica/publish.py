"""Publishing: a world's wiki as a folder of static files.

The folder works on any static host with the author's app closed: no Python,
no database, no model. This module owns the whole public path. It replaces the
old exporter in `routers/misc.py`, which reused its output directory (so a
later, more restricted export left earlier articles and portraits on disk),
published entities still waiting in the Queue, and printed the author's
private notes into stub pages.

What is decided, and where it came from (the Codex design session of
2026-12-15 and `docs/BRIEF-public-wiki-rebuild.md`):

- PUBLICATION AND PRESENTATION ARE SEPARATE. The author's cutoff decides what
  exists in the files. A reader's chosen chapter only decides whether a
  warning is shown before an article. Nothing past the cutoff is written out,
  in any file, in any form.
- ONE COMPLETE ARTICLE PER ENTITY. No progressive articles. An article whose
  subject first appears after the reader's chosen chapter opens behind a
  warning with Go back and Continue.
- THE BUILD IS STAGED. Everything is written to a staging folder, checked, and
  only then swapped in. A failed build leaves the last good one untouched,
  and the build before the current one is kept beside it.
- SITE SETTINGS OUTLIVE A BUILD. Navigation entries, embeds, links, labels,
  the homepage choices, custom CSS and each article's address are stored with
  the world, not in the output.
- PUBLISHING IS OFF until the author turns it on for a world.

Relative links only, so the same folder works under any base path.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import time
import unicodedata
from pathlib import Path

from . import infobox, mentions, pages, pictures, symbols, themes

CREDIT_URL = "https://github.com/m4gpier/wikimatica"

# How many categories the bar shows before the rest go under More.
BAR_CATEGORIES = 4
ROTATE_SECONDS = 45
GUIDE_SECTIONS = 3
GUIDE_LINKS = 5
GUIDE_ART = 3
MENU_LINKS = 6                  # articles listed under a category in the bar

DEFAULTS: dict = {
    "enabled": False,
    "symbol": "",
    "title": "",                # blank: the world's own name
    "welcome": "",
    "corner": "",               # the author's corner, plain text
    "cutoff_chapter_id": None,  # None: everything read so far is published
    "spotlight_count": 3,
    "pinned": [],               # entity ids, shown first in the spotlight
    "nav": [],                  # [{kind: embed|link, label, url, slug}]
    "category_labels": {},      # type key -> label
    "category_order": [],       # type keys, first to last
    "category_symbols": {},     # type key -> symbol name
    "custom_css": "",
    "base_url": "",             # the public address, when the author knows it
    "theme": "",                # blank: the app's active theme
    "slugs": {},                # str(entity id) -> address, kept across builds
}

# The word the first-appearance warning uses for a subject of each type.
NOUNS = {"character": "character", "location": "location",
         "faction": "organisation", "item": "object", "concept": "article",
         "species": "species"}

# Entity lifecycles that are NOT the author's settled record.
UNPUBLISHED = ("provisional", "obsolete", "flagged", "pending_approval")

# Sections an article may carry that are written for the author only.
_PRIVATE_SECTION = re.compile(
    r"(?is)<h2[^>]*>\s*(?:<[^>]+>\s*)*"
    r"(?:author(?:'|&#x27;|&#39;|\u2019)s\s+layer|narrative\s+function)\b"
    r".*?(?=<h2\b|\Z)")
_ENTITY_LINK = re.compile(
    r'(?is)<a\b[^>]*\bhref="/world/\d+/entity/(\d+)"[^>]*>(.*?)</a>')
_APP_LINK = re.compile(r'(?is)<a\b[^>]*\bhref="/[^"]*"[^>]*>(.*?)</a>')
_TAG = re.compile(r"(?s)<[^>]+>")
_HREF = re.compile(r'(?:href|src)="([^"]*)"')


class PublishError(Exception):
    """The build was refused. The previous build is untouched."""


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------

def _key(world_id: int) -> str:
    return f"site:{int(world_id)}"


def settings(con: sqlite3.Connection, world_id: int) -> dict:
    """Load defaults for missing settings. An unreadable cutoff blocks export."""
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_key(world_id),)).fetchone()
    out = json.loads(json.dumps(DEFAULTS))
    if row:
        try:
            stored = json.loads(row["value"])
        except (TypeError, ValueError):
            stored = None
        if isinstance(stored, dict):
            for k, v in stored.items():
                if k in DEFAULTS and isinstance(v, type(DEFAULTS[k])
                                                if DEFAULTS[k] is not None
                                                else (int, type(None))):
                    out[k] = v
        if not isinstance(stored, dict) or (stored.get("cutoff_chapter_id") is not None
                                            and type(stored["cutoff_chapter_id"]) is not int):
            out["cutoff_chapter_id"] = -1
    return out


def save(con: sqlite3.Connection, world_id: int, values: dict) -> dict:
    """Store site settings. Unknown keys are dropped."""
    cur = settings(con, world_id)
    for k, v in values.items():
        if k in DEFAULTS:
            cur[k] = v
    cur["nav"] = clean_nav(cur.get("nav") or [])
    try:
        cur["spotlight_count"] = max(0, min(20, int(cur["spotlight_count"])))
    except (TypeError, ValueError):
        cur["spotlight_count"] = DEFAULTS["spotlight_count"]
    con.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (_key(world_id), json.dumps(cur)))
    con.commit()
    return cur


def safe_url(url: str) -> str:
    """An http(s) address, or ''. An embed or a link goes into the page as an
    attribute, so nothing but a web address is accepted."""
    url = (url or "").strip()
    return url if re.match(r"(?i)^https?://[^\s\"'<>]+$", url) else ""


def menu_of(label: str) -> tuple[str, str]:
    """`(menu, name)`: "Games / Emily Talker" is Emily Talker, in a menu
    called Games. A label with no slash stands in the bar by itself."""
    menu, _, name = label.rpartition(" / ")
    return menu.strip(), name.strip()


def clean_nav(entries: list) -> list[dict]:
    """Author navigation entries, in the author's order. An entry with no
    label or no usable address is dropped."""
    out = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        kind = e.get("kind") if e.get("kind") in ("embed", "link") else "link"
        label = " ".join(str(e.get("label") or "").split())[:60]
        url = safe_url(str(e.get("url") or ""))
        if not label or not url:
            continue
        entry = {"kind": kind, "label": label, "url": url}
        if kind == "embed":
            entry["slug"] = slugify(str(e.get("slug") or "") or menu_of(label)[1])
        out.append(entry)
    return out


def nav_collisions(entries: list[dict]) -> list[str]:
    """Public paths claimed by more than one page."""
    seen: dict[str, int] = {}
    for e in entries:
        if e.get("kind") == "embed":
            seen[e["slug"]] = seen.get(e["slug"], 0) + 1
    return sorted(f"p/{s}.html" for s, n in seen.items() if n > 1)


# --------------------------------------------------------------------------
# addresses
# --------------------------------------------------------------------------

def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text[:80].strip("-")


def assign_slugs(entities: list[dict], stored: dict) -> dict:
    """`{str(id): slug}` for every entity given. An address already assigned
    is kept, so a link somebody shared still works after a rename or a
    rebuild; a new entity takes its name, numbered if the name is taken."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for e in entities:                       # kept addresses first
        s = stored.get(str(e["id"]))
        if isinstance(s, str) and s and s == slugify(s) and s not in taken:
            out[str(e["id"])] = s
            taken.add(s)
    for e in sorted(entities, key=lambda e: e["id"]):
        if str(e["id"]) in out:
            continue
        base = slugify(e["name"]) or f"entity-{e['id']}"
        s, n = base, 2
        while s in taken:
            s, n = f"{base}-{n}", n + 1
        out[str(e["id"])] = s
        taken.add(s)
    return out


# --------------------------------------------------------------------------
# what is public
# --------------------------------------------------------------------------

def strip_private(body: str) -> str:
    """An article body without the sections written for the author."""
    return _PRIVATE_SECTION.sub("", body or "")


def _plain(fragment: str, limit: int = 0) -> str:
    text = html.unescape(_TAG.sub(" ", fragment or ""))
    text = " ".join(text.split())
    if limit and len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:. ") + "\u2026"
    return text


def db_chapter_no(row) -> str:
    from . import db
    return db.chapter_no(row)


def chapter_label(row) -> str:
    """`Chapter 12`, with the work named only where the world has several."""
    return f"Chapter {db_chapter_no(row)}"


def gather(con: sqlite3.Connection, world_id: int, cfg: dict) -> dict:
    """Everything a build needs, already cut down to what may be published.

    Every count, alias, summary and link in the result respects the cutoff:
    the templates are handed nothing they would have to remember to hide."""
    world = con.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
    if world is None:
        raise PublishError("No such world.")
    order = mentions.reading_order(con, world_id)
    # A SUPPLEMENTAL STORY HAS NO PLACE IN THE TIMELINE AND HAS READERS. It
    # comes last, so somebody who is only in it still says where they appear.
    #
    # THE AUTHOR'S NOTE FILES ARE NOT ONE. A file under `_notes/` is a work
    # of a supplemental story too, so adding every supplemental chapter put
    # the note files' names under Appearances and in the site's chapter list
    # (found 2026-12-25). Asked of the path, because the shape is the same.
    from . import ingest
    book = pages.books(con, world_id)
    in_order = set(order)
    private = {r["id"] for r in con.execute(
        "SELECT c.id, w.source_path FROM chapters c JOIN works w "
        "ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=?", (world_id,))
        if ingest.is_note_file(r["source_path"])}
    order += [cid for cid in sorted(book, key=lambda c: book[c]["n"])
              if cid not in in_order and cid not in private and con.execute(
                  "SELECT 1 FROM chapters WHERE id=? AND role='manuscript'",
                  (cid,)).fetchone()]
    cutoff = cfg.get("cutoff_chapter_id")
    if cutoff is not None:
        if cutoff not in order:
            raise PublishError("The publication cutoff is no longer in the manuscript. "
                               "Choose a chapter or explicitly publish all chapters.")
        order = order[:order.index(cutoff) + 1]
        allowed: set[int] | None = set(order)
    else:
        cutoff, allowed = None, None
    pos = {cid: i for i, cid in enumerate(order)}

    chapters = []
    works_seen: list[str] = []
    for cid in order:
        ch = con.execute(
            "SELECT c.id, c.ordinal, c.label, c.title, w.title AS work_title, "
            "s.timeline FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE c.id=?", (cid,)).fetchone()
        if ch["timeline"] == "main" and ch["work_title"] not in works_seen:
            works_seen.append(ch["work_title"])
        chapters.append(dict(ch))
    # A chapter names its book where there are several main ones, and always
    # in a side story. The one main book needs no introduction.
    several = len(works_seen) > 1
    for i, ch in enumerate(chapters):
        ch["pos"] = i
        ch["no"] = db_chapter_no(ch)
        b = book.get(ch["id"]) or {}
        title = ch["work_title"] or "Untitled"
        ch["only"] = bool(b.get("only"))
        ch["cite"] = (title if ch["only"] else f"{title} Ch {ch['no']}"
                      if b.get("book") else f"Ch {ch['no']}")
        ch["label"] = (title if ch["only"] else
                       f"{title} \u00b7 {chapter_label(ch)}"
                       if several or ch["timeline"] != "main" else chapter_label(ch))

    # The text a reader may see, for testing whether an alias is in it.
    allowed_text = ""
    if allowed is not None:
        allowed_text = "\n".join(
            (r["text"] or "") for r in con.execute(
                "SELECT c.id, c.text FROM chapters c JOIN works w ON c.work_id=w.id "
                "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
                (world_id,)).fetchall() if r["id"] in allowed).lower()

    rows = con.execute(
        "SELECT e.id, e.name, e.type, e.summary, e.status, p.kind AS page_kind "
        "FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
        "WHERE e.world_id=? AND e.entity_state='active' "
        "ORDER BY e.name COLLATE NOCASE", (world_id,)).fetchall()
    entities = []
    for r in rows:
        if (r["status"] or "") in UNPUBLISHED:
            continue
        counts = {m["chapter_id"]: m["count"] for m in con.execute(
            "SELECT chapter_id, count FROM mentions WHERE entity_id=?",
            (r["id"],)).fetchall()}
        seen = sorted(pos[c] for c in counts if c in pos)
        if not seen:
            # Named by the author and never in the text: they are still in the
            # chapters their facts came from.
            seen = sorted({pos[f["chapter_id"]] for f in con.execute(
                "SELECT chapter_id FROM facts WHERE entity_id=? AND status='canon'",
                (r["id"],)) if f["chapter_id"] in pos})
        if allowed is not None and not seen:
            continue                      # not yet in the published chapters
        total = sum(n for c, n in counts.items()
                    if allowed is None or c in allowed)
        aliases = []
        for a in con.execute(
                "SELECT alias, misspelling, scope, status FROM aliases "
                "WHERE entity_id=? ORDER BY alias COLLATE NOCASE",
                (r["id"],)).fetchall():
            if a["misspelling"] or (a["scope"] or "always") != "always":
                continue
            if (a["status"] or "") in UNPUBLISHED:
                continue
            if allowed is not None and a["alias"].lower() not in allowed_text:
                continue
            aliases.append(a["alias"])
        kind = r["page_kind"] if r["page_kind"] in ("prose", "manual") else "stub"
        if allowed is not None:
            kind = "stub"                 # the article was written from it all
        entities.append({
            "id": r["id"], "name": r["name"], "type": r["type"] or "concept",
            "summary": (r["summary"] or "") if allowed is None else "",
            "aliases": aliases, "mentions": total,
            "first_pos": seen[0] if seen else None, "seen": seen,
            "kind": kind,
        })
    return {"world": dict(world), "order": order, "allowed": allowed,
            "private": private,
            "cutoff": cutoff, "chapters": chapters, "entities": entities,
            "several_works": several}


def _site_theme(con: sqlite3.Connection, cfg: dict) -> tuple[str, dict]:
    theme = themes.get_theme(cfg.get("theme") or "") if cfg.get("theme") else None
    if theme:
        return themes.css_block(theme), theme
    return themes.active_css(con)


def output_dir(world: dict) -> Path:
    from . import web
    return web.EXPORT_DIR / world["name"]


def search_template(cfg: dict) -> str:
    base = (cfg.get("base_url") or "").strip()
    if base and not base.endswith("/"):
        base += "/"
    return f"{base}all.html?q={{query}}"


def build(con: sqlite3.Connection, world_id: int,
          out: Path | None = None) -> dict:
    """Build the site into `out` (default: the world's export folder).

    Returns `{out, articles, stubs, pages, routes, search_template,
    previous}`. Raises `PublishError` and leaves `out` exactly as it was when
    anything fails, before or after the files are written."""
    from . import web
    cfg = settings(con, world_id)
    clashes = nav_collisions(cfg["nav"])
    if clashes:
        raise PublishError("Two pages claim the same address: "
                           + ", ".join(clashes) + ".")
    data = gather(con, world_id, cfg)
    world, entities = data["world"], data["entities"]
    out = Path(out) if out else output_dir(world)
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = out.parent / f".{out.name}.staging-{os.getpid()}-{int(time.time())}"
    if stage.exists():
        shutil.rmtree(stage)
    try:
        report = _write(con, world_id, cfg, data, stage, web)
        _validate(stage)
        previous = _swap(stage, out)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    # Addresses are assigned once and kept. Stored only after a good build.
    cfg["slugs"] = {**cfg.get("slugs", {}), **report.pop("slugs")}
    save(con, world_id, {"slugs": cfg["slugs"]})
    report.update(out=out, previous=previous,
                  search_template=search_template(cfg))
    return report


def preview_article(con, world_id: int, entity_id: int) -> str:
    """Render one reader article with the saved publication rules, without exporting."""
    from . import web
    cfg = settings(con, world_id)
    data = gather(con, world_id, cfg)
    if not any(e["id"] == entity_id for e in data["entities"]):
        raise PublishError("This entry is outside the current publication selection.")
    return _write(con, world_id, cfg, data, None, web, preview_id=entity_id)


def _write(con, world_id: int, cfg: dict, data: dict, stage: Path | None, web,
           *, preview_id: int | None = None) -> dict | str:
    world, entities = data["world"], data["entities"]
    allowed = data["allowed"]
    env = web.jinja_env
    theme_css, theme = _site_theme(con, cfg)
    labels = {**web.type_labels(world_id), **cfg.get("category_labels", {})}
    order = [t for t in cfg.get("category_order", []) if t in labels]
    order += [t for t in web.type_order(world_id) if t not in order]
    order += sorted({e["type"] for e in entities} - set(order))
    slugs = assign_slugs(entities, cfg.get("slugs", {}))
    published = {e["id"] for e in entities}
    by_id = {e["id"]: e for e in entities}
    for e in entities:
        e["slug"] = slugs[str(e["id"])]
        e["symbol"] = symbols.for_type(
            e["type"], cfg.get("category_symbols", {}).get(e["type"]))

    if stage is not None:
        (stage / "a").mkdir(parents=True)
        (stage / "assets" / "portraits").mkdir(parents=True)
    articles = [by_id[preview_id]] if preview_id is not None else entities

    copied: dict[bytes, str] = {}
    for e in articles:
        # Every portrait the page may show, the original included. A scene
        # stands in several articles: the file is written once. A picture in
        # an article shows what the article tells, so a cutoff holds both back.
        e["placed"] = infobox.pictures(con, e["id"])
        held = {p["id"] for p in e["placed"]} if allowed is not None else set()
        if held:
            e["placed"] = []
        e["portrait_files"], e["looks"] = {}, {}
        for pid in infobox.portrait_ids(e["id"]):
            src = infobox.portrait_path(e["id"], pid)
            if not src or pid in held:
                continue
            e["looks"][pid] = pictures.look(src)
            if stage is None:
                e["portrait_files"][pid] = f"/portraits/{e['id']}/{pid}"
                continue
            data_ = src.read_bytes()
            key = hashlib.sha256(data_).digest()
            if key not in copied:
                name = (f"{e['slug']}{'' if pid == infobox.MAIN else '-' + pid}"
                        f"{src.suffix.lower()}")
                (stage / "assets" / "portraits" / name).write_bytes(data_)
                copied[key] = f"assets/portraits/{name}"
            e["portrait_files"][pid] = copied[key]
        shown = infobox.resolve(con, e["id"], pick=lambda xs: xs[0])["views"][0]
        e["portrait"] = e["portrait_files"].get(shown["portrait"])
        e["cut"] = e["looks"].get(shown["portrait"], {}).get("cut", False)

    categories = []
    for t in order:
        members = [e for e in entities if e["type"] == t]
        if members:
            categories.append({
                "key": t, "label": labels.get(t, t.title()),
                "symbol": symbols.for_type(
                    t, cfg.get("category_symbols", {}).get(t)),
                "count": len(members),
                "top": sorted(members, key=lambda e: (-e["mentions"],
                                                      e["name"].lower()))})
            # REPRESENTATIVE ARTWORK for the homepage guide: the pictures of
            # its best known articles, or its symbol where none has one. A
            # moving picture stays on its own page.
            categories[-1]["art"] = [
                e for e in categories[-1]["top"] if e.get("portrait")
                and not e["portrait"].endswith(".gif")][:GUIDE_ART]
    nav, menus = [], []
    for n in cfg["nav"]:
        menu, name = menu_of(n["label"])
        item = {**n, "label": name, "href": f"p/{n['slug']}.html"
                if n["kind"] == "embed" else n["url"]}
        nav.append(item)
        there = [m for m in menus if menu and m["label"] == menu]
        if there:
            there[0]["pages"].append(item)
        else:
            menus.append({"label": menu, "pages": [item]})
    title = (cfg.get("title") or "").strip() or world["name"]
    site_id = f"wm-{world_id}-{slugify(world['name'])}"
    base_url = (cfg.get("base_url") or "").strip()
    if base_url and not base_url.endswith("/"):
        base_url += "/"
    generated = time.strftime("%Y-%m-%d")
    common = dict(
        site_title=title, world=world, categories=categories,
        bar=categories[:BAR_CATEGORIES], more=categories[BAR_CATEGORIES:],
        menu_links=MENU_LINKS,
        nav=nav, menus=menus, theme_css=theme_css, theme_mode=themes.clean_mode(
            theme.get("mode"), theme),
        google_fonts=themes.google_families(theme),
        mark=symbols.MARK, sym=symbols.svg, credit_url=CREDIT_URL,
        custom_css=bool((cfg.get("custom_css") or "").strip()),
        site_id=site_id, base_url=base_url, generated=generated,
        cutoff_label=(data["chapters"][-1]["label"]
                      if data["cutoff"] is not None and data["chapters"] else ""),
        has_chapters=bool(data["chapters"]))

    def rewrite(body: str, root: str) -> str:
        def entity(m):
            eid = int(m.group(1))
            if eid in published:
                return (f'<a href="{root}a/{by_id[eid]["slug"]}.html">'
                        f'{m.group(2)}</a>')
            return m.group(2)
        body = _ENTITY_LINK.sub(entity, body)
        # Anything else in the app has no public page: keep the words.
        return _APP_LINK.sub(lambda m: m.group(1), body)

    stubs = 0
    where = {c["id"]: c for c in data["chapters"]}
    routes = ["index.html", "all.html"]
    # A citation in the prose is given its book's title, and a note file's
    # title is not for readers: with those chapters left out of what may be
    # named, a citation to one stays the bare number it was written as.
    nameable = allowed
    if allowed is None and data["private"]:
        nameable = {r["id"] for r in con.execute(
            "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
            (world_id,))} - data["private"]
    for e in articles:
        view = pages.entity_view(con, e["id"], world_id, allowed=allowed)
        body = rewrite(strip_private(pages.reader_numbers(
            con, world_id, view["page_html"], e["id"], nameable)), "../")
        facts = [{"category": g.get("heading") or g["category"], "facts": [
            {"html": rewrite(f["html"], "../"), "said": _said(f),
             "where": where[f["chapter_id"]]["cite"]
             if f["chapter_id"] in where else ""}
            for f in sorted(g["facts"], key=lambda f: where[f["chapter_id"]]["pos"]
                            if f["chapter_id"] in where else -1)]}
            for g in view["fact_appendix"]]
        rel_groups = []
        approved = [r for r in view["rels"] if r["status"] == "canon"]
        for g in pages.rel_groups(approved, e["id"]):
            rels = [{"slug": by_id[r["other_id"]]["slug"],
                     "name": r["other_name"],
                     "reads": infobox.reads_from(r, e["id"]),
                     "note": (r["note"] or "") if allowed is None or r["as_of_chapter"] in allowed else "",
                     "overview": (r["overview"] or "") if allowed is None else ""}
                    for r in g["rels"] if r["other_id"] in published]
            if rels:
                rel_groups.append({"category": g["category"], "rels": rels})
        works: list[dict] = []
        for a in (data["chapters"][i] for i in e["seen"]):
            wt = a["work_title"] or "Untitled"
            if not works or works[-1]["title"] != wt:
                works.append({"title": wt, "only": a["only"], "chapters": []})
            works[-1]["chapters"].append({"no": a["no"], "title": a["title"] or ""})
        first = (data["chapters"][e["first_pos"]]["label"]
                 if e["first_pos"] is not None else "")
        if e["kind"] == "stub":
            stubs += 1
            # A stub is the collected information; its stored body repeats
            # the aliases and relationships the page already shows.
            body = (f"<p>{html.escape(e['summary'])}</p>" if e["summary"] else "")
        # INFOBOX VIEWS, under the same limits: approved facts, nothing past
        # the cutoff, and only relationships to published articles. The
        # opening portrait is the first; a view with no default lets the
        # page pick one each visit.
        box = infobox.resolve(con, e["id"], allowed=allowed,
                              statuses=("canon",), among=published,
                              pick=lambda xs: xs[0])
        for bv in box["views"]:
            bv["portraits"] = [
                {**p, "src": e["portrait_files"][p["id"]],
                 "attributes": pictures.attributes(e["looks"][p["id"]])}
                for p in bv["portraits"] if e["portrait_files"].get(p["id"])]
            bv["rels"] = [{**r, "slug": by_id[r["other_id"]]["slug"]}
                          for r in bv["rels"] if r["other_id"] in by_id]
        desc = e["summary"] or _plain(body, 200)
        body, gallery = pictures.place(body, [
            {**p, "src": ("" if stage is None else "../") + e["portrait_files"][p["id"]]}
            for p in e["placed"]])
        page = env.get_template("site_article.html").render(
            box=box, preview=stage is None,
            preview_css=cfg["custom_css"].replace("<", r"\3c ") if stage is None else "",
            **common, root="../", e=e, body=body, gallery=gallery, facts=facts,
            rel_groups=rel_groups, works=works,
            first_label=first, type_label=labels.get(e["type"], e["type"]),
            page_title=web.display_name(e["name"]),
            noun=NOUNS.get(e["type"], e["type"] if e["type"].isalpha()
                           else "article"),
            description=_plain(desc, 200),
            page_path=f"a/{e['slug']}.html")
        if stage is None:
            return page
        (stage / "a" / f"{e['slug']}.html").write_text(page, encoding="utf-8")
        routes.append(f"a/{e['slug']}.html")

    # --- homepage ---
    ranked = sorted(entities, key=lambda e: (-e["mentions"], e["name"].lower()))
    pinned = [by_id[i] for i in cfg.get("pinned", []) if i in by_id]
    want = int(cfg.get("spotlight_count", 3))
    # Pins always show; the rest of the count is filled by mentions.
    spotlight = pinned + [e for e in ranked if e not in pinned]
    spotlight = spotlight[:max(want, len(pinned))]
    guide = sorted(categories, key=lambda c: -c["count"])[:GUIDE_SECTIONS]
    (stage / "index.html").write_text(
        env.get_template("site_home.html").render(
            **common, root="", spotlight=spotlight, guide=guide,
            guide_links=GUIDE_LINKS,
            others=[c for c in categories if c not in guide],
            welcome=cfg.get("welcome", ""), corner=cfg.get("corner", ""),
            total=len(entities), rotate=ROTATE_SECONDS,
            page_title=title, description=_plain(cfg.get("welcome", ""), 200),
            page_path=""),
        encoding="utf-8")

    # --- all articles ---
    (stage / "all.html").write_text(
        env.get_template("site_all.html").render(
            **common, root="", total=len(entities), stubs=stubs,
            page_title="All articles", description="", page_path="all.html"),
        encoding="utf-8")

    # --- the author's embedded pages ---
    if any(n["kind"] == "embed" for n in nav):
        (stage / "p").mkdir()
    for n in nav:
        if n["kind"] != "embed":
            continue
        (stage / "p" / f"{n['slug']}.html").write_text(
            env.get_template("site_embed.html").render(
                **common, root="../", entry=n, page_title=n["label"],
                description="", page_path=f"p/{n['slug']}.html"),
            encoding="utf-8")
        routes.append(f"p/{n['slug']}.html")

    # --- assets ---
    shipped = Path(__file__).resolve().parent / "templates"
    for name in ("site.css", "site.js"):
        shutil.copyfile(shipped / name, stage / "assets" / name)
    (stage / "assets" / "site-data.js").write_text(
        "window.WM_SITE = " + json.dumps({
            "id": site_id,
            "chapters": [c["label"] for c in data["chapters"]],
            "rotate": ROTATE_SECONDS,
        }, ensure_ascii=False) + ";\n", encoding="utf-8")
    if common["custom_css"]:
        (stage / "assets" / "custom.css").write_text(
            cfg["custom_css"], encoding="utf-8")
    extra = web.ROOT / "site_assets" / str(world_id)
    if extra.is_dir():
        shutil.copytree(extra, stage / "assets" / "custom")
    (stage / "site.json").write_text(json.dumps({
        "name": title, "generated": generated,
        "base_url": base_url, "search_template": search_template(cfg),
        "routes": routes,
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    return {"articles": len(entities) - stubs, "stubs": stubs,
            "pages": len(routes), "routes": routes, "slugs": slugs}


def _said(f: dict) -> str:
    """Whose claim a fact is, where it is not the narration's."""
    from . import cite
    if not f.get("speaker_name"):
        return ""              # "speaker unrecorded" is the author's business
    try:
        return cite.said_phrase(f.get("voice") or "", f.get("speaker_name") or "")
    except Exception:
        return ""


def _validate(stage: Path) -> None:
    """Every local link in the staged site reaches a file in it, and nothing
    points back into the author's app."""
    problems = []
    files = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()}
    for rel in sorted(f for f in files if f.endswith(".html")):
        text = (stage / rel).read_text(encoding="utf-8")
        here = Path(rel).parent
        for target in _HREF.findall(text):
            target = html.unescape(target)
            if not target or target.startswith(("#", "data:", "mailto:")):
                continue
            if re.match(r"(?i)^https?://", target):
                continue
            if target.startswith("/") or re.match(r"(?i)^[a-z][a-z0-9+.-]*:", target):
                problems.append(f"{rel}: {target} leaves the site")
                continue
            path = target.split("#", 1)[0].split("?", 1)[0]
            if not path:
                continue
            resolved = os.path.normpath((here / path).as_posix()).replace("\\", "/")
            if resolved.startswith("..") or resolved not in files:
                problems.append(f"{rel}: {target} goes nowhere")
    if problems:
        raise PublishError("The build has broken links: "
                           + "; ".join(problems[:8])
                           + (f" (+{len(problems) - 8} more)"
                              if len(problems) > 8 else ""))


def _swap(stage: Path, out: Path) -> Path | None:
    """Put the staged build in place. The build it replaces is kept beside it
    as `<name>.previous`; the one before that is removed."""
    previous = out.parent / f"{out.name}.previous"
    kept = None
    if out.exists():
        hold = out.parent / f".{out.name}.old-{os.getpid()}"
        try:
            os.replace(out, hold)
        except OSError as exc:
            raise PublishError(
                f"The export folder is in use and could not be replaced: {out}. "
                "Close anything open inside it and build again.") from exc
        try:
            os.replace(stage, out)
        except OSError:
            os.replace(hold, out)           # put the good build back
            raise
        if previous.exists():
            shutil.rmtree(previous, ignore_errors=True)
        try:
            os.replace(hold, previous)
            kept = previous
        except OSError:
            shutil.rmtree(hold, ignore_errors=True)
    else:
        os.replace(stage, out)
    return kept
