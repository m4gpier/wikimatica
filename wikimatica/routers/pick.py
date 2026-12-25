"""The picker's data (plan 9.4): what already exists, as options.

One endpoint per world serves every kind the picker can choose from, so the
templates carry no lists of their own and a new chooser is one macro call.
`create.json` is the picker's inline "make a new entity called X": it goes
through the same path a typed-in entity does, and a tombstoned name is
refused here exactly as the scan refuses it.
"""
from fastapi import APIRouter, Form
from fastapi.responses import JSONResponse

from .. import db, extract, mentions, web
from ..web import db_conn

router = APIRouter()

KINDS = ("entity", "chapter", "group", "story")


def _entities(con, world_id: int, q: str, etype: str, limit: int) -> dict:
    labels = web.type_labels(world_id)
    where = ["e.world_id=?", "e.status != 'obsolete'"]
    args: list = [world_id]
    if etype:
        where.append("e.type=?")
        args.append(etype)
    if q:
        # THE NAME OR ANY ALIAS: he types "Rhiney" and finds Rhinoplasty.
        where.append("(e.name LIKE ? COLLATE NOCASE OR EXISTS (SELECT 1 FROM "
                     "aliases a WHERE a.entity_id=e.id AND a.alias LIKE ? "
                     "COLLATE NOCASE))")
        args += [f"%{q}%", f"%{q}%"]
    rows = con.execute(
        "SELECT e.id, e.name, e.type, COALESCE(SUM(m.count), 0) AS mentions "
        "FROM entities e LEFT JOIN mentions m ON m.entity_id=e.id "
        f"WHERE {' AND '.join(where)} GROUP BY e.id "
        "ORDER BY mentions DESC, e.name COLLATE NOCASE LIMIT ?",
        (*args, limit)).fetchall()
    present = [r["type"] for r in con.execute(
        "SELECT DISTINCT type FROM entities WHERE world_id=? AND "
        "status != 'obsolete'", (world_id,))]
    order = {t: i for i, t in enumerate(web.TYPE_ORDER)}
    present.sort(key=lambda t: (order.get(t, 99), t))
    return {
        "options": [{"id": r["id"], "label": r["name"], "type": r["type"],
                     "sub": f"{labels.get(r['type'], r['type'])} · "
                            f"{r['mentions']:,} mentions"} for r in rows],
        "types": [{"key": t, "label": labels.get(t, t)} for t in present],
        "more": len(rows) >= limit,
    }


def _chapters(con, world_id: int, q: str, limit: int) -> dict:
    order = mentions.reading_order(con, world_id)
    if not order:
        return {"options": [], "types": [], "more": False}
    marks = ",".join("?" * len(order))
    rows = {r["id"]: r for r in con.execute(
        f"SELECT c.id, c.ordinal, c.label, c.title, w.title AS work FROM chapters c "
        f"JOIN works w ON c.work_id=w.id WHERE c.id IN ({marks})", order)}
    out = []
    for cid in order:
        r = rows.get(cid)
        if not r:
            continue
        label = (f"Ch {db.chapter_no(r)}"
                 + (f" · {r['title']}" if r["title"] else ""))
        if q and q.lower() not in label.lower():
            continue
        out.append({"id": cid, "label": label, "sub": r["work"] or ""})
    return {"options": out[:limit], "types": [], "more": len(out) > limit}


def _groups(con, world_id: int, q: str, limit: int) -> dict:
    rows = con.execute(
        "SELECT id, name, kind FROM groups WHERE world_id=? AND "
        "status != 'retired' AND name LIKE ? COLLATE NOCASE "
        "ORDER BY name COLLATE NOCASE LIMIT ?",
        (world_id, f"%{q}%", limit)).fetchall()
    return {"options": [{"id": r["id"], "label": r["name"],
                         "sub": r["kind"] or "", "type": r["kind"] or ""}
                        for r in rows],
            "types": [], "more": len(rows) >= limit}


def _stories(con, world_id: int, q: str, limit: int) -> dict:
    rows = con.execute(
        "SELECT id, name FROM stories WHERE world_id=? AND name LIKE ? "
        "COLLATE NOCASE ORDER BY ord, name LIMIT ?",
        (world_id, f"%{q}%", limit)).fetchall()
    return {"options": [{"id": r["id"], "label": r["name"]} for r in rows],
            "types": [], "more": len(rows) >= limit}


@router.get("/world/{world_id}/pick/{kind}.json")
def pick(world_id: int, kind: str, q: str = "", type: str = "",
         limit: int = 400):
    if kind not in KINDS:
        return JSONResponse({"error": f"unknown kind {kind!r}"},
                            status_code=404)
    q = q.strip()
    limit = max(1, min(int(limit or 400), 1000))
    with db_conn() as con:
        if kind == "entity":
            return JSONResponse(_entities(con, world_id, q, type.strip(),
                                          limit))
        if kind == "chapter":
            return JSONResponse(_chapters(con, world_id, q, limit))
        if kind == "group":
            return JSONResponse(_groups(con, world_id, q, limit))
        return JSONResponse(_stories(con, world_id, q, limit))


@router.post("/world/{world_id}/pick/entity/create.json")
def pick_create(world_id: int, name: str = Form(...),
                etype: str = Form("character")):
    """The picker's inline create. THE SAME DOOR AS A TYPED-IN ENTITY: an
    existing name is returned rather than duplicated, and a tombstoned name
    is refused with the reason, so the picker cannot resurrect what he
    deleted with "never recreate" ticked."""
    name = " ".join(name.split()).strip()
    if not name:
        return JSONResponse({"error": "a name is needed"}, status_code=400)
    with db_conn() as con:
        # ONE IMPLEMENTATION of "he made this entity", shared with the cast
        # list's `worth an entry` ruling. It was an INSERT here and would have
        # been a second one there.
        have = con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND name=? "
            "COLLATE NOCASE AND status != 'obsolete'",
            (world_id, name)).fetchone()
        eid, err = extract.author_entity(con, world_id, name, etype)
        if err:
            return JSONResponse({"error": err}, status_code=409)
        if have:
            return JSONResponse({"id": have["id"], "label": have["name"],
                                 "existing": True})
    return JSONResponse({"id": eid, "label": name, "existing": False})
