"""Shared plumbing for the web layer: templates, rendering, DB lifetimes."""
import json as _json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import ai, budget, db, notify

ROOT = Path(__file__).resolve().parent.parent
MANUSCRIPTS_DIR = ROOT / "manuscripts"
EXPORT_DIR = ROOT / "wiki_export"
# Run logs sit under the export folder rather than in a third top-level
# directory: "files Wikimatica made for me" is already a place the author
# knows, and one more folder beside the manuscripts is one more thing to
# explain.
RUN_LOG_DIR = EXPORT_DIR / "run logs"
PORTRAITS_DIR = ROOT / "portraits"
PORTRAIT_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
# SIX SINCE 2026-08-31, his ruling: `species` earned its own category off a
# real run, where Elves and Dracons had been filed as FACTIONS and Wyverns,
# Wyrms and Hydras as CONCEPTS - a kind of creature is neither, and no
# amount of evidence in the prompt can fix a category that does not exist.
# Species sits beside character because that is what it is closest to.
TYPE_ORDER = ["character", "species", "location", "faction", "concept",
              "item"]
# Suggested colors for new custom types, in order. Each new type offers the
# first one this world hasn't taken, so consecutive types never default to
# the same swatch; hues are spread and mid-toned to stay legible as pills
# and graph nodes in both light and dark themes.
TYPE_PALETTE = ["#6b5b95", "#2f8f6f", "#c1663c", "#4a7fb5", "#a34b6b",
                "#7d8a3c", "#8c5ac8", "#b8892c", "#3f9a9a", "#b4534e"]


def portrait_file(entity_id: int) -> Path | None:
    """The entity's portrait on disk, if one was uploaded."""
    for ext in PORTRAIT_EXTS:
        p = PORTRAITS_DIR / f"{entity_id}{ext}"
        if p.is_file():
            return p
    return None


_DRIFT_RE = re.compile(r"'([^']+)'\s*\(\d+x\)")


def drift_spellings(detail: str) -> list[str]:
    """The spellings quoted in a terminology-drift flag, most-used first —
    they arrive as "Possible spelling drift: 'Utarou' (1000x) vs 'Utaoru'
    (6x)". Any other flag text yields nothing and the card stays plain."""
    return _DRIFT_RE.findall(detail or "")


def fact_source(row) -> tuple[str | None, int]:
    """Generic (label, sort-key) for where a fact came from. Reading-order
    chapters keep 'Ch N'; supplemental sources (notes categories, appendices)
    show their work title instead — worlds with no chapter spine never see a
    fake 'Ch 1'. Row needs chapter_id / ch_ordinal / ch_title / work_title /
    tl (story timeline)."""
    if row["chapter_id"] is None:
        return None, 99999
    if row["tl"] == "supplemental":
        return (row["work_title"] or row["ch_title"] or "notes"), 90000
    return f"Ch {row['ch_ordinal']}", row["ch_ordinal"]


def chapter_labels(con, world_id: int) -> dict[str, int]:
    """Unique human label -> chapter id for every chapter in the world, for
    source type-aheads. Reading-order chapters label as 'Ch N · title';
    supplemental ones as 'Work: title' (a notes category file reads as
    'General: notes')."""
    out: dict[str, int] = {}
    for r in con.execute(
            "SELECT c.id, c.ordinal, c.title, w.title work_title, s.timeline "
            "FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
            "ORDER BY s.ord, s.sub, w.ord, c.ordinal", (world_id,)).fetchall():
        if r["timeline"] == "supplemental":
            base = f"{r['work_title']}: {r['title'] or 'notes'}"
        else:
            base = f"Ch {r['ordinal']}" + (f" · {r['title']}" if r["title"] else "")
        label, i = base, 2
        while label in out:
            label, i = f"{base} ({i})", i + 1
        out[label] = r["id"]
    return out


def world_folder(con, world) -> Path:
    """The world's source folder, defaulting (and persisting) the standard
    manuscripts location when none was ever set."""
    if world["source_folder"]:
        return Path(world["source_folder"])
    from . import ingest
    folder = MANUSCRIPTS_DIR / ingest.safe_filename(world["name"], f"world-{world['id']}")
    con.execute("UPDATE worlds SET source_folder=? WHERE id=?",
                (str(folder), world["id"]))
    con.commit()
    return folder

# auto_reload recompiles a template only when its file changes on disk:
# live editing still works, unchanged templates render from cache.
jinja_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
    autoescape=select_autoescape(["html"]),
    auto_reload=True,
)
# Templates parse a drift flag's quoted spellings through this.
jinja_env.filters["drift_spellings"] = lambda d: drift_spellings(d)


