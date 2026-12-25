"""Infobox views: one entity, several ways of looking at it.

His words for it were a "gear" system: the infobox shifts depending on what
you are looking for, almost entirely author controlled. Eleanor as Duchess,
as an officer, as the Rook. A view is a name, which properties it shows and
with what values, which portraits belong to it, and up to three key
relationships.

EVERY ENTITY HAS ONE VIEW WITHOUT ANYBODY MAKING IT. That first view is the
mechanical infobox (`properties.infobox`) with nothing changed, and it stays
mechanical until he edits it. Further views are his.

NO MODEL IS ASKED ANYTHING HERE. Properties are read by `properties`, key
relationships are ranked by how many passages back them, and a portrait with
no default is picked at random once per page. A portrait the author has
placed in a section is in the article instead (`pictures.py`).

Stored as one JSON document per entity in `infobox_views`, created on first
use, cleared when its entity is deleted. Extra portraits are files named
`<entity id>_<n>.<ext>` beside the original `<entity id>.<ext>`, which is
portrait `0`.
"""
from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

from . import properties, ties, web
from .pictures import look

KEY_RELATIONSHIPS = 3
MAX_VIEWS = 12
MAX_PORTRAITS = 40             # an illustrated character has a lot of them
MAIN = "0"                     # the original single portrait

TABLE = """CREATE TABLE IF NOT EXISTS infobox_views (
    entity_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL
)"""
GONE = """CREATE TRIGGER IF NOT EXISTS infobox_views_gone
AFTER DELETE ON entities BEGIN
    DELETE FROM infobox_views WHERE entity_id = OLD.id;
END"""

GROUPS = {k: group for k, _, group in properties.VOCABULARY}


def _ready(con: sqlite3.Connection) -> None:
    con.execute(TABLE)
    con.execute(GONE)


def _blank_view(vid: str = "v1", name: str = "") -> dict:
    return {"id": vid, "name": name, "first": False, "fields": {},
            "custom": [], "portraits": [], "default_portrait": "",
            "relationships": []}


