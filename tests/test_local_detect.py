"""Zero-config local server detection: probing, adoption, wizard route."""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import httpx

from wikimatica import ai, health

# --- detect_local_servers: Ollama answers on 11434, LM Studio refuses,
# llama.cpp answers with an error status, KoboldCpp hangs up mid-probe.
def handler(request: httpx.Request) -> httpx.Response:
    port = request.url.port
    if port == 11434:
        return httpx.Response(200, json={"data": [
            {"id": "llama3.1:8b"}, {"id": "qwen3:4b"}]})
    if port == 8080:
        return httpx.Response(503, text="loading")
    raise httpx.ConnectError("refused")


found = health.detect_local_servers(transport=httpx.MockTransport(handler))
assert len(found) == 1, found
assert found[0]["label"] == "Ollama" and found[0]["kind"] == "ollama"
assert found[0]["base_url"] == "http://localhost:11434/v1"
assert found[0]["models"] == ["llama3.1:8b", "qwen3:4b"], found[0]["models"]

# Nothing running -> empty, quickly and without raising.
def all_down(request):
    raise httpx.ConnectError("refused")
assert health.detect_local_servers(transport=httpx.MockTransport(all_down)) == []

# --- adopt_local_server fills the provider and activates it.
con = db.connect()
cfg = health.adopt_local_server(con, "http://localhost:11434/v1",
                                ["llama3.1:8b", "qwen3:4b"], model="qwen3:4b")
assert ai.active_provider_id(con) == "openai_compat"
saved = ai.provider_config(con, "openai_compat")
assert saved["base_url"] == "http://localhost:11434/v1"
assert saved["models"] == ["llama3.1:8b", "qwen3:4b"]
assert saved["scan_model"] == "qwen3:4b" and saved["budget_mode"] == "none"
assert ai.scan_model(con) == "openai_compat:qwen3:4b"

# --- routes: the probe endpoint and the one-click adoption.
from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
canned = [{"kind": "lmstudio", "label": "LM Studio",
           "base_url": "http://localhost:1234/v1", "models": ["mistral-7b"]}]
with patch("wikimatica.health.detect_local_servers", return_value=canned):
    r = c.get("/api/local_servers.json")
assert r.status_code == 200 and r.json()["servers"][0]["label"] == "LM Studio"

r = c.post("/setup/use_local", data={
    "base_url": "http://localhost:1234/v1", "model": "mistral-7b",
    "models_json": json.dumps(["mistral-7b"])}, follow_redirects=False)
assert r.status_code == 303 and "step=4" in r.headers["location"]
saved = ai.provider_config(con, "openai_compat")
assert saved["base_url"] == "http://localhost:1234/v1"
assert "mistral-7b" in saved["models"] and saved["prose_model"] == "mistral-7b"

# The wizard's local card carries the detection zone.
r = c.get("/setup?step=3")
assert "local-detect" in r.text and "local_servers.json" in r.text

# --- detect_installed: found when a binary exists and nothing runs.
with patch.object(health, "_ollama_paths", return_value=[Path("C:/fake/ollama.exe")]), \
     patch.object(health, "_lmstudio_paths",
                  return_value={"cli": None, "app": None}):
    inst = health.detect_installed(set())
    assert inst == [{"kind": "ollama", "label": "Ollama"}], inst
    assert health.detect_installed({"ollama"}) == [], "running kinds are excluded"

# --- launch_local: spawns detached and waits until the port answers.
spawned = {}


class FakeProc:
    pid = 4242


def fake_popen(argv, **kwargs):
    spawned["argv"] = argv
    spawned["kwargs"] = kwargs
    return FakeProc()


def up_after_launch(request: httpx.Request) -> httpx.Response:
    if request.url.port == 11434:
        return httpx.Response(200, json={"data": [{"id": "llama3.1:8b"}]})
    raise httpx.ConnectError("refused")


with patch.object(health, "_ollama_paths", return_value=[Path("C:/fake/ollama.exe")]), \
     patch("subprocess.Popen", side_effect=fake_popen):
    result = health.launch_local("ollama", wait_s=3,
                                 transport=httpx.MockTransport(up_after_launch))
assert result["ok"] and result["models"] == ["llama3.1:8b"], result
assert spawned["argv"][1] == "serve" and "ollama" in spawned["argv"][0]
assert "creationflags" in spawned["kwargs"] or "start_new_session" in spawned["kwargs"]

with patch.object(health, "_ollama_paths", return_value=[]):
    result = health.launch_local("ollama", wait_s=1)
assert not result["ok"] and "not installed" in result["detail"]

# --- ownership: the spawn was recorded, and shutdown stops exactly it.
reg_path = health._spawn_registry_path()
assert reg_path.exists(), "spawn registry not written"
reg = json.loads(reg_path.read_text(encoding="utf-8"))
assert reg["ollama"] == {"pid": 4242, "image": "ollama.exe"}, reg

killed = {}


def fake_kill_run(argv, **kwargs):
    killed["argv"] = argv

    class R:
        returncode = 0
    return R()


with patch("subprocess.run", side_effect=fake_kill_run), \
     patch("os.kill", side_effect=lambda pid, sig: killed.update(posix=pid)):
    stopped = health.shutdown_spawned()
