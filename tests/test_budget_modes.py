"""Budget modes (weighted / dollars / none), provider-column ledgers,
health checks, settings routes, logs viewer normalization."""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: `run_checks` on claude_cli
# looks for the real command line.
import _offline  # noqa: E402,F401

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import httpx

from wikimatica import ai, budget, health
from wikimatica.providers import base

# THE LOGS VIEWER BELOW WRITES TWO RECORDS, and they went into the real
# call_logs/ on every run (found 2026-12-25). Same discipline as DB_PATH.
base.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"

con = db.connect()

# --- A FRESH RECORD STARTS ON THE LOCAL SERVER, which has no meter at all
# (his ruling 2026-12-26). It was the Claude CLI and its weighted window.
state = budget.window_state(con)
assert ai.active_provider_id(con) == "openai_compat" == ai.DEFAULT_PROVIDER
assert (state["mode"], state["provider"]) == ("none", "openai_compat"), state

# --- weighted mode: the Claude CLI's meter, so that backend is PICKED here,
# the way Setup or the LLM popup picks it. Unaffected by other providers'
# spend.
assert ai.activate(con, "claude_cli") is True
budget.record(con, None, "extract", "sonnet", None, 100_000, 20_000)
con.execute(
    "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
    "output_tokens, overridden_cap, provider, created_at) "
    "VALUES (NULL, 'extract', 'gpt-x', NULL, 900000, 100000, 0, 'openai_compat', ?)",
    (time.time(),))
con.commit()
state = budget.window_state(con)
assert state["mode"] == "weighted_window" and state["provider"] == "claude_cli"
assert state["spent_weighted"] == 120_000, state  # foreign ledger excluded

# --- record with a selector stamps the selector's provider and bare model.
budget.record(con, None, "page", "gemini_api:gemini-2.5-pro", None, 1000, 2000)
row = con.execute("SELECT provider, model FROM token_log ORDER BY id DESC "
                  "LIMIT 1").fetchone()
assert (row["provider"], row["model"]) == ("gemini_api", "gemini-2.5-pro"), dict(row)

# --- A REAL CALL IS CHARGED TO THE PROVIDER THAT ANSWERED IT, not to whichever
# one is active: a Claude pass run from a local setup never reached its cap.
from wikimatica import call  # noqa: E402


class Answers:
    supports_schema = False

    def __init__(self, pid):
        self.id = pid

    def complete(self, prompt, model, **kw):
        assert model == "haiku", model
        return {"text": '{"ok": 1}', "input_tokens": 70, "output_tokens": 7}


