"""Wikimatica: local FastAPI app assembly.

Routes live in wikimatica/routers/ (one module per GUI section); shared
plumbing (templates, render, DB lifetimes) in wikimatica/web.py.
"""
import logging
import logging.handlers
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import budget, db, updater, web
from . import project as _project

# A PROJECT FOLDER, if the pointer names one, becomes this run's record and
# folders. Before the routers import: `routers.library` binds the manuscripts
# folder when it is imported.
_project.activate()

from .providers import base as _providers_base
from .routers import (appearance, cast, entities, groups, library, misc,
                      review_next, runs, scans, setup, threads_notes, pick,
                      website, buildwiki, infoboxes, articlestyle,
                      projects, gdrive)

app = FastAPI(title="Wikimatica")

# Brand assets (favicon, PWA icons, the mark) — the app's only static mount.
_ASSETS = Path(__file__).resolve().parent.parent / "assets"
if _ASSETS.is_dir():
    app.mount("/assets", StaticFiles(directory=_ASSETS), name="assets")

# Scan narration goes to the start.bat console AND wikimatica.log on disk.
_logger = logging.getLogger("wikimatica")
_logger.setLevel(logging.INFO)
if not _logger.handlers:
    _fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    _sh = logging.StreamHandler()
    _sh.setFormatter(_fmt)
    _logger.addHandler(_sh)
    # ROTATED, since 2026-09-05. This was a plain FileHandler and the file had
    # reached 7.5 MB — and it is the file every error page sends him to
    # ("Reference {ref}. Details are in wikimatica.log"), so the one thing it
    # has to support is finding a short code in it. `housekeeping` prunes the
    # per-call logs and the ledger and never touched this one, because a log
    # a handler holds open is the logger's business rather than the policy's.
    #
    # Five 2 MB files: a scan narrates hundreds of lines and he reads the log
    # after a run that went wrong, so a day or two of history is the useful
    # window and anything older is what `call_logs/` already keeps properly.
    _fh = logging.handlers.RotatingFileHandler(
        Path(__file__).resolve().parent.parent / "wikimatica.log",
        maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _logger.addHandler(_fh)

_bak = db.backup()
if _bak:
    _logger.info("database backed up to %s", _bak.name)
db.init()

# Runs execute on this server's threads, so any 'running' row at startup was
# orphaned by a restart or crash. Mark it stopped so the UI never shows a ghost.
_con = db.connect()
_con.execute("UPDATE runs SET status='stopped' WHERE status='running'")
_con.commit()

# How many SUCCESSFUL call logs to keep on disk, from the same settings table
# the rest of the housekeeping policy lives in. Read once at startup because
# `providers.base` prunes on every call and has no database of its own; a
# changed setting takes effect on the next restart, which is the same
# contract every other policy value here has.
try:
    _providers_base.LOG_KEEP = int(
        db.get_setting(_con, "prune_call_logs_keep") or _providers_base.LOG_KEEP)
except (TypeError, ValueError):
    pass                      # a hand-edited setting must not stop the app
_con.close()

# review_next is the first router on the REBUILT schema. The two coexist until
# cutover: it shares the shell and theme, and touches `wikimatica-next.db` only.
for _mod in (library, scans, entities, groups, threads_notes, runs, setup,
             appearance, misc, review_next, pick, cast, website,
             buildwiki, infoboxes, articlestyle, projects, gdrive):
    app.include_router(_mod.router)


# --- nothing leaves the app looking like a stack trace (item 5a) ---------
# There were no exception handlers at all, so anything nobody anticipated
# rendered FastAPI's own error page: no sidebar, no theme, no way back, and
# for a 500 a full traceback carrying the user's directory structure and
# Windows username. A writer cannot act on any of that, and it is exactly the
# text they would paste into a public issue.

@app.exception_handler(budget.NeedsConfirmation)
async def _needs_confirmation(request: Request, exc: budget.NeedsConfirmation):
    """A run big enough to be worth seeing first.

    ONE handler for every launcher there is or will be. The alternative was a
    check at each of a dozen launch sites, which is precisely the arrangement
    that let the most expensive run in the app ship without one.

    It re-offers the SAME form with `confirm` added, so saying yes runs
    exactly what was asked for -- no re-picking a model, no losing a
    selection.
    """
    info = exc.info
    try:
        form = dict(await request.form())
    except Exception:                                         # noqa: BLE001
        form = {}
    form.pop("confirm", None)
    # WHY it is larger, not merely that it is. "48 calls" alone leaves the
    # reader to guess what usual was, and the threshold that was crossed is
    # already in the info `preflight` returns - it just was not being said.
    policy = info.get("policy") or {}
    limits = []
    if policy.get("calls"):
        limits.append(f"{int(policy['calls']):,} calls")
    if policy.get("dollars") and info.get("mode") == "dollars":
        limits.append(f"${float(policy['dollars']):,.2f}")
    if len(limits) == 1:
        tail = f" — above your limit of {limits[0]}."
    elif limits:
        tail = f" — above your limits of {' and '.join(limits)}."
    else:
        tail = "."
    why = f"This run is {', '.join(info['reasons'])}" + tail

    # ANSWER IN THE SHAPE THE CALLER ASKED FOR. The run modal posts with
    # `Accept: application/json` and parses the reply; handing it this HTML
    # page made `JSON.parse` throw on the doctype, and the modal reported
    # "Network error: SyntaxError" for a run that was merely waiting to be
    # confirmed. Same question, same words, same `confirm` answer - the modal
    # re-submits with it set.
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse(
            {"error": why + " Nothing has been spent yet. "
                      "Do you wish to continue?",
             "needs_confirm": True,
             "reasons": info["reasons"],
             "what": info.get("what", "")},
            status_code=409)
    return web.notice(
        request, "warning", why,
        remedy=("Nothing has been spent yet. Run it if that is what you "
                "meant, or go back and narrow it down. The thresholds are "
                "yours to set in System settings."),
        resubmit={"action": str(request.url.path), "fields": form},
        actions=[{"href": "/settings#preflight",
                  "label": "Change when this asks"}],
        title="Before this runs")


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    """404s and the other deliberate HTTP refusals, in the app's own chrome."""
    if exc.status_code == 404:
        return web.notice(
            request, "error", "There is nothing at that address.",
            remedy=str(exc.detail or "").strip()
            or "The target may have been renamed or deleted.",
            actions=[{"href": "/", "label": "Back to the Library"}],
            status_code=404, title="Not found")
    return web.notice(
        request, "error",
        str(exc.detail or "The request could not be completed."),
        actions=[{"href": "/", "label": "Back to the Library"}],
        status_code=exc.status_code, title="Error")


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    """The genuinely unexpected. NEVER show the traceback: it means nothing to
    a writer and it leaks paths, usernames and sometimes prompt text.

    It goes to wikimatica.log behind a short reference code that the page
    shows instead, so "it broke" becomes a thing that can be looked up — and
    the same code is what makes the diagnostic bundle (5b) worth attaching."""
    ref = uuid.uuid4().hex[:8]
    _logger.exception("[%s] unhandled error on %s %s",
                      ref, request.method, request.url.path)
    # NEUTRAL, NOT NARRATIVE (his note, 2026-09-03). "Something went wrong
    # inside Wikimatica" and "Nothing was lost" are the app talking about
    # itself; what a reader needs is what failed, what to quote, and where to
    # go. The reassurance also went because it could not always be true — a
    # request that failed halfway may well have written something.
    try:
        return web.notice(
            request, "error", "The request could not be completed.",
            remedy=f"Reference {ref}. Details are in wikimatica.log.",
            actions=[{"href": "/", "label": "Back to the Library"}],
            status_code=500, title="Error")
    except Exception:
        # The error page itself failed (a broken theme, a dead database). Say
        # so in plain text rather than recursing into another 500.
        _logger.exception("[%s] the error page ALSO failed", ref)
        return PlainTextResponse(
            "Error. The error page could not be drawn either. "
            f"Reference {ref}. Details are in wikimatica.log.",
            status_code=500)


@app.on_event("startup")
def _seed_call_table() -> None:
    """Give the matrix its 21 calls and their floors.

    The schema deliberately ships this table EMPTY - `UnassignedTask` exists so
    an unassigned call refuses rather than defaulting - so filling it is an act
    of the APPLICATION, done once at startup, and idempotent. Without it every
    resolve on a fresh database refuses, which is correct for a library and
    useless for a running app.
    """
    from . import db_next as dn, matrix, searchterms
    try:
        con = dn.connect()
        try:
            matrix.seed_calls(con)
            matrix.seed_backend_dials(con)
            # The shipped search synonyms, on the same terms: a table the
            # schema declared and nothing had ever filled (plan 12.1). Never
            # overwrites, so a world's own words survive every startup.
            searchterms.seed(con)
        finally:
            con.close()
    except Exception:                                         # noqa: BLE001
        _logger.exception("could not seed the call table")


@app.on_event("startup")
def _update_check() -> None:
    """Ask GitHub once a day whether a newer version exists.

    On a thread, so it NEVER blocks startup or a page render -- an app that
    takes an extra ten seconds to open because a release server is slow has
    made the user pay for a feature they did not ask for. A failed check is
    recorded and shown in Settings; it is never surfaced as an interruption,
    because being offline is not an error worth telling anyone about.

    Off in one click: Settings -> Updates. See db.DEFAULT_SETTINGS for why it
    is on by default.
    """
    import threading

    def run():
        try:
            con = db.connect()
            try:
                updater.check_and_cache(con)
            finally:
                con.close()
        except Exception:                                     # noqa: BLE001
            pass          # a version check may never take the app down with it

    threading.Thread(target=run, daemon=True).start()


@app.on_event("startup")
def _auto_open_local_server() -> None:
    """Opt-in only (Settings → Auto-open): start the configured local server
    if it isn't answering. Off by default because starting one loads a model
    into VRAM. Runs on a thread so a slow server never delays the app, and
    what it starts is registered for shutdown like any Start-it click."""
    import threading

    con = db.connect()
    try:
        if db.get_setting(con, "local_autostart") != "1":
            return
    finally:
        con.close()

    def work() -> None:
        from . import health
        con = db.connect()
        try:
            state = health.backend_state(con)
        finally:
            con.close()
        if state["kind"] != "server_down" or not state["start"]:
            return
        kind = state["start"]["kind"]
        if kind == "custom":
            con = db.connect()
            try:
                cmd = db.get_setting(con, "local_server_command")
            finally:
                con.close()
            result = health.launch_custom(cmd)
        else:
            result = health.launch_local(kind)
        _logger.info("auto-open %s: %s", state["start"]["label"],
                     "running" if result.get("ok") else result.get("detail"))

    threading.Thread(target=work, daemon=True).start()


@app.on_event("shutdown")
def _stop_spawned_servers() -> None:
    # Local servers Wikimatica itself started (the Start-it buttons) shut
    # down with the app; servers the user started stay untouched.
    from . import health
    for kind in health.shutdown_spawned():
        _logger.info("stopped %s (started by Wikimatica)", kind)
