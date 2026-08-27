"""Start Wikimatica: python run.py (or double-click start.bat).
Serves on http://127.0.0.1:8377 and opens your browser automatically.
Pass --no-browser to skip opening a window."""
import socket
import sys
import threading
import webbrowser

import uvicorn

URL = "http://127.0.0.1:8377"


def _port_in_use() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", 8377)) == 0


def _open_browser() -> None:
    webbrowser.open(URL)


_ctrl_handler_ref = None  # keep the callback alive; GC would crash the handler


def _arm_console_close_cleanup() -> None:
    """Windows: closing the console window hard-kills Python — FastAPI's
    shutdown event never runs, which would leave app-started local servers
    (Ollama) behind. A console control handler gets ~5 s of grace on
    CTRL_CLOSE/LOGOFF/SHUTDOWN: enough to stop what we own. Ctrl+C also
    lands here first; shutdown_spawned() is idempotent, so the app-level
    shutdown hook running right after is harmless."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    from wikimatica import health

    def _handler(event: int) -> bool:
        # CTRL_C=0, CTRL_BREAK=1, CTRL_CLOSE=2, CTRL_LOGOFF=5, CTRL_SHUTDOWN=6
        try:
            health.shutdown_spawned()
        except Exception:  # noqa: BLE001 - never block process teardown
            pass
        return False  # continue default processing (normal exit)

    global _ctrl_handler_ref
    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    _ctrl_handler_ref = handler_type(_handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_ctrl_handler_ref, True)


if __name__ == "__main__":
    if _port_in_use():
        # Server already running (another window): just open the browser.
        print(f"Wikimatica is already running at {URL}; opening browser.")
        _open_browser()
        sys.exit(0)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, _open_browser).start()
    _arm_console_close_cleanup()
    print(f"Wikimatica starting at {URL}")
    uvicorn.run("wikimatica.app:app", host="127.0.0.1", port=8377)
