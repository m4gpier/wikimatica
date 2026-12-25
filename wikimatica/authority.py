"""Authority states: who owns each piece of wiki information.

  ai        — LLM-authored. Later scans and generations may update, dedupe,
              or supersede it freely (the original behaviour).
  semi      — Guarded. The LLM never modifies it directly; a change it wants
              becomes a pending proposal in the Queue.
  authorial — Locked ground truth. The LLM neither modifies nor proposes;
              contradictions surface as flags only.

The author's own edits get the `default_author_authority` setting (shipped
as authorial). Obsolete rides the existing status lifecycle; Disputed is an
open flag on the item.
"""
import json
import sqlite3
import time

from . import db

LEVELS = ("ai", "semi", "authorial")
LABELS = {"ai": "LLM", "semi": "Guarded", "authorial": "Authorial"}
ICONS = {"ai": "✦", "semi": "◐", "authorial": "✎"}
TITLES = {
    "ai": "LLM-authored — scans may update or supersede it freely. Click to guard it.",
    "semi": "Guarded — LLM changes wait for your approval in the Queue. Click to lock it.",
    "authorial": "Authorial — locked ground truth; the LLM never touches it. Click to release it.",
}

# What table each badge kind lives in.
# `event` IS DELIBERATELY ABSENT, 2026-09-01. It was here, and `pending` has
# no branch for it, so an event proposal rendered as nothing and was dropped as
# moot - a kind declared half-way, which reads as support and is not. Nothing
# writes one today; when something does, it needs a `pending` branch and a
# `resolve` branch in the same change, and the entry here comes back with them.
TABLES = {"fact": "facts", "relationship": "relationships",
          "thread": "threads", "entity": "entities"}


# --------------------------------------------------------------------------
# FROZEN FIELDS: the per-COLUMN pin (schema `frozen_fields`)
# --------------------------------------------------------------------------
# ARMED 2026-09-03, on his instruction. The column was on six tables from the
# first day of the rebuild, `extract` READ it to decide whether a rename may
# touch `name`, and nothing anywhere could SET it — a guard no author could
# arm, found by the schema-wiring sweep.
#
# WHY IT IS NOT THE SAME AS `authority`. That badge owns a whole ROW: an
# `authorial` fact is off limits entirely. This pins ONE COLUMN and leaves the
# rest machine-editable, which is the schema's own example: *"an event whose
# in_world_date is frozen keeps its date while its description stays
# machine-editable."* It therefore only earns its keep where a row has more
# than one column a machine can change — which is why `facts` is deliberately
# absent below. A fact's only machine-writable column is its statement, so
# freezing it and marking the row `authorial` are the same act, and offering
# both would be two names for one thing.
#
# WHAT EACH ENTRY IS: (target_kind, action) -> (table, column), read off
# `resolve`'s own branches rather than invented, so a frozen column and the
# thing that would overwrite it cannot drift apart. `test_frozen_fields`
# walks the branches and fails if one gains a write this map does not know.
CHANGES = {
    ("summary", "update"):     ("entities", "summary"),
    ("entity", "retype"):      ("entities", "type"),
    ("entity", "debut"):       ("entities", "debut_chapter"),
    ("entity", "retire_after"): ("entities", "retired_after_chapter"),
    ("thread", "sharpen"):     ("threads", "description"),
    ("thread", "update"):      ("threads", "narrative_status"),
}

# What a person may pin, per table, with the words a person uses for it.
FREEZABLE = {
    "entities": {"name": "Name", "type": "Kind", "summary": "Summary",
                 "debut_chapter": "First chapter",
                 "retired_after_chapter": "Last chapter"},
    "events": {"description": "Description", "in_world_date": "Date"},
    "threads": {"description": "Question",
                "narrative_status": "Narrative status"},
    "relationships": {"type": "Kind", "note": "Note", "overview": "Overview"},
}


def frozen(con: sqlite3.Connection, table: str, row_id: int) -> set:
    """Which columns of this row are pinned. Empty for anything unpinned."""
    if table not in FREEZABLE:
        return set()
    row = con.execute(f"SELECT frozen_fields FROM {table} WHERE id=?",
                      (row_id,)).fetchone()
    return frozen_set(row["frozen_fields"] if row else "")


def frozen_set(value) -> set:
    """The stored comma-separated list as a set. One parser, because
    `extract` had its own and a second reading of the same string is a second
    answer to the same question."""
    return {f.strip() for f in (value or "").split(",") if f.strip()}


