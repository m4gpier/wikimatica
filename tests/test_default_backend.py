"""A fresh install starts on the local server, and the Claude CLI is used and
listed only where somebody picked it (his rulings 2026-12-26: "double check
there's no automatic Claude CLI being included in this or a bias towards it",
then "The default should be local backend").

Three defaults favoured that one backend, and he met them by unzipping the
test build on a PC with Claude Code installed and signed in:

  * it was the stored default, so a fresh copy read a manuscript through it
    without being asked;
  * it was what an unreadable setting fell back to;
  * alone among the five it counted as set up with no key to look for, so its
    three models sat in every model list and the LLM popup offered a one-press
    Switch to it on every install.

Beside those: it was first in Setup with "Best quality per dollar" on its
card, first in Settings, and the first card on the Settings page configured
its meter for everybody.

What is pinned here is the behaviour at the screens and across an update.
`test_providers` holds the rules themselves (`ai.is_configured`,
`ai.activate`, the order of `ai.PROVIDERS`).
"""
import json
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")
# Run on its own, a health check on a command-line backend would look for the
# real command.
import _offline  # noqa: E402,F401

import wikimatica.db as db
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "next.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from wikimatica import web  # noqa: E402
import wikimatica.routers.library as lib_routes  # noqa: E402
from wikimatica import profiles, themes  # noqa: E402

web.EXPORT_DIR = _tmp / "export"
web.PORTRAITS_DIR = _tmp / "portraits"
lib_routes.MANUSCRIPTS_DIR = _tmp / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = _tmp / "themes"
profiles.USER_DIR = _tmp / "profiles"

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import ai, scan  # noqa: E402
from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()

FRESH_CLI = json.loads(db.DEFAULT_SETTINGS["provider_claude_cli"])
# What an install from before 1.0.0 holds: the same blob, with no record of
# anybody having picked the backend.
OLD_CLI = {k: v for k, v in FRESH_CLI.items() if k != "enabled"}


def cli() -> dict:
    con.commit()
    return json.loads(db.get_setting(con, "provider_claude_cli"))


def start_over(active: str = "openai_compat", blob: dict | None = None) -> None:
    """A fresh record's backend settings, or an older install's blob."""
    db.set_setting(con, "ai_provider", active)
    db.set_setting(con, "task_providers",
                   json.dumps({"scan": "", "prose": "", "utility": ""}))
    db.set_setting(con, "provider_claude_cli",
                   json.dumps(FRESH_CLI if blob is None else blob))
    con.execute("DELETE FROM token_log")
    con.commit()


def popup(page: str) -> str:
    return re.search(r'<dialog id="llm-dlg">(.*?)</dialog>', page, re.S).group(1)


# ---------------------------------------------------- a fresh install, on screen
assert db.get_setting(con, "ai_provider") == "openai_compat"
settings = c.get("/settings").text
assert '<option value="openai_compat" selected>' in settings, \
    "the active backend a fresh install shows is the local server"
order = list(dict.fromkeys(re.findall(r'action="/settings/provider/([a-z_]+)"',
                                      settings)))
assert order == list(ai.PROVIDERS), order
assert order[0] == "openai_compat" and order.index("claude_cli") == 3
# The two settings that belong to a subscription's meter are not put in front
# of somebody who has no such backend.
assert "Budget window" not in settings and "window_capacity_tokens" not in settings
assert "Max thinking tokens" not in settings
# The LLM popup offers nothing nobody set up: no card, no Switch, no model.
box = popup(settings)
assert "claude" not in box.lower() and "/settings/switch_backend" not in box, box[:600]
assert ai.model_groups(con) == []
# Setup lists the local server first and marks it as where things stand.
step3 = c.get("/setup?step=3").text
cards = re.findall(r'name="provider" value="([a-z_]+)"', step3)
assert cards == list(ai.PROVIDERS), cards
assert step3.count("currently selected") == 1
assert step3.index("currently selected") < step3.index("Anthropic API key"), \
    "the card marked as selected is the local server's, the first one"
assert "Best quality" not in step3 and "recommended" not in step3.lower()
print("a fresh install shows the local server, and no Claude CLI anywhere "
      "but its own card OK")

# AND IT SAYS SO IN ITS OWN WORDS. With the local server as the default, a
# fresh install opened on "Ollama isn't answering" and a Start button, for a
# server nobody there had chosen. Nothing set up is said first, names no
# server, and looks for none.
import httpx  # noqa: E402

from wikimatica import health  # noqa: E402


def _no_probe(request):
    raise AssertionError(f"a server was looked for: {request.url}")