def _hexof(value: str) -> str:
    """A colour well can only show #rrggbb, and half the theme variables are
    rgba(). Showing '#888888' for every shadow made the picker a liar: the
    swatch never matched the colour and picking from it destroyed the alpha."""
    v = str(value or "").strip()
    if len(v) == 7 and v.startswith("#"):
        return v
    m = re.match(r"rgba?\(([^)]*)\)", v, re.I)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        try:
            r, g, b = (max(0, min(255, int(float(x)))) for x in parts[:3])
            return f"#{r:02x}{g:02x}{b:02x}"
        except (ValueError, TypeError):
            pass
    if len(v) == 4 and v.startswith("#"):        # #abc
        return "#" + "".join(c * 2 for c in v[1:])
    return "#888888"


def _alphaof(value: str):
    """The alpha in an rgba(), or None when the value has none — which is what
    decides whether a row gets an opacity slider at all."""
    m = re.match(r"rgba\(([^)]*)\)", str(value or "").strip(), re.I)
    if not m:
        return None
    parts = [p.strip() for p in m.group(1).split(",")]
    if len(parts) < 4:
        return None
    try:
        return max(0.0, min(1.0, float(parts[3])))
    except (ValueError, TypeError):
        return None


jinja_env.filters["hexof"] = _hexof
# "2026-08-29 13:33" reads; a float does not.
jinja_env.filters["ts"] = lambda t: (
    time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "-")
jinja_env.filters["alphaof"] = _alphaof
# The notification vocabulary (icon, word, tone per severity) lives in
# notify.py so Python and the templates cannot drift apart, and so 13c's
# Undo reuses this icon set rather than inventing a second one.
# A TEMPLATE GLOBAL, not something each route remembers to pass. Naive
# pluralisation renders "entitys"; a route that forgets the argument renders
# a 500. Registering it once removes both failures - and the second one is
# real: a template reloads from disk while the router stays in memory, so the
# two can disagree until the server restarts.
# Words a title stays quiet about, unless they open the name.
_SMALL = frozenset("a an and as at but by for from in nor of on or the to with"
                   .split())


def display_name(name: str) -> str:
    """How a name READS, from how the manuscript WRITES it (plan 4.2, his
    ruling on question 2).

    The record stores the manuscript's own most frequent form, so `skill tree`
    is stored `skill tree` and every search, every mention count and every
    citation keeps matching the prose. Only the DISPLAY is cased, which is why
    this is one function called from templates rather than a column: a stored
    `Skill Tree` would stop matching the text it came from.

    TWO RULES, and the second is his, 2026-09-04. Lower-case titles were still
    reaching the wiki because this was called from three templates out of
    twenty, so the rule is now enforced by `tests/test_display_parity.py`
    rather than by remembering.

      1. AN ENTIRELY LOWER-CASE NAME IS TITLE-CASED. `skill tree` reads
         `Skill Tree`, and `of`, `the` and their kind stay small unless they
         open it. This is the 4.2 ruling, unchanged.
      2. EVERY OTHER NAME KEEPS ITS OWN CASING AND GAINS A CAPITAL, as though
         it opened a sentence. `the Duke of Dracons` reads `The Duke of
         Dracons`; `Pinklia`, `McDonald` and `Ai-Megle` are already capital
         and are returned untouched.

    HIS WORDS: "nothing to do with how it's actually used, just a visual thing
    for my own sake." So rule 2 is unconditional, and the cost is accepted: a
    name the author deliberately opens in lower case - an `iPhone` - reads
    `IPhone` here. Nothing about the row changes, only how it is drawn.
    """
    name = (name or "").strip()
    if not name:
        return name
    if not name.islower():
        # HIS OWN CASING, PLUS A CAPITAL. `capitalize()` is wrong here - it
        # lower-cases the tail, so `Duke of DRACONS` would come back
        # `Duke of dracons` and this would be editing his spelling rather
        # than opening it.
        return name[0].upper() + name[1:]
    words = name.split()
    return " ".join(
        w.capitalize() if i == 0 or w not in _SMALL else w
        for i, w in enumerate(words))


def _plural(kind: str, n: int = 2) -> str:
    from . import review
    return review.label(kind, n)