def freeze(con: sqlite3.Connection, table: str, row_id: int, column: str,
           on: bool = True) -> set:
    """Pin or release one column. Returns what is pinned afterwards.

    Refuses a column that is not freezable rather than storing it: a pin
    nothing enforces is worse than no pin, because it reads as protection.
    """
    if table not in FREEZABLE or column not in FREEZABLE[table]:
        return frozen(con, table, row_id)
    have = frozen(con, table, row_id)
    have.add(column) if on else have.discard(column)
    con.execute(f"UPDATE {table} SET frozen_fields=? WHERE id=?",
                (",".join(sorted(have)), row_id))
    con.commit()
    return have


def author_default(con: sqlite3.Connection) -> str:
    v = db.get_setting(con, "default_author_authority")
    return v if v in LEVELS else "authorial"


def set_level(con: sqlite3.Connection, kind: str, item_id: int,
              value: str) -> bool:
    if kind not in TABLES or value not in LEVELS:
        return False
    con.execute(f"UPDATE {TABLES[kind]} SET authority=? WHERE id=?",
                (value, item_id))
    con.commit()
    return True


def cycle(value: str) -> str:
    return LEVELS[(LEVELS.index(value) + 1) % len(LEVELS)] \
        if value in LEVELS else "ai"


def propose(con: sqlite3.Connection, world_id: int, target_kind: str,
            target_id: int, action: str, proposed: str = "",
            reason: str = "", run_id: int | None = None) -> None:
    """File an AI-wanted change against a guarded item. Duplicate pending
    proposals for the same target+action collapse into one (latest wins)."""
    con.execute(
        "DELETE FROM proposals WHERE world_id=? AND target_kind=? AND "
        "target_id=? AND action=? AND status='pending'",
        (world_id, target_kind, target_id, action))
    con.execute(
        "INSERT INTO proposals (world_id, target_kind, target_id, action, "
        "proposed, reason, run_id, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
        (world_id, target_kind, target_id, action, proposed, reason, run_id,
         time.time()))


