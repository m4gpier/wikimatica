"""Snapshots, and the way back in (item 7).

`db.backup()` has always taken a timestamped copy at every start, and
`backup_zip()` could hand one to the author. **There was no path back in.**
When a consolidation pass retired 77 of a 124-fact protagonist, recovery took
a developer, sqlite, the 13:33:21 snapshot and a canon-then/obsolete-now diff.
A writer on their own would have lost the record and never known which 77.

THREE RULES, all of them his:

- **Restore is PER-WORLD.** Whole-database would be simpler and is not what
  someone with two worlds and one wrecked world wants.
- **It says exactly what it will replace, before it does it.** A restore that
  surprises you is a second disaster.
- **A snapshot is taken BEFORE the restore**, so restoring is itself undoable.
  The one operation nobody expects to need undoing is the one you reach for
  when already panicking.

**WHAT A RESTORE COVERS, and why it stops there:** the world's WIKI DATA —
everything the extraction and the author built, which is exactly the set
`_wipe_wiki_data` deletes. Manuscripts, chapters, stories and works are NOT
restored: they come from files on disk that Wikimatica does not own, and a
restore that rolled them back would put the wiki out of step with the writing.
The record is what gets damaged and the record is what comes back.
"""
import re
import shutil
import sqlite3
import time
from pathlib import Path

from . import db