from . import cite as _cite, confidence  # noqa: E402
# ONE implementation of a citation mark, reachable from a template and
# from Python. `ask` composes answers in Python and the results page
# renders rows in Jinja; both must produce the same mark.
jinja_env.globals["cite_mark"] = _cite.mark
jinja_env.globals["cite_glyph"] = _cite.glyph
# WHO SAID IT, on the same terms and for the same reason. `facts.voice` and
# `facts.speaker_id` were computed by P4b and rendered by nothing; this is the
# one implementation every surface that shows a fact now calls.
jinja_env.globals["voice_mark"] = _cite.voice
# The same words as plain text, for the mark's `data-derived`: who said it
# lives in the popup now, not beside the claim (his ruling, 2026-09-03).
jinja_env.globals["said_note"] = _cite.said_note
# How one evidence line labels itself, shared by the list and the answer.
# Any template can colour a raw score without importing the module.
jinja_env.globals["band_of"] = lambda c: confidence.band(c)
jinja_env.globals["band_key_of"] = lambda c: confidence.band_key(c)
jinja_env.globals["ev_label"] = lambda e, wid: __import__(
    "wikimatica.ask", fromlist=["ask"]).label_for(e, wid)
jinja_env.globals["plural"] = _plural
# A chapter's number as the manuscript writes it ("7.5"), else its position.
jinja_env.globals["chapter_no"] = db.chapter_no
jinja_env.globals["chapter_roles"] = [
    {"id": k, "label": v} for k, v in db.CHAPTER_ROLES]
jinja_env.globals["chapter_role_label"] = dict(db.CHAPTER_ROLES)
# What a run counts, by its kind. The run screen called every unit "chapters",
# so a generate reported "0/1 chapters" for an article.
jinja_env.globals["run_unit"] = lambda kind: __import__(
    "wikimatica.runner", fromlist=["runner"]).UNIT.get(kind, "steps")


def kind_options(world_id: int) -> list:
    """Every entity kind this world knows, shaped for the picker.

    A JINJA GLOBAL rather than a route variable, and that is the whole point.
    The six built-in kinds were hardcoded in NINE places once — a type the
    extractor offers but a form refuses is a row that cannot be saved by
    hand — and `dashboard.html` was still one of them: it listed the six
    literally, so his `skill` kind, with 38 entities under it, could not be
    chosen there at all. A global means a screen gets the right list without
    its route having to remember to pass one.
    """
    from . import extract
    labels = type_labels(world_id)
    with db_conn() as con:
        keys = extract.allowed_types(con, world_id)
    return [{"id": k, "label": labels.get(k, k)} for k in keys]


jinja_env.globals["kind_options"] = kind_options

# ONE ENTITY'S KIND, AS A WORD TO READ. The stored keys are `faction` and
# `item`; the screen says Organisation and Object. A world's own kind is
# keyed on its slugged label, so the key reads back as the label.
KIND_NAMES = {"character": "Character", "species": "Species",
              "location": "Location", "faction": "Organisation",
              "concept": "Concept", "item": "Object"}


def kind_name(key) -> str:
    key = str(key or "")
    return KIND_NAMES.get(key) or key.replace("-", " ").capitalize()


jinja_env.globals["kind_word"] = kind_name
# ROWS AS PICKER OPTIONS. Jinja has no list comprehensions, so a template
# holding `[{id, label}]`-shaped rows either gets them built in its route or
# does something unreadable with `map` and `zip`. One helper instead, so a
# screen can offer a picker over what it already has.
# THE DIAL DECLARATION, for any screen that wants to show what a run
# resolves to. `dials.grouped()` is the areas in reading order; `dial_source`
# turns a matrix layer name into the one word the settings page shows, so the
# two cannot say different things about the same value.
def dial_source(won: str) -> str:
    won = str(won or "default")
    if won in ("profile", "world", "run"):
        return "You"
    if won == "profile_file":
        return "Profile"
    if won.startswith("tier"):
        return "Tier"
    if won.startswith("task"):
        return "Task"
    return "Default"


jinja_env.globals["dial_source"] = dial_source
jinja_env.globals["dial_areas"] = lambda: __import__(
    "wikimatica.dials", fromlist=["x"]).grouped()
jinja_env.globals["note_types"] = lambda: [
    {"id": t, "label": t} for t in db.NOTE_TYPES]
jinja_env.globals["as_options"] = lambda rows, id_key="id", label_key="name": [
    {"id": r[id_key], "label": r[label_key]} for r in rows]
# HOW A TIE READS, so a hand-added relationship is offered the same words the
# queue card, the entity page and the article prompt use. `pet` is a name for
# a programmer; "keeps" is what a writer is choosing between.
jinja_env.globals["tie_options"] = lambda: [
    {"id": t.name, "label": t.reads or t.name}
    for t in __import__("wikimatica.ties", fromlist=["x"]).AUTHOR_TABLE]
