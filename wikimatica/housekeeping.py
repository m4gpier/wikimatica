"""Keeping the app's own house (item 7, second half).

**Nate, 2026-08-28: "we need some general backup and data management, prevent
databases from bloating and requiring manual cleanup."** So this is not a
chore anyone has to remember: it is a policy that can be seen, adjusted, and
run — and one that is safe to run without reading the fine print first.

**THE HARD RULE: a cleanup prunes MACHINERY, never the RECORD.** Facts,
entities, articles, relationships, aliases, chapters, events, notes and
threads are what the author has spent months building and what the LLM has
spent money extracting. Nothing here can touch them, and that is enforced by
an ALLOWLIST rather than by care: `PRUNABLE` names every table this module
may delete from, and a test asserts the record's tables are absent from it. A
future edit that adds `facts` to a query fails the suite rather than a user's
world.

What is machinery: the token ledger, run history, the digest caches, the
mention index, resolved proposals, orphan rows left by past deletions, and
the per-call log files on disk. All of it is either regenerable, or history
whose value decays — which is precisely what makes it prunable and the record
not.

MEASURED on his own database, 2026-08-28: 4.2 MB after 711 calls and one
finished world, with 798 token_log rows, 659 run_events and 301 call-log
files. Not alarming yet, which is exactly why the policy should exist before
it is urgent.
"""
import time
from pathlib import Path

from . import db, snapshots

# EVERY table this module may delete from. Adding one here is a deliberate
# act; anything absent cannot be pruned by any code path below.
PRUNABLE = frozenset({
    "token_log", "runs", "run_events", "scene_digests", "fact_digests",
    "mentions", "proposals", "dedup_ok", "spinoff_proposals", "tombstones",
})

# The record. Named explicitly so the guarantee is testable rather than
# implied by the absence of a name from the set above.
PROTECTED = frozenset({
    "facts", "entities", "pages", "chapters", "aliases", "relationships",
    "events", "notes", "threads", "worlds", "stories", "works", "groups",
    "group_members", "settings", "entity_types", "flags", "reader_model",
})

POLICY = {
    # Days of finished run history to keep. The rolling budget window is
    # hours, so older rows are history rather than accounting.
    "prune_runs_days": 90,
    # ...but never fewer than this many runs, however old, so a quiet month
    # does not erase the trail entirely.
    "prune_runs_min": 25,
    "prune_tokens_days": 180,
    # Per-call logs on disk. The biggest count and the least durable value:
    # they exist to debug a run that just happened.
    "prune_call_logs_days": 30,
    "prune_backups_keep": 10,
}


def _guard(table: str) -> str:
    """Nothing reaches SQL without passing this."""
    if table in PROTECTED or table not in PRUNABLE:
        raise ValueError(
            f"{table!r} is not prunable. A cleanup removes machinery — logs, "
            f"digests, counters — and never the record.")
    return table


def policy(con) -> dict:
    out = {}
    for k, default in POLICY.items():
        try:
            out[k] = int(db.get_setting(con, k) or default)
        except (TypeError, ValueError):
            out[k] = default
    return out


def _n(con, sql, args=()) -> int:
    try:
        return con.execute(sql, args).fetchone()[0]
    except Exception:
        return 0


def survey(con, pol: dict | None = None) -> dict:
    """What a cleanup would remove, counted, WITHOUT removing anything.

    The author sees this before pressing anything: "prevent databases from
    bloating" is only trustworthy if it can be inspected first."""
    p = pol or policy(con)
    now = time.time()
    run_cut = now - p["prune_runs_days"] * 86400
    tok_cut = now - p["prune_tokens_days"] * 86400

    # Runs old enough to drop, minus the floor that always survives.
    keep_ids = [r[0] for r in con.execute(
        "SELECT id FROM runs ORDER BY id DESC LIMIT ?",
        (p["prune_runs_min"],)).fetchall()]
    q = ",".join("?" * len(keep_ids)) or "0"
    old_runs = _n(con,
                  f"SELECT COUNT(*) FROM runs WHERE status != 'running' "
                  f"AND created_at < ? AND id NOT IN ({q})",
                  (run_cut, *keep_ids))

    items = [
        {"key": "runs", "label": "finished runs and their steps",
         "n": old_runs,
         "why": f"older than {p['prune_runs_days']} days; the most recent "
                f"{p['prune_runs_min']} are always kept"},
        {"key": "token_log", "label": "token ledger entries",
         "n": _n(con, "SELECT COUNT(*) FROM token_log WHERE created_at < ?", (tok_cut,)),
         "why": f"older than {p['prune_tokens_days']} days. The budget window "
                f"is measured in hours, so these are history, not accounting"},
        {"key": "digests", "label": "cached scene and fact digests",
         "n": _n(con, "SELECT COUNT(*) FROM scene_digests WHERE entity_id NOT IN "
                      "(SELECT id FROM entities)")
              + _n(con, "SELECT COUNT(*) FROM fact_digests WHERE entity_id NOT IN "
                        "(SELECT id FROM entities)"),
         "why": "belonging to entities that no longer exist. Digests are a "
                "cache and are remade on demand"},
        {"key": "mentions", "label": "mention-index rows",
         "n": _n(con, "SELECT COUNT(*) FROM mentions WHERE entity_id NOT IN "
                      "(SELECT id FROM entities) OR chapter_id NOT IN "
                      "(SELECT id FROM chapters)"),
         "why": "pointing at an entity or chapter that is gone. The index is "
                "rebuilt by any scan"},
        {"key": "proposals", "label": "settled proposals",
         "n": _n(con, "SELECT COUNT(*) FROM proposals WHERE status != 'pending' "
                      "AND created_at < ?", (run_cut,)),
         "why": "already accepted or rejected, and older than the run window. "
                "Pending ones are never touched"},
        {"key": "orphans", "label": "orphan rows from past deletions",
         "n": _n(con, "SELECT COUNT(*) FROM dedup_ok WHERE fact_a NOT IN "
                      "(SELECT id FROM facts) OR fact_b NOT IN "
                      "(SELECT id FROM facts)")
              + _n(con, "SELECT COUNT(*) FROM spinoff_proposals WHERE "
                        "entity_id NOT IN (SELECT id FROM entities)"),
         "why": "left behind pointing at things that were deleted"},
    ]

    logs = call_log_survey(p)
    items.append({"key": "call_logs", "label": "per-call log files on disk",
                  "n": logs["n"],
                  "why": f"older than {p['prune_call_logs_days']} days "
                         f"({logs['mb']} MB). They exist to debug a run that "
                         f"has just happened"})
    return {"policy": p, "items": items,
            "total": sum(i["n"] for i in items),
            "db_mb": round(db.DB_PATH.stat().st_size / 1e6, 1)
            if db.DB_PATH.is_file() else 0}


