"""Setup's task-model probe: a model id the backend LISTS but refuses to
serve must be flagged before the first run, and the verdict must be cached."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: the preflight route rebuilds
# its backend from settings, without the fake transport.
import _offline  # noqa: E402,F401

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()
# CALL LOGS GO TO A TEMP DIR TOO (2026-09-06): a real provider class logs
# every complete(), and without this the suite wrote hundreds of test
# records into the developer's live call_logs/ - crowding out the evidence
# of his own runs at LOG_KEEP. Same discipline as DB_PATH, same reason.
from wikimatica.providers import base as _pbase_iso  # noqa: E402

_pbase_iso.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"

import httpx

from wikimatica import ai, health
from wikimatica.providers.gemini_api import GeminiApiProvider

# Google's own failure mode: ListModels happily returns gemini-2.5-flash, and
# generateContent on it 404s for a key that never used it.
RETIRED = ("This model models/gemini-2.5-flash is no longer available to new "
           "users. Please update your code to use models/gemini-3.7-flash.")
calls = []


def handler(request: httpx.Request) -> httpx.Response:
    calls.append(str(request.url))
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"models": [
            {"name": "models/gemini-2.5-flash"},
            {"name": "models/gemini-3.7-flash"}]})
    if "gemini-2.5-flash" in str(request.url):
        return httpx.Response(404, json={"error": {"message": RETIRED}})
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
        "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1}})


def make(cfg_extra=None):
    cfg = {"base_url": "http://fake", "api_key": "k",
           "models": ["gemini-2.5-flash", "gemini-3.7-flash"],
           "scan_model": "gemini-2.5-flash",
           "prose_model": "gemini-3.7-flash",
           "utility_model": "gemini-2.5-flash",
           "_transport": httpx.MockTransport(handler)}
    cfg.update(cfg_extra or {})
    return cfg


con = db.connect()

# --- task_models dedupes and keeps task order.
cfg = make()
assert health.task_models(cfg) == ["gemini-2.5-flash", "gemini-3.7-flash"], cfg

# --- the probe calls each task model once and flags only the dead one.
calls.clear()
checks = health.probe_task_models(con, "gemini_api", cfg, GeminiApiProvider(cfg))
by_name = {c["check"]: c for c in checks}
assert len(checks) == 2, checks
assert not by_name["model_callable:gemini-2.5-flash"]["ok"], checks
assert by_name["model_callable:gemini-3.7-flash"]["ok"], checks
# Two generations, one per distinct task model â€” the duplicate utility model
# must not cost a third call.
assert len([c for c in calls if "generateContent" in c]) == 2, calls
# The failure names the retirement and points at where to fix it, rather than
# blaming the key or the network.
bad = by_name["model_callable:gemini-2.5-flash"]
assert "no longer available" in bad["detail"], bad
assert "Settings" in bad["fix"], bad

# --- second run is free: verdicts come from the cache.
calls.clear()
again = health.probe_task_models(con, "gemini_api", cfg, GeminiApiProvider(cfg))
assert not [c for c in calls if "generateContent" in c], calls
assert again == checks, (again, checks)

# --- force re-probes.
calls.clear()
health.probe_task_models(con, "gemini_api", cfg, GeminiApiProvider(cfg), force=True)
assert len([c for c in calls if "generateContent" in c]) == 2, calls

# --- a rotated key invalidates every verdict; stale entries are dropped.
calls.clear()
rotated = make({"api_key": "different"})
health.probe_task_models(con, "gemini_api", rotated, GeminiApiProvider(rotated))
assert len([c for c in calls if "generateContent" in c]) == 2, calls
cache = json.loads(db.get_setting(con, health.PROBE_CACHE_SETTING))
assert len(cache) == 2, cache  # only the current credential's rows survive

# --- run_checks never probes on its own: the wizard's check step must render
# without spending tokens, and fetches /setup/probe.json afterwards instead.
db.set_setting(con, "ai_provider", "gemini_api")
db.set_setting(con, "provider_gemini_api", json.dumps(
    {k: v for k, v in make().items() if k != "_transport"}))
calls.clear()
res = health.run_checks(con, "gemini_api")
assert not any(c["check"].startswith("model_callable") for c in res["checks"]), res
assert not [c for c in calls if "generateContent" in c], calls

# --- retirement wording is what picks the "replace the model id" fix.
assert health._looks_retired("HTTP 404: " + RETIRED)
assert health._looks_retired("model_not_found: no such model")
assert not health._looks_retired("HTTP 429: quota exceeded for this project")
assert not health._looks_retired("connection refused")

# --- no task models configured is itself a flagged failure, not a crash.
empty = {"scan_model": "", "prose_model": "", "utility_model": "", "models": []}
out = health.probe_task_models(con, "gemini_api", empty, GeminiApiProvider(empty))
assert len(out) == 1 and not out[0]["ok"], out

# --- the wizard's check step renders the probe hooks and spends nothing to
# do it; the verdicts arrive from /setup/probe.json afterwards.
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

calls.clear()
page = TestClient(app).get("/setup?step=4").text
assert 'id="probe-rows"' in page, "probe container missing from step 3"
assert "/setup/probe.json" in page, "step 3 never asks for the probe"
assert not [c for c in calls if "generateContent" in c], calls
# Re-check is what re-spends the probe, so it must carry the flag through.
assert "reprobe=1" in page, "Re-check does not force a fresh probe"

print("model probe OK")