assert stopped == ["ollama"], stopped
assert ("argv" in killed and "PID eq 4242" in " ".join(killed["argv"])
        and "IMAGENAME eq ollama.exe" in " ".join(killed["argv"])) \
    or killed.get("posix") == 4242, killed
assert not reg_path.exists(), "registry should clear after shutdown"
# Idempotent: nothing recorded, nothing to stop.
assert health.shutdown_spawned() == []

# --- server_up probe + the author's custom start command.
assert health.server_up("http://fake:1/v1", transport=httpx.MockTransport(
    lambda request: httpx.Response(200, json={"data": []})))


def refused(request):
    raise httpx.ConnectError("refused")


assert not health.server_up("http://fake:1/v1",
                            transport=httpx.MockTransport(refused))

custom_seen = {}


def fake_popen_custom(cmd, **kwargs):
    custom_seen["cmd"] = cmd
    custom_seen["kwargs"] = kwargs
    return FakeProc()


with patch("subprocess.Popen", side_effect=fake_popen_custom):
    r = health.launch_custom("C:/llm/start_server.bat --fast")
assert r["ok"], r
assert custom_seen["cmd"] == "C:/llm/start_server.bat --fast"
assert custom_seen["kwargs"].get("shell") is True
assert not health.launch_custom("")["ok"], "empty command must refuse"
print("server_up + custom start command OK")

# --- warm_model: Ollama native load vs generic one-token completion.
warm_seen = {}


def warm_handler(request: httpx.Request) -> httpx.Response:
    warm_seen["path"] = request.url.path
    warm_seen["body"] = json.loads(request.content)
    return httpx.Response(200, json={"done": True})


r = health.warm_model("http://localhost:11434/v1", "qwen3:4b",
                      transport=httpx.MockTransport(warm_handler))
assert r["ok"] and warm_seen["path"] == "/api/generate", warm_seen
assert warm_seen["body"]["model"] == "qwen3:4b" and warm_seen["body"]["prompt"] == ""

r = health.warm_model("http://localhost:1234/v1", "mistral-7b",
                      transport=httpx.MockTransport(warm_handler))
assert r["ok"] and warm_seen["path"] == "/v1/chat/completions", warm_seen
assert warm_seen["body"]["max_tokens"] == 1

# --- routes: launch endpoint and warm-on-adopt firing the background load.
with patch("wikimatica.health.launch_local",
           return_value={"ok": True, "detail": "running", "models": ["m"]}):
    r = c.post("/api/launch_local", data={"kind": "ollama"})
assert r.status_code == 200 and r.json()["ok"]

import threading

warm_called = threading.Event()
with patch("wikimatica.health.warm_model",
           side_effect=lambda *a, **k: warm_called.set()):
    r = c.post("/setup/use_local", data={
        "base_url": "http://localhost:1234/v1", "model": "mistral-7b",
        "models_json": json.dumps(["mistral-7b"]), "warm": "1"},
        follow_redirects=False)
assert r.status_code == 303 and "warming=mistral-7b" in r.headers["location"]
assert warm_called.wait(5), "warm thread must fire"

# The wizard card carries the Automatic/Manual toggle.
r = c.get("/setup?step=3")
assert "btn-auto" in r.text and "Manual" in r.text and "launchLocal" in r.text

# --- backend_state: what makes the sidebar LLM chip flash.
db.set_setting(con, "ai_provider", "openai_compat")
cfg = ai.provider_config(con, "openai_compat")
cfg["base_url"] = "http://localhost:11434/v1"
cfg["models"] = ["qwen3:4b"]
db.set_setting(con, "provider_openai_compat", json.dumps(cfg))

down = httpx.MockTransport(refused)
up = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": []}))
st = health.backend_state(con, transport=down)
assert not st["ok"] and st["kind"] == "server_down", st
assert "Ollama" in st["reason"], st["reason"]      # smart name, not a raw URL
st = health.backend_state(con, transport=up)
assert st["ok"] and st["kind"] == "ready", st

# A backend with no models is just as unrunnable, and says so.
cfg["models"] = []
db.set_setting(con, "provider_openai_compat", json.dumps(cfg))
st = health.backend_state(con, transport=up)
assert not st["ok"] and st["kind"] == "unconfigured", st

# Local-only checks: a CLI-only setup never probes (no transport needed).
db.set_setting(con, "ai_provider", "claude_cli")
st = health.backend_state(con)
assert st["ok"] and st["kind"] == "ready", st

# The endpoint the chip polls, and its short cache.
r = c.get("/api/llm_state")
assert r.status_code == 200 and r.json()["ok"] is True, r.text
with patch("wikimatica.health.backend_state") as fake:
    assert c.get("/api/llm_state").json()["ok"] is True   # served from cache
    assert not fake.called, "cached state must not re-probe"
    fake.return_value = {"ok": False, "kind": "server_down",
                         "reason": "Ollama isn't answering", "start": None}
    assert c.get("/api/llm_state?fresh=1").json()["kind"] == "server_down"

# Starting a server invalidates that cache, so the chip can stop flashing.
with patch("wikimatica.health.launch_local",
           return_value={"ok": True, "detail": "running", "models": ["m"]}):
    c.post("/api/launch_local", data={"kind": "ollama"})
assert c.get("/api/llm_state").json()["ok"] is True, "cache kept a stale alarm"

con.close()
print("local server detection OK: probe, adopt, launch, warm, routes, chip state")
