"""Shared payload builder for the relationship graphs.

The world graph, group graphs, and entity ego graphs all speak the same
dialect: nodes carry id/label/etype/mentions/first_pos/url (plus center on ego
graphs), edges carry reltype/directed/label/overview/as_of/first_pos, and the
payload includes reading-order marks so every graph can time-scrub.
"""
from . import mentions


def build(con, world_id: int, *, ids=None, center: int | None = None,
          allowed=None, statuses=("active",)):
    """Graph payload for cytoscape.

    ids: restrict to these entity ids (group graphs). None = world-wide, with
         isolated entities omitted.
    center: one-hop ego graph around this entity (overrides ids).
    allowed: as-of chapter-id set; edges first seen outside it are dropped.
    statuses: entity statuses to admit as nodes (None = any).
    """
    mentions.backfill_rel_first_seen(con, world_id)
    order = mentions.reading_order(con, world_id)
    pos = {cid: i for i, cid in enumerate(order)}

    if center is not None:
        ids = {center}
        for r in con.execute(
            "SELECT entity_a, entity_b, first_seen_chapter FROM relationships "
            "WHERE entity_a=? OR entity_b=?", (center, center)).fetchall():
            if allowed is not None and r["first_seen_chapter"] not in allowed:
                continue
            ids.add(r["entity_a"])
            ids.add(r["entity_b"])

    if ids is not None:
        ids = set(ids)
        q = ",".join("?" * len(ids)) or "0"
        rels = con.execute(
            f"SELECT entity_a, entity_b, type, note, overview, as_of_chapter, "
            f"directed_from, first_seen_chapter FROM relationships "
            f"WHERE entity_a IN ({q}) AND entity_b IN ({q})",
            (*ids, *ids)).fetchall()
    else:
        rels = con.execute(
            "SELECT r.entity_a, r.entity_b, r.type, r.note, r.overview, "
            "r.as_of_chapter, r.directed_from, r.first_seen_chapter "
            "FROM relationships r "
            "JOIN entities ea ON r.entity_a=ea.id "
            "JOIN entities eb ON r.entity_b=eb.id "
            "WHERE ea.world_id=? AND ea.entity_state='active' AND eb.entity_state='active'",
            (world_id,)).fetchall()
    if allowed is not None:
        rels = [r for r in rels if r["first_seen_chapter"] in allowed]

    node_ids = set(ids) if ids is not None else (
        {r["entity_a"] for r in rels} | {r["entity_b"] for r in rels})

    nodes = []
    kept = set()
    ch_sets: dict[str, set] = {}
    for eid in node_ids:
        e = con.execute(
            "SELECT id, name, type, entity_state FROM entities WHERE id=?",
            (eid,)).fetchone()
        if e is None or (statuses is not None
                         and e["entity_state"] not in statuses):
            continue
        mrows = con.execute(
            "SELECT chapter_id, count FROM mentions WHERE entity_id=?",
            (eid,)).fetchall()
        ch_sets[str(eid)] = {r["chapter_id"] for r in mrows}
        first = min((pos[r["chapter_id"]] for r in mrows if r["chapter_id"] in pos),
                    default=None)
        data = {"id": str(eid), "label": e["name"], "etype": e["type"],
                "mentions": sum(r["count"] for r in mrows), "first_pos": first,
                "url": f"/world/{world_id}/entity/{eid}"}
        if center is not None:
            data["center"] = eid == center
        nodes.append({"data": data})
        kept.add(str(eid))

    edges = []
    for r in rels:
        if str(r["entity_a"]) not in kept or str(r["entity_b"]) not in kept:
            continue
        if r["directed_from"] in (r["entity_a"], r["entity_b"]):
            src = r["directed_from"]
            tgt = r["entity_b"] if src == r["entity_a"] else r["entity_a"]
            directed = True
        else:
            src, tgt, directed = r["entity_a"], r["entity_b"], False
        edges.append({"data": {
            "source": str(src), "target": str(tgt),
            "reltype": (r["type"] or "other"), "directed": directed,
            "label": (r["type"] or "") + (f" · {r['note']}" if r["note"] else ""),
            "overview": r["overview"] or "",
            "as_of": r["as_of_chapter"],
            "first_pos": pos.get(r["first_seen_chapter"]),
            # Co-occurrence ("comorbidity"): chapters both entities appear
            # in — the layout pulls frequent co-stars close together.
            "weight": len(ch_sets.get(str(src), set())
                          & ch_sets.get(str(tgt), set())),
        }})

    marks = []
    for i, cid in enumerate(order):
        ch = con.execute("SELECT ordinal FROM chapters WHERE id=?", (cid,)).fetchone()
        marks.append({"pos": i, "ordinal": ch["ordinal"] if ch else i + 1})
    return {"nodes": nodes, "edges": edges,
            "total_chapters": len(order), "marks": marks}
