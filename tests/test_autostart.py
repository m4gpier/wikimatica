"""Auto-open for local backends: off by default, opt-in through Settings,
and it never starts anything the author didn't ask for."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import _auto_open_local_server, app

c = TestClient(app)
con = db.connect()

# Default: off, and nothing is probed or launched.
assert db.get_setting(con, "local_autostart") == "0"
with patch("wikimatica.health.backend_state") as probe, \
     patch("wikimatica.health.launch_local") as launch:
    _auto_open_local_server()
    time.sleep(0.3)
    assert not probe.called, "a disabled auto-open must not even probe"
    assert not launch.called
print("off by default OK")

# The Settings checkbox turns it on and off (an unchecked box sends nothing,
# so the off case is the one that actually needs handling).
c.post("/settings", data={"local_autostart": "1"}, follow_redirects=False)
assert db.get_setting(con, "local_autostart") == "1"
page = c.get("/settings").text
assert 'name="local_autostart"' in page and "checked" in page
c.post("/settings", data={"window_hours": "5"}, follow_redirects=False)
assert db.get_setting(con, "local_autostart") == "0", "unchecking must stick"
print("settings toggle OK")

# On + server down + something to start = it starts, on a thread.
db.set_setting(con, "local_autostart", "1")
with patch("wikimatica.health.backend_state",
           return_value={"ok": False, "kind": "server_down", "reason": "down",
                         "start": {"kind": "ollama", "label": "Ollama"}}), \
     patch("wikimatica.health.launch_local",
           return_value={"ok": True, "detail": "running"}) as launch:
    _auto_open_local_server()
    for _ in range(40):
        if launch.called:
            break
        time.sleep(0.05)
assert launch.called and launch.call_args[0][0] == "ollama", launch.call_args
print("auto-open starts a down server OK")

# A server that's already answering is left alone.
with patch("wikimatica.health.backend_state",
           return_value={"ok": True, "kind": "ready", "reason": "", "start": None}), \
     patch("wikimatica.health.launch_local") as launch:
    _auto_open_local_server()
    time.sleep(0.3)
    assert not launch.called, "a healthy server must not be relaunched"

# Down but nothing recognized to start: no guessing.
with patch("wikimatica.health.backend_state",
           return_value={"ok": False, "kind": "server_down", "reason": "down",
                         "start": None}), \
     patch("wikimatica.health.launch_local") as launch:
    _auto_open_local_server()
    time.sleep(0.3)
    assert not launch.called
print("leaves healthy and unknown servers alone OK")

# The author's own command wins when they set one.
db.set_setting(con, "local_server_command", "C:/llm/start.bat")
with patch("wikimatica.health.backend_state",
           return_value={"ok": False, "kind": "server_down", "reason": "down",
                         "start": {"kind": "custom", "label": "your local LLM server"}}), \
     patch("wikimatica.health.launch_custom",
           return_value={"ok": True, "detail": "running"}) as custom:
    _auto_open_local_server()
    for _ in range(40):
        if custom.called:
            break
        time.sleep(0.05)
assert custom.called and custom.call_args[0][0] == "C:/llm/start.bat", custom.call_args
print("custom start command honoured OK")
print("all auto-open tests passed")