# ONE SPELLING, and it is a filter. It was a global called from three
# templates out of twenty, which is how lower-case titles kept reaching the
# wiki - and a global is easy to forget precisely because it reads like the
# raw value beside it. `{{ e.name | named }}` is short enough to use on all
# fifty sites, and `test_display_parity` fails on a name rendered without it.
jinja_env.filters["named"] = display_name
# THE SECOND-LOOK PRESETS, so a button's name, its modal and the settings it
# applies all come from one table (his ask, 2026-09-04). A template that
# hard-codes any of them is how one pass came to have two names.
jinja_env.globals["preset"] = lambda job: __import__(
    "wikimatica.secondlook", fromlist=["x"]).preset(job)
jinja_env.globals["sev"] = notify.SEVERITIES
# Sample copy for the Appearance specimen, so every severity is on
# screen while a theme is being edited.
jinja_env.globals["SPEC_NOTICE"] = notify.SPECIMEN

# THE OLD PIPELINE'S WRITE DOOR IS SHUT (2026-08-30).
#
# Refine is extraction with a focus list: every Refine route reaches
# `extraction.extract_chapter`, which writes facts straight into the record
# with no citation, no confidence and no review - the three things the rebuilt
# record exists to provide. While both pipelines write the same tables that is
# not a stale feature, it is contamination: a fact with no citation cannot be
# judged, promoted, explained or undone, and nothing downstream can tell it
# apart from one that can.
#
# The routes stay and answer honestly rather than vanishing, and every button
# that reaches one says so before it is pressed. Flip the flag when refinement
# is rebuilt on the new call system.
REFINE_OFFLINE = True
REFINE_OFFLINE_WHY = (
    "Refine is offline during the cutover. It writes facts with no citation, "
    "which the rebuilt record cannot review, score or explain. Scan does the "
    "same reading and files every fact against the sentence it came from.")
jinja_env.globals["refine_offline"] = REFINE_OFFLINE_WHY if REFINE_OFFLINE else ""


