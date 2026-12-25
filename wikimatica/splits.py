"""Is this one entity, or two wearing one name? (plan 4.6)

His ruling on question 12: **both manual and automatic.** The manual half is
the split screen, which exists. This is the automatic half — Python nominates,
the model rules on Everything and Exacting, and the queue holds it elsewhere.

WHAT THIS COSTS IF IT IS WRONG, and why the nominators below are narrow: a
split proposal is a card asking "are these two people?", and a queue full of
those about characters who are obviously one person teaches him to press
"leave it" without reading — at which point the one real split in the book
goes past unread too. A nominator that cries wolf is worse than no nominator.

THE PLAN'S FIRST SIGNAL DOES NOT SURVIVE CONTACT WITH HIS RECORD. It reads
"an entity whose facts disagree on identity (two species, two birth places,
an age that only ever goes backwards)". Measured on Monster Girls, grouping
facts by subject and predicate:

    Utarou   pred `be`  6 objects: from another world, nude, unable to …
    Henrek   pred `be`  4 objects: a knight, good with a sword, from Dryholm …
    Joelson  pred `be`  3 objects: minor nobility, the horse master …

Every one of those is TRUE, and `be` is simply the copula — so "facts
disagree on the same predicate" nominates every well-documented character in
the book. The plan's three EXAMPLES are the real rule, and what they have in
common is that each is single-valued BY NATURE: a person has one birthplace,
and an age does not fall. Those are the two built here, plus the name-form
clustering, which is a different kind of evidence entirely.
"""
import sqlite3

from . import anchors, continuity, db_next

# How far apart two name-form clusters must sit before the split is worth
# asking about. Two chapters of overlap is a scene where both names are used
# of one person; a clean partition down the book is the Junior/Rhiney shape.
OVERLAP_MAX = 2
# A name has to be USED before its distribution says anything. One sentence
# is an accident of phrasing, not a pattern.
FORM_MIN = 4


def _cited_chapters(con: sqlite3.Connection, fact_id: int) -> set:
    return {r["o"] for r in con.execute(
        "SELECT DISTINCT ch.ordinal o FROM citations c "
        "JOIN sentences s ON s.id=c.sentence_id "
        "JOIN chapters ch ON ch.id=s.source_id "
        "WHERE c.target_kind='fact' AND c.target_id=? "
        "AND s.source_kind='chapter'", (fact_id,)) if r["o"] is not None}


def two_homes(con: sqlite3.Connection, world_id: int) -> list:
    """Entities the record says are FROM two different places.

    STRUCTURAL, and single-valued by nature — a person has one birthplace,
    which is what makes this safe where "two `be` objects" is not. It reads
    `is_from` ties rather than facts because `ties.py` gave the record a
    proper name for that claim, and a typed edge cannot be confused with a
    sentence that merely mentions a town.
    """
    out = []
    for r in con.execute(
            "SELECT r.entity_a AS eid, e.name, COUNT(DISTINCT r.entity_b) n, "
            "GROUP_CONCAT(DISTINCT b.name) places FROM relationships r "
            "JOIN entities e ON e.id=r.entity_a "
            "JOIN entities b ON b.id=r.entity_b "
            "WHERE e.world_id=? AND r.type='is_from' AND r.status!='obsolete' "
            "GROUP BY r.entity_a HAVING n > 1", (world_id,)):
        out.append({"entity_id": r["eid"], "name": r["name"],
                    "why": f"the record says {r['name']} is from "
                           f"{r['n']} different places: {r['places']}"})
    return out


def age_goes_backwards(con: sqlite3.Connection, world_id: int) -> list:
    """Entities whose stated age FALLS as the book goes on.

    A rising number is time passing and `continuity.time_passing` already
    refuses to call it a contradiction. A falling one is the plan's own third
    example, and it is the cleanest identity signal there is: two people of
    different ages sharing a name is exactly what a generational pair looks
    like from inside the record.
    """
    out = []
    rows = con.execute(
        "SELECT f.id, f.entity_id, f.statement, e.name FROM facts f "
        "JOIN entities e ON e.id=f.entity_id WHERE e.world_id=? AND "
        "f.status!='obsolete' AND (f.statement LIKE '%years old%' OR "
        "f.statement LIKE '% aged %' OR f.statement LIKE '%years of age%')",
        (world_id,)).fetchall()
    by_entity: dict = {}
    for r in rows:
        n = continuity.quantity(r["statement"])
        if n is None:
            continue
        by_entity.setdefault(r["entity_id"], []).append(
            (continuity._first_chapter(con, r["id"]), n, r["statement"],
             r["name"]))
    for eid, items in by_entity.items():
        items.sort()
        for (c1, n1, s1, name), (c2, n2, s2, _n) in zip(items, items[1:]):
            if c2 > c1 and n2 < n1:
                out.append({"entity_id": eid, "name": name,
                            "why": f"{name} is {n1:g} in chapter {c1:g} and "
                                   f"{n2:g} in chapter {c2:g}, which is not "
                                   f"time passing: \"{s1}\" then \"{s2}\""})
                break
    return out


