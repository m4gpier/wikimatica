"""The groups pass: is a mechanical cluster a real group? (plan 9.1)

`grouping.py` builds groups from the relationship graph and from
co-occurrence, for free, and it is good at finding that a set of people
belong together. What it cannot do is say WHETHER they are a group the book
would recognise, what that group is CALLED, or whether the cluster it built
and the `faction` entity three rows away are the same thing — all three are
judgements about a story, and the record already holds the evidence for
every one of them.

ONE CALL PER WORLD, not one per group. The whole point is the comparison: a
model shown seven clusters and the world's factions at once can say "these
two are the Avoisan Church" in a way it cannot when shown either alone.

WHAT IT IS GIVEN, and every part is already on the record:

  - the world's `faction` entities, with the sentence each was first seen in
  - the mechanical groups, with their members
  - the `member_of`, `serves`, `leads` and `family` ties among those members,
    which is the structure `ties.py` gave the record in P4a

WHAT IT PROPOSES: which clusters are real, what each is called, who belongs,
which cluster and faction are one thing, and a one-line summary.

NOTHING HERE WRITES. Every answer becomes a proposal through the one door
`authority.resolve` already owns, auto-applied where the profile buys that
and queued everywhere else — his ruling on question 10, the same shape as
threads.
"""
import json
import sqlite3

from . import anchors, call, db_next, runlog, ties

# How many clusters go in one prompt. Seven is what his record produces and
# a comfortable list for a 14B; beyond this the comparison the pass exists
# for stops being a comparison and becomes a memory test.
BATCH = 8
# A cluster smaller than this is two people who were in a room together.
MIN_MEMBERS = 2

HEAD = """You are tidying the group list for an author's private wiki.

A GROUP is a set of characters the story itself would recognise together: a
faction, a household, a crew, a family. A set of people who merely appear in
the same chapters is NOT a group.

For each numbered cluster below, answer:
  real     true if the story would recognise these people as a group
  name     what it should be called, in the book's own words. NEVER a
           nickname or an alias — the group's name, as the narration says it
  members  the numbers of the people who genuinely belong, from the list
           shown. Leave out anyone who is merely nearby
  same_as  if this cluster IS one of the factions listed at the end, its
           letter. Otherwise leave it out
  summary  one plain line saying what the group is

Say nothing about a cluster you are unsure of: leaving `real` false is a
real answer and a better one than a guess.
"""

SCHEMA = {
    "type": "object",
    "properties": {"groups": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "cluster": {"type": "integer"},
            "real": {"type": "boolean"},
            "name": {"type": "string"},
            "members": {"type": "array", "items": {"type": "integer"}},
            "same_as": {"type": "string"},
            "summary": {"type": "string"},
        },
        "required": ["cluster", "real"]}}},
    "required": ["groups"]}


def _factions(con: sqlite3.Connection, world_id: int) -> list:
    """The world's faction entities, with the line each was first seen in.

    THE FIRST SENTENCE IS THE EVIDENCE. A faction's NAME says almost nothing
    to a model — `the Watch` could be anything — and the sentence that
    introduces it usually says exactly what it is.
    """
    out = []
    for r in con.execute(
            "SELECT id, name, summary FROM entities WHERE world_id=? AND "
            "type IN ('faction','group') AND status != 'obsolete' "
            "ORDER BY name", (world_id,)):
        line = ""
        cite = con.execute(
            "SELECT c.sentence_id FROM citations c JOIN facts f "
            "ON f.id=c.target_id AND c.target_kind='fact' "
            "WHERE f.entity_id=? ORDER BY c.id LIMIT 1", (r["id"],)).fetchone()
        if cite:
            line = anchors.text_of(con, cite["sentence_id"]).replace("\n", " ")
        out.append({"id": r["id"], "name": r["name"],
                    "summary": (r["summary"] or "").strip(), "line": line})
    return out


def _ties_among(con: sqlite3.Connection, ids: list) -> list:
    """The `member_of`, `serves`, `leads` and `family` edges inside a cluster.

    THE FOUR THAT SAY "THESE PEOPLE BELONG TOGETHER", read from the table
    rather than listed here: `ties.reads` gives the wording the card and the
    article already use, so the model is shown the same words a person is.
    """
    if len(ids) < 2:
        return []
    marks = ",".join("?" * len(ids))
    return [f"{r['a']} {ties.reads(r['type'])} {r['b']}" for r in con.execute(
        f"SELECT ea.name a, eb.name b, r.type FROM relationships r "
        f"JOIN entities ea ON ea.id=r.entity_a "
        f"JOIN entities eb ON eb.id=r.entity_b "
        f"WHERE r.type IN ('member_of','serves','leads','family') AND "
        f"r.entity_a IN ({marks}) AND r.entity_b IN ({marks}) AND "
        f"r.status != 'obsolete'", (*ids, *ids))]


