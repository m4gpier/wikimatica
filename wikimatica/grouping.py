"""Automatic grouping. Pure Python, zero tokens.

Two group kinds, both derived from data the scans already collect:
- Affiliations: characters connected to a faction or location entity by a
  relationship edge become that faction/location's group.
- Cast clusters: connected components over character-character relationship
  edges plus strong co-occurrence (sharing 3+ chapters), labeled by their
  most-mentioned members.
"""
import sqlite3
from collections import defaultdict


class _UnionFind:
    def __init__(self):
        self.parent: dict[int, int] = {}

    def find(self, x: int) -> int:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def compute_groups(con: sqlite3.Connection, world_id: int,
                   min_shared_chapters: int = 3, min_cluster: int = 3) -> dict:
    ents = {e["id"]: dict(e) for e in con.execute(
        "SELECT id, name, type FROM entities WHERE world_id=? AND entity_state='active'",
        (world_id,)).fetchall()}
    chars = {i for i, e in ents.items() if e["type"] == "character"}
    hubs = {i for i, e in ents.items() if e["type"] in ("faction", "location")}

    rels = [(r["entity_a"], r["entity_b"]) for r in con.execute(
        "SELECT entity_a, entity_b FROM relationships").fetchall()
        if r["entity_a"] in ents and r["entity_b"] in ents]

    mention_counts = {i: 0 for i in ents}
    chapters: dict[int, set[int]] = defaultdict(set)
    for m in con.execute(
        "SELECT entity_id, chapter_id, count FROM mentions").fetchall():
        if m["entity_id"] in ents:
            chapters[m["entity_id"]].add(m["chapter_id"])
            mention_counts[m["entity_id"]] += m["count"]

    # Affiliations: characters tied to a faction/location by a relationship.
    affiliations = []
    for hub in sorted(hubs, key=lambda h: ents[h]["name"]):
        members = sorted(
            {a if b == hub else b for a, b in rels if hub in (a, b)} & chars,
            key=lambda i: -mention_counts[i])
        if len(members) >= 2:
            affiliations.append({
                "hub_id": hub, "name": ents[hub]["name"],
                "kind": ents[hub]["type"],
                "members": [{"id": i, "name": ents[i]["name"]} for i in members],
            })

    # Cast clusters: character-character relationship edges + strong co-occurrence.
    uf = _UnionFind()
    for a, b in rels:
        if a in chars and b in chars:
            uf.union(a, b)
    char_list = sorted(chars)
    for i, a in enumerate(char_list):
        for b in char_list[i + 1:]:
            if len(chapters[a] & chapters[b]) >= min_shared_chapters:
                uf.union(a, b)

    comps: dict[int, list[int]] = defaultdict(list)
    for c in chars:
        comps[uf.find(c)].append(c)
    clusters = []
    for members in comps.values():
        if len(members) < min_cluster:
            continue
        members.sort(key=lambda i: -mention_counts[i])
        top = [ents[m]["name"] for m in members[:2]]
        clusters.append({
            "label": f"Cast around {' & '.join(top)}",
            "members": [{"id": i, "name": ents[i]["name"]} for i in members],
        })
    clusters.sort(key=lambda c: -len(c["members"]))

    # Variant groups: a name/alias claimed by 2+ entities marks identity variants
    # (Julia / Pinklia both answering to "Julia").
    name_owners: dict[str, dict] = {}
    alias_rows = con.execute(
        "SELECT a.entity_id, a.alias FROM aliases a JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=? AND e.entity_state='active'", (world_id,)).fetchall()
    entity_aliases: dict[int, set[str]] = defaultdict(set)
    for i, e in ents.items():
        slot = name_owners.setdefault(e["name"].lower(), {"display": e["name"], "ids": set()})
        slot["ids"].add(i)
    for r in alias_rows:
        if r["entity_id"] in ents:
            entity_aliases[r["entity_id"]].add(r["alias"])
            slot = name_owners.setdefault(r["alias"].lower(),
                                          {"display": r["alias"], "ids": set()})
            slot["ids"].add(r["entity_id"])
    # One CLUSTER, one group: entities are unioned across every shared name, so
    # Julia/Pinklia/Bluelia form a single component however many aliases they
    # have in common. Emitting a group per shared name instead produced a pile
    # of overlapping subsets ("Julia variants", "Pinky variants", "Twolia
    # variants"…) that all described the same handful of people.
    var_uf = _UnionFind()
    for slot in name_owners.values():
        ids = sorted(slot["ids"])
        for other in ids[1:]:
            var_uf.union(ids[0], other)
    var_comps: dict[int, set[int]] = defaultdict(set)
    for slot in name_owners.values():
        if len(slot["ids"]) < 2:
            continue
        for i in slot["ids"]:
            var_comps[var_uf.find(i)].add(i)
    variants = []
    for comp in var_comps.values():
        if len(comp) < 2:
            continue
        members = sorted(comp, key=lambda i: -mention_counts[i])
        # Named for its most-present member, which stays put as aliases come
        # and go — the label used to be whichever name won a dict race.
        variants.append({
            "label": f"{ents[members[0]]['name']} variants",
            "members": [{"id": i, "name": ents[i]["name"]} for i in members],
        })
    variants.sort(key=lambda g: -len(g["members"]))

    # Family groups: connected components over family-typed relationship edges,
    # labeled by a shared surname when one is detectable from aliases/facts.
    fam_uf = _UnionFind()
    fam_edges = con.execute(
        "SELECT entity_a, entity_b FROM relationships WHERE type LIKE '%family%'").fetchall()
    fam_members: set[int] = set()
    for r in fam_edges:
        if r["entity_a"] in ents and r["entity_b"] in ents:
            fam_uf.union(r["entity_a"], r["entity_b"])
            fam_members.update((r["entity_a"], r["entity_b"]))
    fam_comps: dict[int, list[int]] = defaultdict(list)
    for m in fam_members:
        fam_comps[fam_uf.find(m)].append(m)
    families = []
    for members in fam_comps.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda i: -mention_counts[i])
        # Surname heuristic: an alias of one member that also shows up in another
        # member's aliases or canon facts ("surname is Porak, shared with...").
        surname = None
        for m in members:
            for a in entity_aliases[m]:
                if " " in a or len(a) < 3:
                    continue
                for other in members:
                    if other == m:
                        continue
                    if a in entity_aliases[other]:
                        surname = a
                        break
                    hit = con.execute(
                        "SELECT 1 FROM facts WHERE entity_id=? AND status='canon' "
                        "AND statement LIKE ? LIMIT 1", (other, f"%{a}%")).fetchone()
                    if hit:
                        surname = a
                        break
                if surname:
                    break
            if surname:
                break
        label = (f"{surname} family" if surname
                 else f"Family of {' & '.join(ents[m]['name'] for m in members[:2])}")
        families.append({
            "label": label,
            "members": [{"id": i, "name": ents[i]["name"]} for i in members],
        })

    return {"affiliations": affiliations, "clusters": clusters,
            "variants": variants, "families": families}


