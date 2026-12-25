"""Runs, token history, and the call logs (what was actually sent to Claude)."""
import json
import time

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import ai, budget, diagnostics, profiles, runner, web
from ..ai import LOG_DIR as CALL_LOG_DIR
from ..web import db_conn, get_or_404, render

router = APIRouter()

# How a run's kind reads to the author. The table stores four machine words;
# these are what the persistent indicator says out loud.
RUN_VERBS = {"scan": "Scanning", "refine": "Refining",
             "generate": "Writing articles", "rebuild": "Rebuilding"}


# How long a finished run stays announced. Long enough to be seen after
# walking away from the machine for a moment; short enough that coming back an
# hour later does not greet you with news you already knew.
FINISHED_WINDOW_S = 120


@router.get("/running.json")
def running():
    """Everything running right now, and anything that just finished (4c).

    A run outlives the page that launched it: the run modal only exists while
    you are standing on that page with it open, so navigating away used to
    lose sight of a scan entirely — it kept going, invisibly, and the only way
    back was to remember which world's Runs page to open. Worse, NOTHING
    announced completion, so a finished run was as silent as a running one.

    Deliberately world-agnostic and cheap: the progress numbers come out of
    the same `detail` blob the run modal already reads, so there is no second
    source of truth about how far along a run is."""
    now = time.time()

    def shape(r, d):
        done, total = int(d.get("done") or 0), int(d.get("total") or 0)
        return {
            "id": r["id"], "world_id": r["world_id"],
            "world": r["world"] or "",
            "verb": RUN_VERBS.get(r["kind"], r["kind"]),
            "done": done, "total": total,
            "failed": int(d.get("failed") or 0),
            "stage": d.get("stage") or "",
            "href": f"/world/{r['world_id']}/runs/{r['id']}",
        }

    def detail_of(r):
        try:
            return json.loads(r["detail"]) if r["detail"] else {}
        except ValueError:
            # One unreadable row must not take down the indicator, which
            # renders on every page in the app.
            return {}

    cols = ("r.id, r.kind, r.world_id, r.detail, r.created_at, r.status, "
            "r.finished_at, w.name AS world")
    live, finished = [], []
    with db_conn() as con:
        for r in con.execute(
                f"SELECT {cols} FROM runs r LEFT JOIN worlds w ON w.id=r.world_id "
                "WHERE r.status='running' ORDER BY r.created_at").fetchall():
            d = detail_of(r)
            item = shape(r, d)
            elapsed = max(0.0, now - (r["created_at"] or now))
            item["elapsed"] = int(elapsed)
            # The ETA is derived from THIS run's own pace rather than from the
            # launch estimate, so it corrects itself as the run goes and does
            # not keep quoting a number the run has already disproved. Nothing
            # is claimed until an item has actually finished.
            remaining = item["total"] - item["done"] - item["failed"]
            if item["done"] and remaining > 0 and elapsed > 0:
                item["eta"] = int(elapsed / item["done"] * remaining)
            # What it is chewing on right now — the line he wanted carried
            # out of the run modal and onto the indicator.
            current = d.get("current") or []
            item["current"] = [str(x) for x in current][:2]
            live.append(item)

        for r in con.execute(
                f"SELECT {cols} FROM runs r LEFT JOIN worlds w ON w.id=r.world_id "
                "WHERE r.status != 'running' AND r.finished_at IS NOT NULL "
                "AND r.finished_at > ? ORDER BY r.finished_at",
                (now - FINISHED_WINDOW_S,)).fetchall():
            item = shape(r, detail_of(r))
            item["status"] = r["status"]
            item["ago"] = int(now - r["finished_at"])
            # Severity is item 4's, so a finished run reads the same way as
            # every other thing the app says. A clean finish is success; a
            # partial one is a warning, because "done" must not hide failures.
            if r["status"] == "done":
                item["sev"] = "warning" if item["failed"] else "success"
            elif r["status"] == "stopped":
                item["sev"] = "info"
            else:
                item["sev"] = "error"
            finished.append(item)
    return JSONResponse({"runs": live, "finished": finished})