def candidates(con: sqlite3.Connection, world_id: int) -> list:
    """The mechanical groups worth asking about. Free.

    Manual groups are left alone — he made them, and a model does not get to
    rule on what he typed. A dismissed one stays dismissed for the same
    reason `grouping.sync_groups` respects that flag: he already said no.
    """
    out = []
    for g in con.execute(
            "SELECT id, name, kind FROM groups WHERE world_id=? AND "
            "status='active' AND kind != 'manual' AND "
            "COALESCE(manual_members,0)=0 ORDER BY id", (world_id,)):
        members = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type FROM group_members gm "
            "JOIN entities e ON e.id=gm.entity_id WHERE gm.group_id=? "
            "ORDER BY e.name", (g["id"],))]
        if len(members) >= MIN_MEMBERS:
            out.append({"id": g["id"], "name": g["name"], "kind": g["kind"],
                        "members": members})
    return out


def _prompt(groups: list, factions: list, con) -> str:
    blocks = []
    for i, g in enumerate(groups, start=1):
        lines = [f"{i}. currently called “{g['name']}” ({g['kind']})"]
        for j, m in enumerate(g["members"], start=1):
            lines.append(f"     {j}. {m['name']} ({m['type']})")
        for t in _ties_among(con, [m["id"] for m in g["members"]]):
            lines.append(f"     tie: {t}")
        blocks.append("\n".join(lines))
    tail = ""
    if factions:
        tail = "\n\nThe factions this world already records:\n" + "\n".join(
            f"  {chr(65 + i)}. {f['name']}"
            + (f" — {f['summary']}" if f["summary"] else "")
            + (f"\n       first seen: {f['line'][:160]}" if f["line"] else "")
            for i, f in enumerate(factions[:12]))
    return HEAD + "\n" + "\n\n".join(blocks) + tail + "\n"


def run(con: sqlite3.Connection, world_id: int, *, model="", provider=None,
        res=None, run_id=None, say=None, auto: bool = False) -> dict:
    """Ask about this world's clusters and write proposals. One call a batch.

    Returns what it did. Every answer is CHECKED before it becomes a
    proposal: a cluster number outside the list is the model wandering, a
    member number outside the cluster's own list is dropped, and a `same_as`
    letter naming no faction is ignored. The checks are the same shape as
    `census.rule`'s, and for the same reason — a small model asked four
    things at once will get one of them slightly wrong.
    """
    say = say or (lambda *a, **k: None)
    from . import authority, threadcheck
    groups = candidates(con, world_id)
    if not groups:
        return {"asked": 0, "proposed": 0}
    factions = _factions(con, world_id)
    asked = made = 0
    for start in range(0, len(groups), BATCH):
        batch = groups[start:start + BATCH]
        say(f"    groups: asking about {len(batch)} cluster(s)",
            runlog.HEADLINE)
        try:
            parsed, _, _ = call.ask(
                con, "consolidate-rels", _prompt(batch, factions, con),
                schema=SCHEMA, model=model, provider=provider, run_id=run_id,
                res=res, call_kind="groups")
        except Exception as e:                                # noqa: BLE001
            # A FAILED BATCH LEAVES ITS GROUPS EXACTLY AS THEY WERE. An
            # unavailable check is an absent check, and the mechanical
            # grouping that produced them is still perfectly usable.
            say(f"    groups: that batch did not run ({type(e).__name__}: "
                f"{str(e)[:90]})", runlog.PROBLEM)
            continue
        asked += len(batch)
        for item in (parsed or {}).get("groups") or []:
            try:
                n = int(item.get("cluster", 0))
            except (TypeError, ValueError):
                continue
            if not 1 <= n <= len(batch):
                continue
            g = batch[n - 1]
            payload = {}
            if not item.get("real"):
                payload = {"dismiss": True}
            else:
                name = " ".join(str(item.get("name") or "").split())
                if name and name != g["name"]:
                    payload["name"] = name
                summary = " ".join(str(item.get("summary") or "").split())
                if summary:
                    payload["summary"] = summary
                keep = []
                for x in item.get("members") or []:
                    try:
                        k = int(x)
                    except (TypeError, ValueError):
                        continue
                    if 1 <= k <= len(g["members"]):
                        keep.append(g["members"][k - 1]["id"])
                # A MEMBER LIST THAT KEEPS EVERYONE SAYS NOTHING, and an
                # EMPTY one is the model failing to answer rather than
                # saying the group has nobody in it. Neither is written.
                if keep and len(keep) < len(g["members"]):
                    payload["members"] = keep
                letter = str(item.get("same_as") or "").strip().upper()[:1]
                if letter and "A" <= letter <= "Z":
                    idx = ord(letter) - 65
                    if 0 <= idx < len(factions[:12]):
                        payload["same_as"] = factions[idx]["id"]
            if not payload:
                continue
            threadcheck._settle(con, _propose(
                con, world_id, g["id"], payload, run_id), auto)
            made += 1
    con.commit()
    say(f"    groups: {made} proposal(s) from {asked} cluster(s)"
        + (" — applied" if auto else " — waiting for you"), runlog.HEADLINE)
    return {"asked": asked, "proposed": made, "applied": made if auto else 0}


def _propose(con, world_id: int, group_id: int, payload: dict, run_id) -> int:
    con.execute(
        "INSERT INTO proposals (world_id, target_kind, target_id, action, "
        "proposed, reason, run_id, status, created_at) "
        "VALUES (?,'group',?,'update',?,?,?,'pending',?)",
        (world_id, group_id, json.dumps(payload),
         "read against the world's factions and its ties", run_id,
         db_next.now()))
    return con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