# --- Nav registry -------------------------------------------------------
# One source of truth: the sidebar, the mobile menu, the Ctrl+K
# quick-switcher page list, and the Help page all render from this. tier
# 'primary' is always visible; 'more' sits behind the group's expander. qs:
# richer name for the quick-switcher. help: one-line description for the Help
# page. (There was a `reader` flag for the pages reader view kept. Reader
# view is the built website from 1.0.0 and has no sidebar of this app's.)
NAV_GROUPS = [
    # THE WORKBENCH (2026-12-19): six destinations and the build, then
    # everything else under Tools. Plot threads, scans and the other
    # specialist screens are tools, not the standard path.
    {"label": "Workspace", "world": True, "items": [
        {"path": "", "label": "Overview", "tier": "primary", "exact": True,
         "help": "Where authoring starts: find or make an entity, and see what needs work right now."},
        {"path": "/manuscripts", "label": "Manuscripts", "tier": "primary",
         "help": "The files this world is built from: their order, what each is for, and how they stand to one another."},
        {"path": "/wiki", "label": "Wiki", "tier": "primary", "qs": "Browse the wiki",
         "help": "The wiki itself: every entity grouped by category, with filtering, batch article generation, and the featured article."},
        {"path": "/queue", "label": "Queue", "tier": "primary",
         "help": "Everything waiting on your ruling. Switch between the list and one card at a time on the page."},
        {"path": "/website", "label": "Website", "tier": "primary",
         "help": "Publish the wiki as a website: what is in it, how it looks, and the build itself."},
        {"path": "/build", "label": "Build wiki", "tier": "primary",
         "help": "Read, organise, write and publish in one run."},
    ]},
    {"label": "Tools", "world": True, "items": [
        {"path": "/search", "label": "Search", "tier": "primary",
         "help": "Full-text search across articles, facts, chapters, and notes."},
        {"path": "/timeline", "label": "Timeline", "tier": "primary",
         "help": "Story events in reading order, placed on the in-world clock where it is known — with thread arcs, pacing, cast lifelines, and a story-time editor."},
        {"path": "/chapters", "label": "Chapters", "tier": "primary",
         "help": "The shelf: every book in the world, opening to its chapters and then to the writing itself, marked and annotated."},
        {"path": "/notes", "label": "Notes", "tier": "primary",
         "help": "Authorial notes that steer the LLM, plus worldbuilding note capture that scans like any other source."},
        {"path": "/health", "label": "Health", "tier": "primary", "qs": "World health",
         "help": "What needs attention: staleness, open plot threads, and continuity flags."},
        {"path": "/threads", "label": "Threads", "tier": "more",
         "help": "Open plot threads and where they pay off."},
        {"path": "/duplicates", "label": "Duplicates", "tier": "more", "qs": "Find duplicates",
         "help": "Entities that may be one thing, to merge or keep separate, and recent merges to undo."},
        {"path": "/graph", "label": "Graph", "tier": "more", "qs": "Relationship graph",
         "help": "The relationship graph over the whole cast."},
        {"path": "/groups", "label": "Groups", "tier": "more",
         "help": "Families, factions, and other member lists — detected and manual."},
        {"path": "/reader", "label": "Audience", "tier": "more", "qs": "Audience knowledge",
         "help": "Spoiler-safe audience view: what a reader knows as of a chapter."},
        {"path": "/stats", "label": "Stats", "tier": "more", "qs": "Writing stats",
         "help": "Words per chapter, cast growth, and screen-time share."},
        {"path": "/random", "label": "🎲 Random", "tier": "more", "qs": "Random article",
         "help": "Jump to a random article."},
        {"path": "/scan", "label": "Scan", "tier": "more",
         "help": "Preview exactly what would be sent to the LLM and what it costs; nothing is sent until you confirm."},
        {"path": "/cast", "label": "Cast list", "tier": "more", "qs": "Cast list (the census)",
         "help": "Every name the manuscript uses, counted before any LLM runs: how often, how often capitalised, where it first appears, and what each was ruled to be. Overrule any of them, and see which names no scan has made an entity of."},
        {"path": "/secondlook", "label": "Second look", "tier": "more",
         "help": "Judge what a scan produced rather than add to it: retype, close, cut and reconsider. It reads the record, not the manuscript, so it costs a fraction of a scan."},
        {"path": "/changes", "label": "Changes", "tier": "more",
         "help": "What changed on disk since the last scan, chapter by chapter."},
        {"path": "/todo", "label": "To run", "tier": "more", "qs": "To run (outstanding work)",
         "help": "Everything the LLM can do right now — chapters to scan, stubs with no article, and articles their facts outgrew — each selectable and launchable from one page."},
        {"path": "/refine/next", "label": "Refine", "tier": "more",
         "help": "Go back over what the record holds — re-read the source for chosen characters, judge what is already there, or check for contradictions. Skips chapters that have not changed."},
        {"path": "/runs", "label": "Runs", "tier": "more",
         "help": "Every scan and generation run, with live progress."},
        {"path": "/lab", "label": "Model Lab", "tier": "more",
         "help": "Each model's work on this world, side by side: speed, re-asks, and what became of what it made."},
    ]},
    {"label": "System", "world": False, "items": [
        {"path": "/", "label": "Library", "tier": "primary", "exact": True,
         "help": "Every world you have, and what each one needs from you. "
                 "A world's own manuscripts live under its World settings."},
        {"path": "/appearance", "label": "Appearance", "tier": "primary",
         "help": "Themes — pick, edit, import, export — and light/dark mode."},

        {"path": "/runs", "label": "Runs", "tier": "more", "exact": True,
         "qs": "Runs across every world",
         "help": "Every scan, refine and generate this install has ever done, "
                 "newest first, with what each cost and what failed."},
        {"path": "/logs", "label": "Call logs", "tier": "more",
         "help": "Every LLM call verbatim: the exact prompt, response, and tokens."},
    ]},
]


@contextmanager
def db_conn():
    """A connection whose close survives every early return and exception."""
    con = db.connect()
    try:
        yield con
    finally:
        con.close()


def entity_groups(con, world_id: int, statuses=("active",),
                  hints: dict | None = None,
                  lifecycle: tuple | None = None) -> list[dict]:
    """Entities grouped by category for the shared picker (base.html's
    entity_picker macro): custom types included, alphabetical within each
    group. hints: optional {entity_id: text} shown dim beside the name.

    `statuses` is the STAGE axis (onstage/offstage). `lifecycle` is the
    separate question of whether the row has been ruled on, and most pickers
    do not care - a provisional entity is a perfectly good thing to file a
    fact against. The Queue's merge dialog is the exception: merging one
    unruled entity into another unruled one is not a decision, so it passes
    ('canon',) and offers the settled cast only.
    """
    labels = type_labels(world_id)
    q = ",".join("?" * len(statuses))
    where, args = "", [world_id, *statuses]
    if lifecycle:
        where = f" AND status IN ({','.join('?' * len(lifecycle))})"
        args += list(lifecycle)
    by_type: dict[str, list] = {}
    for e in con.execute(
        f"SELECT id, name, type FROM entities WHERE world_id=? "
        f"AND entity_state IN ({q}){where} ORDER BY name COLLATE NOCASE",
            args).fetchall():
        by_type.setdefault(e["type"], []).append(
            {"id": e["id"], "name": e["name"],
             "hint": (hints or {}).get(e["id"], "")})
    order = type_order(world_id)
    ordered = [t for t in order if t in by_type] + \
        sorted(t for t in by_type if t not in order)
    return [{"key": t, "label": labels.get(t, t), "entities": by_type[t]}
            for t in ordered]


