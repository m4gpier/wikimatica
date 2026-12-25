"""First-run wizard: auto-offer, backend pick, quick config, finish paths."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

import wikimatica.web as web
from wikimatica import ai
from wikimatica.app import app
from wikimatica.routers import library as library_mod

tmp = Path(tempfile.mkdtemp())
web.MANUSCRIPTS_DIR = tmp / "manuscripts"
library_mod.MANUSCRIPTS_DIR = web.MANUSCRIPTS_DIR
web.MANUSCRIPTS_DIR.mkdir(parents=True)
demo_src = tmp / "demo"
demo_src.mkdir()
(demo_src / "01 - Tiny.md").write_text("# Chapter 1\n\nA knight rides.\n",
                                       encoding="utf-8")
library_mod.DEMO_DIR = demo_src

c = TestClient(app)
con = db.connect()

# Fresh install: the app opens on the Library, which offers Setup. It handed
# off to the wizard until 2026-12-19.
r = c.get("/", follow_redirects=False)
assert r.status_code == 200 and 'id="lib-fresh"' in r.text, r.status_code
assert 'href="/setup"' in r.text

# All four steps render.
for step in (1, 2, 3, 4):
    r = c.get(f"/setup?step={step}")
    assert r.status_code == 200, (step, r.status_code)
assert "Checking:" in c.get("/setup?step=4").text  # health panel present

# Picking a backend with quick config lands it in the provider blob.
r = c.post("/setup/backend", data={
    "provider": "openai_compat", "base_url": "http://localhost:11434/v1",
    "api_key": "", "model": "llama3.1:8b"}, follow_redirects=False)
assert r.status_code == 303 and "step=4" in r.headers["location"]
assert ai.active_provider_id(con) == "openai_compat"
cfg = ai.provider_config(con, "openai_compat")
assert "llama3.1:8b" in cfg["models"] and cfg["scan_model"] == "llama3.1:8b"

# Skip: marks done; the library stops redirecting even with zero worlds.
r = c.post("/setup/finish", data={"action": "skip"}, follow_redirects=False)
assert r.status_code == 303
assert db.get_setting(con, "setup_done") == "1"
r = c.get("/", follow_redirects=False)
assert r.status_code == 200, r.status_code

# Demo path: creates the world and lands on its scan preview.
db.set_setting(con, "setup_done", "0")
r = c.post("/setup/finish", data={"action": "demo"}, follow_redirects=False)
assert r.status_code == 303 and "/scan" in r.headers["location"], dict(r.headers)
assert db.get_setting(con, "setup_done") == "1"
assert con.execute("SELECT 1 FROM worlds WHERE name=?",
                   (library_mod.DEMO_WORLD_NAME,)).fetchone()

# Restore claude_cli so later assertions elsewhere see the default.
db.set_setting(con, "ai_provider", "claude_cli")
con.close()
print("wizard OK: auto-offer, backend quick-config, skip, demo")