state = health.backend_state(con, transport=httpx.MockTransport(_no_probe))
assert state == {"ok": False, "kind": "unconfigured", "start": None,
                 "reason": "No LLM backend is set up yet. Setup picks one."}, state
# Setup finished on the local server with no model pulled: now it is that
# server's own gap, and it is named.
db.set_setting(con, "setup_done", "1")
state = health.backend_state(con, transport=httpx.MockTransport(_no_probe))
assert state["kind"] == "unconfigured" and "Ollama" in state["reason"], state
db.set_setting(con, "setup_done", "0")
print("a fresh install says no backend is set up, and names no server OK")

# A page without the meter's card leaves the meter's three values alone.
before = {k: db.get_setting(con, k) for k in
          ("window_hours", "window_capacity_tokens", "cap_percent",
           "max_thinking_tokens")}
r = c.post("/settings", data={"stub_mention_threshold": "7"})
assert r.status_code == 303
con.commit()
assert db.get_setting(con, "stub_mention_threshold") == "7"
assert {k: db.get_setting(con, k) for k in before} == before
print("saving Settings without the meter's card changes none of its values OK")

# ----------------------------------------------- picking it, through each door
# Setup.
r = c.post("/setup/backend", data={"provider": "claude_cli"})
assert r.status_code == 303 and "step=4" in r.headers["location"]
assert db.get_setting(con, "ai_provider") == "claude_cli"
assert cli()["enabled"] is True
picked = c.get("/settings").text
assert "Budget window" in picked and "Max thinking tokens" in picked, \
    "its two settings appear once it is in use"
assert "such as the Claude CLI" in picked
# It stays listed when another backend becomes the active one.
r = c.post("/settings/switch_backend",
           data={"ai_provider": "openai_compat", "back": "/settings"})
assert r.status_code == 303 and db.get_setting(con, "ai_provider") == "openai_compat"
con.commit()
assert [g["provider"] for g in ai.model_groups(con)] == ["claude_cli"]
box = popup(c.get("/settings").text)
assert 'name="ai_provider" value="claude_cli"' in box, "now there is a Switch to it"

# The LLM popup's Switch.
start_over()
c.post("/settings/switch_backend", data={"ai_provider": "claude_cli", "back": "/"})
assert cli()["enabled"] is True and db.get_setting(con, "ai_provider") == "claude_cli"

# The LLM popup's Use everywhere. The mark is written after the models are.
start_over()
c.post("/settings/use_model", data={"model": "sonnet", "provider": "claude_cli",
                                    "back": "/"})
got = cli()
assert got["enabled"] is True and got["scan_model"] == "sonnet", got

# Settings: a task routed to it, with another backend active.
start_over()
c.post("/settings/activate", data={"ai_provider": "openai_compat",
                                   "task_prose": "claude_cli"})
assert cli()["enabled"] is True and db.get_setting(con, "ai_provider") == "openai_compat"

# SAVING ITS CARD IS NOT PICKING IT, and does not un-pick it either.
start_over()
c.post("/settings/provider/claude_cli", data={"scan_model": "opus"})
got = cli()
assert got["enabled"] is False and got["scan_model"] == "opus", got
c.post("/settings/switch_backend", data={"ai_provider": "claude_cli", "back": "/"})
c.post("/settings/provider/claude_cli", data={"scan_model": "haiku"})
assert cli()["enabled"] is True and cli()["scan_model"] == "haiku"
# A backend that does not exist changes nothing.
start_over()
c.post("/settings/switch_backend", data={"ai_provider": "nope", "back": "/"})
assert db.get_setting(con, "ai_provider") == "openai_compat" and \
    cli()["enabled"] is False
print("Setup, the popup's two presses and a routed task each list it; saving "
      "its card does not OK")


# ----------------------------------- an install from before the flag existed
def adopted(active="openai_compat", routing=None, served=False, blob=None):
    start_over(active, OLD_CLI if blob is None else blob)
    if routing:
        db.set_setting(con, "task_providers", json.dumps(routing))
    if served:
        con.execute(
            "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
            "output_tokens, overridden_cap, provider, created_at) VALUES "
            "(NULL, 'extract', 'sonnet', NULL, 10, 5, 0, 'claude_cli', ?)",
            (time.time(),))
    con.commit()
    db.adopt_chosen_backends(con)
    return cli()


assert adopted(active="claude_cli")["enabled"] is True, "it is the active one"
assert adopted(served=True)["enabled"] is True, "the ledger holds a call it served"
assert adopted(routing={"scan": "", "prose": "claude_cli",
                        "utility": ""})["enabled"] is True, "a task is routed to it"
never = adopted()
assert never["enabled"] is False, "never active, never routed, never called"
assert {k: v for k, v in never.items() if k != "enabled"} == OLD_CLI, \
    "nothing else in the blob is touched"