def pending(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Pending proposals with a human-readable description of the target."""
    out = []
    for p in con.execute(
            "SELECT * FROM proposals WHERE world_id=? AND status='pending' "
            "ORDER BY id DESC", (world_id,)).fetchall():
        current, label = "", ""
        if p["target_kind"] == "fact":
            row = con.execute(
                "SELECT f.statement, e.name, e.id AS eid FROM facts f "
                "JOIN entities e ON f.entity_id=e.id WHERE f.id=?",
                (p["target_id"],)).fetchone()
            if row:
                current, label = row["statement"], row["name"]
        elif p["target_kind"] == "summary":
            row = con.execute("SELECT summary, name FROM entities WHERE id=?",
                              (p["target_id"],)).fetchone()
            if row:
                current, label = row["summary"], row["name"]
        elif p["target_kind"] == "thread":
            # A RETIRED THREAD TAKES ITS PROPOSALS WITH IT, his ask of
            # 2026-09-04: *"when threads are invalidated they are just auto
            # removed from the queue"*. Sharpening the wording of a question
            # already ruled never to have been one is not a decision he can
            # usefully make, and after a full recheck there are hundreds of
            # them. `status='obsolete'` is read here rather than the row being
            # deleted, because retiring is reversible and the thread is still
            # on the Threads screen to be put back.
            row = con.execute(
                "SELECT description FROM threads WHERE id=? AND "
                "status != 'obsolete'", (p["target_id"],)).fetchone()
            if row:
                current, label = row["description"], "plot thread"
        elif p["target_kind"] == "relationship":
            row = con.execute(
                "SELECT r.type, ea.name AS a, eb.name AS b FROM relationships r "
                "JOIN entities ea ON r.entity_a=ea.id "
                "JOIN entities eb ON r.entity_b=eb.id WHERE r.id=?",
                (p["target_id"],)).fetchone()
            if row:
                current = row["type"]
                label = f"{row['a']} ↔ {row['b']}"
        elif p["target_kind"] == "entity":
            row = con.execute("SELECT name, type FROM entities WHERE id=?",
                              (p["target_id"],)).fetchone()
            if row:
                current, label = row["type"], row["name"]
        elif p["target_kind"] == "group":
            # WITHOUT THIS BRANCH EVERY GROUP PROPOSAL IS DROPPED AS MOOT by
            # the `if not label` below — silently, on a screen whose whole
            # job is to show him what is waiting. Rendering and applying are
            # two halves of one feature and a kind that has only the second
            # is invisible, which is the shape of finding 10 twice over.
            row = con.execute(
                "SELECT name, kind FROM groups WHERE id=?",
                (p["target_id"],)).fetchone()
            if row:
                n = con.execute(
                    "SELECT COUNT(*) c FROM group_members WHERE group_id=?",
                    (p["target_id"],)).fetchone()["c"]
                current = f"{row['name']} — {n} member" + ("s" if n != 1 else "")
                label = "group"
        if not label:
            continue  # target vanished; the proposal is moot
        item = {**dict(p), "current": current, "target_label": label}
        if p["target_kind"] == "fact" and p["action"] == "move":
            # proposed stores the destination entity's id; show its name.
            row = con.execute("SELECT name FROM entities WHERE id=?",
                              (int(p["proposed"]),)).fetchone() \
                if str(p["proposed"]).isdigit() else None
            item["proposed"] = (f"belongs to {row['name']}" if row
                                else "belongs to a deleted entity")
        elif p["target_kind"] == "fact" and p["action"] == "dedup":
            # A duplicate GROUP: proposed is every member's id, keeper first.
            # The card offers each surviving wording; once fewer than two are
            # still canon the group is moot and drops out.
            ids = [int(i) for i in str(p["proposed"]).split(",") if i.strip().isdigit()]
            if not ids:
                continue
            q = ",".join("?" * len(ids))
            alive = {r["id"]: r["statement"] for r in con.execute(
                f"SELECT id, statement FROM facts WHERE id IN ({q}) "
                f"AND status='canon'", ids).fetchall()}
            members = [{"id": i, "statement": alive[i]} for i in ids if i in alive]
            if len(members) < 2:
                continue
            item["members"] = members
        elif p["target_kind"] == "group" and p["action"] == "update":
            # RAW JSON IS NOT A PROPOSAL A WRITER CAN RULE ON. The card would
            # otherwise read `{"name": "The Avoisan Church", "members":
            # [4, 9]}` and ask him to approve it, which is asking him to read
            # a data structure — the same fault `_claim_text` fixed for
            # relationships in finding 21c.
            try:
                d = json.loads(p["proposed"])
            except ValueError:
                d = {}
            bits = []
            if d.get("dismiss"):
                bits.append("not a real group — set it aside")
            if d.get("name"):
                bits.append(f"call it “{d['name']}”")
            if d.get("same_as"):
                row = con.execute("SELECT name FROM entities WHERE id=?",
                                  (d["same_as"],)).fetchone()
                if row:
                    bits.append(f"this is the same thing as {row['name']}")
            if isinstance(d.get("members"), list):
                names = [r["name"] for r in con.execute(
                    "SELECT name FROM entities WHERE id IN ("
                    + ",".join("?" * len(d["members"])) + ") ORDER BY name",
                    d["members"])] if d["members"] else []
                bits.append("keep only " + (", ".join(names) or "nobody"))
            if d.get("summary"):
                bits.append(f"“{d['summary']}”")
            item["proposed"] = "; ".join(bits) or "no change"
        out.append(item)
    return out


def _stub_refresh(con: sqlite3.Connection, entity_id: int) -> None:
    """Regenerate a stub page after a fact changes hands (prose is never
    touched). Lazy import: pages imports this module."""
    from . import pages
    row = con.execute("SELECT kind FROM pages WHERE entity_id=?",
                      (entity_id,)).fetchone()
    if not row or row["kind"] == "stub":
        pages.save_page(con, entity_id, pages.render_stub(con, entity_id), "stub")


def remember_coexist(con: sqlite3.Connection, ids: list[int]) -> None:
    """Record that these facts may all stand together, so the duplicate sweep
    never groups them again. Called whenever a dedup ruling leaves more than
    one of them canon — accepted-while-keeping-both, or rejected outright."""
    ids = sorted(set(ids))
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            con.execute("INSERT OR IGNORE INTO dedup_ok (fact_a, fact_b) "
                        "VALUES (?, ?)", (a, b))


def remember_resolved_dedups(con: sqlite3.Connection, world_id: int) -> int:
    """Backfill the memory from rulings made before it existed: every already
    resolved dedup proposal whose members are still canon was, by definition,
    a group the author let stand. Idempotent. Returns pairs considered."""
    n = 0
    for r in con.execute(
        "SELECT target_id, proposed FROM proposals WHERE world_id=? "
        "AND action='dedup' AND status IN ('accepted','rejected')",
        (world_id,)).fetchall():
        # target_id belongs to the group under both formats: today it is the
        # keeper, and in the original two-way rows it was the drop while
        # `proposed` held the single keeper id.
        ids = {int(i) for i in str(r["proposed"]).split(",") if i.strip().isdigit()}
        ids.add(r["target_id"])
        ids = sorted(ids)
        if len(ids) < 2:
            continue
        q = ",".join("?" * len(ids))
        alive = [row["id"] for row in con.execute(
            f"SELECT id FROM facts WHERE id IN ({q}) AND status='canon'",
            ids).fetchall()]
        if len(alive) > 1:
            remember_coexist(con, alive)
            n += 1
    con.commit()
    return n


def queue_load(con: sqlite3.Connection, world_id: int) -> dict:
    """Queue entries awaiting a ruling, including eligible proposals."""
    from . import review
    counts = review.pending_counts(con, world_id)
    rows = [p for p in pending(con, world_id)
            if p["target_kind"] in review.TABLE or p["target_kind"] == "summary"]
    return {"entities": counts["entity"], "aliases": counts["alias"],
            "facts": counts["fact"], "events": counts["event"],
            "relationships": counts["relationship"], "threads": counts["thread"],
            "cast": counts["cast"], "proposals": len(rows),
            "total": sum(counts.values()) + len(rows), "proposal_rows": rows}


def prune_moot(con: sqlite3.Connection, world_id: int) -> int:
    """Reject the pending proposals that can never be ruled on — their fact or
    entity is gone, or a dedup pair's keeper has already been retired. pending()
    hides them, so left alone they linger forever and inflate every raw count.
    Returns how many were cleared."""
    live = {p["id"] for p in pending(con, world_id)}
    dead = [r["id"] for r in con.execute(
        "SELECT id FROM proposals WHERE world_id=? AND status='pending'",
        (world_id,)).fetchall() if r["id"] not in live]
    for pid in dead:
        con.execute("UPDATE proposals SET status='rejected' WHERE id=?", (pid,))
    con.commit()
    return len(dead)


def delete_fact(con: sqlite3.Connection, fact_id: int) -> None:
    """Remove a fact ROW, not a status. The dedup rulings that name it go
    first: dedup_ok has a foreign key onto facts(id) both ways round, and it is
    the ONLY table that references a fact, so clearing those two columns is the
    whole of the cleanup.

    A soft delete would be the HARDER option here, not the safer one —
    facts.status is constrained by CHECK(status IN ('canon','obsolete',
    'flagged')) and SQLite cannot alter a CHECK without rebuilding the table.

    IRREVERSIBLE, like merge, split and entity delete already are: Undo and
    Restore are not built yet, so a database backup is the only net. When Undo
    lands this action inherits it — do not grow a second undo here."""
    con.execute("DELETE FROM dedup_ok WHERE fact_a=? OR fact_b=?",
                (fact_id, fact_id))
    con.execute("DELETE FROM facts WHERE id=?", (fact_id,))


def resolve(con: sqlite3.Connection, proposal_id: int, ruling: str = "accept",
            keep: int | None = None, send_to: int | None = None) -> str:
    """Rule on one proposal: accept, reject, or delete. Returns a flash
    message.

    DELETE is a third ruling on the same proposal, not a third kind of
    proposal. Accept and reject were the only two, so refusing a bad fact
    update KEPT THE WRONG ORIGINAL and left the author no way out of the Queue
    — the fact had to be hunted down on the entity page afterwards. Delete
    throws the fact away instead, and is offered only where it means something:
    a fact proposal that is not a dedup group. A dedup group's members are
    ruled on by which one SURVIVES, so "delete" there would be a modifier on
    accept rather than a ruling, and it is deliberately not offered.

    `keep` matters
    for 'dedup' groups: the fact id — or LIST of ids — that survive, since a
    group of five can hold two genuinely distinct facts and three restatements.
    Everything else in the group retires; an empty pick falls back to the
    computed keeper, because a ruling that retires every copy would lose the
    information outright. `send_to` is the author's own destination pick from
    the card's picker: for 'dedup' it moves the survivors there, for 'move' it
    overrides the mechanical guess — the fact goes where the author says, not
    where the machinery guessed."""
    p = con.execute("SELECT * FROM proposals WHERE id=? AND status='pending'",
                    (proposal_id,)).fetchone()
    if not p:
        return "That proposal is gone."
    if ruling == "delete":
        if p["target_kind"] != "fact" or p["action"] == "dedup":
            return "That proposal cannot be deleted."
        delete_fact(con, p["target_id"])
        # Any other pending proposal about that fact is now unrulable, so it is
        # closed here rather than left in the Queue pointing at nothing.
        con.execute(
            "UPDATE proposals SET status='rejected' WHERE status='pending' "
            "AND target_kind='fact' AND target_id=?", (p["target_id"],))
        con.commit()
        return "Fact deleted."
    accept = ruling == "accept"
    # A PINNED COLUMN REFUSES THE CHANGE, and says so (his instruction,
    # 2026-09-03). One check at the one door where an accepted proposal
    # rewrites an existing row's column, rather than a guard at each of the
    # twenty branches below — which is the arrangement that let `resolve`
    # gain three dead branches in the first place.
    #
    # It REJECTS the proposal rather than leaving it pending: a question
    # already answered by a pin is not a question, and leaving it in the
    # Queue would ask it again after every scan.
    if accept:
        pin = CHANGES.get((p["target_kind"], p["action"]))
        if pin and pin[1] in frozen(con, pin[0], p["target_id"]):
            con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                        (proposal_id,))
            con.commit()
            label = FREEZABLE[pin[0]][pin[1]]
            return f"{label} is pinned on that row, so this was not applied."
    if accept:
        if p["target_kind"] == "fact" and p["action"] == "refile":
            # A MOMENT, NOT A LASTING TRUTH (2026-09-04): accepting files the
            # fact as an event. `review.refile_fact` is the ONE implementation
            # - the queue verb, the entity page and this all land there - and
            # accepting is HIS ruling, so it carries an author's force.
            from . import review as _review
            got = _review.refile_fact(con, p["target_id"],
                                      world_id=p["world_id"], by="author")
            if got.get("error"):
                con.execute("UPDATE proposals SET status='rejected' "
                            "WHERE id=?", (proposal_id,))
                con.commit()
                return got["error"]
            # The fact is gone, so any other pending question about it is
            # unrulable - closed here rather than left pointing at nothing,
            # exactly as the delete ruling does above.
            con.execute(
                "UPDATE proposals SET status='rejected' WHERE "
                "status='pending' AND target_kind='fact' AND target_id=? "
                "AND id != ?", (p["target_id"], proposal_id))
        elif p["target_kind"] == "fact" and p["action"] == "obsolete":
            con.execute("UPDATE facts SET status='obsolete' WHERE id=?",
                        (p["target_id"],))
        elif p["target_kind"] == "fact" and p["action"] == "dedup":
            # target = the computed keeper, proposed = every member id. The
            # author's pick survives; every other member of the group retires,
            # however many there are.
            ids = [int(i) for i in str(p["proposed"]).split(",")
                   if i.strip().isdigit()] or [p["target_id"]]
            picked = ({int(k) for k in keep} if isinstance(keep, (list, tuple, set))
                      else {int(keep)} if keep is not None else set())
            chosen = [i for i in ids if i in picked] or [p["target_id"]]
            retire = [i for i in ids if i not in chosen]
            if retire:
                q = ",".join("?" * len(retire))
                con.execute(
                    f"UPDATE facts SET status='obsolete' WHERE id IN ({q})",
                    retire)
            # Keeping several means the author judged them distinct: remember
            # it, or the sweep regroups them and asks again forever.
            if len(chosen) > 1:
                remember_coexist(con, chosen)
            if send_to:
                dest = con.execute(
                    "SELECT id FROM entities WHERE id=? AND world_id=? "
                    "AND status != 'obsolete'",
                    (send_to, p["world_id"])).fetchone()
                if dest:
                    q = ",".join("?" * len(chosen))
                    con.execute(
                        f"UPDATE facts SET entity_id=? WHERE id IN ({q})",
                        (dest["id"], *chosen))
                    _stub_refresh(con, dest["id"])
        elif p["target_kind"] == "fact" and p["action"] == "move":
            # proposed = the guessed destination; the author's own pick from
            # the card's picker (send_to) overrides it — a guess is a guess.
            dest = None
            if send_to:
                dest = con.execute(
                    "SELECT id FROM entities WHERE id=? AND world_id=? AND "
                    "status != 'obsolete'",
                    (send_to, p["world_id"])).fetchone()
            if dest is None and str(p["proposed"]).isdigit():
                dest = con.execute(
                    "SELECT id FROM entities WHERE id=? AND status != "
                    "'obsolete'", (int(p["proposed"]),)).fetchone()
            if dest:
                con.execute("UPDATE facts SET entity_id=? WHERE id=?",
                            (dest["id"], p["target_id"]))
                _stub_refresh(con, dest["id"])
            else:
                con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                            (proposal_id,))
                con.commit()
                return "The destination entity no longer exists."
        elif p["target_kind"] == "fact" and p["action"] == "update":
            con.execute("UPDATE facts SET statement=? WHERE id=?",
                        (p["proposed"], p["target_id"]))
        elif p["target_kind"] == "summary" and p["action"] == "update":
            con.execute("UPDATE entities SET summary=? WHERE id=?",
                        (p["proposed"], p["target_id"]))
        elif p["target_kind"] == "thread" and p["action"] == "update":
            try:
                data = json.loads(p["proposed"])
            except ValueError:
                data = {}
            # The NARRATIVE axis. Older proposals spelled it `status`, which
            # is now the lifecycle column, so accept either key and write the
            # one that means what the proposal meant.
            state = data.get("thread_state", data.get("status"))
            if state in ("open", "paid_off", "abandoned"):
                con.execute(
                    "UPDATE threads SET thread_state=?, resolved_chapter=? WHERE id=?",
                    (state, data.get("resolved_chapter"), p["target_id"]))
                # AND WHAT IT ANSWERED. His ruling of 2026-09-01, filed
                # settled-and-unbuilt since: a thread is a question ASKED and
                # a question ANSWERED, and until now closing one wrote a
                # state flag that said a question had been settled without
                # ever saying what it was settled WITH. Only written where
                # the proposal carries one, so an older proposal - or a close
                # he makes by hand - leaves whatever is already there.
                if (data.get("answer") or "").strip():
                    con.execute("UPDATE threads SET answer=? WHERE id=?",
                                (data["answer"].strip(), p["target_id"]))
                # THE PAYOFF SENTENCE IS EVIDENCE, so it is stored where all
                # the other evidence lives (plan 8). `role='payoff'` is what
                # lets the queue card show the plant and the payoff side by
                # side — without it a thread's citations are an undifferentiated
                # list and the one line that answers the question is
                # indistinguishable from the lines that asked it.
                #
                # Applied HERE rather than in `threadcheck` because this is
                # the one implementation of what accepting a proposal means:
                # a close he clicks and a close the model made on Everything
                # must record the same thing, and a second writer with its own
                # rules is finding 12a exactly.
                #
                # `payoff_cited_by` travels with it because the two closes
                # know different things: the payoff pass POINTED at a line
                # and read it, while a chapter-level close named a thread
                # number and Python guessed which line answered it. `rarity`
                # is the word for a guess and `confidence` scores it at
                # nothing, so the card can show the line without the record
                # claiming anybody read it.
                if state == "paid_off" and data.get("payoff_sentence"):
                    from . import anchors as _anchors
                    _anchors.cite(con, "thread", p["target_id"],
                                  int(data["payoff_sentence"]),
                                  cited_by=data.get("payoff_cited_by",
                                                    "model"),
                                  role="payoff")
        elif p["target_kind"] == "group" and p["action"] == "update":
            # THE GROUPS PASS (plan 9.1). Written here rather than in
            # `grouppass` because this is the one implementation of what
            # accepting a proposal means — a ruling he clicks and one the
            # model made on Everything must do the same thing, and a second
            # writer with its own rules is finding 12a exactly.
            try:
                data = json.loads(p["proposed"])
            except ValueError:
                data = {}
            gid = p["target_id"]
            if data.get("dismiss"):
                # NOT DELETED. `dismissed` is what stops `grouping.sync_groups`
                # rebuilding the same cluster on the next sweep, so it is
                # both the gentler answer and the only one that STAYS.
                con.execute("UPDATE groups SET status='dismissed' WHERE id=?",
                            (gid,))
            else:
                if data.get("name"):
                    con.execute("UPDATE groups SET name=? WHERE id=?",
                                (data["name"], gid))
                if data.get("summary"):
                    con.execute("UPDATE groups SET summary=? WHERE id=?",
                                (data["summary"], gid))
                members = data.get("members")
                if isinstance(members, list) and members:
                    marks = ",".join("?" * len(members))
                    con.execute(
                        f"DELETE FROM group_members WHERE group_id=? AND "
                        f"entity_id NOT IN ({marks})", (gid, *members))
                    # `manual_members` because a RULED membership is not a
                    # mechanical one any more: without it the next
                    # `sync_groups` would put back exactly the people this
                    # ruling took out.
                    con.execute("UPDATE groups SET manual_members=1 "
                                "WHERE id=?", (gid,))
                if data.get("same_as"):
                    # THE CLUSTER AND THE FACTION ARE ONE THING. The faction
                    # entity is the survivor — it has a name, a type, facts
                    # and citations, where a cluster has a membership list —
                    # so the group takes its name and joins it, and the
                    # entity is added as a member of its own group so the
                    # page can be reached from either.
                    ent = con.execute(
                        "SELECT name FROM entities WHERE id=?",
                        (data["same_as"],)).fetchone()
                    if ent:
                        con.execute("UPDATE groups SET name=?, kind='affiliation' "
                                    "WHERE id=?", (ent["name"], gid))
                        con.execute(
                            "INSERT OR IGNORE INTO group_members "
                            "(group_id, entity_id) VALUES (?,?)",
                            (gid, data["same_as"]))
        elif p["target_kind"] == "thread" and p["action"] == "invalid":
            # NOT DELETED. `obsolete` is the lifecycle's own word for "not
            # current, and the evidence is kept" - the same reasoning as the
            # oversight sweep's throw. A model said this was never a plot
            # question; that is worth acting on, not worth destroying over.
            con.execute("UPDATE threads SET status='obsolete' WHERE id=?",
                        (p["target_id"],))
        elif p["target_kind"] == "thread" and p["action"] == "merge":
            keep = int(p["proposed"]) if str(p["proposed"]).isdigit() else 0
            if con.execute("SELECT 1 FROM threads WHERE id=?",
                           (keep,)).fetchone():
                # THE EVIDENCE MOVES WITH IT. The later thread's citations
                # become the survivor's - that is what makes this a merge
                # rather than a deletion with extra steps - and the survivor
                # keeps the earlier planting, because earliest wins here as it
                # does at the door.
                con.execute(
                    "UPDATE OR IGNORE citations SET target_id=? WHERE "
                    "target_kind='thread' AND target_id=?",
                    (keep, p["target_id"]))
                con.execute("DELETE FROM citations WHERE target_kind='thread' "
                            "AND target_id=?", (p["target_id"],))
                con.execute("UPDATE threads SET status='obsolete' WHERE id=?",
                            (p["target_id"],))
            else:
                con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                            (proposal_id,))
                con.commit()
                return "The thread this would fold into no longer exists."
        elif p["target_kind"] == "thread" and p["action"] == "sharpen":
            # THE SAME SHAPE GUARDS THE DOOR APPLIES, because this IS a door.
            # `intake.take_threads` refuses a compound or over-long question -
            # and then a sharpen wrote one straight into the row, past every
            # check, because nothing here knew the rules existed. On a real
            # 48-chapter run 47 sharpens were accepted and five of them turned
            # a clean single question INTO a compound one; on `thread_apply:
            # auto` that lands unread.
            #
            # ONE DOOR MEANS ONE DOOR. A second write path with its own
            # (absent) rules is the bug, not the wording.
            #
            # ALL FOUR OF THE DOOR'S RULES, NOT TWO (2026-09-06). This ran
            # `_compound` and `_thread_too_long` and stopped there, so the two
            # SHAPE rules - the ones `_shape_note` marks a reread line with -
            # were checked on a new thread and not on a rewrite of an old one.
            # The 24B run walked straight through the gap: it sharpened "Will
            # Hope become comfortable around Utarou or remain fearful of his
            # intense interest?" - a fate, the keepable kind - into "How will
            # Hope's relationship with Utarou DEVELOP", which is the
            # interpretive kind, and it landed on `thread_apply: auto`.
            #
            # ONLY WHERE THE REWRITE MAKES IT WORSE. A sharpen that trips a
            # cue the current wording already trips is still an improvement in
            # every other respect, and refusing it would pin a bad thread to
            # its first draft. What is refused is a rewrite that ADDS a fault.
            from . import intake
            wording = intake.split_question((p["proposed"] or "").strip())
            bad = intake._compound(wording) or intake._thread_too_long(wording)
            if not bad:
                now = con.execute("SELECT description FROM threads WHERE id=?",
                                  (p["target_id"],)).fetchone()
                was = (now["description"] if now else "") or ""
                for rule in (intake._interpretive, intake._orphan):
                    if rule(wording) and not rule(was):
                        bad = rule(wording)
                        break
            if bad:
                con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                            (proposal_id,))
                con.commit()
                return f"That wording is not an improvement: {bad}."
            if wording:
                con.execute("UPDATE threads SET description=? WHERE id=?",
                            (wording, p["target_id"]))
        elif p["target_kind"] == "alias":
            # THE ALIAS INTERROGATION'S VERDICTS. Every one is an action the
            # app already had a button for - `scope`, `misspelling`, the
            # entity a row hangs off, and removal - so accepting a card does
            # exactly what he would have done by hand.
            if p["action"] == "situational":
                con.execute("UPDATE aliases SET scope='situational' WHERE id=?",
                            (p["target_id"],))
            elif p["action"] == "misspelling":
                con.execute("UPDATE aliases SET misspelling=1 WHERE id=?",
                            (p["target_id"],))
            elif p["action"] == "reassign":
                dest = int(p["proposed"]) if str(p["proposed"]).isdigit() else 0
                if con.execute("SELECT 1 FROM entities WHERE id=?",
                               (dest,)).fetchone():
                    con.execute("UPDATE OR IGNORE aliases SET entity_id=? "
                                "WHERE id=?", (dest, p["target_id"]))
                else:
                    con.execute(
                        "UPDATE proposals SET status='rejected' WHERE id=?",
                        (proposal_id,))
                    con.commit()
                    return "That entity no longer exists."
            elif p["action"] == "drop":
                con.execute("DELETE FROM aliases WHERE id=?", (p["target_id"],))
        elif (p["target_kind"] == "entity"
                and p["action"] in ("debut", "retire_after")):
            # AN ENTITY'S ACTIVE LIFE, proposed mechanically from where the
            # book actually mentions it. Two nullable columns: accepting sets
            # one, and clearing it later puts the world back exactly as it
            # was - which is why the second look counts this as reversible.
            column = ("debut_chapter" if p["action"] == "debut"
                      else "retired_after_chapter")
            chapter = int(p["proposed"]) if str(p["proposed"]).isdigit() else 0
            if con.execute("SELECT 1 FROM chapters WHERE id=?",
                           (chapter,)).fetchone():
                con.execute(f"UPDATE entities SET {column}=? WHERE id=?",
                            (chapter, p["target_id"]))
            else:
                con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                            (proposal_id,))
                con.commit()
                return "That chapter is no longer in this world."
        elif p["target_kind"] == "entity" and p["action"] == "retype":
            # Only into a type this world actually has — a type deleted
            # since the sweep must not resurrect itself as a bare string.
            from .web import TYPE_ORDER
            ok = p["proposed"] in TYPE_ORDER or con.execute(
                "SELECT 1 FROM entity_types WHERE world_id=? AND key=?",
                (p["world_id"], p["proposed"])).fetchone()
            if ok:
                con.execute("UPDATE entities SET type=? WHERE id=?",
                            (p["proposed"], p["target_id"]))
            else:
                con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                            (proposal_id,))
                con.commit()
                return f"The {p['proposed']} type no longer exists."
        elif p["target_kind"] == "relationship":
            # THE THIRD DEAD BRANCH, and the last of the 2026-08-31 audit's
            # three. `pending` has RENDERED relationship proposals since it
            # was written and `resolve` had no branch for any action on one,
            # so accepting fell through every condition, changed nothing, and
            # then marked the proposal accepted. Exactly the fault fixed for
            # threads in finding 12a - a card that says it did something and
            # did not - surviving on another kind.
            #
            # `update` rewrites the note; `invalid` retires the row rather
            # than deleting it, the same shape `thread`+`invalid` takes,
            # because the evidence is worth keeping and a relationship is
            # cited like anything else.
            if p["action"] == "update":
                con.execute("UPDATE relationships SET note=? WHERE id=?",
                            (p["proposed"], p["target_id"]))
            elif p["action"] == "invalid":
                con.execute("UPDATE relationships SET status='obsolete' "
                            "WHERE id=?", (p["target_id"],))
            else:
                con.execute("UPDATE proposals SET status='rejected' WHERE id=?",
                            (proposal_id,))
                con.commit()
                return (f"“{p['action']}” is not something a relationship "
                        "proposal can do.")
    if not accept and p["target_kind"] == "fact" and p["action"] == "dedup":
        # Rejecting a duplicate group says "these are all distinct" — the
        # strongest possible ruling, so it must stick.
        ids = [int(i) for i in str(p["proposed"]).split(",") if i.strip().isdigit()]
        if len(ids) > 1:
            q = ",".join("?" * len(ids))
            remember_coexist(con, [r["id"] for r in con.execute(
                f"SELECT id FROM facts WHERE id IN ({q}) AND status='canon'",
                ids).fetchall()])
    con.execute("UPDATE proposals SET status=? WHERE id=?",
                ("accepted" if accept else "rejected", proposal_id))
    con.commit()
    return "Proposal accepted." if accept else "Proposal rejected."


def resolve_many(con: sqlite3.Connection, ids: list[int],
                 ruling: str = "accept",
                 keeps: dict[int, list[int]] | None = None,
                 sendtos: dict[int, int] | None = None) -> str:
    """Bulk ruling from the Queue's checkboxes. `keeps` carries each dedup
    group's picked survivors ({proposal_id: [fact_id, ...]}) and `sendtos` its
    optional destination entity — those fields post with the bulk form, so a
    hand-picked ruling holds in bulk too.

    A bulk DELETE skips anything it cannot delete rather than failing the
    batch, and the count says how many it actually took, so a mixed selection
    reports honestly instead of implying it threw away more than it did."""
    done = sum(1 for pid in ids
               if resolve(con, pid, ruling,
                          keep=(keeps or {}).get(pid),
                          send_to=(sendtos or {}).get(pid))
               in ("Proposal accepted.", "Proposal rejected.", "Fact deleted."))
    verb = {"accept": "accepted", "reject": "rejected"}.get(ruling, "deleted")
    noun = "fact" if ruling == "delete" else "proposal"
    return f"{done} {noun}{'' if done == 1 else 's'} {verb}."