# Two auto groups of the same kind this alike ARE the same group. Identity has
# to come from WHO is in a group, never from its label: a variant group used to
# be keyed by whichever alias surfaced it, so one cluster discovered through
# seven aliases became seven groups, and dismissing one only meant the next
# scan re-created it under the next alias.
SAME_GROUP = 0.5
MIN_AUTO_MEMBERS = 2


def _same_group(a: set, b: set) -> bool:
    """Do these member sets describe the same group? True when one is wholly
    contained in the other — a subset adds nothing, and that is exactly the
    shape the alias-fragmented variant groups took — or when they simply
    overlap heavily. Plain Jaccard alone misses containment: [Bluelia, Julia]
    inside [Bluelia, Greylia, Julia, Pinklia, Slimenoid] scores only 0.4."""
    if not a or not b:
        return False
    if a <= b or b <= a:
        return True
    return len(a & b) / len(a | b) >= SAME_GROUP


def group_members(con: sqlite3.Connection, group_id: int) -> set[int]:
    return {r["entity_id"] for r in con.execute(
        "SELECT entity_id FROM group_members WHERE group_id=?", (group_id,)).fetchall()}


def _auto_rows(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Every auto group of a world with its member set attached."""
    rows = [dict(r) for r in con.execute(
        "SELECT id, name, kind, auto_key, status, manual_members FROM groups "
        "WHERE world_id=? AND auto_key IS NOT NULL", (world_id,)).fetchall()]
    for r in rows:
        r["members"] = group_members(con, r["id"])
    return rows


def sync_groups(con: sqlite3.Connection, world_id: int) -> None:
    """Materialize computed groups into the groups table, respecting the author:
    dismissed groups stay dismissed, manually-edited memberships stay manual,
    manual groups are never touched. New auto groups appear; unedited auto
    memberships track the computation.

    A computed group is matched to an existing one by MEMBERSHIP OVERLAP, not
    by name — so the same cluster keeps its row (and its dismissal) however it
    was surfaced this time, and a re-labelled group never forks into two."""
    computed = compute_groups(con, world_id)
    items = []
    for g in computed["affiliations"]:
        # An affiliation IS its hub, so the hub is its lasting identity.
        items.append(("affiliation", f"affiliation:{g['hub_id']}", g["name"],
                      [m["id"] for m in g["members"]] + [g["hub_id"]]))
    for g in computed["variants"]:
        items.append(("variant", None, g["label"], [m["id"] for m in g["members"]]))
    for g in computed["families"]:
        items.append(("family", None, g["label"], [m["id"] for m in g["members"]]))
    for g in computed["clusters"]:
        items.append(("cluster", None, g["label"], [m["id"] for m in g["members"]]))

    existing = _auto_rows(con, world_id)
    claimed: set[int] = set()
    for kind, key, name, member_ids in items:
        members = set(member_ids)
        if len(members) < MIN_AUTO_MEMBERS:
            continue        # a group of one says nothing
        # Membership-derived key for the kinds with no stable anchor of their
        # own; the hub-keyed affiliations keep theirs.
        key = key or "%s:%s" % (kind, ",".join(str(i) for i in sorted(members)))
        match = None
        # An explicit key wins: it is the identity the kind chose for itself.
        twin = con.execute(
            "SELECT id, name, kind, auto_key, status, manual_members FROM groups "
            "WHERE world_id=? AND auto_key=?", (world_id, key)).fetchone()
        if twin is not None and twin["id"] not in claimed:
            match = {**dict(twin), "members": group_members(con, twin["id"])}
        if match is None:
            for row in existing:
                if row["kind"] != kind or row["id"] in claimed:
                    continue
                if _same_group(members, row["members"]):
                    match = row
                    break
        if match is None:
            cur = con.execute(
                "INSERT INTO groups (world_id, name, kind, auto_key) VALUES (?, ?, ?, ?)",
                (world_id, name, kind, key))
            gid = cur.lastrowid
            existing.append({"id": gid, "kind": kind, "status": "active",
                             "manual_members": 0, "members": members})
            claimed.add(gid)
        else:
            claimed.add(match["id"])
            # The author's rulings win: a dismissal covers this cluster however
            # it resurfaced, and hand-edited membership is never overwritten.
            if match["status"] == "dismissed" or match["manual_members"]:
                continue
            gid = match["id"]
            con.execute("UPDATE groups SET name=? WHERE id=? AND page_kind='stub'",
                        (name, gid))
            match["members"] = members
        con.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        con.executemany("INSERT OR IGNORE INTO group_members (group_id, entity_id) "
                        "VALUES (?, ?)", [(gid, m) for m in members])

    # Auto groups nothing computes any more are stale — a cluster that broke
    # up, or a row left behind by an older keying scheme. They are dropped so
    # the browse list stops accumulating ghosts. Never touched: dismissals
    # (they ARE the memory), hand-edited memberships, and anything carrying a
    # written article.
    for row in existing:
        if row["id"] in claimed or row["manual_members"] \
                or row["status"] == "dismissed":
            continue
        page = con.execute("SELECT page_kind FROM groups WHERE id=?",
                           (row["id"],)).fetchone()
        if page and page["page_kind"] not in (None, "", "stub"):
            continue
        con.execute("DELETE FROM group_members WHERE group_id=?", (row["id"],))
        con.execute("DELETE FROM groups WHERE id=?", (row["id"],))
    con.commit()


def consolidate_groups(con: sqlite3.Connection, world_id: int) -> dict:
    """Mechanical cleanup of the auto groups, no LLM: fold duplicates (same
    kind, overlapping membership) into one row and drop auto groups too small
    to mean anything. The survivor is the richest: a ruled-on or hand-edited
    row first, then the one with the most members, then the oldest — and a
    dismissal carried by either side survives, so folding never resurrects a
    group the author already refused. Manual groups are never touched.
    Returns {"merged": n, "dropped": n}."""
    stats = {"merged": 0, "dropped": 0}
    rows = _auto_rows(con, world_id)

    def rank(r):
        return (1 if r["manual_members"] else 0, len(r["members"]), -r["id"])

    for kind in {r["kind"] for r in rows}:
        pool = sorted((r for r in rows if r["kind"] == kind), key=rank, reverse=True)
        gone: set[int] = set()
        for i, keeper in enumerate(pool):
            if keeper["id"] in gone:
                continue
            for other in pool[i + 1:]:
                if other["id"] in gone:
                    continue
                if not _same_group(keeper["members"], other["members"]):
                    continue
                if other["status"] == "dismissed" and keeper["status"] != "dismissed":
                    # The refusal is the stronger ruling; carry it over.
                    con.execute("UPDATE groups SET status='dismissed' WHERE id=?",
                                (keeper["id"],))
                    keeper["status"] = "dismissed"
                for m in other["members"] - keeper["members"]:
                    con.execute("INSERT OR IGNORE INTO group_members "
                                "(group_id, entity_id) VALUES (?, ?)",
                                (keeper["id"], m))
                keeper["members"] |= other["members"]
                con.execute("DELETE FROM group_members WHERE group_id=?", (other["id"],))
                con.execute("DELETE FROM groups WHERE id=?", (other["id"],))
                gone.add(other["id"])
                stats["merged"] += 1
        rows = [r for r in rows if r["id"] not in gone]

    for r in rows:
        if len(r["members"]) < MIN_AUTO_MEMBERS:
            con.execute("DELETE FROM group_members WHERE group_id=?", (r["id"],))
            con.execute("DELETE FROM groups WHERE id=?", (r["id"],))
            stats["dropped"] += 1
    con.commit()
    return stats


def list_groups(con: sqlite3.Connection, world_id: int,
                status: str = "active") -> list[dict]:
    out = []
    for g in con.execute(
        "SELECT * FROM groups WHERE world_id=? AND status=? "
        "ORDER BY kind, name COLLATE NOCASE", (world_id, status)).fetchall():
        members = [dict(r) for r in con.execute(
            "SELECT e.id, e.name FROM group_members gm JOIN entities e ON gm.entity_id=e.id "
            "WHERE gm.group_id=? ORDER BY e.name COLLATE NOCASE", (g["id"],)).fetchall()]
        out.append({**dict(g), "members": members})
    return out


def entity_groups(con: sqlite3.Connection, entity_id: int) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT g.id, g.name FROM group_members gm JOIN groups g ON gm.group_id=g.id "
        "WHERE gm.entity_id=? AND g.status='active' ORDER BY g.name", (entity_id,)).fetchall()]
