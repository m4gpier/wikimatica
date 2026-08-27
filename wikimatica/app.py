"""Wikimatica: local FastAPI app assembly.

Routes live in wikimatica/routers/ (one module per GUI section); shared
plumbing (templates, render, DB lifetimes) in wikimatica/web.py.
"""
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import db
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