# ONCE. A key that is there is the answer, whatever the install did since.
assert adopted(served=True, blob=FRESH_CLI)["enabled"] is False
# The general "give an old blob the new keys" step must not hand this one
# out: it would write `false` into every Claude CLI user's settings.
start_over(blob=OLD_CLI)
db._merge_new_provider_keys(con)
assert "enabled" not in cli(), "merged in as a default instead of being decided"
# And through the front door: an existing install, started on this version.
start_over(active="claude_cli", blob=OLD_CLI)
con.commit()
db.init()
assert cli()["enabled"] is True and db.get_setting(con, "ai_provider") == "claude_cli", \
    "an install already on the Claude CLI stays on it, and stays listed"
start_over(blob=OLD_CLI)
con.commit()
db.init()
assert cli()["enabled"] is False
print("an earlier install keeps the Claude CLI listed where it used it, and "
      "only there OK")

# AN INSTALL FROM BEFORE THERE WERE BACKENDS AT ALL has only ever used it.
# The provider blob is built from its old model settings; it must not be
# moved to the local server by the default planted in the same pass.
live = db.DB_PATH
db.DB_PATH = _tmp / "ancient.db"
try:
    db.init()
    old = db.connect()
    old.execute("DELETE FROM settings WHERE key IN "
                "('provider_claude_cli', 'ai_provider')")
    old.commit()
    old.close()
    db.init()
    old = db.connect()
    assert db.get_setting(old, "ai_provider") == "claude_cli"
    assert json.loads(db.get_setting(old, "provider_claude_cli"))["enabled"] is True
    old.close()
finally:
    db.DB_PATH = live
print("an install from before backends stays on the only one it ever had OK")


# --------------------------------------------- the 0.3.0 carry (scan.carry_settings)
def earlier(name, active, served=False, probed=False, routing=None):
    """A 0.3.0 settings table: the Claude CLI planted as the default, its
    blob with no record of picking, and whatever the install did."""
    path = _tmp / f"{name}.db"
    o = sqlite3.connect(path)
    o.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    o.execute("CREATE TABLE token_log (id INTEGER PRIMARY KEY, provider TEXT, "
              "model TEXT)")
    rows = {"ai_provider": active, "provider_claude_cli": json.dumps(OLD_CLI),
            "setup_done": "1",
            "task_providers": json.dumps(
                routing or {"scan": "", "prose": "", "utility": ""}),
            "model_probe_cache": json.dumps(
                {"claude_cli:haiku:abc123": {"ok": True}} if probed else {})}
    o.executemany("INSERT INTO settings VALUES (?, ?)", rows.items())
    if served:
        o.execute("INSERT INTO token_log (provider, model) VALUES "
                  "('claude_cli', 'sonnet')")
    o.commit()
    o.close()
    return path


def carried(**kw):
    start_over()
    scan.carry_settings(con, earlier(**kw))
    return db.get_setting(con, "ai_provider"), cli()["enabled"]


# The planted default, never used: it does not cross as a choice.
assert carried(name="untouched", active="claude_cli") == ("openai_compat", False)
# Used: it stays the active backend, and stays listed.
assert carried(name="served", active="claude_cli", served=True) == ("claude_cli", True)
# Checked in Setup and not yet run: that was a pick too.
assert carried(name="probed", active="claude_cli", probed=True) == ("claude_cli", True)
# Used once, another backend active since: listed, and the active one kept.
assert carried(name="moved-on", active="gemini_api", served=True) == ("gemini_api", True)
# Another backend all along: not listed.
assert carried(name="other", active="gemini_api") == ("gemini_api", False)
# A task routed to it.
assert carried(name="routed", active="gemini_api",
               routing={"scan": "", "prose": "claude_cli",
                        "utility": ""}) == ("gemini_api", True)
# A ledger from before backends existed has no provider column: every call in
# it was the Claude CLI's.
ancient = _tmp / "pre-provider.db"
o = sqlite3.connect(ancient)
o.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
o.execute("CREATE TABLE token_log (id INTEGER PRIMARY KEY, model TEXT)")
o.executemany("INSERT INTO settings VALUES (?, ?)", {
    "ai_provider": "claude_cli", "provider_claude_cli": json.dumps(OLD_CLI)}.items())
o.execute("INSERT INTO token_log (model) VALUES ('sonnet')")
o.commit()
o.close()
start_over()
scan.carry_settings(con, ancient)
assert (db.get_setting(con, "ai_provider"), cli()["enabled"]) == ("claude_cli", True)
print("the carry from 0.3.0 keeps a Claude CLI that was used, and drops one "
      "that was only the planted default OK")

print("test_default_backend OK")