# Wiki-data tables, in the order a restore must fill them: parents first, so
# a foreign key is never dangling mid-copy. Each entry says how to select that
# world's rows out of an attached snapshot.
#
# This mirrors `library._wipe_wiki_data` deliberately. If a table is added
# there and not here, restore silently drops it — which is why the test walks
# both and compares.
SCOPED = [
    ("entities", "world_id = ?"),
    ("aliases", "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("facts", "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("mentions", "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("relationships",
     "entity_a IN (SELECT id FROM {src}.entities WHERE world_id = ?) "
     "OR entity_b IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("pages", "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("scene_digests", "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("fact_digests", "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("groups", "world_id = ?"),
    ("group_members",
     "group_id IN (SELECT id FROM {src}.groups WHERE world_id = ?)"),
    ("proposals", "world_id = ?"),
    ("flags", "world_id = ?"),
    ("notes", "world_id = ?"),
    ("tombstones", "world_id = ?"),
    ("term_ignores", "world_id = ?"),
    # The rejection memory joined `_wipe_wiki_data` on 2026-08-31, so it has
    # to be carried here too or a restore would hand back a world that has
    # forgotten every claim he turned away - and the next scan would put all
    # of them to him again, which is the exact friction the memory exists to
    # remove. The test that walks both lists is what caught this.
    ("rejections", "world_id = ?"),
    # THE REBUILT RECORD. `_wipe_wiki_data` clears these now, so a snapshot
    # that did not carry them would restore a world with its facts but no
    # evidence for any of them - and `scan.deltas` calls a chapter NEW when
    # nothing cites it, so the restored world would offer to rescan itself.
    # The chapter subquery is the scope: citations and sentences belong to a
    # world through the chapters they point at.
    ("citations",
     "source_kind = 'chapter' AND source_id IN (SELECT c.id FROM "
     "{src}.chapters c JOIN {src}.works w ON c.work_id = w.id "
     "JOIN {src}.stories s ON w.story_id = s.id WHERE s.world_id = ?)"),
    ("sentences",
     "source_kind = 'chapter' AND source_id IN (SELECT c.id FROM "
     "{src}.chapters c JOIN {src}.works w ON c.work_id = w.id "
     "JOIN {src}.stories s ON w.story_id = s.id WHERE s.world_id = ?)"),
    ("derivations",
     "fact_id IN (SELECT f.id FROM {src}.facts f JOIN {src}.entities e "
     "ON f.entity_id = e.id WHERE e.world_id = ?)"),
    ("page_sections",
     "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("review_actions", "world_id = ?"),
    ("review_skips",
     "target_id IN (SELECT f.id FROM {src}.facts f JOIN {src}.entities e "
     "ON f.entity_id = e.id WHERE e.world_id = ?)"),
    ("dedup_ok",
     "fact_a IN (SELECT f.id FROM {src}.facts f JOIN {src}.entities e "
     "ON f.entity_id = e.id WHERE e.world_id = ?)"),
    # Lazily created tables (2026-12-19): kept in step with _wipe_wiki_data.
    ("section_owned",
     "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("infobox_views",
     "entity_id IN (SELECT id FROM {src}.entities WHERE world_id = ?)"),
    ("name_rulings", "world_id = ?"),
    ("entity_merges", "world_id = ?"),
    ("entity_separate", "world_id = ?"),
]

_STAMP = re.compile(r"wikimatica-(\d{8})-(\d{6})(?:-([\w-]+))?\.db$")

# The app was called autowiki before it was called Wikimatica, and snapshots
# taken under the old name are still real snapshots of real worlds. They were
# invisible to every glob here, which meant a folder could sit on tens of
# megabytes that nothing listed, counted or offered to remove.
PATTERNS = ("wikimatica-*.db", "autowiki-*.db")

# SQLite leaves a -wal and a -shm beside a database it has opened. They belong
# to the snapshot, so they go when it goes; without this they accumulate for
# every backup ever pruned, which is the leak this folder actually had.
SIDECARS = ("-wal", "-shm")


def _kin(p: Path) -> list:
    """A snapshot's file and its sidecars, whichever of them exist."""
    return [f for f in [p] + [p.with_name(p.name + s) for s in SIDECARS]
            if f.exists()]


def _all() -> list:
    out = []
    for pat in PATTERNS:
        out.extend(folder().glob(pat))
    return out


def folder() -> Path:
    return db.DB_PATH.parent / "backups"


def _open(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _count(con, table: str, where: str, args) -> int:
    try:
        return con.execute(
            f"SELECT COUNT(*) c FROM {table} WHERE {where}", args).fetchone()["c"]
    except sqlite3.Error:
        return 0


def listing() -> list[dict]:
    """Every snapshot on disk, newest first, with enough to choose between
    them: when it was taken, how big it is, and WHAT THE APP HAD JUST DONE —
    read out of the snapshot's own last run, because "the 13:33 one" means
    nothing and "the one from just before the big refine" means everything."""
    out = []
    # mtime, for the same reason db.backup() prunes by it: a label after
    # the second-resolution stamp makes a name sort disagree with the
    # order things actually happened in, and "newest first" is the whole
    # contract of this listing.
    for p in sorted(_all(), key=lambda f: f.stat().st_mtime, reverse=True):
        m = _STAMP.search(p.name)
        when = p.stat().st_mtime
        row = {"path": str(p), "name": p.name, "when": when,
               "size_mb": round(p.stat().st_size / 1e6, 1), "worlds": [],
               "last_run": None, "readable": True,
               "label": (m.group(3) or "") if m else ""}
        if m:
            try:
                row["when"] = time.mktime(time.strptime(
                    m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
            except ValueError:
                pass
        con = None
        try:
            con = _open(p)
            r = con.execute(
                "SELECT r.id, r.kind, r.status, r.created_at, w.name AS world "
                "FROM runs r LEFT JOIN worlds w ON w.id = r.world_id "
                "ORDER BY r.id DESC LIMIT 1").fetchone()
            if r:
                row["last_run"] = dict(r)
            for w in con.execute("SELECT id, name FROM worlds ORDER BY name"):
                row["worlds"].append({
                    "id": w["id"], "name": w["name"],
                    "entities": _count(con, "entities", "world_id = ?", (w["id"],)),
                    "facts": _count(
                        con, "facts",
                        "entity_id IN (SELECT id FROM entities WHERE world_id = ?)",
                        (w["id"],)),
                })
        except sqlite3.Error as e:
            # A truncated or half-written snapshot must not break the list the
            # author is using to recover.
            row["readable"] = False
            row["error"] = str(e)[:120]
        finally:
            # ALWAYS, and this is not tidiness. On Windows an open handle
            # keeps the file locked, so a connection leaked here made the
            # snapshot undeletable — and the ones that leaked were the
            # unreadable ones, which are exactly the ones worth removing.
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
        out.append(row)
    return out


def preview(con, snapshot: Path, world_id: int) -> dict:
    """What a restore would replace, counted on both sides, BEFORE anything
    happens. His rule: a restore names precisely what it will do first."""
    snap = _open(snapshot)
    world = snap.execute("SELECT id, name FROM worlds WHERE id = ?",
                         (world_id,)).fetchone()
    out = {"world": dict(world) if world else None, "rows": [], "blockers": []}
    if not world:
        out["blockers"].append(
            "That world is not in this snapshot, so there is nothing to "
            "restore from it.")
        snap.close()
        return out

    for table, where in SCOPED:
        n = where.count("?")
        w_snap = where.format(src="main")
        out["rows"].append({
            "table": table,
            "now": _count(con, table, w_snap, (world_id,) * n),
            "then": _count(snap, table, w_snap, (world_id,) * n),
        })

    # ID COLLISIONS. Rowids are reused after a delete, so an entity id this
    # world held in the snapshot may since have been handed to a DIFFERENT
    # world. Copying over it would silently move another world's data.
    ids = [r["id"] for r in snap.execute(
        "SELECT id FROM entities WHERE world_id = ?", (world_id,)).fetchall()]
    if ids:
        q = ",".join("?" * len(ids))
        clash = con.execute(
            f"SELECT COUNT(*) c FROM entities WHERE id IN ({q}) "
            "AND world_id != ?", (*ids, world_id)).fetchone()["c"]
        if clash:
            out["blockers"].append(
                f"{clash} entity id(s) from this snapshot now belong to a "
                "different world. Restoring would overwrite that world's "
                "entities, so it is refused.")

    # Facts point at chapters, and chapters are re-made when a manuscript is
    # re-scanned. Say how many would come back unstamped rather than failing.
    live = {r["id"] for r in con.execute("SELECT id FROM chapters")}
    orphan = sum(
        1 for r in snap.execute(
            "SELECT chapter_id FROM facts WHERE chapter_id IS NOT NULL AND "
            "entity_id IN (SELECT id FROM entities WHERE world_id = ?)",
            (world_id,)).fetchall() if r["chapter_id"] not in live)
    out["orphan_facts"] = orphan
    snap.close()
    return out


def restore_world(con, snapshot: Path, world_id: int) -> dict:
    """Put a world's record back as it was. Caller has already confirmed.

    A snapshot is taken first, unconditionally: this is the operation reached
    for while panicking, and it is the one that most needs to be undoable."""
    plan = preview(con, snapshot, world_id)
    if plan["blockers"]:
        return {"ok": False, "blockers": plan["blockers"]}

    # Labelled so it can never collide with the snapshot being restored
    # FROM: same-second names would otherwise overwrite the good copy
    # with the damaged one, and the restore would put the damage back.
    safety = db.backup("before-restore")
    from .routers.library import _wipe_wiki_data

    con.execute("PRAGMA foreign_keys = OFF")     # mid-copy FKs are transient
    try:
        _wipe_wiki_data(con, world_id)
        con.execute("ATTACH DATABASE ? AS snap", (str(snapshot),))
        copied = {}
        for table, where in SCOPED:
            if not con.execute(
                "SELECT 1 FROM snap.sqlite_master WHERE type='table' "
                "AND name=?", (table,)).fetchone():
                continue
            if not con.execute(
                "SELECT 1 FROM main.sqlite_master WHERE type='table' "
                "AND name=?", (table,)).fetchone():
                ddl = con.execute(
                    "SELECT sql FROM snap.sqlite_master WHERE type='table' "
                    "AND name=?", (table,)).fetchone()
                if ddl and ddl["sql"]:
                    con.execute(ddl["sql"])
                else:
                    continue
            snap_cols = {c["name"] for c in con.execute(
                f"PRAGMA snap.table_info({table})").fetchall()}
            cols = [c["name"] for c in con.execute(
                f"PRAGMA main.table_info({table})").fetchall()
                if c["name"] in snap_cols]
            if not cols:
                continue
            names = ", ".join(cols)
            n = where.count("?")
            cur = con.execute(
                f"INSERT INTO main.{table} ({names}) SELECT {names} "
                f"FROM snap.{table} WHERE {where.format(src='snap')}",
                (world_id,) * n)
            copied[table] = cur.rowcount
        # SQLite refuses to DETACH while a transaction is open, and the
        # INSERT...SELECTs above opened one. Commit the copy first: the wipe
        # and the copy land together either way, which is the transaction
        # boundary that matters.
        con.commit()
        con.execute("DETACH DATABASE snap")
        # A fact whose chapter was re-ingested since points at a row that is
        # gone. Unstamp it rather than refusing the whole restore: an
        # unstamped fact is recoverable, a lost one is not.
        con.execute(
            "UPDATE facts SET chapter_id = NULL WHERE chapter_id IS NOT NULL "
            "AND chapter_id NOT IN (SELECT id FROM chapters) "
            "AND entity_id IN (SELECT id FROM entities WHERE world_id = ?)",
            (world_id,))
        con.commit()
    finally:
        con.execute("PRAGMA foreign_keys = ON")

    try:
        from . import search
        search._rebuild(con)
    except Exception:
        # Search index only. The record is back either way, and a failed
        # reindex must not make a successful restore look like a failure.
        pass
    return {"ok": True, "copied": copied,
            "safety": safety.name if safety else None,
            "orphan_facts": plan.get("orphan_facts", 0)}


# --- removing snapshots, which is the one thing here that removes safety --
#
# Everything else in this module exists to get a world BACK. This is the
# opposite, so it is deliberately not folded into the routine cleanup as a
# side effect: `trim()` is the policy doing its quiet job, and `delete()` is
# the author saying "these, now", which the UI asks about in plain words.
#
# NO SAFETY COPY IS TAKEN FIRST, and that is not an oversight: a backup taken
# to protect an operation whose whole purpose is deleting backups would be
# deleted by it, or survive it and defeat it. The confirm is the guard here.

def delete(names) -> dict:
    """Delete named snapshots. Names are matched against the listing rather
    than joined onto a path, so a name arriving on a request can only ever
    address a file this module already knows about."""
    known = {r["name"]: Path(r["path"]) for r in listing()}
    gone, missing, freed = [], [], 0
    for n in names:
        p = known.get(n)
        if not p:
            missing.append(n)
            continue
        try:
            for f in _kin(p):            # the sidecars go with it
                freed += f.stat().st_size
                f.unlink()
            gone.append(n)
        except OSError:
            missing.append(n)
    return {"deleted": gone, "missing": missing,
            "freed_mb": round(freed / 1e6, 1)}


def trim(keep: int) -> dict:
    """Keep the newest `keep` snapshots, delete the rest. What the retention
    policy does on its own; `keep` of 0 means delete all of them."""
    rows = listing()                      # already newest first
    return delete([r["name"] for r in rows[max(0, int(keep)):]])