def call_log_survey(p: dict) -> dict:
    from .ai import LOG_DIR

    cut = time.time() - p["prune_call_logs_days"] * 86400
    old = [f for f in LOG_DIR.glob("*.json")
           if f.stat().st_mtime < cut] if LOG_DIR.is_dir() else []
    return {"n": len(old), "mb": round(sum(f.stat().st_size for f in old) / 1e6, 1),
            "files": old}


def prune(con) -> dict:
    """Do it. Machinery only, and a snapshot first — this is not destructive
    to the record by construction, but "by construction" is a claim, and a
    backup is a fact."""
    p = policy(con)
    before = survey(con, p)
    safety = db.backup("before-cleanup")
    removed = {}

    keep_ids = [r[0] for r in con.execute(
        "SELECT id FROM runs ORDER BY id DESC LIMIT ?",
        (p["prune_runs_min"],)).fetchall()]
    q = ",".join("?" * len(keep_ids)) or "0"
    cut = time.time() - p["prune_runs_days"] * 86400
    doomed = [r[0] for r in con.execute(
        f"SELECT id FROM runs WHERE status != 'running' AND created_at < ? "
        f"AND id NOT IN ({q})", (cut, *keep_ids)).fetchall()]
    if doomed:
        rq = ",".join("?" * len(doomed))
        # run_events and token_log reference runs, so they go first or the
        # foreign key aborts the delete — the same ordering the world delete
        # already learned.
        for table in ("run_events", "token_log"):
            removed[table] = con.execute(
                f"DELETE FROM {_guard(table)} WHERE run_id IN ({rq})",
                doomed).rowcount
        removed["runs"] = con.execute(
            f"DELETE FROM {_guard('runs')} WHERE id IN ({rq})", doomed).rowcount

    tok_cut = time.time() - p["prune_tokens_days"] * 86400
    removed["token_log"] = removed.get("token_log", 0) + con.execute(
        f"DELETE FROM {_guard('token_log')} WHERE created_at < ?", (tok_cut,)).rowcount

    for table in ("scene_digests", "fact_digests"):
        removed[table] = con.execute(
            f"DELETE FROM {_guard(table)} WHERE entity_id NOT IN "
            "(SELECT id FROM entities)").rowcount
    removed["mentions"] = con.execute(
        f"DELETE FROM {_guard('mentions')} WHERE entity_id NOT IN "
        "(SELECT id FROM entities) OR chapter_id NOT IN "
        "(SELECT id FROM chapters)").rowcount
    removed["proposals"] = con.execute(
        f"DELETE FROM {_guard('proposals')} WHERE status != 'pending' "
        "AND created_at < ?", (cut,)).rowcount
    removed["dedup_ok"] = con.execute(
        f"DELETE FROM {_guard('dedup_ok')} WHERE fact_a NOT IN "
        "(SELECT id FROM facts) OR fact_b NOT IN (SELECT id FROM facts)"
    ).rowcount
    removed["spinoff_proposals"] = con.execute(
        f"DELETE FROM {_guard('spinoff_proposals')} WHERE entity_id NOT IN "
        "(SELECT id FROM entities)").rowcount
    con.commit()

    files = call_log_survey(p)["files"]
    for f in files:
        try:
            f.unlink()
        except OSError:
            pass
    removed["call_log_files"] = len(files)

    # Snapshots need no trimming here. This function takes one at the top,
    # and db.backup() applies `prune_backups_keep` every time it takes one —
    # so the folder is already at the policy by the time we reach this line.
    # Trimming again would be a branch no test could ever reach.

    # VACUUM outside a transaction, so the file actually shrinks rather than
    # keeping the freed pages. This is the part the author can see.
    try:
        con.isolation_level = None
        con.execute("VACUUM")
    except Exception:
        pass
    finally:
        con.isolation_level = ""

    after_mb = round(db.DB_PATH.stat().st_size / 1e6, 1) \
        if db.DB_PATH.is_file() else 0
    return {"removed": {k: v for k, v in removed.items() if v},
            "safety": safety.name if safety else None,
            "before_mb": before["db_mb"], "after_mb": after_mb}