def scan_badge(con, world_id: int) -> int:
    """Sources touched on disk since the world's last completed scan — a
    cheap mtime hint for the sidebar badge (a stat per work, no parsing);
    the Scan page computes the real hash diff when opened."""
    import os
    row = con.execute(
        "SELECT MAX(created_at) t FROM runs WHERE world_id=? "
        "AND kind='scan' AND status='done'", (world_id,)).fetchone()
    last = row["t"] if row else None
    n = 0
    for r in con.execute(
        "SELECT w.source_path FROM works w JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=? AND w.source_path IS NOT NULL",
            (world_id,)).fetchall():
        try:
            mtime = os.path.getmtime(r["source_path"])
        except OSError:
            continue
        if last is None or mtime > last:
            n += 1
    return n


def type_order(world_id: int | None = None) -> list[str]:
    """Built-in entity types plus this world's custom ones, in display order."""
    out = list(TYPE_ORDER)
    if world_id is not None:
        with db_conn() as con:
            off = db.kinds_off(con, world_id)
            out = [t for t in out if t not in off]
            out += [r["key"] for r in con.execute(
                "SELECT key FROM entity_types WHERE world_id=? ORDER BY key",
                (world_id,)).fetchall()]
    return out


def type_labels(world_id: int | None = None) -> dict[str, str]:
    """Display labels for every type key this world knows."""
    labels = {"character": "Characters", "species": "Species",
              "location": "Locations", "faction": "Organisations",
              "concept": "Concepts & Lore", "item": "Objects"}
    if world_id is not None:
        with db_conn() as con:
            for r in con.execute(
                    "SELECT key, label FROM entity_types WHERE world_id=?",
                    (world_id,)).fetchall():
                labels[r["key"]] = r["label"]
    return labels


def get_or_404(row, what: str = "record"):
    """fetchone() result or a 404 — a stale bookmark must not 500."""
    if row is None:
        raise HTTPException(status_code=404, detail=f"No such {what}.")
    return row


RECENT_KEEP = 5


def recent_ids(cookie: str, entity_id: int | None = None) -> list[int]:
    """The recent-articles cookie as ids, newest first, with `entity_id`
    moved to the front. Anything that is not a number is dropped."""
    ids = [int(x) for x in (cookie or "").split(".") if x.isdigit()]
    if entity_id is not None:
        ids = [entity_id] + [i for i in ids if i != entity_id]
    return ids[:RECENT_KEEP]


def recent_articles(con, world_id: int, cookie: str) -> list[dict]:
    """The articles last opened in this world, for the sidebar. The cookie
    holds ids only; a deleted or merged entity simply drops out."""
    ids = recent_ids(cookie)
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = {r["id"]: dict(r) for r in con.execute(
        f"SELECT id, name, type FROM entities WHERE world_id=? "
        f"AND id IN ({marks})", (world_id, *ids))}
    return [rows[i] for i in ids if i in rows]