was = db.get_setting(con, "ai_provider")
db.set_setting(con, "ai_provider", "openai_compat")
for pid in ("claude_cli", "openai_compat"):
    call.ask(con, "summaries", "Say ok.", model="haiku", provider=Answers(pid))
    row = con.execute("SELECT provider, model, input_tokens FROM token_log "
                      "ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(row) == (pid, "haiku", 70), dict(row)
con.execute("DELETE FROM token_log WHERE model='haiku'")
db.set_setting(con, "ai_provider", was)
con.commit()
print("a call is charged to the provider that answered it OK")

# --- dollars mode: pricing math, caps, unpriced models.
gcfg = ai.provider_config(con, "gemini_api")
gcfg.update(models=["gemini-2.5-pro", "mystery"], dollar_cap=1.0,
            pricing={"gemini-2.5-pro": {"in": 1.0, "out": 10.0}})
db.set_setting(con, "provider_gemini_api", json.dumps(gcfg))
gstate = budget.window_state(con, "gemini_api")
assert gstate["mode"] == "dollars"
assert abs(gstate["spent_dollars"] - (1000 / 1e6 * 1.0 + 2000 / 1e6 * 10.0)) < 1e-9
allowed, why = budget.check(con, 10_000_000, "gemini_api:gemini-2.5-pro")
assert not allowed and "$" in why, (allowed, why)
allowed, _ = budget.check(con, 10_000_000, "gemini_api:gemini-2.5-pro", override=True)
assert allowed
allowed, why = budget.check(con, 10_000_000, "gemini_api:mystery")
assert allowed, why  # unpriced models can't be gated

# --- none mode: never gated.
allowed, why = budget.check(con, 10**12, "openai_compat:anything")
assert allowed and "unmetered" in why, (allowed, why)

# --- estimate_run groups cover all configured providers with fits per ledger.
ocfg = ai.provider_config(con, "openai_compat")
ocfg["models"] = ["llama3.1:8b"]
db.set_setting(con, "provider_openai_compat", json.dumps(ocfg))
est = budget.estimate_run(con, ["x" * 8000])
sels = set(est["per_model"])
assert "claude_cli:haiku" in sels and "openai_compat:llama3.1:8b" in sels, sels
# A backend nobody configured (seeded models, no API key) stays out of every
# dropdown; giving it a key brings it back.
assert not any(s.startswith("gemini_api:") for s in sels), sels
gcfg = ai.provider_config(con, "gemini_api")
gcfg["api_key"] = "test-key"
db.set_setting(con, "provider_gemini_api", json.dumps(gcfg))
est = budget.estimate_run(con, ["x" * 8000])
sels = set(est["per_model"])
assert "gemini_api:gemini-2.5-pro" in sels, sels
assert est["per_model"]["openai_compat:llama3.1:8b"]["unit"] == "tokens"
# Time predictions ride along once a model has a measured speed.
assert est["per_model"]["openai_compat:llama3.1:8b"]["time_display"] == ""
db.set_setting(con, "model_speeds", json.dumps(
    {"openai_compat:llama3.1:8b": {"tps": 60.0, "at": 1.0}}))
est2 = budget.estimate_run(con, ["one chapter of text here"])
td = est2["per_model"]["openai_compat:llama3.1:8b"]["time_display"]
assert td.startswith("~") and ("s" in td or "m" in td), td
# ...and it scales with the TOKENS predicted, not a flat per-call average:
# ten times the text must not read as the same wall-clock.
small = budget.estimate_run(con, ["x" * 2000])["per_model"][
    "openai_compat:llama3.1:8b"]
big = budget.estimate_run(con, ["x" * 20000])["per_model"][
    "openai_compat:llama3.1:8b"]
assert big["weighted"] > small["weighted"]
small_s = budget.seconds_for(*budget.split_tokens(small["weighted"]), 60.0)
big_s = budget.seconds_for(*budget.split_tokens(big["weighted"]), 60.0)
# (Not 10x: a call's fixed latency is real and dominates tiny runs. The
# point is that the estimate MOVES with the tokens — the old per-call
# average returned the same number for both.)
assert big_s > small_s * 2, (small_s, big_s)
assert small["time_display"] != big["time_display"], (small, big)
db.set_setting(con, "model_speeds", "{}")
assert est["per_model"]["gemini_api:gemini-2.5-pro"]["unit"] == "dollars"
assert est["per_model"]["claude_cli:haiku"]["unit"] == "weighted"

# --- health: static checks with a mock transport; discover_models.
ocfg["_transport_note"] = "real transports aren't storable; test via provider"
def ok_models(request):
    return httpx.Response(200, json={"data": [{"id": "llama3.1:8b"}]})
from wikimatica.providers.openai_compat import OpenAICompatProvider
checks = OpenAICompatProvider({"base_url": "http://fake:1/v1",
                               "models": ["llama3.1:8b"],
                               "_transport": httpx.MockTransport(ok_models)}
                              ).health()
by_name = {c["check"]: c for c in checks}
assert by_name["endpoint_reachable"]["ok"], checks
assert by_name["models_available"]["ok"], checks
assert all({"check", "ok", "detail", "fix"} <= set(c) for c in checks)

def down(request):
    raise httpx.ConnectError("refused")
checks = OpenAICompatProvider({"base_url": "http://fake:1/v1",
                               "_transport": httpx.MockTransport(down)}).health()
by_name = {c["check"]: c for c in checks}
assert not by_name["endpoint_reachable"]["ok"]
assert "server" in by_name["endpoint_reachable"]["fix"], by_name

result = health.run_checks(con, "claude_cli")
assert result["provider"] == "claude_cli" and isinstance(result["checks"], list)

# --- settings routes assemble blobs; logs viewer reads both record shapes.
from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
r = c.post("/settings/provider/openai_compat", data={
    "base_url": "http://localhost:11434/v1", "api_key": "k",
    "models": "llama3.1:8b\nqwen3:4b", "scan_model": "qwen3:4b",
    "prose_model": "llama3.1:8b", "utility_model": "qwen3:4b",
    "budget_mode": "none", "max_output_tokens": "9000", "dollar_cap": "0",
    "weights": "{}", "pricing": "{}", "has_json_mode": "1",
    "max_tokens_param": "omit"}, follow_redirects=False)
assert r.status_code == 303, r.status_code
cfg = ai.provider_config(con, "openai_compat")
assert cfg["models"] == ["llama3.1:8b", "qwen3:4b"] and cfg["scan_model"] == "qwen3:4b"
assert cfg["max_output_tokens"] == 9000 and cfg["json_mode"] is False
assert cfg["max_tokens_param"] == "omit"

# Bad JSON in a textarea keeps the previous value instead of bricking.
r = c.post("/settings/provider/claude_cli", data={
    "models": "haiku\nsonnet\nopus", "scan_model": "haiku",
    "prose_model": "sonnet", "utility_model": "haiku",
    "budget_mode": "weighted_window", "weights": "{not json"},
    follow_redirects=False)
assert r.status_code == 303
assert ai.provider_config(con, "claude_cli")["weights"], "weights lost on bad JSON"

r = c.post("/settings/activate", data={"ai_provider": "openai_compat",
                                       "task_scan": "", "task_prose": "",
                                       "task_utility": ""}, follow_redirects=False)
assert r.status_code == 303
assert ai.active_provider_id(con) == "openai_compat"
assert budget.window_state(con)["mode"] == "none"
r = c.get("/settings")
assert r.status_code == 200 and "Ollama" in r.text
c.post("/settings/activate", data={"ai_provider": "claude_cli"},
       follow_redirects=False)

# Logs viewer: normalized record and legacy record both render.
base.LOG_DIR.mkdir(parents=True, exist_ok=True)
norm = base.LOG_DIR / "20260101-000000-000-openai_compat-m.json"
norm.write_text(json.dumps({
    "provider": "openai_compat", "model": "m", "prompt": "p", "response": "resp",
    "usage": {"input_tokens": 1, "output_tokens": 2, "estimated": True},
    "raw": "", "stderr": "", "error": None, "endpoint": "http://x",
    "duration_s": 1.2, "created_at": 0}), encoding="utf-8")
legacy = base.LOG_DIR / "20260101-000001-000-haiku.json"
legacy.write_text(json.dumps({
    "model": "haiku", "prompt": "p2",
    "stdout": json.dumps({"result": "old style", "usage": {"input_tokens": 3,
                                                           "output_tokens": 4}}),
    "stderr": ""}), encoding="utf-8")
import wikimatica.routers.runs as runs_router
runs_router.CALL_LOG_DIR = base.LOG_DIR
r = c.get(f"/logs/{norm.name}")
assert r.status_code == 200 and "resp" in r.text and "estimated" in r.text, r.text[:400]
r = c.get(f"/logs/{legacy.name}")
assert r.status_code == 200 and "old style" in r.text

con.close()
print("budget modes, health, settings routes, logs viewer OK")