@router.get("/world/{world_id}/runs/{run_id}", response_class=HTMLResponse)
def run_detail(request: Request, world_id: int, run_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        r = get_or_404(con.execute(
            "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone(), "run")
        run = {**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else {}}
        events = [{**dict(e), "stats": json.loads(e["stats"] or "{}")}
                  for e in con.execute(
            "SELECT * FROM run_events WHERE run_id=? ORDER BY id", (run_id,)).fetchall()]
        totals = {
            "input": sum(e["input_tokens"] for e in events),
            "output": sum(e["output_tokens"] for e in events),
            "seconds": sum(e["seconds"] or 0 for e in events),
            "entities": sum(e["stats"].get("new_entities", 0) for e in events),
            "facts": sum(e["stats"].get("facts", 0) for e in events),
        }
        # FINISH IS OFFERED WHERE IT WAS NOT REACHED (plan 5.3). Every
        # whole-book pass is gated on the run not having been stopped, and
        # runs 1, 2 and 4 on his record were all stopped - so the payoff pass
        # had never executed once. A stopped or failed SCAN is exactly the run
        # that never got them.
        offer_finish = (r["kind"] == "scan"
                        and r["status"] in ("stopped", "failed"))
        open_threads = con.execute(
            "SELECT COUNT(*) n FROM threads t JOIN stories s ON t.story_id=s.id "
            "WHERE s.world_id=? AND t.thread_state='open' AND "
            "t.status != 'obsolete'", (world_id,)).fetchone()["n"]
        # WHAT IT WAS FOR AND WHAT IT MADE, his note 2026-09-03. Read back
        # off the `run_id` every model-made row carries, which had been
        # stamped since the rebuild began and read by nothing.
        did = runner.achieved(con, run_id, world_id)
    return render(request, "run_detail.html", world=dict(world), run=run,
                  events=events, totals=totals, offer_finish=offer_finish,
                  open_threads=open_threads, did=did)


@router.post("/world/{world_id}/runs/finish")
def finish_run(request: Request, world_id: int, model: str = Form(""),
               confirm: bool = Form(False)):
    """Run the whole-book passes now — the book sweep, the thread reread, the
    payoff question, the scoring, the oversight sweep and the cleanups.

    THE SAME `scan.finish` a completed scan chains, so there is one definition
    of what finishing means and a stopped run gets exactly what a finished one
    got.
    """
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        chosen = model or ai.scan_model(con)
        profile = profiles.active(con, world_id)
    try:
        run_id = runner.start_finish(world_id, chosen, profile=profile,
                                     confirmed=confirm)
    except budget.NeedsConfirmation:
        raise
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.get("/world/{world_id}/runs/{run_id}/status.json")
def run_status(world_id: int, run_id: int):
    with db_conn() as con:
        r = con.execute("SELECT status, detail FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        return JSONResponse({"error": "no such run"}, status_code=404)
    return JSONResponse({"status": r["status"],
                         "detail": json.loads(r["detail"]) if r["detail"] else {}})


@router.post("/world/{world_id}/runs/{run_id}/stop")
def stop_run(world_id: int, run_id: int):
    runner.stop_run(run_id)
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/runs/{run_id}/force_stop")
def force_stop_run(world_id: int, run_id: int):
    """The escalation behind Stop (his ask, 2026-09-09): offered once a run
    is already `stopping`, seals the row and abandons the worker — anything
    mid-flight is lost."""
    runner.force_stop(run_id)
    return RedirectResponse(f"/world/{world_id}/runs/{run_id}",
                            status_code=303)


@router.get("/runs", response_class=HTMLResponse)
def all_runs_view(request: Request):
    """Every run, across every world, reachable without picking a world first.

    The all-worlds list already existed behind `?all=1` on a world's own runs
    page — which meant you could only see across worlds by first being inside
    one of them. Runs are a property of the INSTALL, not of a world (the
    indicator in 4c is world-agnostic for the same reason), so it belongs in
    the System menu beside the call logs."""
    return runs_view(request, None, all=1)


@router.get("/world/{world_id}/runs", response_class=HTMLResponse)
def runs_view(request: Request, world_id: int | None, all: int = 0):
    with db_conn() as con:
        # world_id is None on the system-level list: there is no world to
        # scope to, and none to 404 on.
        world = None
        if world_id is not None:
            world = dict(get_or_404(con.execute(
                "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(),
                "world"))
        where, params = ("", []) if all else ("WHERE r.world_id=?", [world_id])
        runs = []
        for r in con.execute(
            f"SELECT r.*, w.name AS world_name FROM runs r "
            f"LEFT JOIN worlds w ON r.world_id=w.id {where} "
            "ORDER BY r.id DESC LIMIT 50", params).fetchall():
            try:
                detail = json.loads(r["detail"]) if r["detail"] else {}
            except ValueError:
                # The runs page is where an author goes when something went
                # wrong, so one unreadable row must not take the whole list
                # down with it. /running.json already tolerated this; this
                # page did not.
                detail = {}
            spend = con.execute(
                "SELECT COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o "
                "FROM token_log WHERE run_id=?", (r["id"],)).fetchone()
            runs.append({**dict(r), "detail": detail, "tokens_in": spend["i"],
                         "tokens_out": spend["o"]})
        hist = budget.history(con)
    return render(request, "runs.html", world=world, runs=runs, hist=hist,
                  all_worlds=bool(all))


@router.post("/world/{world_id}/runs/{run_id}/export_log")
def export_run_log(world_id: int, run_id: int, level: str = Form("")):
    """Write this run out as a readable file and show the author where it is.

    "Export the log, or find the one already on file" — so a second press on
    an unchanged run does not claim to have made something it merely found.

    ANONYMISED, like every file this app writes (his rule, 2026-08-29): a log
    is fully honest only inside the application. The page you are standing on
    shows names; the file it writes says `entity 397`, and says so in its own
    first lines."""
    with db_conn() as con:
        if not con.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
            return web.flash(f"/world/{world_id}/runs",
                             "That run is gone.", "error")
        lvl = diagnostics.clean_level(level)
        path, created = diagnostics.write_run_log(con, run_id,
                                                  web.RUN_LOG_DIR, lvl)
    opened = web.reveal(path)
    made = "Log written" if created else "That log was already on file"
    # A file that names his characters must SAY so at the moment it is made,
    # not only inside itself where it is read after the fact.
    if lvl == "names":
        return web.flash(
            f"/world/{world_id}/runs/{run_id}",
            f"{made}: {path.name}. It contains your world's and characters' "
            "names, so keep it on this computer.", "warning")
    if opened:
        return web.flash(f"/world/{world_id}/runs/{run_id}",
                         f"{made}: {path.name}. The folder is open.", "success")
    # Opening a window can fail for perfectly good reasons; the path is the
    # part the author actually needs.
    return web.flash(f"/world/{world_id}/runs/{run_id}",
                     f"{made}: {path}", "success")


@router.get("/logs", response_class=HTMLResponse)
def call_logs(request: Request):
    # rglob, because a run's calls live in `call_logs/run-<id>/` since
    # 2026-09-06. Sorted by name rather than path so the newest call is first
    # whichever run made it — the file name starts with its timestamp.
    files = []
    if CALL_LOG_DIR.is_dir():
        found = sorted(CALL_LOG_DIR.rglob("*.json"),
                       key=lambda p: p.name, reverse=True)[:100]
        for p in found:
            files.append({"name": p.relative_to(CALL_LOG_DIR).as_posix(),
                          "size_kb": p.stat().st_size // 1024})
    return render(request, "logs.html", files=files, entry=None)


@router.get("/logs/{name:path}", response_class=HTMLResponse)
def call_log_view(request: Request, name: str):
    # `:path` so `run-12/2026...json` reaches this at all. That makes the
    # containment check load-bearing rather than incidental: resolve first,
    # then require the result to sit under the log directory, which is what
    # stops `../` from reading anything else on disk.
    root = CALL_LOG_DIR.resolve()
    path = (CALL_LOG_DIR / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return web.notice(
            request, "error", "That call log is not there any more.",
            remedy="Call logs are files on disk, so one can be deleted or "
                   "cleared out while a page still links to it.",
            actions=[{"href": "/", "label": "Home"}], status_code=404)
    entry = json.loads(path.read_text(encoding="utf-8"))
    if "response" not in entry:
        # Legacy pre-provider record: {model, prompt, stdout, stderr} with
        # the CLI's JSON payload still inside stdout.
        stdout = entry.get("stdout", "")
        try:
            payload = json.loads(stdout)
            entry["response"] = payload.get("result", "")
            entry["usage"] = payload.get("usage", {})
        except json.JSONDecodeError:
            entry["response"] = stdout
            entry["usage"] = {}
    return render(request, "logs.html", files=[], entry=entry, entry_name=name)