def _text(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean(data) -> dict:
    """Whatever was stored or posted, as a document this module can trust.
    Never raises: a damaged document degrades to one blank view."""
    data = data if isinstance(data, dict) else {}
    views = []
    seen = set()
    for v in (data.get("views") or [])[:MAX_VIEWS]:
        if not isinstance(v, dict):
            continue
        vid = _text(v.get("id"), 20) or f"v{len(views) + 1}"
        if vid in seen:
            continue
        seen.add(vid)
        fields = {}
        for key, f in (v.get("fields") or {}).items():
            if not isinstance(f, dict):
                continue
            entry = {"hide": bool(f.get("hide")), "value": _text(f.get("value")),
                     "label": _text(f.get("label"), 40)}
            if entry["hide"] or entry["value"] or entry["label"]:
                fields[_text(key, 60)] = entry
        custom = [{"label": _text(c.get("label"), 40),
                   "value": _text(c.get("value"))}
                  for c in (v.get("custom") or []) if isinstance(c, dict)]
        rels = []
        for r in v.get("relationships") or []:
            if str(r).isdigit() and int(r) not in rels:
                rels.append(int(r))
        views.append({
            "id": vid, "name": _text(v.get("name"), 40),
            "first": bool(v.get("first")), "fields": fields,
            "custom": [c for c in custom if c["label"] and c["value"]][:20],
            "portraits": [_text(p, 8) for p in (v.get("portraits") or [])
                          if _text(p, 8)][:MAX_PORTRAITS],
            "default_portrait": _text(v.get("default_portrait"), 8),
            "relationships": rels[:KEY_RELATIONSHIPS]})
    if not views:
        views = [_blank_view()]
    # Exactly one view is shown first.
    firsts = [v for v in views if v["first"]]
    for v in views:
        v["first"] = False
    (firsts[0] if firsts else views[0])["first"] = True
    captions = {}
    for pid, cap in (data.get("captions") or {}).items():
        if _text(cap, 80):
            captions[_text(pid, 8)] = _text(cap, 160)
    # {portrait: where in the article it stands}. Anything else is a portrait
    # for the box.
    placed = {}
    stored = data.get("placed")
    for pid, at in (stored.items() if isinstance(stored, dict) else ()):
        if isinstance(at, dict) and _text(at.get("section"), 160):
            n = str(at.get("paragraph") or 1)
            placed[_text(pid, 8)] = {
                "section": _text(at["section"], 160),
                "paragraph": min(max(int(n), 1), 99) if n.isdigit() else 1}
    return {"views": views, "captions": captions, "placed": placed}


def load(con: sqlite3.Connection, entity_id: int) -> dict:
    _ready(con)
    row = con.execute("SELECT data FROM infobox_views WHERE entity_id=?",
                      (entity_id,)).fetchone()
    try:
        return clean(json.loads(row["data"]) if row else {})
    except ValueError:
        return clean({})


def save(con: sqlite3.Connection, entity_id: int, data: dict) -> dict:
    _ready(con)
    data = clean(data)
    con.execute("INSERT OR REPLACE INTO infobox_views VALUES (?, ?)",
                (entity_id, json.dumps(data)))
    con.commit()
    return data


def customised(con: sqlite3.Connection, entity_id: int) -> bool:
    """Has he changed anything from the one mechanical view?"""
    data = load(con, entity_id)
    v = data["views"][0]
    return bool(len(data["views"]) > 1 or v["name"] or v["fields"]
                or v["custom"] or v["portraits"] or v["default_portrait"]
                or v["relationships"] or data["captions"] or data["placed"])


# --- portraits ---------------------------------------------------------

def portrait_path(entity_id: int, pid: str) -> Path | None:
    """The file behind one portrait, or None. `pid` is digits only, so it
    can never name a path."""
    pid = str(pid)
    if not pid.isdigit():
        return None
    if pid == MAIN:
        return web.portrait_file(entity_id)
    for ext in web.PORTRAIT_EXTS:
        p = web.PORTRAITS_DIR / f"{entity_id}_{pid}{ext}"
        if p.is_file():
            return p
    return None


def portrait_ids(entity_id: int) -> list[str]:
    """Every portrait this entity has on disk, the original first."""
    out = [MAIN] if web.portrait_file(entity_id) else []
    if web.PORTRAITS_DIR.is_dir():
        extra = set()
        for p in web.PORTRAITS_DIR.glob(f"{entity_id}_*"):
            pid = p.stem.split("_", 1)[1]
            if pid.isdigit() and p.suffix.lower() in web.PORTRAIT_EXTS:
                extra.add(int(pid))
        out += [str(n) for n in sorted(extra)]
    return out


def add_portrait(entity_id: int, ext: str, data: bytes) -> str | None:
    """Store one more portrait; returns its id, or None when the entity has
    as many as it may. The first one an entity gets is the original."""
    have = portrait_ids(entity_id)
    if len(have) >= MAX_PORTRAITS:
        return None
    web.PORTRAITS_DIR.mkdir(exist_ok=True)
    if MAIN not in have:
        (web.PORTRAITS_DIR / f"{entity_id}{ext}").write_bytes(data)
        return MAIN
    pid = str(max(int(p) for p in have) + 1)
    (web.PORTRAITS_DIR / f"{entity_id}_{pid}{ext}").write_bytes(data)
    return pid


def remove_portraits(entity_id: int, only: str | None = None) -> int:
    """Delete one portrait, or all of an entity's. Returns how many went."""
    gone = 0
    for pid in ([only] if only is not None else portrait_ids(entity_id)):
        p = portrait_path(entity_id, pid)
        if p:
            try:
                p.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def pictures(con: sqlite3.Connection, entity_id: int) -> list[dict]:
    """The portraits placed in the article, in the order they were added:
    `[{id, caption, src, section, paragraph, w, h, cut}]`."""
    data = load(con, entity_id)
    return [{"id": p, "caption": data["captions"].get(p, ""),
             "src": f"/portraits/{entity_id}/{p}", **data["placed"][p],
             **look(portrait_path(entity_id, p))}
            for p in portrait_ids(entity_id) if p in data["placed"]]


# --- relationships -----------------------------------------------------

def reads_from(r, entity_id: int) -> str:
    """How a relationship reads from this entity's side: "has member", "is an
    enemy of". A hand-set direction wins over the order the pair happens to be
    stored in."""
    kind = r["type"] if (r["type"] or "") in ties.BY_NAME else ties.clean(r["type"] or "other")
    start = r["directed_from"] if r["directed_from"] is not None else r["entity_a"]
    return ties.reads(kind, start != entity_id)


def relationships(con: sqlite3.Connection, entity_id: int,
                  among: set[int] | None = None, *, allowed=None,
                  statuses=None) -> list[dict]:
    """This entity's relationships, the best supported first:
    `[{id, other_id, other_name, reads, rank}]`. Ranked by how many passages
    back the tie, then by how many chapters the two share. `among` limits
    the other party (the website passes what it publishes)."""
    has_cites = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='citations'").fetchone()
    cols = {c[1] for c in con.execute("PRAGMA table_info(relationships)")}
    live = " AND r.status != 'obsolete'" if "status" in cols else ""
    out = []
    for r in con.execute(
            "SELECT r.*, "
            "ea.name AS a_name, eb.name AS b_name FROM relationships r "
            "JOIN entities ea ON ea.id=r.entity_a "
            "JOIN entities eb ON eb.id=r.entity_b "
            "WHERE (r.entity_a=? OR r.entity_b=?)" + live,
            (entity_id, entity_id)).fetchall():
        if statuses is not None and r["status"] not in statuses:
            continue
        if allowed is not None and r["first_seen_chapter"] not in allowed:
            continue
        mine_a = r["entity_a"] == entity_id
        other = r["entity_b"] if mine_a else r["entity_a"]
        if among is not None and other not in among:
            continue
        cites = con.execute(
            "SELECT COUNT(DISTINCT sentence_id) n FROM citations WHERE "
            "target_kind='relationship' AND target_id=?",
            (r["id"],)).fetchone()["n"] if has_cites else 0
        shared = con.execute(
            "SELECT COUNT(*) n FROM mentions a JOIN mentions b "
            "ON a.chapter_id=b.chapter_id WHERE a.entity_id=? AND b.entity_id=?",
            (entity_id, other)).fetchone()["n"]
        out.append({"id": r["id"], "other_id": other,
                    "other_name": r["b_name"] if mine_a else r["a_name"],
                    "reads": reads_from(r, entity_id),
                    "rank": (cites, shared)})
    out.sort(key=lambda x: (x["rank"], -x["id"]), reverse=True)
    # Two people can be tied twice over. The box has room for three ties, and
    # gave two of them to one person: each person's best comes first.
    seen: set[int] = set()
    first = [x for x in out if not (x["other_id"] in seen or seen.add(x["other_id"]))]
    return first + [x for x in out if x not in first]


# --- the resolved infobox ---------------------------------------------

def resolve(con: sqlite3.Connection, entity_id: int,
            allowed: set[int] | None = None,
            statuses: tuple[str, ...] = ("canon", "provisional"),
            among: set[int] | None = None, pick=random.choice) -> dict:
    """What a page shows: `{views: [{id, name, rows, portraits, portrait,
    rels}], multi}`, the view shown first at the head.

    `rows` are `{key, label, value, group, by}` with `by` one of `facts`
    (read or typed on a fact), `view` (he overrode it here) or `custom`.
    `portrait` is the one to open on: the view's default, else one of its
    portraits chosen by `pick`, else None (the page falls back to the
    category symbol)."""
    data = load(con, entity_id)
    base = properties.infobox(con, entity_id, allowed=allowed,
                              statuses=statuses)
    have = portrait_ids(entity_id)
    rels = relationships(con, entity_id, among, allowed=allowed, statuses=statuses)
    by_rel = {r["id"]: r for r in rels}
    out = []
    for v in data["views"]:
        rows = []
        for p in base:
            f = v["fields"].get(p["key"], {})
            if f.get("hide"):
                continue
            rows.append({"key": p["key"],
                         "label": f.get("label") or p["label"],
                         "value": f.get("value") or p["value"],
                         "group": GROUPS.get(p["key"], "General"),
                         "by": "view" if f.get("value") else "facts"})
        for c in v["custom"]:
            rows.append({"key": "", "label": c["label"], "value": c["value"],
                         "group": "General", "by": "custom"})
        mine = [p for p in (v["portraits"] or have)
                if p in have and p not in data["placed"]]
        portraits = [{"id": p, "caption": data["captions"].get(p, "")}
                     for p in mine]
        opening = (v["default_portrait"] if v["default_portrait"] in mine
                   else (pick(mine) if mine else None))
        chosen = [by_rel[i] for i in v["relationships"] if i in by_rel]
        out.append({"id": v["id"], "name": v["name"], "first": v["first"],
                    "rows": rows, "portraits": portraits, "portrait": opening,
                    # No default was set: a static page picks its own.
                    "random": bool(mine) and v["default_portrait"] not in mine,
                    "rels": (chosen or rels)[:KEY_RELATIONSHIPS],
                    "rels_auto": not chosen})
    # An unnamed view is named by where it was made, before the one shown
    # first is moved to the head.
    for i, v in enumerate(out):
        v["name"] = v["name"] or ("Default" if i == 0 else f"View {i + 1}")
    out.sort(key=lambda v: not v["first"])
    return {"views": out, "multi": len(out) > 1}


# --- editing -----------------------------------------------------------

def add_view(con: sqlite3.Connection, entity_id: int, name: str,
             copy_of: str = "") -> str | None:
    """A new view, optionally a copy of another. Returns its id."""
    data = load(con, entity_id)
    if len(data["views"]) >= MAX_VIEWS:
        return None
    n = 1
    ids = {v["id"] for v in data["views"]}
    while f"v{n}" in ids:
        n += 1
    src = next((v for v in data["views"] if v["id"] == copy_of), None)
    view = json.loads(json.dumps(src)) if src else _blank_view()
    view.update(id=f"v{n}", name=_text(name, 40) or f"View {len(ids) + 1}",
                first=False)
    data["views"].append(view)
    save(con, entity_id, data)
    return view["id"]


def remove_view(con: sqlite3.Connection, entity_id: int, vid: str) -> bool:
    """Remove one view. The last one cannot go: an entity always has one."""
    data = load(con, entity_id)
    if len(data["views"]) < 2:
        return False
    keep = [v for v in data["views"] if v["id"] != vid]
    if len(keep) == len(data["views"]):
        return False
    data["views"] = keep
    save(con, entity_id, data)
    return True


def forget_portrait(con: sqlite3.Connection, entity_id: int, pid: str) -> None:
    """Take a deleted portrait out of every view and out of the article, and
    drop its caption."""
    data = load(con, entity_id)
    for v in data["views"]:
        v["portraits"] = [p for p in v["portraits"] if p != pid]
        if v["default_portrait"] == pid:
            v["default_portrait"] = ""
    data["captions"].pop(pid, None)
    data["placed"].pop(pid, None)
    save(con, entity_id, data)