def world_identity(con, world) -> dict:
    """Use the site's chosen accent and symbol throughout the workbench."""
    from . import publish, symbols, themes
    site = publish.settings(con, world["id"])
    theme = themes.get_theme(site["theme"]) if site["theme"] else None
    palette = ("#14756e", "#99552b", "#805288", "#405fa1", "#50743d", "#9f4467")
    colour = palette[(world["id"] - 1) % len(palette)]
    if theme:
        colour = theme.get("vars", {}).get("accent", colour)
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
        colour = palette[0]
    return {"accent": colour, "symbol": symbols.type_svg(
        world["name"], site["symbol"], size=23)}


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    from . import themes
    with db_conn() as con:
        ctx.setdefault("budget", budget.window_state(con))
        ctx.setdefault("model_options", ai.model_options(con))
        _nicks = ai.nickname_map(con)
        try:
            _speeds = _json.loads(db.get_setting(con, "model_speeds") or "{}")
        except ValueError:
            _speeds = {}
        ctx.setdefault("model_speeds", _speeds)
        theme_css, theme = themes.active_css(con)
        ctx.setdefault("theme_css", theme_css)
        # What the theme DECLARES, not what its file happens to hold.
        ctx.setdefault("theme_mode_decl",
                       themes.clean_mode(theme.get("mode"), theme))
        ctx.setdefault("theme_has_dark", ctx["theme_mode_decl"] == "both")
        # Whatever families this theme actually names, so a font the
        # author chose is a font the browser is given.
        ctx.setdefault("google_fonts", themes.google_families(theme))
        # Browser chrome (mobile address bar, PWA titlebar) matches the page:
        # the ACTIVE theme's paper, per mode, not one fixed brand color.
        _light = (theme.get("vars") or {}).get("paper") or "#ffffff"
        ctx.setdefault("theme_paper", {
            "light": _light,
            "dark": (theme.get("dark") or {}).get("paper") or _light})
        ctx.setdefault("worlds", [dict(r) for r in con.execute(
            "SELECT * FROM worlds ORDER BY name").fetchall()])
    # Routes can pass either the original database row or a dictionary.
    if isinstance(ctx.get("world"), sqlite3.Row):
        ctx["world"] = dict(ctx["world"])
    if isinstance(ctx.get("world"), dict) and ctx["world"].get("id"):
        wid = ctx["world"]["id"]
        ctx.setdefault("type_labels_srv", type_labels(wid))
        with db_conn() as con:
            ctx.setdefault("identity", world_identity(con, ctx["world"]))
            if name == "entity.html":
                from . import publish, symbols
                site = publish.settings(con, wid)
                category = ctx["v"]["entity"]["type"]
                ctx["category_mark"] = symbols.type_svg(
                    category, site["category_symbols"].get(category), size=56)
                article_theme = (themes.get_theme(site["theme"]) if site["theme"] else None) or theme
                ctx["article_fonts"] = {**themes.DEFAULT_FONTS, **article_theme.get("fonts", {})}
                ctx["google_fonts"] = list(dict.fromkeys(
                    ctx["google_fonts"] + themes.google_families(article_theme)))
            ctx.setdefault("recent_articles", recent_articles(
                con, wid, request.cookies.get(f"recent_{wid}", "")))
            ctx.setdefault("custom_types", [dict(r) for r in con.execute(
                "SELECT * FROM entity_types WHERE world_id=? ORDER BY key",
                (wid,)).fetchall()])
            _used = {(t["color"] or "").lower() for t in ctx["custom_types"]}
            _free = [c for c in TYPE_PALETTE if c not in _used]
            ctx.setdefault("next_type_color", _free[0] if _free else
                           TYPE_PALETTE[len(ctx["custom_types"]) % len(TYPE_PALETTE)])
            changed = scan_badge(con, wid)
            if changed:
                ctx.setdefault("nav_badges", {"/scan": changed})
    ctx["fmt_time"] = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""
    # Model display names: author nickname, else shortened path id, else as-is.
    # The shortener also covers models that have LEFT the configured list
    # (old runs, regenerated-with-something-else pages) — raw
    # 'pid:hf.co/…/Huge-Model:Q4' strings never reach the page.
    ctx["nick"] = (lambda m:
                   _nicks.get(m) or (ai._short(ai.parse_selector(m)[1]) if m else m))
    ctx.setdefault("nav_groups", NAV_GROUPS)
    # Routes flash outcomes by redirecting with ?msg=; base.html shows it
    # through the shared notice component. `sev` rides alongside so a refusal
    # stops rendering with a success tick, which is what it did for 25 routes.
    ctx.setdefault("flash", request.query_params.get("msg", ""))
    ctx.setdefault("flash_sev",
                   notify.clean(request.query_params.get("sev")))
    # FOLLOWING THE SYSTEM IS OPT-IN (his call, 2026-08-29). It used to be
    # the default, which meant a theme the author had chosen and looked at
    # could turn into its dark variant on its own, at dusk, without anyone
    # asking for that. A theme is a choice; changing it should be one too.
    mode = request.cookies.get("theme_mode", "light")
    mode = mode if mode in ("light", "dark", "auto") else "light"
    # A theme with ONE look overrides the viewer's preference, because there
    # is nothing to switch to: asking a dark-only theme to be light produced
    # a light attribute over a dark palette, which changed nothing and made
    # the control look broken. The theme's own declaration wins.
    decl = ctx.get("theme_mode_decl", "light")
    # TWO DIFFERENT THINGS, and conflating them made the picker look broken.
    #
    #   theme_pref  what the AUTHOR chose. An app-wide preference for how
    #               Wikimatica handles light and dark, kept whatever theme
    #               happens to be on. Picking "light" while a dark-only theme
    #               is active must still record "light" — it is a standing
    #               instruction, not a request about this one theme.
    #   theme_mode  what actually RENDERS. A single-look theme has nothing to
    #               switch to, so it wins here and only here.
    #
    # Showing the resolved value in the picker made his choice look rejected:
    # he clicked light on a dark-only theme and the dark button stayed lit.
    ctx["theme_pref"] = mode
    ctx["theme_mode"] = mode if decl == "both" else decl
    ctx["current_path"] = request.url.path
    # THE SWITCHER IS IN THE SHELL, so it needs the profile on every page.
    # Cheap: the definitions are cached in `profiles`, and this is one settings
    # read. Guarded because the shell must render even when the rebuilt
    # database is not there yet - a missing profile is a missing control, not
    # a broken page.
    try:
        from . import db_next as _dn, profiles as _profiles
        _ncon = _dn.connect()
        try:
            _wid = ctx["world"]["id"] if isinstance(ctx.get("world"), dict) \
                and ctx["world"].get("id") else None
            ctx.setdefault("profile_now",
                           _profiles.get(_profiles.active(_ncon, _wid)))
            ctx.setdefault("profile_all", _profiles.all_profiles())
        finally:
            _ncon.close()
    except Exception:                                         # noqa: BLE001
        ctx.setdefault("profile_now", None)
        ctx.setdefault("profile_all", [])
    return HTMLResponse(jinja_env.get_template(name).render(**ctx))


