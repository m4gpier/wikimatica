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
TABLES = {"fact": "facts", "relationship": "relationships",
          "thread": "threads", "event": "events", "entity": "entities"}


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
            row = con.execute("SELECT description FROM threads WHERE id=?",
                              (p["target_id"],)).fetchone()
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
    """THE queue count. Every surface that shows "N in the queue" — library
    cards, the dashboard tile, the workbench button, the Todo tally — reads
    this one function, so they can never disagree again.

    It counts exactly what the Queue page can be ruled on: entities awaiting
    approval, proposals that actually RENDER (pending() drops the ones whose
    target is gone), and aliases awaiting a kind. Flags are deliberately NOT
    here: they live on Health and carry their own tallies.

    Returns {entities, proposals, aliases, total, proposal_rows} —
    proposal_rows being the rendered proposals themselves, so a caller that
    also previews them needs only this one call."""
    entities = con.execute(
        "SELECT COUNT(*) n FROM entities WHERE world_id=? "
        "AND status='pending_approval'", (world_id,)).fetchone()["n"]
    aliases = con.execute(
        "SELECT COUNT(*) n FROM aliases a JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=? AND a.approved=0 AND e.status != 'pending_approval'",
        (world_id,)).fetchone()["n"]
    rows = pending(con, world_id)
    return {"entities": entities, "proposals": len(rows), "aliases": aliases,
            "total": entities + len(rows) + aliases, "proposal_rows": rows}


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
    if accept:
        if p["target_kind"] == "fact" and p["action"] == "obsolete":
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
                    "AND status IN ('active','dormant')",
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
                    "status IN ('active','dormant')",
                    (send_to, p["world_id"])).fetchone()
            if dest is None and str(p["proposed"]).isdigit():
                dest = con.execute(
                    "SELECT id FROM entities WHERE id=? AND status IN "
                    "('active','dormant')", (int(p["proposed"]),)).fetchone()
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
            if data.get("status") in ("open", "paid_off", "abandoned"):
                con.execute(
                    "UPDATE threads SET status=?, resolved_chapter=? WHERE id=?",
                    (data["status"], data.get("resolved_chapter"),
                     p["target_id"]))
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