def name_forms_split(con: sqlite3.Connection, world_id: int) -> list:
    """Entities whose two NAME FORMS are used in different parts of the book.

    THE JUNIOR CASE, and the reason plan 4.3 exists: Barney Junior and
    Rhinoplasty are both "Junior" to somebody, and a record that folded them
    would say one character is present in every chapter either appears in. If
    a bare form is used heavily in chapters 1-12 and the full name only from
    30 on, with nothing in between, the record is very likely holding two
    people under one row.

    UNMEASURED ON HIS RECORD, and said plainly rather than implied: this
    reads `alias_uses`, which P2c writes and which the copy measured against
    holds ZERO rows, because it was scanned before that existed. The two
    nominators above were measured; this one is built to the shape of the
    problem 4.3 documented and will have data after his next scan. Its
    thresholds are placeholders like every other number in this rebuild.
    """
    out = []
    for e in con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND "
            "status != 'obsolete'", (world_id,)):
        spread: dict = {}
        for r in con.execute(
                "SELECT a.alias, ch.ordinal o FROM alias_uses u "
                "JOIN aliases a ON a.id=u.alias_id "
                "JOIN sentences s ON s.id=u.sentence_id "
                "JOIN chapters ch ON ch.id=s.source_id "
                "WHERE a.entity_id=? AND s.source_kind='chapter'", (e["id"],)):
            if r["o"] is not None:
                spread.setdefault(r["alias"], set()).add(r["o"])
        # The entity's own name counts as a form: the interesting partition is
        # usually the bare nickname against the full name, not two nicknames.
        own = {r["o"] for r in con.execute(
            "SELECT DISTINCT ch.ordinal o FROM mentions m "
            "JOIN chapters ch ON ch.id=m.chapter_id WHERE m.entity_id=?",
            (e["id"],)) if r["o"] is not None}
        if own:
            spread[e["name"]] = own
        forms = [(k, v) for k, v in spread.items() if len(v) >= FORM_MIN]
        for i, (n1, c1) in enumerate(forms):
            for n2, c2 in forms[i + 1:]:
                if len(c1 & c2) <= OVERLAP_MAX and (max(c1) < min(c2)
                                                    or max(c2) < min(c1)):
                    out.append({
                        "entity_id": e["id"], "name": e["name"],
                        "why": f"\"{n1}\" is used in chapters "
                               f"{min(c1):g}-{max(c1):g} and \"{n2}\" in "
                               f"{min(c2):g}-{max(c2):g}, with no overlap"})
                    break
            else:
                continue
            break
    return out


def nominate(con: sqlite3.Connection, world_id: int) -> list:
    """Every entity worth asking "is this two things?", with the reason.

    FREE. No call, no token — the same shape as the census and the windows
    pass, and for the same reason: the record already knows this and nothing
    was reading it.

    A NOMINATION IS NOT A VERDICT, and here that matters more than usual.
    Splitting an entity moves facts off it, which `secondlook.may` counts as
    DESTRUCTIVE — so this never acts. It proposes, the model rules where the
    profile buys the reading, and the queue holds it everywhere else.
    """
    found: dict = {}
    for fn in (two_homes, age_goes_backwards, name_forms_split):
        for item in fn(con, world_id):
            row = found.setdefault(item["entity_id"],
                                   {"entity_id": item["entity_id"],
                                    "name": item["name"], "reasons": []})
            row["reasons"].append(item["why"])
    return sorted(found.values(), key=lambda r: -len(r["reasons"]))


def flag(con: sqlite3.Connection, world_id: int, run_id=None) -> int:
    """Write the nominations as flags. Returns how many are new.

    A FLAG, NOT A PROPOSAL, and the difference is the whole reason this is
    not a no-op. `authority.resolve` has no `split` branch, so a `proposals`
    row would be accepted, marked accepted, and change nothing — finding 10
    exactly, where every threadcheck ruling was silently applied to nothing.
    And it could not have a branch honestly: splitting means deciding WHICH
    facts, events, aliases and ties go to the new entity, which the split
    screen asks tick by tick and a nomination cannot know.

    So it says "look at this", which is what a flag is for, and the split
    screen is one click from the entity. The plan words it the same way:
    *the flag is a proposal "this may be two things"*.

    ONE PER ENTITY while the first is open — a rescan re-derives the same
    evidence, and a queue that grows a duplicate card every run is a queue
    nobody works.
    """
    n = 0
    for item in nominate(con, world_id):
        if con.execute(
                "SELECT 1 FROM flags WHERE kind='split' AND entity_id=? AND "
                "status='open'", (item["entity_id"],)).fetchone():
            continue
        con.execute(
            "INSERT INTO flags (kind, detail, entity_id, status, world_id) "
            "VALUES ('split', ?, ?, 'open', ?)",
            (f"{item['name']} may be two things — "
             + "; ".join(item["reasons"]), item["entity_id"], world_id))
        n += 1
    con.commit()
    return n
