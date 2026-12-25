"""Terminology guard: spelling-drift detection over invented terms. Pure Python.

Clusters similar capitalized terms across the corpus (Avoisan / Aviosian /
Aviotican). A cluster is only flagged if at least one member is NOT already a
known entity name/alias token: fully-curated similar names (Pinklia / Bluelia)
are deliberate and stay quiet.
"""
import re
import sqlite3
from collections import Counter
from difflib import SequenceMatcher

from .candidates import COMMON

WORD = re.compile(r"[A-Za-z][A-Za-z'’-]{3,}")


def _depossess(w: str) -> str:
    """Strip possessive endings ("Utarou's", "the Aviosians’") so a possessive
    counts as a sighting of the base term instead of reading as drift."""
    lw = w.lower()
    for suf in ("'s", "’s"):
        if lw.endswith(suf):
            return w[:-len(suf)]
    return w.rstrip("'’")


class _UF:
    def __init__(self):
        self.p: dict[str, str] = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _is_plural_pair(a: str, b: str) -> bool:
    a, b = sorted((a, b), key=len)
    return b in (a + "s", a + "es") or (a.endswith("y") and b == a[:-1] + "ies")


def known_tokens(con: sqlite3.Connection, world_id: int) -> set[str]:
    """Every word appearing in an entity name or alias, lowercased."""
    out: set[str] = set()
    for r in con.execute(
        "SELECT e.name, a.alias FROM entities e LEFT JOIN aliases a ON a.entity_id=e.id "
        "WHERE e.world_id=?", (world_id,)).fetchall():
        for s in (r["name"], r["alias"]):
            if s:
                out.update(_depossess(w).lower() for w in WORD.findall(s))
    return out


def term_counts(con: sqlite3.Connection, world_id: int, min_count: int = 2) -> Counter:
    """Recurring capitalized non-common tokens across the world's text."""
    counts: Counter = Counter()
    lower_counts: Counter = Counter()
    for ch in con.execute(
        "SELECT c.text FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?", (world_id,)).fetchall():
        for w in WORD.findall(ch["text"]):
            w = _depossess(w)
            if w[0].isupper():
                if w.lower() not in COMMON:
                    counts[w] += 1
            else:
                lower_counts[w.lower()] += 1
    # A capitalized token that mostly runs lowercase is ordinary sentence case.
    return Counter({t: n for t, n in counts.items()
                    if n >= min_count and lower_counts.get(t.lower(), 0) <= n})


def find_drift(con: sqlite3.Connection, world_id: int,
               threshold: float = 0.78) -> list[list[tuple[str, int]]]:
    """Clusters of similar terms, each sorted most-frequent first."""
    counts = term_counts(con, world_id)
    known = known_tokens(con, world_id)
    ignored = {r["term"] for r in con.execute(
        "SELECT term FROM term_ignores WHERE world_id=?", (world_id,)).fetchall()}
    terms = sorted(counts)
    uf = _UF()
    for i, a in enumerate(terms):
        la = a.lower()
        for b in terms[i + 1:]:
            lb = b.lower()
            if la == lb:
                uf.union(a, b)
                continue
            if la[:2] != lb[:2] or abs(len(la) - len(lb)) > 3:
                continue
            if len(la) < 5 or len(lb) < 5:
                continue
            if _is_plural_pair(la, lb):
                continue
            if SequenceMatcher(a=la, b=lb).ratio() >= threshold:
                uf.union(a, b)
    clusters: dict[str, list[str]] = {}
    for t in terms:
        clusters.setdefault(uf.find(t), []).append(t)
    out = []
    for members in clusters.values():
        distinct = {m.lower() for m in members}
        if len(distinct) < 2:
            continue
        # Fully-known clusters are curated names, not drift.
        if all(m.lower() in known for m in members):
            continue
        # An "ignore forever" ruling covers the cluster until a NEW spelling
        # joins it — a fresh drift is still worth seeing.
        if all(m.lower() in ignored for m in members):
            continue
        out.append(sorted(((m, counts[m]) for m in members), key=lambda x: -x[1]))
    out.sort(key=lambda cl: -sum(n for _, n in cl))
    return out


def flag_drift(con: sqlite3.Connection, world_id: int) -> int:
    """Write terminology flags for detected clusters; dedupes. Returns new flags."""
    new = 0
    for cluster in find_drift(con, world_id):
        detail = "Possible spelling drift: " + " vs ".join(
            f"'{t}' ({n}x)" for t, n in cluster)
        hint_entities(con, world_id, cluster)
        if con.execute("SELECT 1 FROM flags WHERE kind='terminology' AND world_id=? "
                       "AND detail=?", (world_id, detail)).fetchone():
            continue
        con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', ?, ?)",
                    (detail, world_id))
        new += 1
    con.commit()
    return new


def hint_entities(con: sqlite3.Connection, world_id: int, cluster) -> int:
    """Where a drift cluster names two ENTITIES, say so on the rarer row.

    A FLAG NOBODY ACTS ON IS NOT A RULING. Drift detection has always found
    these - on a real 48-chapter run it reported `'Dracons' (57x) vs 'Dragons'
    (11x)` and `'Utarou' vs 'Utaoru' vs 'Utaraou'` - and wrote them to a wall
    nothing reads. Meanwhile `Avoisan Church`, `Avoisian Church` and `Church`
    sat in the record as three entities of three different TYPES: one
    institution, split by a typo, and the merge check never saw it because
    drift is not containment and containment is all `_absorbs` looks for.

    `dup_hint_entity_id` is the existing answer and it was already wired:
    `_needs_a_look` refuses to bulk-approve a row that carries one, and the
    queue shows it. This only has to fill it in.

    THE COMMONER SPELLING WINS, because a cluster is ordered by count and the
    author's own usage is the vote. Never overwrites a hint already there, and
    never points a row at itself.
    """
    names = {}
    for r in con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND "
            "status != 'obsolete'", (world_id,)):
        names.setdefault((r["name"] or "").strip().lower(), r["id"])
    ranked = [names.get(t.strip().lower()) for t, _n in cluster]
    ranked = [e for e in ranked if e]
    if len(ranked) < 2:
        return 0
    keep, rest = ranked[0], ranked[1:]
    n = 0
    for eid in rest:
        if eid == keep:
            continue
        cur = con.execute("SELECT dup_hint_entity_id FROM entities WHERE id=?",
                          (eid,)).fetchone()
        if cur and cur["dup_hint_entity_id"]:
            continue
        # NEVER POINT BACK. A cluster arrives ordered by count, so the
        # commoner spelling is first and this does not arise in practice -
        # but a caller passing one the other way round would leave two rows
        # each naming the other as its duplicate, and a mutual hint is a
        # question with no answer in it.
        back = con.execute("SELECT dup_hint_entity_id FROM entities WHERE id=?",
                           (keep,)).fetchone()
        if back and back["dup_hint_entity_id"] == eid:
            continue
        con.execute("UPDATE entities SET dup_hint_entity_id=? WHERE id=?",
                    (keep, eid))
        n += 1
    return n
