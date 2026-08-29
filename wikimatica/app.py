"""Wikimatica: local FastAPI app assembly.

Routes live in wikimatica/routers/ (one module per GUI section); shared
plumbing (templates, render, DB lifetimes) in wikimatica/web.py.
"""
import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db, updater, web
from .routers import (appearance, entities, groups, library, misc, runs,
                      scans, setup, threads_notes)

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
    _fh = logging.FileHandler(
        Path(__file__).resolve().parent.parent / "wikimatica.log", encoding="utf-8")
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
_con.close()

for _mod in (library, scans, entities, groups, threads_notes, runs, setup,
             appearance, misc):
    app.include_router(_mod.router)


# --- nothing leaves the app looking like a stack trace (item 5a) ---------
# There were no exception handlers at all, so anything nobody anticipated
# rendered FastAPI's own error page: no sidebar, no theme, no way back, and
# for a 500 a full traceback carrying the user's directory structure and
# Windows username. A writer cannot act on any of that, and it is exactly the
# text they would paste into a public issue.

@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    """404s and the other deliberate HTTP refusals, in the app's own chrome."""
    if exc.status_code == 404:
        return web.notice(
            request, "error", "There is nothing at that address.",
            remedy=str(exc.detail or "").strip()
            or "The link may be old, or the thing it pointed at may have "
               "been deleted or renamed.",
            actions=[{"href": "/", "label": "Back to the Library"}],
            status_code=404, title="Not found")
    return web.notice(
        request, "error", str(exc.detail or "Something went wrong."),
        actions=[{"href": "/", "label": "Back to the Library"}],
        status_code=exc.status_code, title="Wikimatica")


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
    try:
        return web.notice(
            request, "error", "Something went wrong inside Wikimatica.",
            remedy=f"Nothing was lost. If it keeps happening, quote the code "
                   f"{ref} — it points at the details in wikimatica.log.",
            actions=[{"href": "/", "label": "Back to the Library"}],
            status_code=500, title="Something went wrong")
    except Exception:
        # The error page itself failed (a broken theme, a dead database). Say
        # so in plain text rather than recursing into another 500.
        _logger.exception("[%s] the error page ALSO failed", ref)
        return PlainTextResponse(
            f"Wikimatica hit an error, and then could not draw its own error "
            f"page. Reference {ref}; the details are in wikimatica.log.",
            status_code=500)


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
