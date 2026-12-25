"""Background run execution. Runs are launched by an explicit, previewed click,
then processed on a worker thread; the GUI polls the runs table for progress.
A failed chapter never blocks the rest of a run.
"""
import contextlib
import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import (ai, authority, awake, budget, call, clockfilter, continuity,
               db, extraction, mentions, pages, runlog, terminology)

log = logging.getLogger("wikimatica")


def _ended_as(exc: BaseException) -> str:
    """`stopped` or `failed`, and the difference is not cosmetic.

    HE PRESSED STOP and run 4 was recorded as `failed` with a ClaudeError and
    a stack trace - the software reporting a fault for having obeyed him. One
    exception class covered a cancel, a context refusal, a bad reply and an
    HTTP 500 alike, so no handler COULD tell them apart; `CallCancelled`
    (plan section 10) is what makes this answerable.

    A `KeyboardInterrupt` counts too: the console is the other way a person
    stops a run, and it means exactly the same thing.
    """
    from .providers import base as _pb
    if isinstance(exc, (_pb.CallCancelled, KeyboardInterrupt)):
        return "stopped"
    return "failed"


def _fail_detail(exc: BaseException) -> tuple[str, str]:
    """`(stage, last log line)` for a run that died on `exc`.

    A NAMED condition — the backend is down, the window overflowed, a
    refusal, the spend cap — is an ANSWER, not a defect: it ends the log
    with its own message and the fix (his report 2026-09-09: forgetting to
    start Ollama read as fifteen lines of stack trace, when the whole truth
    was "Ollama is not running"). Everything else keeps the full traceback,
    because a worker that vanished with only a message once lost its reason
    entirely — the CallCancelled special case in the scan worker is the
    precedent for both halves.
    """
    from .providers import base as _pb
    if isinstance(exc, (_pb.ProviderUnavailable, _pb.ProviderRefused,
                        _pb.ContextTooLong, _pb.BudgetStopped)):
        return str(exc), str(exc)
    import traceback
    return f"{type(exc).__name__}: {exc}", traceback.format_exc()[-2000:]


def _record_event(con, run_id: int, label: str, status: str, seconds: float | None,
                  input_tokens: int = 0, output_tokens: int = 0,
                  stats: dict | None = None, error: str | None = None,
                  log_file: str | None = None,
                  target: tuple[str, int] | None = None) -> None:
    """target = (kind, id) of what this event wrote — ('chapter', 12),
    ('entity', 3), ('group', 5) — so the run page links to the output."""
    kind, tid = target if target else (None, None)
    con.execute(
        "INSERT INTO run_events (run_id, label, status, seconds, input_tokens, "
        "output_tokens, stats, error, log_file, target_kind, target_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, label, status, seconds, input_tokens, output_tokens,
         json.dumps(stats or {}), error, log_file, kind, tid, time.time()))
    con.commit()

# Stop signals per run id, checked between chapters by the workers.
_STOP_EVENTS: dict[int, threading.Event] = {}


def stop_run(run_id: int) -> int:
    """Signal a run to stop and kill its in-flight model processes.
    Chapters already fully extracted are kept; interrupted ones are not
    stamped, so the next scan picks them up again. Returns processes killed."""
    ev = _STOP_EVENTS.get(run_id)
    if ev:
        ev.set()
    # Mark stopping immediately so the UI hides the STOP button on first press.
    con = db.connect()
    _update(con, run_id, stopping=True)
    con.close()
    killed = ai.kill_active(run_id)
    log.info("[run %s] STOP requested; killed %s in-flight LLM process(es)",
             run_id, killed)
    return killed


# Runs whose row `force_stop` has sealed. The abandoned worker checks nothing
# here — `_update` does, so the zombie cannot speak over the final word.
_FORCED: set[int] = set()


def force_stop(run_id: int) -> int:
    """The hard stop (his ask, 2026-09-09): the row is marked `stopped` NOW
    and the worker is ABANDONED rather than waited for.

    The ordinary Stop already kills in-flight calls and is honest about what
    it keeps; this exists for a run that is not answering it. Three moves:
    the stop event and the kill, same as Stop; the run barred from STARTING
    any new call (`base.FORCED_RUNS`, checked at the one register door every
    provider passes through); and the row sealed against the worker's own
    later writes. Whatever was mid-flight — the current chapter's unwritten
    kinds, a pass half-done — is lost; rows already committed are kept, and
    an unstampped chapter is read again next scan.
    """
    from .providers import base as _pb
    ev = _STOP_EVENTS.get(run_id)
    if ev:
        ev.set()
    _pb.FORCED_RUNS.add(run_id)
    killed = ai.kill_active(run_id)
    con = db.connect()
    try:
        _update(con, run_id, "stopped", stopping=False,
                stage="force-stopped — anything mid-flight was lost")
    finally:
        con.close()
    # AFTER the final write, so that write is the one that lands.
    _FORCED.add(run_id)
    log.info("[run %s] FORCE STOP; killed %s call(s); worker abandoned",
             run_id, killed)
    return killed


# How much of a long run's narration survives in its row.
#
# A FLAT TAIL LOSES THE MORNING. `Everything` over 48 chapters writes roughly
# 1,400 lines; keeping the last 500 means waking up to a log that starts at
# chapter 31 - and the chapter you want to see is always one that went wrong
# early. Keeping ALL of them is not the answer either: this blob is rewritten
# on every progress line, so an unbounded log makes a long run rewrite an
# ever-larger row about fifteen hundred times.
#
# So: every HEADLINE and every PROBLEM is kept for the whole run - five or so
# a chapter, a few hundred over a book, and exactly what a person reads
# afterwards - plus a tail of the detail for the live view, which is only ever
# looking at what is happening now.
KEEP_DETAIL = 400


def _keep(lines: list) -> list:
    from . import runlog
    detail, out = [], []
    for ln in lines:
        if runlog.level_of(ln) == runlog.DETAIL:
            detail.append(ln)
        else:
            out.append(ln)
    if len(detail) > KEEP_DETAIL:
        detail = detail[-KEEP_DETAIL:]
    # Back into the order they were written, so the log still reads as a run.
    keep = {id(x) for x in out} | {id(x) for x in detail}
    return [ln for ln in lines if id(ln) in keep]


def _update(con, run_id: int, status: str | None = None, **detail) -> None:
    """Write progress. A FAILURE HERE MUST NOT KILL THE RUN.

    This is bookkeeping about the work, not the work. It took down two real
    scans by raising `database is locked` out of a narration line - the run
    was going fine and its own progress report destroyed it. A status change
    still raises, because losing THAT would leave the ghost this whole path
    exists to prevent.

    A FORCE-STOPPED RUN'S ROW IS FINAL (2026-09-09). `force_stop` writes the
    last word and abandons the worker thread; whatever that thread still
    says on its way down must not overwrite it.
    """
    if run_id in _FORCED:
        return
    try:
        return _update_now(con, run_id, status, **detail)
    except sqlite3.OperationalError:
        if status:
            raise
        log.warning("[run %s] could not write progress; the run continues",
                    run_id)


def _update_now(con, run_id: int, status: str | None = None, **detail) -> None:
    row = con.execute("SELECT detail FROM runs WHERE id=?", (run_id,)).fetchone()
    d = json.loads(row["detail"]) if row and row["detail"] else {}
    d.update(detail)
    if status:
        # Every status change in the app funnels through here, so this is the
        # one place a finish time can be stamped without hunting call sites.
        con.execute(
            "UPDATE runs SET status=?, detail=?, finished_at=? WHERE id=?",
            (status, json.dumps(d),
             None if status == "running" else time.time(), run_id))
    else:
        con.execute("UPDATE runs SET detail=? WHERE id=?", (json.dumps(d), run_id))
    con.commit()


