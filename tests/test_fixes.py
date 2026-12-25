"""Tests for: case-insensitive multi-word aliases, thread-id resolution,
open-threads prompt injection, alias management routes."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import mentions
import _fakecall as fakecall  # noqa: E402
from wikimatica.extraction import apply_extraction, build_prompt

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute(
    "INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 1, 'C1', "
    "'Hope prayed. She had hope the church would fall. The Church rose anyway. "
    "the snow fox watched.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Hope', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'The Church', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'concept', 'Snow Fox', 'active')")
con.commit()

# Case rules: single word stays case-sensitive; multi-word goes insensitive.
mentions.reindex_world(con, 1)
counts = {r["name"]: r["n"] for r in con.execute(
    "SELECT e.name, COALESCE(SUM(m.count),0) n FROM entities e "
    "LEFT JOIN mentions m ON m.entity_id=e.id GROUP BY e.id")}
assert counts["Hope"] == 1, counts       # 'hope' (lowercase) must NOT count
assert counts["The Church"] == 2, counts  # 'the church' + 'The Church'
assert counts["Snow Fox"] == 1, counts    # 'the snow fox' lowercase matches
print("case-matching OK:", counts)

# Threads: resolution by id, and the open list appears in the prompt.
con.execute("INSERT INTO threads (story_id, description, thread_state) VALUES "
            "(1, 'Who sent the letter?', 'open')")
tid = con.execute("SELECT id FROM threads").fetchone()["id"]
prompt = build_prompt(con, 1, "C2", "Some chapter text.", False, story_id=1)
assert f"{tid}: Who sent the letter?" in prompt, "open threads must be in prompt"
assert "at most 2" in prompt.lower() or "MAJOR unresolved" in prompt
apply_extraction(con, 1, 1, 1, {"threads_resolved": [tid]}, "haiku")
# A payoff moves `thread_state`; `status` is the lifecycle and stays put.
row = con.execute("SELECT thread_state, status FROM threads WHERE id=?",
                  (tid,)).fetchone()
assert row["thread_state"] == "paid_off", dict(row)
print("thread id resolution OK")

# An entities_present entry that matches nothing known is a NEW entity —
# models file unknown protagonists there ("obviously she's present") and the
# pipeline used to drop them, facts and all (Alice, demo chapter 1).
apply_extraction(con, 1, 1, 1, {
    "entities_present": [{"name": "Alice", "new_aliases": ["Ali"]}],
    "facts": [{"entity": "Alice",
               "statement": "Alice fell down the rabbit hole."}],
}, "test-model")
alice = con.execute(
    "SELECT id, type, status FROM entities WHERE name='Alice'").fetchone()
assert alice and alice["status"] == "provisional" \
    and alice["type"] == "character", \
    "unmatched present-entry should become a pending new entity"
n = con.execute("SELECT COUNT(*) n FROM facts WHERE entity_id=?",
                (alice["id"],)).fetchone()["n"]
assert n == 1, "her facts should attach in the same pass"
al = con.execute("SELECT alias, approved FROM aliases WHERE entity_id=?",
                 (alice["id"],)).fetchone()
assert al["alias"] == "Ali" and al["approved"] == 0, dict(al)
# A later sighting matches the pending entity instead of duplicating it.
apply_extraction(con, 1, 1, 1, {
    "entities_present": [{"name": "Alice", "new_aliases": ["Alice P."]}]},
    "test-model")
n = con.execute("SELECT COUNT(*) n FROM entities WHERE name='Alice'"
                ).fetchone()["n"]
assert n == 1, "second sighting must not duplicate the pending entity"
print("unmatched entities_present promotion OK")


# Alias routes: add, misspelling toggle, delete.
from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
eid = con.execute("SELECT id FROM entities WHERE name='The Church'").fetchone()["id"]
r = c.post(f"/world/1/entity/{eid}/alias", data={"alias": "Aviosan Church"})
assert r.status_code in (200, 303)
row = con.execute("SELECT id, misspelling FROM aliases WHERE alias='Aviosan Church'").fetchone()
assert row and row["misspelling"] == 0
c.post(f"/world/1/entity/{eid}/alias/{row['id']}/misspelling")
assert con.execute("SELECT misspelling FROM aliases WHERE id=?",
                   (row["id"],)).fetchone()["misspelling"] == 1
c.post(f"/world/1/entity/{eid}/alias/{row['id']}/delete")
assert con.execute("SELECT COUNT(*) n FROM aliases WHERE id=?",
                   (row["id"],)).fetchone()["n"] == 0
print("alias management OK")

# Model nickname syntax in the settings models textarea: "id = Nick" sets,
# a bare line keeps an existing nickname (fetch-from-server safe), and
# "id =" clears one.
import json as _json


def _blob():
    return _json.loads(con.execute(
        "SELECT value FROM settings WHERE key='provider_openai_compat'"
    ).fetchone()["value"])


c.post("/settings/provider/openai_compat",
       data={"models": "modelA = Ace\nmodelB"}, follow_redirects=False)
assert _blob()["models"] == ["modelA", "modelB"], _blob()["models"]
assert _blob()["nicknames"] == {"modelA": "Ace"}, _blob()["nicknames"]
c.post("/settings/provider/openai_compat",
       data={"models": "modelA\nmodelB"}, follow_redirects=False)
assert _blob()["nicknames"] == {"modelA": "Ace"}, "bare line must keep the nickname"
c.post("/settings/provider/openai_compat",
       data={"models": "modelA =\nmodelB"}, follow_redirects=False)
assert _blob()["nicknames"] == {}, "'id =' must clear the nickname"

# "- id" keeps a model configured but hides it from dropdowns; a hidden
# model that IS a task default keeps rendering so selects stay coherent.
c.post("/settings/provider/openai_compat",
       data={"models": "modelA\n- modelB = Bee\nmodelC",
             "prose_model": "modelA"}, follow_redirects=False)
blob = _blob()
assert blob["models"] == ["modelA", "modelB", "modelC"], blob["models"]
assert blob["hidden_models"] == ["modelB"], blob["hidden_models"]
assert blob["nicknames"] == {"modelB": "Bee"}
from wikimatica import ai as _ai
grp = next(g for g in _ai.model_groups(con) if g["provider"] == "openai_compat")
names = [m["full"] for m in grp["models"]]
assert "modelB" not in names and "modelA" in names and "modelC" in names, names
c.post("/settings/provider/openai_compat",
       data={"models": "modelA\n- modelB\nmodelC", "prose_model": "modelB"},
       follow_redirects=False)
grp = next(g for g in _ai.model_groups(con) if g["provider"] == "openai_compat")
assert "modelB" in [m["full"] for m in grp["models"]], \
    "a hidden task default must keep rendering"
print("model nickname + visibility round-trip OK")

# Nav registry: Help renders every registered page with its one-liner.
r = c.get("/help")
assert r.status_code == 200 and "Every page, in one line" in r.text
assert "Call logs" in r.text and "Browse" in r.text and "Queue" in r.text
# READER VIEW IS THE BUILT WEBSITE from 1.0.0 (tests/test_reader_view.py), not
# a mode of this app. The cookie an earlier version set for a year leaves the
# sidebar and the tray exactly as they are.
c.cookies.set("reader_mode", "1")
r = c.get("/world/1/wiki")
assert 'class="side"' in r.text and "Queue</a>" in r.text
assert 'title="Reader view"' in r.text
assert 'title="Leave reader view"' not in r.text
c.cookies.set("reader_mode", "0")
print("nav registry OK, and the old reader cookie changes nothing")

# Library landing is a SHELF: a card per world carrying what that world needs
# from you. Per-world sources moved to that world's admin page (pass (r)).
r = c.get("/")
assert r.status_code == 200
assert "Sources &amp; structure" not in r.text, "sources belong to the world now"
assert 'class="wl-card"' in r.text and 'class="wl-bar"' in r.text
size_line = r.text.split('class="wl-size">', 1)[1].split('</div>', 1)[0]
assert all(s in size_line for s in ("entit", "chapter", "article", "word")), size_line
assert "New world" in r.text and 'action="/worlds"' in r.text
assert 'class="wl-name" href="/world/1"' in r.text
assert 'aria-label="Grid"' in r.text and 'aria-label="List"' in r.text
r = c.get("/world/1/manuscripts")
assert r.status_code == 200 and "<h1>Manuscripts</h1>" in r.text
assert "/world/1/upload" in r.text
print("library shelf + sources on world admin OK")

# Writing stats page renders from indexed data.
r = c.get("/world/1/stats")
assert r.status_code == 200 and "Screen time" in r.text and "Cast growth" in r.text
print("stats page OK")

# Backup download: a zip with a consistent DB snapshot inside.
import io as _io
import zipfile as _zipfile
r = c.get("/backup.zip")
assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
zf = _zipfile.ZipFile(_io.BytesIO(r.content))
assert "wikimatica.db" in zf.namelist(), zf.namelist()

# Changed-sources badge: a source file newer than the last completed scan
# counts; a completed scan afterwards clears it.
from wikimatica import web as web_mod
src = Path(tempfile.mkdtemp()) / "book.txt"
src.write_text("Chapter 1\n\nwords", encoding="utf-8")
con.execute("UPDATE works SET source_path=? WHERE id=1", (str(src),))
con.execute("DELETE FROM runs")
con.commit()
assert web_mod.scan_badge(con, 1) >= 1, "never-scanned sources must count"
import time as _time
con.execute("INSERT INTO runs (kind, model, world_id, status, created_at) "
            "VALUES ('scan', 'm', 1, 'done', ?)", (_time.time() + 60,))
con.commit()
assert web_mod.scan_badge(con, 1) == 0, "a newer completed scan clears it"
print("backup + scan badge OK")

# All-worlds runs view: toggle + world column.
r = c.get("/world/1/runs?all=1")
assert r.status_code == 200 and "every world" in r.text and "<th>World</th>" in r.text
r = c.get("/world/1/runs")
assert "<th>World</th>" not in r.text, "world column only in the all view"

# Speed test: measured tokens/sec is stored per selector and drives ETAs.
def fake_speed_call(prompt, model, timeout=600, **kwargs):
    return {"text": "rivery words " * 40, "input_tokens": 30,
            "output_tokens": 200, "estimated": False, "log_name": ""}


# THE SPEED TEST GOES THROUGH `call.ask(raw=True)` since 2026-09-05, which is
# what put it on the ledger and in the trail. Stubbing the old door left this
# reaching a REAL backend — it tried localhost:11434 and said so.
with fakecall.patched(raw_fake=fake_speed_call):
    r = c.post("/settings/test_speed", data={"provider_id": "claude_cli"})
assert r.status_code == 200 and r.json()["ok"], r.text
# A specific model can be timed too — stored under its own selector.
with fakecall.patched(raw_fake=fake_speed_call):
    r = c.post("/settings/test_speed",
               data={"provider_id": "claude_cli", "model": "opus"})
assert r.json()["ok"], r.text
sp = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='model_speeds'").fetchone()["value"])
assert "claude_cli:opus" in sp, sp
speeds = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='model_speeds'").fetchone()["value"])
sel = next(iter(speeds))
assert speeds[sel]["tps"] > 0, speeds
from wikimatica.routers.entities import _estimate_page_seconds
con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:sonnet": {"tps": 100.0, "at": 1.0}}),))
con.commit()
eta = _estimate_page_seconds(con, "claude_cli:sonnet")
assert 10 <= eta <= 60, f"measured-speed ETA out of range: {eta}"

# A local model gets loaded BEFORE it is timed — a cold model would charge
# its load time to the measurement and leave every ETA pessimistic.
_oc = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='provider_openai_compat'").fetchone()["value"])
_oc.update(base_url="http://localhost:11434/v1", models=["qwen3:4b"],
           prose_model="qwen3:4b")
db.set_setting(con, "provider_openai_compat", _json.dumps(_oc))
order = []
with patch("wikimatica.health.warm_model",
           side_effect=lambda *a, **k: (order.append("warm"),
                                        {"ok": True, "seconds": 4.2,
                                         "detail": "loaded"})[1]), \
     fakecall.patched(raw_fake=lambda *a, **k: (order.append("time"),
                                               fake_speed_call(*a, **k))[1]):
    r = c.post("/settings/test_speed", data={"provider_id": "openai_compat"})
assert r.json()["ok"], r.text
assert order == ["warm", "time"], order
assert "warmed up in 4.2s" in r.json()["detail"], r.json()
# The measurement hands back the refreshed per-article figure (and whether it
# belongs to the prose model) so the popup's pill can't sit stale.
assert r.json()["article_display"].startswith("~"), r.json()
assert r.json()["is_prose"] is True, r.json()
assert "/article" in r.json()["detail"], r.json()
# A model that won't load is reported, not timed into a bogus speed.
with patch("wikimatica.health.warm_model",
           return_value={"ok": False, "seconds": 1.0, "detail": "out of memory"}), \
     patch("wikimatica.ai.call", side_effect=AssertionError("must not time a cold model")):
    r = c.post("/settings/test_speed", data={"provider_id": "openai_compat"})
assert not r.json()["ok"] and "out of memory" in r.json()["detail"], r.json()
print("speed test warms the model first OK")

# Graph edges carry co-occurrence weight (shared chapters).
from wikimatica import graphdata
con.execute("INSERT OR IGNORE INTO mentions (entity_id, chapter_id, count) VALUES (1, 1, 3)")
con.execute("INSERT OR IGNORE INTO mentions (entity_id, chapter_id, count) VALUES (2, 1, 2)")
con.execute("INSERT OR IGNORE INTO relationships (entity_a, entity_b, type) VALUES (1, 2, 'ally')")
con.commit()
g = graphdata.build(con, 1, statuses=None)
edge = next(e for e in g["edges"]
            if {e["data"]["source"], e["data"]["target"]} == {"1", "2"})
assert edge["data"]["weight"] >= 1, edge
print("runs toggle + speed test + graph weight OK")

# One search bar, two buttons: do=ask routes the same q into ask-the-wiki;
# the fresh page centers as a hero, a queried page does not.
r = c.get("/world/1/search")
assert "search-hero" in r.text, "fresh search page should center"
r = c.get("/world/1/search", params={"q": "Hope"})
assert 'class=""' in r.text or "search-hero" not in r.text.split("sbox")[0], \
    "queried page should not center"


def fake_ask_answer(prompt, model, timeout=600, **kwargs):
    return ({"answer_html": "<p>Hope prays.</p>"},
            {"input_tokens": 4, "output_tokens": 4, "log_name": None})


with fakecall.patched(fake_ask_answer):
    r = c.get("/world/1/search", params={"q": "Hope church", "do": "ask"})
assert r.status_code == 200 and "Hope prays." in r.text, \
    "do=ask must route the bar's text into ask-the-wiki"
print("unified search/ask bar OK")

# Sidebar LLM popup: switching the backend changes ONLY ai_provider —
# task routing survives.
con.execute("UPDATE settings SET value=? WHERE key='task_providers'",
            (_json.dumps({"scan": "claude_cli", "prose": "", "utility": ""}),))
con.commit()
c.post("/settings/switch_backend",
       data={"ai_provider": "openai_compat", "back": "/"}, follow_redirects=False)
assert con.execute("SELECT value FROM settings WHERE key='ai_provider'"
                   ).fetchone()["value"] == "openai_compat"
routing = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='task_providers'").fetchone()["value"])
assert routing["scan"] == "claude_cli", "switching must not clobber task routing"
c.post("/settings/switch_backend",
       data={"ai_provider": "claude_cli", "back": "/"}, follow_redirects=False)
con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:sonnet": {"tps": 50.0, "at": 1.0}}),))
con.commit()
r = c.get("/world/1/wiki")
# THE SQUARE KEEPS `llm-btn`, because `llmAlarm` keys on it and is the
# only warning that no backend can actually run.
assert 'id="llm-dlg"' in r.text and "llm-btn" in r.text
# Each backend in its own card, active/Switch sharing one control box, and
# the page-level actions living in the dialog header.
assert 'class="llm-card' in r.text and 'class="llm-state' in r.text
assert 'class="llm-act" href="/settings#backends"' in r.text
assert "Full backend settings →" not in r.text, "footer links moved to the header"
# Measured speed sits with the backend that earned it, not in a footer.
assert "llm-measured" in r.text and "measured:" not in r.text
assert 'data-tps="50.0"' in r.text, "options must carry their own measurement"
print("LLM switcher OK")

# One press moves EVERY role to the chosen model and its backend goes active
# (his ask, 2026-09-06). The task routing is cleared on purpose: a category
# pinned to another backend would silently keep its old model, and "all
# models" that moves two of three is a lie wearing a flash message.
con.execute("UPDATE settings SET value=? WHERE key='task_providers'",
            (_json.dumps({"scan": "claude_cli", "prose": "", "utility": ""}),))
con.commit()
db.set_setting(con, "provider_openai_compat", _json.dumps(
    {"models": ["m-old", "m-new"], "scan_model": "m-old",
     "prose_model": "m-old", "utility_model": "m-old",
     # The banner test below reads this config too, and `backend_state`
     # keys "local setup" off base_url - a fixture without one would
     # quietly turn that test's openai_compat user into an API-only one.
     "base_url": "http://localhost:11434"}))
c.post("/settings/use_model",
       data={"model": "openai_compat:m-new", "back": "/"},
       follow_redirects=False)
_cfg = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='provider_openai_compat'"
    ).fetchone()["value"])
assert all(_cfg[k] == "m-new" for k in
           ("scan_model", "prose_model", "utility_model")), _cfg
assert con.execute("SELECT value FROM settings WHERE key='ai_provider'"
                   ).fetchone()["value"] == "openai_compat"
_routing = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='task_providers'"
    ).fetchone()["value"])
assert not any(_routing.values()), \
    "a category pinned elsewhere would keep its old model - all means all"
c.post("/settings/use_model",
       data={"model": "openai_compat:m-ghost", "back": "/"},
       follow_redirects=False)
_cfg = _json.loads(con.execute(
    "SELECT value FROM settings WHERE key='provider_openai_compat'"
    ).fetchone()["value"])
assert _cfg["scan_model"] == "m-new", "an unlisted model must change nothing"
r = c.get("/world/1/wiki")
assert '/settings/use_model' in r.text and ">Use everywhere<" in r.text, \
    "the popup must carry the one-press switch"
print("Use everywhere moves every role and the backend OK")

# The Library's "local server is not running" banner shows ONLY for setups
# that use the openai_compat backend (active or task-routed) — never for
# claude/API-only users.
con.execute("UPDATE settings SET value='claude_cli' WHERE key='ai_provider'")
con.execute("UPDATE settings SET value=? WHERE key='task_providers'",
            (_json.dumps({"scan": "", "prose": "", "utility": ""}),))
con.commit()
r = c.get("/")
assert "is not running" not in r.text, "claude-only user must never see it"

from wikimatica import health as health_mod
with patch.object(health_mod, "server_up", return_value=False), \
     patch.object(health_mod, "detect_installed",
                  return_value=[{"kind": "ollama", "label": "Ollama"}]):
    con.execute("UPDATE settings SET value='openai_compat' WHERE key='ai_provider'")
    con.commit()
    r = c.get("/")
    assert "is not running" in r.text, "openai_compat user should see the banner"
    # Routed-but-not-active also counts as using local.
    con.execute("UPDATE settings SET value='claude_cli' WHERE key='ai_provider'")
    con.execute("UPDATE settings SET value=? WHERE key='task_providers'",
                (_json.dumps({"scan": "openai_compat", "prose": "", "utility": ""}),))
    con.commit()
    r = c.get("/")
    assert "is not running" in r.text, "task-routed local use should see it too"
con.execute("UPDATE settings SET value=? WHERE key='task_providers'",
            (_json.dumps({"scan": "", "prose": "", "utility": ""}),))
con.commit()
print("local banner gating OK")

# Smart openai_compat label from base_url; est_seconds from measured speed.
from wikimatica import ai as ai_mod
cfg_oc = ai_mod.provider_config(con, "openai_compat")
cfg_oc["base_url"] = "http://localhost:11434/v1"
db.set_setting(con, "provider_openai_compat", _json.dumps(cfg_oc))
assert ai_mod.provider_label(con, "openai_compat") == "Ollama"
cfg_oc["base_url"] = "https://openrouter.ai/api/v1"
db.set_setting(con, "provider_openai_compat", _json.dumps(cfg_oc))
assert ai_mod.provider_label(con, "openai_compat") == "OpenRouter"
cfg_oc["base_url"] = "http://my.weird.host:9999/v1"
db.set_setting(con, "provider_openai_compat", _json.dumps(cfg_oc))
assert ai_mod.provider_label(con, "openai_compat") == "OpenAI-compatible server"
assert ai_mod.provider_label(con, "claude_cli") == ai_mod.PROVIDERS["claude_cli"].label

con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:sonnet": {"tps": 50.0, "at": 1.0}}),))
cfg_cc = ai_mod.provider_config(con, "claude_cli")
cfg_cc["prose_model"] = "sonnet"
db.set_setting(con, "provider_claude_cli", _json.dumps(cfg_cc))
con.commit()
from wikimatica import budget

# Speed-tested models sort to the top of their backend's list (they are the
# ones actually in use, and the only rows with a real ETA); untimed models
# keep their configured order behind them.
con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:opus": {"tps": 40.0, "at": 1.0}}),))
con.commit()
gcc = next(x for x in ai_mod.model_groups(con) if x["provider"] == "claude_cli")
names = [m["full"] for m in gcc["models"]]
assert names[0] == "opus", names
assert names[1:3] == ["haiku", "sonnet"], names
order = [s for s in budget.estimate_run(con, ["x" * 400])["per_model"]
         if s.startswith("claude_cli:")]
assert order[0] == "claude_cli:opus", order
con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:sonnet": {"tps": 50.0, "at": 1.0}}),))
con.commit()
print("timed models sort first OK")

# Generation tab: a weights preview priced by THIS entity's facts, and the
# same estimate the launch gate applies (a preview must never promise a run
# the gate then blocks).
eid = con.execute("SELECT id FROM entities LIMIT 1").fetchone()["id"]
base = budget.prose_estimate(con, eid)
con.execute("INSERT INTO facts (entity_id, statement) VALUES (?, ?)",
            (eid, "A long fact. " * 400))
con.commit()
assert budget.prose_estimate(con, eid) > base, "facts must move the estimate"
r = c.get(f"/world/1/entity/{eid}")
assert "gen-weights" in r.text and "What it weighs" in r.text, "no weights preview"
assert f"{budget.prose_estimate(con, eid):,}" in r.text, "preview tokens off"
con.execute("DELETE FROM facts WHERE entity_id=? AND statement LIKE 'A long fact.%'",
            (eid,))
con.commit()

g = next(g for g in ai_mod.model_groups(con) if g["provider"] == "claude_cli")
# One typical article (a fixed 2,500 tokens) at the measured 50 tok/s — a
# stable backend-to-backend yardstick, not a history average that drifts.
assert g["est_seconds"] == int(budget.article_seconds(50.0)), g["est_seconds"]
assert 50 < g["est_seconds"] < 70, g["est_seconds"]
# Rendered, not raw seconds: "~2824s/article" is unreadable.
assert g["est_display"].startswith("~"), g["est_display"]
if g["est_seconds"] >= 90:
    assert "m" in g["est_display"], g["est_display"]
# Halve the speed and the figure must double — it tracks the measurement.
con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:sonnet": {"tps": 25.0, "at": 1.0}}),))
con.commit()
g2 = next(g for g in ai_mod.model_groups(con) if g["provider"] == "claude_cli")
assert g2["est_seconds"] > g["est_seconds"] * 1.7, (g["est_seconds"], g2["est_seconds"])
con.execute("UPDATE settings SET value=? WHERE key='model_speeds'",
            (_json.dumps({"claude_cli:sonnet": {"tps": 50.0, "at": 1.0}}),))
con.commit()
print("smart labels + backend ETA OK")

# Shared entity picker on the rebuilt Refine page: grouped, filterable,
# with quick-scope presets — no more tag wall. Its controls live in the
# page header (detached bar), the list runs full-width in columns, and the
# checkboxes reach their form by id since they no longer sit inside it.
r = c.get("/world/1/refine")
assert r.status_code == 200 and 'id="refine-picker"' in r.text, "picker missing"
assert "Filter entities…" in r.text
assert "Never refined" in r.text, "presets missing"
assert "Characters ·" in r.text, "category grouping missing"
assert 'class="page-head"' in r.text, "controls not in a page header"
assert 'data-epick-for="refine-picker"' in r.text, "detached bar not wired"
assert 'form="refine-pick"' in r.text, "checkboxes not joined to the form"
assert "epick-cols" in r.text and "main-wide" in r.text, "not using the width"
assert "max-height" not in r.text.split('id="refine-picker"')[1][:400], \
    "picker list still capped with an inner scrollbar"
print("refine picker OK")
print("all fix tests passed")
