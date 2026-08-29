"""Background run execution. Runs are launched by an explicit, previewed click,
then processed on a worker thread; the GUI polls the runs table for progress.
A failed chapter never blocks the rest of a run.
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import (ai, authority, budget, continuity, db, extraction, mentions,
               pages, terminology)

log = logging.getLogger("wikimatica")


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
    """Signal a run to stop and kill its in-flight claude processes.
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
    log.info("[run %s] STOP requested; killed %s in-flight claude process(es)",
             run_id, killed)
    return killed


def _update(con, run_id: int, status: str | None = None, **detail) -> None:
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
              sort_out: bool = False) -> int:
    """items for scan/refine: [{chapter_id, story_id, title, text, is_excerpt}].
    Returns the run id immediately; work happens on a thread."""
    con = db.connect()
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

    def add_log(wcon, msg, err=False):
        """One line into the run's rolling log — the modal renders these live,
        so a run is never a silent progress bar."""
        with lock:
            state["log"].append({"t": int(time.time() - t_start),
                                 "msg": msg[:220], "err": bool(err)})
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


RETYPE_PROMPT = """A wiki for a work of fiction has a category called "{label}".
{hint}
Below are entities currently filed under other categories. Say which ones
genuinely belong in "{label}" instead. Be strict: only move an entity when its
facts make the category obviously correct. Most entities belong where they are.

Respond with ONLY a JSON object mapping id to a short reason, listing ONLY the
entities that should move: {{"12": "a spell, not an object", "31": "…"}}
An empty object is a fine answer.

{entities}"""


def start_type_sweep(world_id: int, type_key: str, model: str,
                     overridden: bool) -> int:
    """Ask a utility model which existing entities belong in a (usually
    just-created) category. Nothing moves: every hit becomes a pending
    proposal for the Queue."""
    con = db.connect()
    row = con.execute("SELECT label FROM entity_types WHERE world_id=? AND key=?",
                      (world_id, type_key)).fetchone()
    label = row["label"] if row else type_key
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM entities WHERE world_id=? AND status IN ('active','dormant') "
        "AND type != ?", (world_id, type_key)).fetchall()]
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
            data, usage = ai.call_json(
                RETYPE_PROMPT.format(label=label, hint=hint,
                                     entities="\n".join(lines)),
                model, run_id=run_id, task="type-sweep")
            budget.record(con, run_id, "type-sweep", model, world_id,
                          usage["input_tokens"], usage["output_tokens"], overridden)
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


def start_summaries(world_id: int, model: str, overridden: bool) -> int:
    """Batch-refresh entity summaries: ~30 entities per Claude call."""
    con = db.connect()
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM entities WHERE world_id=? AND status='active'",
        (world_id,)).fetchall()]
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
            data, usage = ai.call_json(
                SUMMARY_PROMPT.format(entities="\n".join(lines)), model,
                run_id=run_id, task="summaries")
            budget.record(con, run_id, "summaries", model, world_id,
                          usage["input_tokens"], usage["output_tokens"], overridden)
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
        except ai.ClaudeError as e:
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

{text}"""


def start_date_events(world_id: int, model: str, overridden: bool,
                      limit: int | None = None, reclock: bool = False) -> int:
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
        allowed, reason = budget.check(
            con, budget.estimate_tokens(ch["text"]) + 500, model, overridden)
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
            data, usage = ai.call_json(
                DATE_EVENTS_PROMPT.format(
                    title=label, text=ch["text"], prev=round(prev, 1),
                    base=base["label"] if base else "the story's first chapter",
                    events="\n".join(f"[{e['id']}] {e['description']}" for e in events)),
                model, run_id=run_id, task="date-events")
            budget.record(con, run_id, "date-events", model, world_id,
                          usage["input_tokens"], usage["output_tokens"], overridden)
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
            _record_event(con, run_id, label, "ok", time.time() - t0,
                          usage["input_tokens"], usage["output_tokens"],
                          {"flashback_events": n_set}, target=("chapter", cid))
        except ai.ClaudeError as e:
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


def start_group_prose(world_id: int, group_id: int, model: str, overridden: bool) -> int:
    con = db.connect()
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
                   overridden: bool, depth: float = 1.0) -> int:
    con = db.connect()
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
                               depth))
    t.start()
    return run_id


def _execute_generate(run_id, world_id, entity_ids, model, overridden,
                      depth=1.0):
    stop = _STOP_EVENTS.setdefault(run_id, threading.Event())
    con = db.connect()
    done = failed = 0
    errors = []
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
        steps: list[dict] = []

        def progress(msg: str) -> None:
            steps.append({"t": round(time.time() - t0, 1), "msg": msg})
            _update(con, run_id, stage=msg, steps=steps[-14:])
            log.info("[run %s] %s: %s", run_id, label, msg)

        try:
            _, violations = pages.generate_prose(con, run_id, eid, model, overridden,
                                                 progress=progress, depth=depth)
            secs = time.time() - t0
            _record_event(con, run_id, label, "ok", secs,
                          stats={"lint_violations": len(violations)},
                          target=("entity", eid))
            log.info("[run %s] page done in %.0fs: %s%s", run_id, secs, label,
                     " (failed lint, flagged)" if violations else "")
            done += 1
        except Exception as e:  # noqa: BLE001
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