# --- how the app talks back (item 4a) -----------------------------------
# Two entry points, one vocabulary. Routes stop hand-building `?msg=` URLs and
# stop returning bare HTML, so severity, placement and dismissal are decided in
# one place instead of at 60-odd call sites.

def flash(path: str, msg: str, severity: str = notify.DEFAULT_SEVERITY):
    """Redirect somewhere, saying what just happened. The 303 matters: it turns
    a POST into a GET so a refresh cannot resubmit the action."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(notify.flash_url(path, msg, severity),
                            status_code=303)


def notice(request: Request, severity: str, text: str, remedy: str = "",
           actions: list[dict] | None = None, status_code: int = 200,
           title: str = "", **ctx) -> HTMLResponse:
    """A whole page that says why something did not happen, inside the app's
    own chrome rather than as a bare `<p>` on a white background.

    ALWAYS give it a way out. Twenty-seven dead ends replaced by this; a good
    third of them offered no link at all, so the only exit was the back button
    — and after a POST that re-posts. `actions` defaults to the referring page
    for exactly that reason. A 'blocked' notice should also carry a `remedy`
    naming what to change, because a refusal the author cannot act on is only
    marginally better than a silent one."""
    if actions is None:
        back = request.headers.get("referer")
        actions = [{"href": back, "label": "Go back"}] if back else []
    severity = notify.clean(severity)
    # Through render(), not a bare template call: a dead end that loses the
    # sidebar, the theme and the world is still a dead end. It only stops
    # looking like the app at the moment the author most needs orientation.
    page = render(request, "notice.html", severity=severity, text=text,
                  remedy=remedy, actions=actions,
                  page_title=title or notify.SEVERITIES[severity]["word"],
                  **ctx)
    return HTMLResponse(page.body, status_code=status_code,
                        media_type="text/html")


def reveal(path) -> bool:
    """Open a folder in the desktop's own file manager. True if it opened.

    Wikimatica serves only on localhost, so "the server" and "the author's
    machine" are the same computer and this is the one place where opening a
    window is the right answer rather than a security problem. It is always
    user-initiated, and the path is always one the app itself just wrote —
    never anything that came in on a request.

    Failure is fine and expected: a headless machine, a locked-down desktop,
    or a platform nobody thought of. The caller falls back to telling the
    author the path instead."""
    import subprocess
    import sys as _sys
    from pathlib import Path

    folder = Path(path)
    folder = folder if folder.is_dir() else folder.parent
    try:
        if _sys.platform == "win32":
            import os
            os.startfile(str(folder))                     # noqa: S606
        elif _sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
        return True
    except Exception:
        return False


def over_cap(request: Request, reason: str, back: str = "",
             label: str = "Back", scope: str = "") -> HTMLResponse:
    """The token cap refused a run. Thirteen routes said this in their own
    words, five of them with no link out at all, and none of them mentioned
    the checkbox that would have let the run proceed.

    This is the whole point of a 'blocked' severity as distinct from 'error':
    nothing is broken, the app is doing exactly what it was told to, and there
    are two things the author can do about it. Say both."""
    return notice(
        request, "blocked",
        f"{scope}{reason}" if scope else reason,
        remedy='Tick "override cap" on the form you just left to run it '
               "anyway, or raise the cap in Settings.",
        actions=([{"href": back, "label": label}] if back else [])
                + [{"href": "/settings", "label": "Settings"}],
        status_code=409, title="Over the token cap")