def start_run(kind: str, model: str, world_id: int, items: list[dict],
              overridden: bool, target_entities: list[str] | None = None,
              sort_out: bool = False,
              confirmed: bool = False) -> int:
    """items for scan/refine: [{chapter_id, story_id, title, text, is_excerpt}].
    Returns the run id immediately; work happens on a thread."""
    con = db.connect()
    # scan/refine: one call per item, priced on the item's own text.
    _gate(con, model, len(items),
          budget.with_output(sum(budget.estimate_tokens(i.get("text") or "")
                                 + 700 for i in items)),
          confirmed, task=("scan" if kind == "scan" else "utility"),
          what=f"{kind} {len(items)} chapters")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, detail, created_at) "
        "VALUES (?, ?, ?, ?, 'running', ?, ?)",
        (kind, model, world_id, json.dumps(target_entities or []),
         json.dumps({"total": len(items), "done": 0, "failed": 0}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()

    t = threading.Thread(target=_execute, daemon=True,
                         args=(run_id, kind, model, world_id, items, overridden,
                               target_entities, sort_out))
    t.start()
    return run_id


def _execute(run_id, kind, model, world_id, items, overridden, target_entities,
             sort_out=False):
    """Extract chapters on a small worker pool. Each worker holds its own SQLite
    connection; progress detail shows exactly which chapters are in flight."""
    con0 = db.connect()
    workers = max(1, int(db.get_setting(con0, "llm_concurrency")))
    con0.close()

    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    lock = threading.Lock()
    t_start = time.time()
    state = {"done": 0, "failed": 0, "errors": [], "current": [], "skipped": 0,
             "log": []}

    def push_state(wcon):
        _update(wcon, run_id, done=state["done"], failed=state["failed"],
                errors=state["errors"][-5:], current=list(state["current"]),
                log=state["log"][-60:])

    def add_log(wcon, msg, err=False, level=None):
        """One line into the run's rolling log — the modal renders these live,
        so a run is never a silent progress bar.

        HEADLINE BY DEFAULT, which is the opposite of `scan.say` and right for
        the opposite reason. This log is already a summary - one line per item
        with its result, plus each sweep's outcome - so every line of it
        belongs in the simple view. Defaulting it to `detail`, as the scan
        does, would have blanked the article-generation modal the moment the
        tick was left unticked: same `log` key, same filter, no levels.
        """
        with lock:
            state["log"].append(
                {"t": int(time.time() - t_start), "msg": msg[:220],
                 "err": bool(err),
                 "lv": level or (runlog.PROBLEM if err else runlog.HEADLINE)})
            push_state(wcon)

    def work(item):
        label = item["title"] or f"chapter {item['chapter_id']}"
        if stop.is_set():
            with lock:
                state["skipped"] += 1
            wcon = db.connect()
            _record_event(wcon, run_id, label, "skipped", None,
                          target=("chapter", item["chapter_id"]))
            add_log(wcon, f"{label} — skipped (run stopped)")
            wcon.close()
            log.info("[run %s] skipped (stopped): %s", run_id, label)
            return
        wcon = db.connect()
        try:
            # The launch check used an estimate; a long run can outgrow the
            # window while it works. Re-gate every chapter (override still wins).
            est = budget.estimate_tokens(item["text"]) + 700
            allowed, reason = budget.check(wcon, est, model, overridden)
            if not allowed:
                stop.set()
                with lock:
                    state["skipped"] += 1
                    state["budget_exhausted"] = True
                _record_event(wcon, run_id, label, "skipped", None, error=reason[:500],
                              target=("chapter", item["chapter_id"]))
                _update(wcon, run_id, budget_exhausted=True)
                add_log(wcon, f"{label} — stopped: budget exhausted "
                              f"({reason[:120]})", err=True)
                log.warning("[run %s] budget exhausted mid-run; stopping: %s",
                            run_id, reason)
                return
            with lock:
                state["current"].append(label)
                push_state(wcon)
            log.info("[run %s] extracting: %s (%s, ~%s chars)",
                     run_id, label, model, len(item["text"]))
            t0 = time.time()
            try:
                result = extraction.extract_chapter(
                    wcon, run_id, world_id, item["story_id"], item["chapter_id"],
                    item["title"], item["text"], item["is_excerpt"], model,
                    overridden, focus=target_entities)
                secs = time.time() - t0
                s = result["stats"]
                _record_event(wcon, run_id, label, "ok", secs,
                              result["input_tokens"], result["output_tokens"], s,
                              log_file=result.get("log_name"),
                              target=("chapter", item["chapter_id"]))
                log.info("[run %s] done in %.0fs: %s — %s new entities, %s facts, "
                         "%s aliases, %s threads (%s in / %s out)",
                         run_id, secs, label, s["new_entities"], s["facts"],
                         s["aliases"], s["threads"],
                         result["input_tokens"], result["output_tokens"])
                with lock:
                    state["done"] += 1
                # Who the facts landed on — a focused refine that keeps filing
                # everything under the original is visible immediately.
                attr = ", ".join(f"{n} {v}" for n, v in sorted(
                    (s.get("facts_by_entity") or {}).items(),
                    key=lambda kv: -kv[1])[:4])
                add_log(wcon, f"{label} — ok in {secs:.0f}s: {s['facts']} facts"
                              + (f" ({attr})" if attr else "")
                              + f", {s['aliases']} aliases, {s['new_entities']} new"
                              + (f", {s['dup_facts_skipped']} dup skipped"
                                 if s.get("dup_facts_skipped") else "")
                              + (f", {s['retired_skips']} blocked by retirement"
                                 if s.get("retired_skips") else ""))
            except Exception as e:  # noqa: BLE001 - one bad chapter must not kill the run
                secs = time.time() - t0
                _record_event(wcon, run_id, label, "failed", secs, error=str(e)[:500],
                              target=("chapter", item["chapter_id"]))
                log.warning("[run %s] FAILED after %.0fs: %s — %s",
                            run_id, secs, label, str(e)[:500])
                with lock:
                    state["failed"] += 1
                    state["errors"].append(f"{label}: {str(e)[:500]}")
                add_log(wcon, f"{label} — FAILED after {secs:.0f}s: {str(e)[:160]}",
                        err=True)
            with lock:
                state["current"].remove(label)
                push_state(wcon)
        finally:
            wcon.close()

    con = db.connect()
    run_started = time.time()
    # SAME HOLD AS A SCAN. Generating articles for a whole cast is hours of
    # work too, and a machine that sleeps through it is the same failure -
    # "does the program keep my PC awake" is a question about the program,
    # not about one of its buttons.
    _awake = awake.keep_awake()
    try:
        log.info("[run %s] %s started: %s chapters, model %s, %s workers",
                 run_id, kind, len(items), model, workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(work, items))

        mentions.reindex_world(con, world_id)
        pages.refresh_stubs(con, world_id)
        if kind == "scan" and state["done"] and not stop.is_set():
            _update(con, run_id, stage="continuity check")
            cstats = continuity.check_run(con, run_id, world_id, run_started, overridden)
            log.info("[run %s] continuity: %s suspicious pairs, %s flagged, %s suppressed",
                     run_id, cstats["pairs"], cstats["flagged"], cstats["suppressed"])
            _update(con, run_id, continuity=cstats)
            # Scans clean up after themselves — every step here is pure
            # Python, no LLM call, and everything lands in the Queue or the
            # flag list instead of applying silently.
            _update(con, run_id, stage="hygiene")
            touched = [r["entity_id"] for r in con.execute(
                "SELECT DISTINCT f.entity_id FROM facts f "
                "JOIN entities e ON f.entity_id=e.id "
                "WHERE e.world_id=? AND f.created_at >= ?",
                (world_id, run_started)).fetchall()]
            if touched:
                dups = extraction.file_duplicate_proposals(
                    con, world_id, touched, run_id=run_id)
                if dups:
                    add_log(con, f"duplicate sweep: {dups} reworded fact"
                                 f"{'' if dups == 1 else 's'} proposed to the Queue")
            auto = extraction.approve_safe_aliases(con, world_id)
            if auto:
                add_log(con, f"alias triage: {auto} mechanical variant"
                             f"{'' if auto == 1 else 's'} auto-approved; the rest "
                             "wait in the Queue")
            drift = terminology.flag_drift(con, world_id)
            if drift:
                add_log(con, f"terminology check: {drift} spelling-drift "
                             f"flag{'' if drift == 1 else 's'} raised for Health")
        if kind == "refine" and target_entities and not stop.is_set():
            # Ownership stage: one call per name-cluster decides which entity
            # each existing fact belongs to (Julia vs her split-off slimes).
            _update(con, run_id, stage="fact ownership")
            add_log(con, "ownership pass: deciding which facts belong where…")
            try:
                own = extraction.redistribute_facts(
                    con, run_id, world_id, target_entities, model, overridden)
                for cl in own["clusters"]:
                    _record_event(con, run_id, f"ownership: {cl['label'][:80]}",
                                  "ok", None, stats=cl)
                    add_log(con, f"ownership [{cl['label'][:70]}]: "
                                 f"{cl['moved']} moved, {cl['proposed']} proposed "
                                 f"for the Queue, {cl['flagged']} flagged, "
                                 f"{cl['skipped']} already known at the target"
                                 + (f", {cl['unplaced']} past-retirement strays "
                                    "sent to the Queue as 'potentially …' "
                                    "guesses (or flagged when guess-less)"
                                    if cl.get("unplaced") else ""))
                if own.get("unplaced") and not own["clusters"]:
                    add_log(con, f"{own['unplaced']} facts sit on a retired "
                                 "entity past its cutoff with no successor to "
                                 "move to — flagged for your ruling", err=True)
                if not own["clusters"]:
                    add_log(con, "ownership pass: the targets share no names "
                                 "with anyone — nothing to redistribute")
                if own.get("blocked"):
                    add_log(con, "ownership pass stopped: " + own["blocked"][:150],
                            err=True)
                _update(con, run_id, ownership={
                    k: own[k] for k in ("moved", "proposed", "flagged",
                                        "skipped", "unplaced")})
                log.info("[run %s] ownership: %s moved, %s proposed, %s flagged",
                         run_id, own["moved"], own["proposed"], own["flagged"])
                # Duplicate sweep, mechanical and free: the re-extraction above
                # is exactly where reworded copies creep in, so every refine
                # ends by proposing the restatements to the Queue.
                _update(con, run_id, stage="duplicate sweep")
                sweep_ids = {eid for cl in own["clusters"]
                             for eid in cl.get("entity_ids", [])}
                for name in target_entities:
                    eid = extraction.find_entity(con, world_id, name)
                    if eid:
                        sweep_ids.add(eid)
                dups = extraction.file_duplicate_proposals(
                    con, world_id, sorted(sweep_ids), run_id=run_id)
                _update(con, run_id, dup_proposals=dups)
                if dups:
                    add_log(con, f"duplicate sweep: {dups} reworded fact"
                                 f"{'' if dups == 1 else 's'} proposed to the "
                                 "Queue — nothing retired without your say-so")
                else:
                    add_log(con, "duplicate sweep: no reworded facts detected")
            except Exception as e:  # noqa: BLE001 - the stage must not kill the run
                _record_event(con, run_id, "ownership pass", "failed", None,
                              error=str(e)[:500])
                add_log(con, f"ownership pass FAILED: {str(e)[:160]}", err=True)
                with lock:
                    state["errors"].append(f"ownership: {str(e)[:300]}")
        if kind == "refine" and target_entities:
            q = ",".join("?" * len(target_entities))
            con.execute(
                f"UPDATE entities SET refined_model=? WHERE world_id=? AND name IN ({q})",
                (model, world_id, *target_entities))
            con.commit()
            # Complete Recheck: the re-read has just poured fresh facts in
            # beside the old ones, so this is exactly the moment to sort them
            # out. Runs only when the launcher asked for it, and never kills
            # the run: a failed cleanup leaves the re-read's work intact.
            if sort_out and not stop.is_set():
                from . import consolidate
                for name in target_entities:
                    row = con.execute(
                        "SELECT id FROM entities WHERE world_id=? AND name=?",
                        (world_id, name)).fetchone()
                    if not row:
                        continue
                    try:
                        s = consolidate.sort_out_entity(
                            con, run_id, row["id"], model, overridden,
                            progress=lambda m: add_log(con, m))
                        _record_event(con, run_id, f"sort out {name}", "ok", None,
                                      stats=s, target=("entity", row["id"]))
                        add_log(con, f"{name} sorted out: "
                                     f"{s.get('duplicates', 0)} duplicate and "
                                     f"{s.get('debatable', 0)} debatable group(s) "
                                     f"queued, {s.get('clarified', 0)} wording "
                                     f"proposal(s), {s.get('extraction_holes', 0)} "
                                     f"under-scanned and {s.get('stale_chapters', 0)} "
                                     f"rewritten chapter(s) flagged")
                    except Exception as e:  # noqa: BLE001
                        _record_event(con, run_id, f"sort out {name}", "failed",
                                      None, error=str(e)[:500])
                        add_log(con, f"sort out FAILED for {name}: "
                                     f"{str(e)[:160]}", err=True)
        # One row per relationship pair, mechanically: pure Python, no LLM —
        # merge anything that still slipped through (or predates the limit).
        merged = extraction.consolidate_relationships(con, world_id)
        if merged:
            add_log(con, f"relationship consolidation: {merged} duplicate "
                         f"row{'' if merged == 1 else 's'} merged into their pairs")
        if stop.is_set():
            status = "stopped"
        elif state["done"] == 0 and state["failed"] > 0:
            status = "failed"
        else:
            # Partial failures stay 'done': the failed chapters are re-offered
            # by the next scan, and the detail carries the failure count.
            status = "done"
        _update(con, run_id, status=status,
                done=state["done"], failed=state["failed"],
                skipped=state["skipped"], errors=state["errors"][-5:],
                current=[], log=state["log"][-60:])
        log.info("[run %s] %s: %s done, %s failed, %s skipped",
                 run_id, status, state["done"], state["failed"], state["skipped"])
    except Exception as e:  # noqa: BLE001
        _update(con, run_id, status="failed", fatal=str(e))
    finally:
        _STOP_EVENTS.pop(run_id, None)
        con.close()
        if _awake:
            awake.release()


RETYPE_PROMPT = """A wiki for a work of fiction has a category called "{label}".
{hint}
Below are entities currently filed under other categories. Say which ones
genuinely belong in "{label}" instead. Be strict: only move an entity when its
facts make the category obviously correct. Most entities belong where they are.

Respond with ONLY a JSON object mapping id to a short reason, listing ONLY the
entities that should move: {{"12": "a spell, not an object", "31": "…"}}
An empty object is a fine answer.

{entities}"""


def start_reread(world_id: int, model: str, kinds, *, profile: str = "",
                 overrides: dict | None = None,
                 confirmed: bool = False) -> int:
    """Throw one kind away across the book and read it again.

    His ask, 2026-09-04: *"a 'reset and reread everything' button in the UI
    ... for any specific set of features that can be reread (so you can do a
    new model to test)"*.

    PRICED PER CHAPTER PER KIND, because that is what it spends: `_pack`
    groups by kind, so a single-kind read is one call a chapter. Fifty
    chapters of threads is fifty calls against the six-kind scan that
    produced them.

    AND THE GATE SEES THE DELETION. This is the one run that destroys before
    it builds, so what it is about to clear is named in the sentence he
    confirms - a call count alone would not say that anything was going.
    """
    from . import db_next, reread
    picked = reread.clean(kinds)
    if not picked:
        raise ValueError("nothing to re-read")
    rec = db_next.connect()
    try:
        chapters = reread.chapters_to_read(rec, world_id)
        have = reread.counts(rec, world_id)
    finally:
        rec.close()
    if not chapters:
        raise ValueError("no chapter in this world has been read yet")
    calls = max(1, len(chapters) * len(picked))
    losing = ", ".join(
        f"{have.get(k, 0)} {reread.RESETTABLE[k]['label'].lower()}"
        for k in picked)
    con = db.connect()
    _gate(con, model, calls, budget.with_output(calls * 700), confirmed,
          task="extract",
          what=f"clearing {losing}, then reading {len(chapters)} chapter(s) "
               "again for them")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, "
        "detail, created_at) VALUES ('reread', ?, ?, '[]', 'running', ?, ?)",
        (model, world_id,
         json.dumps({"total": len(chapters), "done": 0, "failed": 0,
                     "stage": "starting", "log": []}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(
        target=_execute_scan_next, daemon=True,
        args=(run_id, world_id, chapters, model, {}, profile,
              dict(overrides or {}), tuple(picked), list(picked)))
    t.start()
    return run_id


def start_second_look(world_id: int, model: str, *, profile: str = "",
                      overrides: dict | None = None, chapter_ids=None,
                      entity_ids=None, confirmed: bool = False) -> int:
    """The second look, booked like every other run.

    PRICED ON WHAT IT WILL ASK, not on the manuscript: this pass reads the
    RECORD and spends a call only where a judgement is needed, which is the
    whole reason it is affordable on a world a scan has already read. The
    estimate is therefore per doubtful ROW, not per chapter.
    """
    from . import db_next, secondlook
    rec = db_next.connect()
    try:
        pre = secondlook.preflight(rec, world_id, overrides=overrides,
                                   chapter_ids=chapter_ids,
                                   entity_ids=entity_ids, profile=profile)
    finally:
        rec.close()
    # A call is roughly one small question with its evidence. Deliberately
    # coarse: it exists to put a number in front of him before he spends, and
    # `preflight` already tells him what the pass will actually do.
    calls = pre["counts"]["threads"] + pre["counts"]["entities"]
    con = db.connect()
    _gate(con, model, calls, budget.with_output(calls * 700), confirmed,
          task="utility",
          what=f"a second look at {calls} row(s) on {pre['scope']}")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, "
        "detail, created_at) VALUES ('second-look', ?, ?, '[]', 'running', ?, ?)",
        (model, world_id,
         json.dumps({"total": len(pre["jobs"]), "done": 0, "failed": 0,
                     "stage": "starting", "log": []}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(
        target=_execute_second_look, daemon=True,
        args=(run_id, world_id, model, profile, dict(overrides or {}),
              list(chapter_ids or []), list(entity_ids or [])))
    t.start()
    return run_id


def _execute_second_look(run_id, world_id, model, profile, overrides,
                         chapter_ids, entity_ids):
    from . import scan as scanmod, secondlook
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    t0 = time.time()
    lines: list[dict] = []
    book = None

    state = {"total": 0, "done": 0}

    def progress(msg: str, level: str = runlog.DETAIL) -> None:
        lines.append({"t": round(time.time() - t0, 1), "msg": msg, "lv": level})
        # THE BAR MOVES TOO. `total`/`done` were only written when the whole
        # pass FINISHED, so the modal showed an empty bar for the length of the
        # run - and a run that says nothing and shows nothing is
        # indistinguishable from one that has hung.
        _update(book, run_id, total=state["total"], done=state["done"],
                stage=msg.strip()[:140], log=_keep(lines))

    # WHERE THE LAST JOB'S ROW STOPPED, so each one is priced as ITSELF.
    # `_record_event` was handed `time.time() - t0` - seconds since the RUN
    # began - so every row showed the cumulative clock and the last job looked
    # like it had taken the whole pass. And it was handed no tokens at all,
    # which is why every second-look row read `0 / 0` while a scan's rows did
    # not.
    mark = {"t": t0, "tok": (0, 0)}

    def _spent() -> tuple:
        """(input, output) this run has logged so far.

        READ FROM THE LEDGER rather than tallied here. `call.ask` writes every
        attempt to `token_log` against this run, so the sum is already the
        truth - and a second counter beside it is a second thing to keep in
        step. The jobs themselves never see a token count: `secondlook` calls
        four modules that each reach the model their own way.
        """
        try:
            r = book.execute(
                "SELECT COALESCE(SUM(input_tokens),0) i, "
                "COALESCE(SUM(output_tokens),0) o FROM token_log WHERE run_id=?",
                (run_id,)).fetchone()
            return int(r["i"]), int(r["o"])
        except Exception:                                     # noqa: BLE001
            return mark["tok"]

    def on_job(name: str, done: int, total: int) -> None:
        """One row per job on the Runs page, as it happens."""
        state.update(total=total, done=done)
        if done:
            now, tok = time.time(), _spent()
            # NO `target`: the run page links a row to what it wrote, and a
            # job writes many things rather than one. A bogus ('job', 0) would
            # render as a dead link to entity zero.
            _record_event(book, run_id, name, "ok", round(now - mark["t"], 1),
                          input_tokens=max(0, tok[0] - mark["tok"][0]),
                          output_tokens=max(0, tok[1] - mark["tok"][1]))
            mark["t"], mark["tok"] = now, tok

    _awake = awake.keep_awake()
    try:
        book = db.connect()
        progress("Starting.", runlog.HEADLINE)
        provider, _pid, bare = scanmod.backend(model)
        out = secondlook.run(book, world_id, model=bare, provider=provider,
                             overrides=overrides, chapter_ids=chapter_ids,
                             entity_ids=entity_ids, run_id=run_id,
                             progress=progress, stop=stop, on_job=on_job,
                             selector=model, profile=profile)
        _update(book, run_id, "done", total=len(out["jobs"]),
                done=len(out["jobs"]), failed=0,
                stage="stopped" if out.get("stopped") else "done",
                log=_keep(lines))
    except BaseException as e:                                # noqa: BLE001
        stage, detail = _fail_detail(e)
        try:
            if book is None:
                book = db.connect()
            _update(book, run_id, _ended_as(e), stage=stage,
                    log=_keep(lines + [{"t": round(time.time() - t0, 1),
                                        "msg": detail, "lv": runlog.PROBLEM}]))
        except Exception:                                     # noqa: BLE001
            log.exception("could not mark the second look failed")
        raise
    finally:
        if _awake:
            awake.release()
        if book is not None:
            book.close()
        _STOP_EVENTS.pop(run_id, None)


def start_finish(world_id: int, model: str, *, profile: str = "",
                 confirmed: bool = False) -> int:
    """The end-of-run passes, on demand — his Finish button (plan 5.3).

    EVERY ONE OF THEM WAS GATED ON THE RUN NOT HAVING BEEN STOPPED, and runs
    1, 2 and 4 on his record were all stopped by hand. So the payoff pass —
    the one that closes threads — had never executed once, and twenty-three
    threads sat open with one closed. A scan that completes still chains
    these; this is the way in for one that did not.
    """
    from . import db_next as dn, scan as scanmod
    rec = dn.connect()
    try:
        story = rec.execute("SELECT id FROM stories WHERE world_id=? LIMIT 1",
                            (world_id,)).fetchone()
        # PRICED ON THE THREADS, because the payoff question is what this
        # spends: one small call per open thread, and the other passes are
        # either free or one call for the whole book.
        open_threads = rec.execute(
            "SELECT COUNT(*) n FROM threads t JOIN stories s "
            "ON t.story_id=s.id WHERE s.world_id=? AND t.thread_state='open' "
            "AND t.status != 'obsolete'", (world_id,)).fetchone()["n"]
    finally:
        rec.close()
    calls = max(1, int(open_threads) + 2)
    con = db.connect()
    _gate(con, model, calls, budget.with_output(calls * 900), confirmed,
          task="utility",
          what=f"the whole-book passes: the book sweep, the thread reread and "
               f"the payoff question over {open_threads} open thread(s)")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, "
        "detail, created_at) VALUES ('finish', ?, ?, '[]', 'running', ?, ?)",
        (model, world_id,
         json.dumps({"total": calls, "done": 0, "failed": 0,
                     "stage": "starting", "log": []}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(target=_execute_finish, daemon=True,
                         args=(run_id, world_id, model, profile,
                               story["id"] if story else None))
    t.start()
    return run_id


def _execute_finish(run_id, world_id, model, profile, story_id):
    from . import scan as scanmod
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    t0 = time.time()
    lines: list[dict] = []
    book = None

    def progress(msg: str, level: str = runlog.DETAIL) -> None:
        lines.append({"t": round(time.time() - t0, 1), "msg": msg, "lv": level})
        _update(book, run_id, stage=msg.strip()[:140], log=_keep(lines))

    _awake = awake.keep_awake()
    try:
        book = db.connect()
        progress("Starting.", runlog.HEADLINE)
        provider, _pid, bare = scanmod.backend(model)
        out = scanmod.finish(book, world_id, story_id=story_id, model=bare,
                             provider=provider, run_id=run_id, say=progress,
                             stopped=True,
                             **({"profile": profile} if profile else {}))
        paid = (out.get("payoff") or {}).get("proposed", 0)
        _update(book, run_id, "done", total=1, done=1, failed=0,
                stage=f"done — {paid} thread(s) proposed closed",
                log=_keep(lines))
    except BaseException as e:                                # noqa: BLE001
        stage, detail = _fail_detail(e)
        try:
            if book is None:
                book = db.connect()
            _update(book, run_id, _ended_as(e), stage=stage,
                    log=_keep(lines + [{"t": round(time.time() - t0, 1),
                                        "msg": detail, "lv": runlog.PROBLEM}]))
        except Exception:                                     # noqa: BLE001
            log.exception("could not mark the finish run failed")
        raise
    finally:
        if _awake:
            awake.release()
        if book is not None:
            book.close()
        _STOP_EVENTS.pop(run_id, None)


def start_census(world_id: int, model: str, *, profile: str = "",
                 confirmed: bool = False) -> int:
    """Rule the census's pending names, on demand — the cast list's button.

    HIS RULING ON QUESTION 12, the second of the two triggers: the same code a
    scan runs at its start, reachable from the cast list on any profile, so a
    Balanced or Quick world can still have its names settled without buying a
    whole scan's worth of judgement calls.

    PRICED PER BATCH, because that is what it spends: twenty names ride in one
    call. The count itself is free and is re-taken here first, so a name added
    to the manuscript since the last scan is ruled on with the rest.
    """
    from . import census, db_next
    rec = db_next.connect()
    try:
        waiting = len(census.pending(rec, world_id))
    finally:
        rec.close()
    calls = max(1, -(-waiting // census.BATCH))
    con = db.connect()
    _gate(con, model, calls, budget.with_output(calls * 1400), confirmed,
          task="utility",
          what=f"ruling on {waiting} name(s) the count could not settle — "
               f"{calls} call(s)")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, "
        "detail, created_at) VALUES ('census', ?, ?, '[]', 'running', ?, ?)",
        (model, world_id,
         json.dumps({"total": calls, "done": 0, "failed": 0,
                     "stage": "starting", "log": []}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(target=_execute_census, daemon=True,
                         args=(run_id, world_id, model, profile))
    t.start()
    return run_id


def _execute_census(run_id, world_id, model, profile):
    from . import census, scan as scanmod
    _STOP_EVENTS.setdefault(run_id, threading.Event())
    t0 = time.time()
    lines: list[dict] = []
    book = None

    def progress(msg: str, level: str = runlog.DETAIL) -> None:
        lines.append({"t": round(time.time() - t0, 1), "msg": msg, "lv": level})
        _update(book, run_id, stage=msg.strip()[:140], log=_keep(lines))

    _awake = awake.keep_awake()
    try:
        book = db.connect()
        progress("Starting.", runlog.HEADLINE)
        scopes = {"profile": profile} if profile else {}
        # THE COUNT FIRST, and it is free. Ruling on a stale list would ask
        # about names the manuscript no longer uses and miss the ones it
        # gained since the last scan.
        counted = census.take(book, world_id, say=progress, **scopes)
        provider, _pid, bare = scanmod.backend(model)
        out = census.rule(book, world_id, model=bare, provider=provider,
                          run_id=run_id, say=progress, **scopes)
        _record_event(book, run_id, f"census: {out['ruled']} ruled",
                      "ok" if not out["failed"] else "failed",
                      round(time.time() - t0, 1))
        _update(book, run_id, "done", total=out["batches"],
                done=out["batches"] - out["failed"], failed=out["failed"],
                stage=f"{counted['candidates']} counted, {out['ruled']} ruled",
                log=_keep(lines))
    except BaseException as e:                                # noqa: BLE001
        stage, detail = _fail_detail(e)
        try:
            if book is None:
                book = db.connect()
            _update(book, run_id, _ended_as(e), stage=stage,
                    log=_keep(lines + [{"t": round(time.time() - t0, 1),
                                        "msg": detail, "lv": runlog.PROBLEM}]))
        except Exception:                                     # noqa: BLE001
            log.exception("could not mark the census run failed")
        raise
    finally:
        if _awake:
            awake.release()
        if book is not None:
            book.close()
        _STOP_EVENTS.pop(run_id, None)


def start_refine(world_id: int, model: str, *, profile: str = "",
                 selection: dict | None = None, mode=("reread",),
                 authority: str = "", force: bool = False,
                 cap: int | None = None, overrides: dict | None = None,
                 confirmed: bool = False) -> int:
    """A refine run, booked like every other run (plan §18).

    PRICED ON WHAT IT WILL ASK. The re-read is one call per (chapter, entity)
    pair AFTER the skip rule has thinned them, so quoting the selection rather
    than the plan would overstate a repeat run by an order of magnitude -- on
    his record, 30 pairs become 11.
    """
    from . import db_next, refine
    rec = db_next.connect()
    try:
        sel = selection or {"chapters": [], "entities": [], "threads": []}
        # None means "the default"; 0 means "no cap at all", which is what
        # Complete Recheck asks for and what `cap or REREAD_CAP` threw away.
        cap = refine.REREAD_CAP if cap is None else cap
        plan = refine.plan(rec, world_id, sel, mode=mode, authority=authority,
                           profile=profile, force=force, cap=cap)
    finally:
        rec.close()
    calls = max(1, plan["calls"])
    con = db.connect()
    _gate(con, model, calls, budget.with_output(calls * 700), confirmed,
          task="utility",
          what=(f"a refine of {plan['selection']['entities']} entit"
                f"{'y' if plan['selection']['entities'] == 1 else 'ies'} "
                f"({' + '.join(plan['modes'])}) — {calls} call(s)"
                + (f", {plan['skipped']} pair(s) skipped as unchanged"
                   if plan["skipped"] else "")))
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, "
        "detail, created_at) VALUES ('refine-next', ?, ?, ?, 'running', ?, ?)",
        (model, world_id, json.dumps(sel.get("entities") or []),
         json.dumps({"total": calls, "done": 0, "failed": 0,
                     "stage": "starting", "log": []}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(
        target=_execute_refine, daemon=True,
        args=(run_id, world_id, model, profile, dict(sel), list(mode),
              authority, force, cap, dict(overrides or {})))
    t.start()
    return run_id


def _execute_refine(run_id, world_id, model, profile, sel, mode, authority,
                    force, cap, overrides):
    from . import db_next, refine, scan as scanmod
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    t0 = time.time()
    lines: list[dict] = []
    book = None
    state = {"total": 0, "done": 0}

    def progress(msg: str, level: str = runlog.DETAIL) -> None:
        lines.append({"t": round(time.time() - t0, 1), "msg": msg, "lv": level})
        _update(book, run_id, total=state["total"], done=state["done"],
                stage=msg.strip()[:140], log=_keep(lines))

    def on_job(name: str, done: int, total: int) -> None:
        state.update(total=total, done=done)

    _awake = awake.keep_awake()
    rec = None
    try:
        book = db.connect()
        rec = db_next.connect()
        progress("Starting.", runlog.HEADLINE)
        provider, _pid, bare = scanmod.backend(model)
        out = refine.run(rec, world_id, sel, mode=mode, authority=authority,
                         model=bare, provider=provider, selector=model,
                         profile=profile, force=force,
                         cap=refine.REREAD_CAP if cap is None else cap,
                         run_id=run_id,
                         progress=progress, stop=stop, on_job=on_job,
                         overrides=overrides)
        done = out.get("reread", {}).get("asked", 0)
        _update(book, run_id, "done", total=max(state["total"], done),
                done=done, failed=out.get("reread", {}).get("failed", 0),
                stage="stopped" if out.get("reread", {}).get("stopped")
                else "done", log=_keep(lines))
    except BaseException as e:                                # noqa: BLE001
        stage, detail = _fail_detail(e)
        try:
            if book is None:
                book = db.connect()
            _update(book, run_id, _ended_as(e), stage=stage,
                    log=_keep(lines + [{"t": round(time.time() - t0, 1),
                                        "msg": detail, "lv": runlog.PROBLEM}]))
        except Exception:                                     # noqa: BLE001
            log.exception("could not mark the refine failed")
        raise
    finally:
        if _awake:
            awake.release()
        for c in (book, rec):
            if c is not None:
                c.close()
        _STOP_EVENTS.pop(run_id, None)


def start_scan_next(world_id: int, items: list[dict], model: str,
                    overridden: bool, profile: str = "",
                    overrides: dict | None = None,
                    confirmed: bool = False) -> int:
    """A scan on the REBUILT record, booked like every other run.

    THE FIRST PIECE OF MACHINERY TO CROSS OVER (his call, 2026-08-30). The
    RECORD moves; the run BOOKKEEPING deliberately does not. Runs live in the
    old `runs` table because that is where the run modal, the runs list, the
    run detail page and the persistent indicator all already look - and a run
    is a property of the INSTALL, not of the schema it wrote to. Moving both
    at once would have meant reimplementing four surfaces to watch a scan.
    """
    con = db.connect()
    _gate(con, model, len(items),
          budget.with_output(sum(budget.estimate_tokens(i.get("text") or "")
                                 + 700 for i in items)),
          confirmed, task="scan",
          what=f"scan {len(items)} chapters on the rebuilt record")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, "
        "detail, created_at) VALUES ('scan', ?, ?, '[]', 'running', ?, ?)",
        (model, world_id,
         json.dumps({"total": len(items), "done": 0, "failed": 0,
                     "stage": "starting", "log": []}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()

    t = threading.Thread(
        target=_execute_scan_next, daemon=True,
        args=(run_id, world_id, [i["chapter_id"] for i in items], model,
              overridden, profile, dict(overrides or {})))
    t.start()
    return run_id


def _execute_scan_next(run_id, world_id, chapter_ids, model, overridden,
                       profile, overrides, kinds=None, wipe_kinds=None):
    """Read these chapters. `kinds` narrows what is asked for and
    `wipe_kinds` throws those kinds away first - which together are what a
    re-read is (his ask, 2026-09-04)."""
    from . import scan as scanmod

    # EVERYTHING IS INSIDE THE TRY, including opening the databases and
    # resolving the backend. It was not, and a failure in any of those killed
    # the worker thread while the row stayed `running` for ever: no log line,
    # no failure, no way to tell from the outside whether the thread had
    # started at all. A ghost run is worse than a failed one, because a failed
    # one tells you something.
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    t0 = time.time()
    lines: list[dict] = []
    state = {"done": 0, "failed": 0}
    book = rec = None

    def progress(msg: str, level: str = runlog.DETAIL) -> None:
        # THE LEVEL IS RECORDED HERE, at the moment the line is written, so
        # the modal and the Runs page can both filter it afterwards without
        # either of them guessing from the prose - his note, and the reason
        # an old run stays filterable once the wording has moved on.
        lines.append({"t": round(time.time() - t0, 1), "msg": msg,
                      "lv": level})
        # The bar is advanced by `on_chapter`, which knows a chapter finished
        # as a FACT rather than by matching the shape of a sentence. Matching
        # prose was always going to break the first time the wording changed.
        #
        # 500 lines, not 30: a chapter now narrates every call, every intake
        # verdict and what each cost, and 30 lines did not survive four
        # chapters. This is the record of what the run did, and it has to
        # still be there on the Runs page tomorrow.
        _update(book, run_id, total=len(chapter_ids), done=state["done"],
                failed=state["failed"], stage=msg.strip()[:140],
                log=_keep(lines))

    def on_chapter(cid, label, rep, seconds, error) -> None:
        """One row in the run's own table, per chapter, as it happens."""
        if error:
            state["failed"] += 1
        else:
            state["done"] += 1
        kinds = (rep or {}).get("kinds") or {}
        # WHAT THE CHAPTER COST, from the ledger: every call names its
        # chapter now, so the sum is the truth rather than a mark's diff.
        tok = (0, 0)
        try:
            r = book.execute(
                "SELECT COALESCE(SUM(input_tokens),0), "
                "COALESCE(SUM(output_tokens),0) FROM token_log "
                "WHERE run_id=? AND chapter_id=?", (run_id, cid)).fetchone()
            tok = (int(r[0]), int(r[1]))
        except Exception:                                     # noqa: BLE001
            pass
        _record_event(
            book, run_id, label, "failed" if error else "ok", seconds,
            input_tokens=tok[0], output_tokens=tok[1],
            stats={"new_entities": (kinds.get("entities") or {}).get("created", 0),
                   "facts": (kinds.get("facts") or {}).get("created", 0),
                   "events": (kinds.get("events") or {}).get("created", 0),
                   "threads": (kinds.get("threads") or {}).get("created", 0),
                   "calls": (rep or {}).get("calls", 0),
                   **{f"{k}.{n}": v for k, vs in kinds.items()
                      for n, v in (vs or {}).items()}},
            error=error, target=("chapter", cid))

    # KEEP THE MACHINE AWAKE, from THIS thread, for as long as it works.
    # Only the machine: the screen is free to sleep, his ask. Windows tracks
    # this per thread and clears it when the thread exits, so a crash or a
    # kill releases the hold by dying - the `finally` below is the tidy path,
    # not the only one. See `wikimatica/awake.py`.
    _awake = awake.keep_awake()
    try:
        book = db.connect()      # the run's bookkeeping: OLD database
        if _awake:
            progress("Keeping this machine awake until the run finishes. "
                     "The screen may still sleep.", runlog.HEADLINE)
        elif awake.SUPPORTED:
            progress("Could NOT ask Windows to stay awake - if this machine "
                     "sleeps, the run will be cut short.", runlog.PROBLEM)
        # FIRST LINE BEFORE ANY WORK. "The log is empty" then means the thread
        # never ran, rather than being indistinguishable from "it ran and said
        # nothing" - which is exactly the ambiguity that made a stuck run
        # impossible to diagnose.
        progress("Starting.", runlog.HEADLINE)
        if stop.is_set():
            # Stop was only ever checked BETWEEN chapters, so a run stopped
            # before it finished its first one could not be stopped at all.
            _update(book, run_id, "stopped", total=len(chapter_ids), done=0,
                    failed=0, stage="stopped before it began", log=lines)
            return
        # ONE CONNECTION, NOT TWO. `book` and `rec` addressed the SAME FILE
        # from the moment the records merged, and every narration line written
        # while the record held an open write transaction deadlocked against
        # it: `progress()` -> `_update()` -> "database is locked". It killed a
        # run twice - once from `purge_orphans` committing only when it had
        # deleted something, once from an entity INSERT loop that narrates
        # each row and commits after the loop.
        #
        # Committing more carefully each time is chasing instances of a
        # structural fault. Two connections to one file buy nothing here and
        # cost exactly this, so there is one.
        rec = book               # the RECORD and the bookkeeping, one file
        # The selector picks the provider; the BARE id is what it is asked for.
        provider, _pid, bare = scanmod.backend(model)
        # THE RUNS SCREEN SAYS WHEN READS FAN OUT (his ask, 2026-09-06).
        # The pool was invisible outside one DETAIL log line; this stamp
        # renders as a pill on the runs list and the run page, and stays on
        # a finished run as the account of how it ran. Only above 1 -
        # serial is the default, and the signal is the exception.
        from . import extract as extractmod
        par = extractmod.parallel_of(provider)
        if par > 1:
            _update(book, run_id, parallel=par)
        # THE WIPE IS INSIDE THE TRY AND BEFORE THE FIRST CALL, so a run that
        # dies leaves a partly-rebuilt kind rather than the old rows and the
        # new ones side by side - and a failure here is reported like any
        # other rather than killing the thread silently.
        if wipe_kinds:
            from . import reread as _rr
            gone = _rr.wipe(rec, world_id, wipe_kinds)
            cleared = ", ".join(
                f"{n} {_rr.RESETTABLE[k]['label'].lower()}"
                for k, n in gone.items())
            progress(f"Cleared {cleared or 'nothing'} — reading "
                     f"{len(chapter_ids)} chapter(s) again for "
                     + ", ".join(_rr.RESETTABLE[k]["label"].lower()
                                 for k in wipe_kinds) + ".",
                     runlog.HEADLINE)
        out = scanmod.run(rec, world_id, chapter_ids, model=bare,
                          provider=provider, profile=profile,
                          overrides=overrides, progress=progress, stop=stop,
                          run_id=run_id, on_chapter=on_chapter, kinds=kinds)
        _update(book, run_id, "stopped" if out.get("stopped") else "done",
                total=len(chapter_ids),
                done=state["done"], failed=len(out["refused"]),
                stage=("held at the review gate" if out["held"]
                       else ("stopped by you between chapters"
                             if out.get("stopped") else "done")),
                log=_keep(lines),
                totals=out["totals"], sweep=out["sweep"])
    except BaseException as e:                                # noqa: BLE001
        # BaseException, not Exception: a worker that dies on anything at all
        # must still mark its row, or it leaves the ghost this was written for.
        #
        # THE WHOLE TRACEBACK GOES IN THE ROW, not just the message. A worker
        # that printed "Starting." and then vanished left its reason only in
        # the terminal, which is exactly where nobody was looking - and if the
        # row could not be written the reason was lost entirely.
        import traceback
        tb = traceback.format_exc()
        # THE EVENT OR THE EXCEPTION. `stop.is_set()` catches the button;
        # `CallCancelled` catches a cancel that reached the call another way,
        # and before the error hierarchy existed there was no second test to
        # make - every cancellation looked like every other failure.
        from .providers import base as _pb
        if stop.is_set() or isinstance(e, _pb.CallCancelled):
            # HIS STOP IS NOT A FAILURE. The in-flight call was cut off,
            # everything the chapter had already admitted is committed and
            # kept, and the chapter is read again next scan. Recorded as
            # stopped, in one line, not as a traceback (2026-09-02).
            lines.append({"t": round(time.time() - t0, 1),
                          "msg": "Stopped by you. What this chapter had "
                                 "already written is kept; it will be read "
                                 "again next scan.", "lv": runlog.HEADLINE})
            if book is not None:
                try:
                    book.rollback()
                except BaseException:                         # noqa: BLE001
                    pass
            try:
                with contextlib.closing(db.connect()) as fresh:
                    _update(fresh, run_id, "stopped",
                            stage=("stopped by you after "
                                   f"{state['done']} chapter(s)"),
                            log=_keep(lines), total=len(chapter_ids),
                            done=state["done"], failed=state["failed"])
            except BaseException:                             # noqa: BLE001
                log.exception("[run %s] could not mark the run stopped",
                              run_id)
            return
        # A NAMED CONDITION ENDS THE LOG WITH ITS OWN SENTENCE, no frames
        # (his report 2026-09-09: Ollama not started read as a stack trace).
        # `err` still drives the colour; `lv` decides whether it is SHOWN.
        # A crash must survive the simple view - it is the one thing a person
        # watching a run absolutely has to see.
        stage, _detail = _fail_detail(e)
        named = _detail == stage
        lines.append({"t": round(time.time() - t0, 1),
                      "msg": stage, "err": True, "lv": runlog.PROBLEM})
        if not named:
            for frame in tb.strip().splitlines()[-12:]:
                lines.append({"t": round(time.time() - t0, 1),
                              "msg": frame.rstrip(), "err": True,
                              "lv": runlog.PROBLEM})
        log.exception("[run %s] scan on the rebuilt record failed", run_id)
        # LET GO OF THE WRITE LOCK FIRST. A constraint failure leaves `book`
        # inside an aborted transaction still holding the WAL writer, so the
        # fresh connection below waits out `busy_timeout` and raises "database
        # is locked" - and the run keeps its 'running' row until the next
        # restart. That is exactly what happened on 2026-08-31: the crash
        # logged at 09:56:18 and "could not mark the run failed" eleven seconds
        # later, which is the ten-second timeout. The rollback costs nothing
        # (everything this run meant to keep was committed row by row) and it
        # is what makes the account below reachable at all.
        if book is not None:
            try:
                book.rollback()
            except BaseException:                             # noqa: BLE001
                pass
        try:
            # A FRESH connection: whatever killed the run may have been the
            # reason `book` no longer works, and reusing it would lose the
            # only account of what happened.
            with contextlib.closing(db.connect()) as fresh:
                _update(fresh, run_id, "failed",
                        stage=stage[:200],
                        log=_keep(lines), total=len(chapter_ids),
                        done=state["done"], failed=state["failed"] or 1)
        except BaseException:                                 # noqa: BLE001
            # LAST RESORT: if the database itself is the problem, the crash
            # still has to survive somewhere a person will find it.
            try:
                crash = Path(db.DB_PATH).with_name("last-run-crash.txt")
                crash.write_text("run %s" % run_id + chr(10) + tb,
                                 encoding="utf-8")
                log.error("[run %s] could not mark the run failed; wrote %s",
                          run_id, crash)
            except BaseException:                             # noqa: BLE001
                pass
    finally:
        if book is not None:
            book.close()         # `rec` IS `book`; closing twice is pointless
        _STOP_EVENTS.pop(run_id, None)
        if _awake:
            awake.release()


def start_type_sweep(world_id: int, type_key: str, model: str,
                     overridden: bool,
                     confirmed: bool = False) -> int:
    """Ask a utility model which existing entities belong in a (usually
    just-created) category. Nothing moves: every hit becomes a pending
    proposal for the Queue."""
    con = db.connect()
    row = con.execute("SELECT label FROM entity_types WHERE world_id=? AND key=?",
                      (world_id, type_key)).fetchone()
    label = row["label"] if row else type_key
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM entities WHERE world_id=? AND status != 'obsolete' "
        "AND type != ?", (world_id, type_key)).fetchall()]
    _gate(con, model, len(ids), 400 * len(ids) * 3, confirmed,
          task="utility", what=f"sweep {len(ids)} entities")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, detail, created_at) "
        "VALUES ('generate', ?, ?, ?, 'running', ?, ?)",
        (model, world_id, json.dumps([f"type:{type_key}"]),
         json.dumps({"total": len(ids), "done": 0, "failed": 0,
                     "task": "type-sweep"}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(target=_execute_type_sweep, daemon=True,
                         args=(run_id, world_id, type_key, label, ids, model,
                               overridden))
    t.start()
    return run_id


def _execute_type_sweep(run_id, world_id, type_key, label, ids, model, overridden):
    profile = _world_profile(world_id)
    from . import authority
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    con = db.connect()
    done = failed = found = 0
    hint = con.execute("SELECT summary FROM entities WHERE world_id=? AND type=? "
                       "LIMIT 1", (world_id, type_key)).fetchone()
    hint = (f'An entity already filed there: "{hint["summary"]}"'
            if hint and hint["summary"] else "")
    for i in range(0, len(ids), 30):
        if stop.is_set():
            break
        batch = ids[i:i + 30]
        allowed, reason = budget.check(con, 400 * len(batch), model, overridden)
        if not allowed:
            _update(con, run_id, budget_exhausted=True)
            stop.set()
            break
        lines = []
        for eid in batch:
            e = con.execute("SELECT name, type, summary FROM entities WHERE id=?",
                            (eid,)).fetchone()
            facts = con.execute(
                "SELECT statement FROM facts WHERE entity_id=? AND status='canon' "
                "ORDER BY id LIMIT 5", (eid,)).fetchall()
            lines.append(f"[{eid}] {e['name']} (currently {e['type']}): "
                         + (e["summary"] or "")
                         + " | ".join(f["statement"] for f in facts))
        t0 = time.time()
        try:
            # THROUGH THE MATRIX, since 2026-09-05. `type-sweep` has had a
            # blast radius and a tier floor in `matrix.CALLS` since the
            # matrix was written and this call never resolved one, so
            # neither applied and the run left no `call_resolutions` row.
            # `call.ask` records the ledger itself, which is why the
            # `budget.record` that stood here is gone rather than moved.
            data, _res, usage = call.ask(
                con, "type-sweep",
                RETYPE_PROMPT.format(label=label, hint=hint,
                                     entities="\n".join(lines)),
                model=model, run_id=run_id, profile=profile)
            moved = 0
            if isinstance(data, dict):
                for key, why in data.items():
                    if not str(key).isdigit() or int(key) not in batch:
                        continue          # only entities we actually offered
                    authority.propose(con, world_id, "entity", int(key), "retype",
                                      proposed=type_key, reason=str(why)[:300],
                                      run_id=run_id)
                    moved += 1
                con.commit()
            found += moved
            done += len(batch)
            _record_event(con, run_id, f"{len(batch)} entities", "ok",
                          time.time() - t0, usage["input_tokens"],
                          usage["output_tokens"], {"proposed": moved})
        except Exception as e:  # noqa: BLE001 - one bad batch must not kill the sweep
            failed += len(batch)
            _record_event(con, run_id, f"{len(batch)} entities", "failed",
                          time.time() - t0, error=str(e)[:500])
            log.warning("[run %s] type sweep batch failed: %s", run_id, str(e)[:300])
        _update(con, run_id, done=done, failed=failed, proposed=found)
    status = "stopped" if stop.is_set() else ("failed" if done == 0 and failed else "done")
    _update(con, run_id, status=status, done=done, failed=failed, proposed=found)
    log.info("[run %s] type sweep %s: %s proposals for %s", run_id, status, found, label)
    _STOP_EVENTS.pop(run_id, None)
    con.close()


SUMMARY_PROMPT = """Rewrite the one-line wiki index summary for each entity below,
from its facts. One blunt sentence each; no em-dashes; state current status.
Respond with ONLY a JSON object mapping id to summary: {{"12": "…", "31": "…"}}

{entities}"""


def start_summaries(world_id: int, model: str, overridden: bool,
                    confirmed: bool = False) -> int:
    """Batch-refresh entity summaries: ~30 entities per Claude call."""
    con = db.connect()
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM entities WHERE world_id=? AND entity_state='active'",
        (world_id,)).fetchall()]
    _gate(con, model, len(ids), 400 * len(ids) * 3, confirmed,
          task="utility", what=f"summarise {len(ids)} entities")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, detail, created_at) "
        "VALUES ('generate', ?, ?, ?, 'running', ?, ?)",
        (model, world_id, json.dumps(ids),
         json.dumps({"total": len(ids), "done": 0, "failed": 0, "task": "summaries"}),
         time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(target=_execute_summaries, daemon=True,
                         args=(run_id, world_id, ids, model, overridden))
    t.start()
    return run_id


def _execute_summaries(run_id, world_id, ids, model, overridden):
    profile = _world_profile(world_id)
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    con = db.connect()
    done = failed = 0
    for i in range(0, len(ids), 30):
        if stop.is_set():
            break
        batch = ids[i:i + 30]
        allowed, reason = budget.check(con, 400 * len(batch), model, overridden)
        if not allowed:
            _update(con, run_id, budget_exhausted=True)
            log.warning("[run %s] budget exhausted mid-run; stopping: %s", run_id, reason)
            stop.set()
            break
        lines = []
        for eid in batch:
            e = con.execute("SELECT name, type, narrative_status FROM entities WHERE id=?",
                            (eid,)).fetchone()
            facts = con.execute(
                "SELECT statement FROM facts WHERE entity_id=? AND status='canon' "
                "ORDER BY id DESC LIMIT 6", (eid,)).fetchall()
            lines.append(f"[{eid}] {e['name']} ({e['type']}"
                         + (f", {e['narrative_status']}" if e["narrative_status"] else "")
                         + "): " + " | ".join(f["statement"] for f in facts))
        try:
            data, _res, usage = call.ask(
                con, "summaries",
                SUMMARY_PROMPT.format(entities="\n".join(lines)),
                model=model, run_id=run_id, profile=profile)
            if isinstance(data, dict):
                for k, v in data.items():
                    if str(k).isdigit() and int(k) in batch and isinstance(v, str) and v.strip():
                        # Guarded/authorial summaries: never overwritten in
                        # bulk — guarded ones become Queue proposals.
                        row = con.execute(
                            "SELECT authority, summary FROM entities WHERE id=?",
                            (int(k),)).fetchone()
                        if row and row["authority"] == "ai":
                            con.execute("UPDATE entities SET summary=? WHERE id=?",
                                        (v.strip(), int(k)))
                        elif row and row["authority"] == "semi" \
                                and v.strip() != (row["summary"] or "").strip():
                            authority.propose(
                                con, world_id, "summary", int(k), "update",
                                proposed=v.strip(), run_id=run_id,
                                reason="summary refresh rewrote it")
                        done += 1
                con.commit()
        # `call.CallRefused` beside it: the reject ladder giving up is a
        # different failure from the backend saying no, and a batch that
        # raises either must not take the rest of the refresh with it.
        except (ai.ClaudeError, call.CallRefused) as e:
            failed += len(batch)
            log.warning("[run %s] summary batch failed: %s", run_id, str(e)[:200])
        _update(con, run_id, done=done, failed=failed)
    pages.refresh_stubs(con, world_id)
    status = "stopped" if stop.is_set() else \
        ("failed" if done == 0 and failed > 0 else "done")
    _update(con, run_id, status=status, done=done, failed=failed)
    _STOP_EVENTS.pop(run_id, None)
    con.close()


DATE_EVENTS_PROMPT = """You maintain the story clock of a serialized novel. In-world
time moves steadily FORWARD from chapter to chapter; flashbacks are occasional and
explicitly framed. The clock counts days since the story's present at {base}
(day 0). The previous chapter's present ended at day {prev}.

Read the chapter and respond with ONLY a JSON object:
{{"chapter_day": <the day this chapter's present-day scenes end — a number >= {prev}.
  Use the previous value if the chapter picks up immediately; add stated or implied
  elapsed time ("next morning" +1, "three weeks later" +21, a season change ~+90;
  travel and training take their stated time; estimate conservatively when unstated)>,
 "events": {{"<event id>": {{"day": <number>, "marker": "<the text's phrasing>"}}}}}}

List under "events" ONLY an event that is NOT in this chapter's present — a
flashback, memory, or recounted backstory. Compute its day from this chapter's
own present (at chapter_day 60, "18 months earlier" is day -480); "marker" is the
text's phrasing ("18 months earlier", "winter solstice"). Events in the chapter's
present are simply omitted. Never invent time the text does not support.

CHAPTER: {title}
EVENTS:
{events}
{excerpt_note}
{text}"""


# Sent ONLY when the chapter has been prefiltered. Without it the model is
# reading an excerpt while believing it has the whole chapter, which is a
# worse failure than sending too much: a short-looking chapter reads as a
# short span of time.
EXCERPT_NOTE = """
NOTE: the text below is an EXCERPT of the chapter, kept for its time
references. "[...]" marks omitted passages. Judge elapsed time only from what
is shown; do not assume the omitted parts were brief or uneventful.
"""


def start_date_events(world_id: int, model: str, overridden: bool,
                      limit: int | None = None, reclock: bool = False,
                      confirmed: bool = False) -> int:
    """Build the story clock: walk each story's chapters in order, one budgeted
    Claude call per un-clocked chapter, filling chapters.story_day (monotonic,
    forward-only) and events.story_day for explicitly framed flashbacks.
    reclock wipes the world's existing clock first (e.g. after moving the time
    base) so every chapter is re-judged; human-readable markers are kept."""
    con = db.connect()
    if reclock:
        # Author-pinned values (story_day_curated) stand; only Claude's
        # judgments are wiped and re-made.
        con.execute(
            "UPDATE chapters SET story_day=NULL WHERE story_day_curated=0 "
            "AND id IN ("
            "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?)", (world_id,))
        con.execute(
            "UPDATE events SET story_day=NULL WHERE story_day_curated=0 "
            "AND id IN ("
            "SELECT ev.id FROM events ev JOIN stories s ON ev.story_id=s.id "
            "WHERE s.world_id=?)", (world_id,))
        con.commit()
    chapter_ids = [r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c "
        "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=? AND c.story_day IS NULL "
        "ORDER BY s.ord, s.sub, w.ord, c.ordinal", (world_id,)).fetchall()]
    if limit:
        chapter_ids = chapter_ids[:limit]
    # The run that ate 28% of this project's lifetime spend. Priced on what
    # the prefilter will actually send, not on whole chapters.
    if chapter_ids:
        _level = db.get_setting(con, "clock_prefilter")
        _raw = budget.with_output(sum(
            budget.estimate_tokens(clockfilter.view(r["text"], _level)[0]) + 700
            for r in con.execute(
                "SELECT text FROM chapters WHERE id IN ({})".format(
                    ",".join("?" * len(chapter_ids))), chapter_ids).fetchall()))
        _gate(con, model, len(chapter_ids), _raw, confirmed,
              task="date-events",
              what=f"date {len(chapter_ids)} chapters")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, detail, created_at) "
        "VALUES ('generate', ?, ?, '[]', 'running', ?, ?)",
        (model, world_id,
         json.dumps({"total": len(chapter_ids), "done": 0, "failed": 0,
                     "task": "date-events"}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(target=_execute_date_events, daemon=True,
                         args=(run_id, world_id, chapter_ids, model, overridden))
    t.start()
    return run_id


def _gate(con, model: str, calls: int, raw_tokens: int, confirmed: bool,
          task: str | None = None, what: str = "") -> None:
    """Stop before spending, if this run is big enough to be worth seeing.

    Every start_* calls this. `confirmed` defaults to False everywhere it is
    threaded through, so a launcher that forgets it makes the run ASK -- which
    is the harmless direction. Forgetting the other way is how date-events ran
    181 times and 28% of the project's spend without anyone seeing a number.
    """
    if confirmed or not calls:
        return
    pid, cfg, bare = budget._cfg_for_model(con, model, task)
    in_est, out_est = budget.split_tokens(raw_tokens)
    dollars = budget.dollars_for(cfg, bare, in_est, out_est)
    info = budget.preflight(con, model, calls, dollars, task,
                            raw_tokens=raw_tokens)
    if info["needs_ok"]:
        info["what"] = what
        info["model"] = model
        info["raw_tokens"] = raw_tokens
        raise budget.NeedsConfirmation(info)


def _prev_story_day(con, story_id: int, chapter_id: int) -> float:
    """The clock value carried into this chapter: the nearest preceding chapter
    of the same story with a story_day, else 0 (the base's present)."""
    rows = con.execute(
        "SELECT c.id, c.story_day FROM chapters c JOIN works w ON c.work_id=w.id "
        "WHERE w.story_id=? ORDER BY w.ord, c.ordinal", (story_id,)).fetchall()
    prev = 0.0
    for r in rows:
        if r["id"] == chapter_id:
            break
        if r["story_day"] is not None:
            prev = r["story_day"]
    return prev


def _execute_date_events(run_id, world_id, chapter_ids, model, overridden):
    profile = _world_profile(world_id)
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    con = db.connect()
    done = failed = dated = 0
    for cid in chapter_ids:
        if stop.is_set():
            break
        ch = con.execute("SELECT ordinal, title, text FROM chapters WHERE id=?",
                         (cid,)).fetchone()
        events = con.execute(
            "SELECT id, description FROM events WHERE chapter_id=? ORDER BY id",
            (cid,)).fetchall()
        label = f"Ch {ch['ordinal']}" + (f" · {ch['title']}" if ch["title"] else "")
        # Prefilter BEFORE the budget check, so the estimate is of what will
        # actually be sent rather than of the whole chapter (item 9).
        level = db.get_setting(con, "clock_prefilter")
        sent_text, filt = clockfilter.view(ch["text"], level)
        allowed, reason = budget.check(
            con, budget.estimate_tokens(sent_text) + 500, model, overridden)
        if not allowed:
            _update(con, run_id, budget_exhausted=True)
            log.warning("[run %s] budget exhausted mid-run; stopping: %s", run_id, reason)
            stop.set()
            break
        srow = con.execute(
            "SELECT w.story_id FROM chapters c JOIN works w ON c.work_id=w.id "
            "WHERE c.id=?", (cid,)).fetchone()
        base = db.story_time_base(con, srow["story_id"]) if srow else None
        prev = _prev_story_day(con, srow["story_id"], cid) if srow else 0.0
        t0 = time.time()
        try:
            data, _res, usage = call.ask(
                con, "date-events",
                DATE_EVENTS_PROMPT.format(
                    title=label, text=sent_text, prev=round(prev, 1),
                    excerpt_note=(EXCERPT_NOTE if filt["saved_pct"] else ""),
                    base=base["label"] if base else "the story's first chapter",
                    events="\n".join(f"[{e['id']}] {e['description']}" for e in events)),
                model=model, run_id=run_id, chapter_id=cid, profile=profile)
            n_set = 0
            if isinstance(data, dict):
                # Time only moves forward: clamp to the running clock. The base
                # chapter itself IS day 0 by definition.
                try:
                    day = float(data.get("chapter_day"))
                except (TypeError, ValueError):
                    day = prev
                if base and cid == base["chapter_id"]:
                    day = 0.0
                day = max(day, prev)
                con.execute("UPDATE chapters SET story_day=? WHERE id=?", (day, cid))
                batch_ids = {e["id"] for e in events}
                for k, v in (data.get("events") or {}).items():
                    if not (str(k).isdigit() and int(k) in batch_ids
                            and isinstance(v, dict)):
                        continue
                    try:
                        ev_day = float(v.get("day"))
                    except (TypeError, ValueError):
                        continue
                    marker = v.get("marker")
                    if isinstance(marker, str):
                        # A sloppy model response can leak JSON or commentary
                        # into the marker; keep only the first clean line.
                        marker = (marker.split("}")[0].split("\n")[0]
                                  .strip().strip('"')[:80]) or None
                    else:
                        marker = None
                    con.execute(
                        "UPDATE events SET story_day=?, in_world_date="
                        "COALESCE(NULLIF(in_world_date, ''), ?) "
                        "WHERE id=? AND story_day_curated=0",
                        (ev_day, marker, int(k)))
                    n_set += 1
                con.commit()
            dated += n_set
            done += 1
            # The prefilter's decision rides along with the event that
            # already exists, rather than as a second row per chapter. It is
            # recorded rather than silent because this is the one setting
            # that changes what the model was shown: a date that comes out
            # wrong has to be traceable to it, not look like the model's own
            # mistake.
            stats = {"flashback_events": n_set}
            if filt["level"] != "off":
                stats["clock_filter"] = filt["level"]
                stats["sent_sentences"] = f"{filt['kept']}/{filt['total']}"
                if filt["fallback"]:
                    stats["whole_chapter_sent"] = "no time markers found"
                elif filt["saved_pct"]:
                    stats["chars_saved_pct"] = filt["saved_pct"]
            _record_event(con, run_id, label, "ok", time.time() - t0,
                          usage["input_tokens"], usage["output_tokens"],
                          stats, target=("chapter", cid))
        except (ai.ClaudeError, call.CallRefused) as e:
            failed += 1
            _record_event(con, run_id, label, "failed", time.time() - t0,
                          error=str(e)[:500], target=("chapter", cid))
            log.warning("[run %s] date-events failed on %s: %s",
                        run_id, label, str(e)[:500])
        _update(con, run_id, done=done, failed=failed, events_dated=dated)
    status = "stopped" if stop.is_set() else \
        ("failed" if done == 0 and failed > 0 else "done")
    _update(con, run_id, status=status, done=done, failed=failed,
            events_dated=dated)
    _STOP_EVENTS.pop(run_id, None)
    con.close()


def start_group_prose(world_id: int, group_id: int, model: str, overridden: bool,
                      confirmed: bool = False) -> int:
    con = db.connect()
    _gate(con, model, 1, budget.with_output(
              budget.group_estimate(con, group_id)),
          confirmed, task="prose", what="write a group article")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, detail, created_at) "
        "VALUES ('generate', ?, ?, ?, 'running', ?, ?)",
        (model, world_id, json.dumps([f"group:{group_id}"]),
         json.dumps({"total": 1, "done": 0, "failed": 0, "task": "group-page"}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()

    def worker():
        wcon = db.connect()
        g = wcon.execute("SELECT name FROM groups WHERE id=?", (group_id,)).fetchone()
        label = g["name"] if g else f"group {group_id}"
        log.info("[run %s] generating group page: %s (%s)", run_id, label, model)
        t0 = time.time()
        try:
            _, violations = pages.generate_group_prose(wcon, run_id, group_id, model, overridden)
            _record_event(wcon, run_id, label, "ok", time.time() - t0,
                          stats={"lint_violations": len(violations)},
                          target=("group", group_id))
            _update(wcon, run_id, status="done", done=1, failed=0)
            log.info("[run %s] group page done: %s", run_id, label)
        except Exception as e:  # noqa: BLE001
            _record_event(wcon, run_id, label, "failed", time.time() - t0,
                          error=str(e)[:500], target=("group", group_id))
            _update(wcon, run_id, status="failed", done=0, failed=1,
                    errors=[str(e)[:500]])
            log.warning("[run %s] group page FAILED: %s — %s", run_id, label, str(e)[:500])
        finally:
            wcon.close()

    threading.Thread(target=worker, daemon=True).start()
    return run_id


def start_generate(world_id: int, entity_ids: list[int], model: str,
                   overridden: bool, length_scale: float = 1.0,
                   confirmed: bool = False, call_depth: str = "") -> int:
    con = db.connect()
    _gate(con, model, len(entity_ids),
          budget.with_output(sum(budget.prose_estimate(con, e)
                                 for e in entity_ids)),
          confirmed, task="prose",
          what=f"write {len(entity_ids)} articles")
    cur = con.execute(
        "INSERT INTO runs (kind, model, world_id, target_entities, status, detail, created_at) "
        "VALUES ('generate', ?, ?, ?, 'running', ?, ?)",
        (model, world_id, json.dumps(entity_ids),
         json.dumps({"total": len(entity_ids), "done": 0, "failed": 0}), time.time()))
    run_id = cur.lastrowid
    con.commit()
    con.close()
    t = threading.Thread(target=_execute_generate, daemon=True,
                         args=(run_id, world_id, entity_ids, model, overridden,
                               length_scale, call_depth))
    t.start()
    return run_id


def _world_profile(world_id: int) -> str:
    """This world's profile, for a run kind with no screen to override it.

    `start_scan_next`, `start_census`, `start_refine`, `start_finish` and
    `start_second_look` all take `profile=` because each has a launch screen
    that can pick one. The type sweep, the summary refresh, the story clock,
    a group article and a batch generate are one-press buttons with no such
    screen — so the world's own profile IS the answer, and threading a
    parameter through their eight routers would only add eight places to
    forget it.

    Wrapped, and it falls back to the shipped default: a run must not fail
    because a profile lookup did.
    """
    try:
        from . import db_next as _dn, profiles as _profiles
        ncon = _dn.connect()
        try:
            return _profiles.active(ncon, world_id)
        finally:
            ncon.close()
    except Exception:                                         # noqa: BLE001
        from . import profiles as _profiles
        return _profiles.DEFAULT_PROFILE


def _profile_article_dials(world_id: int) -> tuple[float, str, int]:
    """(length_scale, call_depth, verify_batch) for this world, from its
    profile.

    THIS IS WHERE THE CARDS BECOME TRUE. `call_depth` and `length` were
    declared by every profile and read by nothing; the cards advertised
    "article work planned" and no code performed it. Resolved through the
    matrix like every other dial, so a run-layer override still outranks the
    profile.

    Wrapped: the rebuilt database is a separate file, and prose generation
    must not stop working because it is absent. A missing profile means the
    shipped defaults, which is what generation used before this existed.
    """
    try:
        from . import call_depth as _cd, db_next as _dn, matrix as _mx
        from . import pages as _pages, profiles as _profiles
        ncon = _dn.connect()
        try:
            scopes = {"profile": _profiles.active(ncon, world_id)}
            length, _ = _mx.layered(ncon, "length", **scopes)
            depth, _ = _mx.layered(ncon, "call_depth", **scopes)
            vbatch, _ = _mx.layered(ncon, "verify_batch", **scopes)
        finally:
            ncon.close()
        try:
            vbatch = int(_mx.DEFAULTS["verify_batch"] if vbatch is None
                         else vbatch)
        except (TypeError, ValueError):
            vbatch = 1
        return (_pages.DEPTHS.get(str(length or "").lower(), 1.0),
                _cd.clean(depth), vbatch)
    except Exception:                                         # noqa: BLE001
        from . import call_depth as _cd
        return 1.0, _cd.DEFAULT, 1


def _execute_generate(run_id, world_id, entity_ids, model, overridden,
                      length_scale=1.0, call_depth=""):
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    # The caller passes a length only when the author picked one on the
    # Generation tab; 1.0 means "unset", so the profile answers instead.
    profile_len, call_depth_name, verify_batch = _profile_article_dials(world_id)
    if length_scale == 1.0:
        length_scale = profile_len
    # HIS PICK OUTRANKS THE PROFILE. Empty means he did not pick, so the
    # profile answers — the same rule as every other dial.
    if call_depth:
        from . import call_depth as _cd
        call_depth_name = _cd.clean(call_depth)
    con = db.connect()
    done = failed = 0
    errors = []
    run_t0 = time.time()
    lines: list[dict] = []
    for eid in entity_ids:
        if stop.is_set():
            break
        allowed, reason = budget.check(
            con, budget.prose_estimate(con, eid), model, overridden)
        if not allowed:
            _update(con, run_id, budget_exhausted=True)
            log.warning("[run %s] budget exhausted mid-run; stopping: %s", run_id, reason)
            stop.set()
            break
        name_row = con.execute("SELECT name FROM entities WHERE id=?", (eid,)).fetchone()
        label = name_row["name"] if name_row else f"entity {eid}"
        log.info("[run %s] generating prose page: %s (%s)", run_id, label, model)
        t0 = time.time()
        # WHERE THIS ARTICLE'S TOKENS START. Every call `generate_prose` makes
        # goes through `budget.record`, which writes a `token_log` row against
        # this run — so what the article cost is already recorded, and the
        # event simply never read it. A generate showed `0 / 0` tokens on the
        # run screen for the most expensive call in the app (his report,
        # 2026-09-03).
        mark = con.execute("SELECT COALESCE(MAX(id), 0) m FROM token_log"
                           ).fetchone()["m"]
        # ONE NARRATION VOCABULARY. A scan writes `detail.log` and a generate
        # wrote `detail.steps` — the same list of lines under two names — and
        # the run screen only knows how to render `log`. So an article that
        # took ninety seconds showed "No events yet" on the run page for the
        # whole ninety, while the modal beside it narrated every step (his
        # report, 2026-09-03, with both screens side by side).
        #
        # The run's log is CUMULATIVE across the articles in the run, so the
        # page reads as one run rather than restarting at each entity.
        def progress(msg: str) -> None:
            lines.append({"t": round(time.time() - run_t0, 1), "msg": msg,
                          "lv": "detail"})
            _update(con, run_id, stage=f"{label}: {msg}"[:140],
                    log=_keep(lines))
            log.info("[run %s] %s: %s", run_id, label, msg)

        try:
            _, violations = pages.generate_prose(
                con, run_id, eid, model, overridden, progress=progress,
                length_scale=length_scale, call_depth_name=call_depth_name,
                verify_batch=verify_batch,
                stop=stop)
            secs = time.time() - t0
            spent = con.execute(
                "SELECT COALESCE(SUM(input_tokens),0) i, "
                "COALESCE(SUM(output_tokens),0) o, COUNT(*) c "
                "FROM token_log WHERE run_id=? AND id > ?",
                (run_id, mark)).fetchone()
            _record_event(con, run_id, label, "ok", secs,
                          input_tokens=spent["i"], output_tokens=spent["o"],
                          stats={"lint_violations": len(violations),
                                 "calls": spent["c"]},
                          target=("entity", eid))
            log.info("[run %s] page done in %.0fs: %s%s", run_id, secs, label,
                     " (failed lint, flagged)" if violations else "")
            done += 1
        except Exception as e:  # noqa: BLE001
            # A page the author stopped is not a page that failed. The two
            # arrived here identically while the only way to interrupt was to
            # kill the in-flight call, so pressing STOP wrote "page FAILED"
            # into the log and counted against the run's failure tally.
            if stop.is_set():
                _record_event(con, run_id, label, "stopped", time.time() - t0,
                              target=("entity", eid))
                log.info("[run %s] page stopped: %s", run_id, label)
                break
            _record_event(con, run_id, label, "failed", time.time() - t0,
                          error=str(e)[:500], target=("entity", eid))
            log.warning("[run %s] page FAILED: %s — %s", run_id, label, str(e)[:500])
            failed += 1
            errors.append(f"{label}: {str(e)[:500]}")
        _update(con, run_id, done=done, failed=failed, errors=errors[-5:])
    status = "stopped" if stop.is_set() else \
        ("failed" if done == 0 and failed > 0 else "done")
    _update(con, run_id, status=status, done=done, failed=failed)
    _STOP_EVENTS.pop(run_id, None)
    con.close()


# --------------------------------------------------------------------------
# WHAT A RUN IS FOR, AND WHAT IT ACTUALLY DID (his note 2026-09-03)
# --------------------------------------------------------------------------
# *"Make sure each run clearly states WHAT it achieves and actually DID in
# its own dedicated box. Expanding that box: links to articles made, entities
# made, etc."*
#
# THE SCREEN WAS SPEAKING ONE RUN KIND'S LANGUAGE FOR ALL OF THEM. A census
# run showed "1/1 chapters · 0 new entities · 0 facts" while its own log said
# it had counted 102 names and ruled 4 - so the summary read as a run that
# achieved nothing, on a run that did exactly what it was asked. Those tiles
# are the SCAN's vocabulary, and four of the five mean nothing to a census, a
# generate or a Finish.
#
# So: one line saying what this KIND of run is for, and a count of what THIS
# run produced, read back off the `run_id` every model-made row already
# carries. That stamp has been on every row since the rebuild began and
# nothing had ever read it - the same shape as `citations.role` and the
# contradiction flag.
PURPOSE = {
    "reread": "Throws one kind of the record away and reads every chapter "
              "you have already read again, asking only for that kind - so a "
              "new model or a changed ask can be judged without a full "
              "rescan.",
    "scan": "Reads your chapters and proposes what the story says — names, "
            "facts, events, relationships and plot questions.",
    "census": "Counts every name in the whole book before any model runs, "
              "and rules what a count cannot settle on its own.",
    "finish": "The passes that read the WHOLE book rather than one chapter: "
              "the book sweep, the thread reread, the payoff check and the "
              "free tidying.",
    "generate": "Writes articles from what the record already holds. It "
                "proposes no new facts.",
    "refine": "Goes back over entities that already exist and fills in what "
              "the first reading missed.",
    "refine-next": "Re-reads a chosen part of the record against the "
                   "manuscript and judges what is there.",
    "second-look": "Judges what a scan produced — cutting, sharpening, "
                   "closing and merging rather than adding.",
    "rebuild": "Rebuilds derived material from the record. Nothing new is "
               "proposed.",
}

# Each kind, the table it lives in, how it reads, and where one of them is.
# `None` for a link means the kind has no page of its own and the queue is
# where it is ruled on.
# BOTH FORMS, DECLARED. Appending "s" renders "4 name ruleds" and
# "3 entitys", which is the sort of thing that makes a screen look unfinished
# however well it works — the same reason `review.PLURAL` exists.
_PRODUCED = (
    ("entities", "entity", "entities", "name", "/world/{w}/entity/{id}"),
    ("facts", "fact", "facts", "statement", None),
    ("events", "event", "events", "description", None),
    ("relationships", "relationship", "relationships", "note", None),
    ("threads", "plot question", "plot questions", "description", None),
    ("aliases", "other name", "other names", "alias", None),
    ("proposals", "proposed change", "proposed changes", "reason", None),
)
# WHAT A RUN COUNTS. The run screen said "0/1 chapters" over a generate, which
# writes articles — his report of 2026-09-03, with the screenshot. One word per
# kind, from the one place, so the tile and the narration cannot disagree.
UNIT = {"scan": "chapters", "reread": "chapters",
        "generate": "articles", "census": "names",
        "refine": "entities", "rebuild": "entities", "groups": "groups",
        "secondlook": "entities", "finish": "passes"}
SAMPLE = 8


def achieved(con, run_id: int, world_id: int = 0) -> dict:
    """What this run produced, by kind, with a few of them to click.

    READ BACK OFF `run_id`, exactly. Nothing here is inferred from a time
    window: every row a model made carries the run that made it, and a
    report built on "rows created while the run happened" would credit a
    run with whatever he was doing in another tab.

    `count` is everything; `sample` is the first few, because a scan that
    made 400 facts should say 400 and show a handful rather than render a
    page nobody can read.
    """
    out = {"purpose": "", "kinds": [], "total": 0}
    row = con.execute("SELECT kind, world_id FROM runs WHERE id=?",
                      (run_id,)).fetchone()
    if row is None:
        return out
    out["purpose"] = PURPOSE.get(row["kind"], "")
    world_id = world_id or row["world_id"] or 0
    for table, one, many, claim, href in _PRODUCED:
        try:
            n = con.execute(
                f"SELECT COUNT(*) c FROM {table} WHERE run_id=?",
                (run_id,)).fetchone()["c"]
        except Exception:                                     # noqa: BLE001
            continue
        if not n:
            continue
        sample = [{"id": r["id"],
                   "label": (r["claim"] or "").strip()[:90] or f"#{r['id']}",
                   "href": href.format(w=world_id, id=r["id"]) if href else ""}
                  for r in con.execute(
                      f"SELECT id, {claim} AS claim FROM {table} "
                      f"WHERE run_id=? ORDER BY id LIMIT {SAMPLE}",
                      (run_id,))]
        out["kinds"].append({"key": table, "label": one if n == 1 else many,
                             "count": n, "sample": sample,
                             "more": max(0, n - SAMPLE)})
        out["total"] += n

    # THE ARTICLES, which are not a table stamped with a run: a page is
    # rewritten in place, so "which run wrote this" lives in the run's own
    # events rather than on the row. This is the one he asked for by name.
    pages = [{"id": e["target_id"], "label": e["label"] or f"#{e['target_id']}",
              "href": f"/world/{world_id}/entity/{e['target_id']}"}
             for e in con.execute(
                 "SELECT DISTINCT target_id, label FROM run_events WHERE "
                 "run_id=? AND target_kind='entity' AND status='ok' "
                 "ORDER BY id", (run_id,))]
    if pages:
        out["kinds"].append({"key": "pages",
                             "label": "article" if len(pages) == 1
                                      else "articles",
                             "count": len(pages), "sample": pages[:SAMPLE],
                             "more": max(0, len(pages) - SAMPLE)})
        out["total"] += len(pages)

    # AND THE NAMES A CENSUS RULED, which is the case that prompted all of
    # this: the run that showed "0 new entities, 0 facts" had ruled four.
    try:
        named = con.execute(
            "SELECT id, name, ruling FROM cast_candidates WHERE run_id=? "
            "ORDER BY uses DESC", (run_id,)).fetchall()
    except Exception:                                         # noqa: BLE001
        named = []
    if named:
        out["kinds"].append({
            "key": "cast",
            "label": "name ruled" if len(named) == 1 else "names ruled",
            "count": len(named),
            "sample": [{"id": r["id"], "label": f"{r['name']} — {r['ruling']}",
                        "href": f"/world/{world_id}/cast?q={r['name']}"}
                       for r in named[:SAMPLE]],
            "more": max(0, len(named) - SAMPLE)})
        out["total"] += len(named)
    return out
