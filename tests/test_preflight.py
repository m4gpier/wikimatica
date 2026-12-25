"""Cost preflight and a real spend wall (item 10).

The meter REPORTED and did not PROTECT. date-events ran 1,640,197 input
tokens over 181 calls -- 28% of this project's lifetime spend -- and nobody
noticed until an audit counted it. A writer on a metered key has no audit.

Nate's rulings, 2026-08-29: EITHER threshold (calls or money) fires; a run
that would eat 25% of what is left asks too; an unpriced model warns loudly
but still runs; gemini_api gets the same $5 wall anthropic_api has.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

from wikimatica import ai, budget

con = db.connect()
HAIKU = "anthropic_api:claude-haiku-4-5-20251001"

# --- the three triggers, each on its own -------------------------------
assert not budget.preflight(con, HAIKU, 5, 0.03)["needs_ok"], \
    "routine work must not be interrupted"
assert budget.preflight(con, HAIKU, 25, 0.16)["needs_ok"], "a long cheap run"
assert budget.preflight(con, HAIKU, 3, 0.30)["needs_ok"], "a short dear run"
print("either threshold fires on its own OK")

# EITHER, not both -- that is the point. 20 calls is 13c on flash-lite and
# $1.66 on opus; one number could not have caught both.
r = budget.preflight(con, HAIKU, 30, 0.02)
assert r["needs_ok"] and "30 calls" in r["reasons"][0]
r = budget.preflight(con, HAIKU, 2, 1.50)
assert r["needs_ok"] and "$1.50" in r["reasons"][0]
print("a long cheap run and a short expensive one both ask OK")

# --- an unpriced model warns, and still runs ----------------------------
r = budget.preflight(con, "anthropic_api:brand-new-model", 2, None)
assert r["needs_ok"] and r["unpriced"], "an unknown price must be seen"
assert "no price set" in " ".join(r["reasons"])
print("an unpriced model on a metered key asks loudly OK")

# --- A SUBSCRIPTION IS NOT AN UNPRICED MODEL ----------------------------
# weighted_window has no dollar price BY DESIGN. Treating that as "cost
# unknown" made every single run on a Claude plan stop and ask.
r = budget.preflight(con, "claude_cli:haiku", 5, None, raw_tokens=20_000)
assert not r["needs_ok"], f"a small subscription run must not ask: {r['reasons']}"
assert not r["unpriced"], "a subscription is priced, just not in dollars"
r = budget.preflight(con, "claude_cli:haiku", 40, None, raw_tokens=20_000)
assert r["needs_ok"], "but a long one still asks, on the call count"
print("a subscription backend is not treated as unpriced OK")

# --- an unmetered backend still counts calls ----------------------------
r = budget.preflight(con, "openai_compat:local", 60, None)
assert r["needs_ok"], "60 calls is worth seeing even when it is free"
assert not r["metered"]
r = budget.preflight(con, "openai_compat:local", 3, None)
assert not r["needs_ok"], "and three is not"
print("a free backend asks on volume, not on money OK")

# --- global, with a per-model override ----------------------------------
p = budget.preflight_policy(con)
assert p["calls"] == 20 and p["dollars"] == 0.25 and p["budget_pct"] == 25
assert p["source"] == "global"
OPUS = "anthropic_api:claude-opus-4-5-20251101"
db.set_setting(con, "preflight_overrides",
               json.dumps({OPUS: {"calls": 5, "dollars": 0.10}}))
con.commit()
p = budget.preflight_policy(con, OPUS)
assert p["calls"] == 5 and p["dollars"] == 0.10 and p["source"] == "model"
assert p["budget_pct"] == 25, "an unset key still comes from the global"
assert budget.preflight_policy(con, HAIKU)["calls"] == 20, \
    "another model is unaffected"
assert budget.preflight(con, OPUS, 6, 0.01)["needs_ok"], \
    "the tighter per-model count applies"
print("a per-model override lays over the global OK")

# A bad override must not silently switch the check off.
for junk in ("{ not json", json.dumps({OPUS: {"calls": "banana"}}),
             json.dumps({OPUS: "nonsense"}), json.dumps(["a list"])):
    db.set_setting(con, "preflight_overrides", junk)
    con.commit()
    assert budget.preflight_policy(con, OPUS)["calls"] == 20, \
        f"malformed override should fall back to the global: {junk[:30]}"
db.set_setting(con, "preflight_overrides", "{}")
con.commit()
print("a malformed override falls back rather than disabling the check OK")

# --- the budget-share trigger -------------------------------------------
cfg = ai.provider_config(con, "anthropic_api")
cfg["dollar_cap"] = 5.0
db.set_setting(con, "provider_anthropic_api", json.dumps(cfg))
con.commit()
r = budget.preflight(con, HAIKU, 2, 2.00)
assert r["needs_ok"] and any("% of the" in x for x in r["reasons"]), r["reasons"]
print("a run that eats a quarter of the remaining budget asks OK")

# --- gemini ships with the same wall anthropic has ----------------------
gem = ai.provider_config(con, "gemini_api")
assert float(gem.get("dollar_cap") or 0) == 5.0, \
    "a metered backend with a 0 cap counts spend and stops nothing"
# and a deliberate 0 is a decision, not the shipped mistake
gem["dollar_cap"] = 0
gem["dollar_cap_chosen"] = True
db.set_setting(con, "provider_gemini_api", json.dumps(gem))
con.commit()
con.close()
db.init()
con = db.connect()
assert float(ai.provider_config(con, "gemini_api").get("dollar_cap") or 0) == 0, \
    "an author who turned the gate off keeps it off"
print("gemini_api gets the $5 wall; a chosen 0 is left alone OK")


# --- the gate, over HTTP, on every launcher -----------------------------
import json as _json
from fastapi.testclient import TestClient
from wikimatica.app import app

cfg = ai.provider_config(con, "anthropic_api")
cfg["dollar_cap"] = 5.0
db.set_setting(con, "provider_anthropic_api", _json.dumps(cfg))
db.set_setting(con, "ai_provider", "anthropic_api")
db.set_setting(con, "preflight_overrides", "{}")
con.commit()

client = TestClient(app)
con.execute("INSERT INTO worlds (id,name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id,world_id,name,ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO works (id,story_id,title,ord) VALUES (1,1,'B',0)")
for i in range(30):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, "
                "content_hash) VALUES (1,?,?,?,?)",
                (i + 1, f"Ch{i+1}", "He waited. " * 400, f"h{i}"))
con.commit()

r = client.post("/world/1/date_events", data={"model": HAIKU},
                follow_redirects=False)
body = " ".join(r.text.split())
# The gate names the LIMIT that was crossed, not just that something was
# "larger than usual" - a threshold he set is a thing he can act on.
assert "above your limit" in body, f"the gate did not fire: {r.status_code}"
assert "30 calls" in body and "your limit" in body and "20 calls" in body,     body[:400]
assert 'name="confirm" value="1"' in body,     "it must offer the SAME run back, not send the author to set it up again"
assert con.execute("SELECT COUNT(*) c FROM runs").fetchone()["c"] == 0,     "NOTHING may start before the author has said yes"
print("a 30-chapter run stops, offers itself back, and starts nothing OK")

client.post("/world/1/date_events", data={"model": HAIKU, "confirm": "1"},
            follow_redirects=False)
assert con.execute("SELECT COUNT(*) c FROM runs").fetchone()["c"] == 1,     "confirming runs exactly what was asked for"
print("confirming runs it OK")

con.execute("DELETE FROM runs")
con.execute("UPDATE chapters SET story_day=1 WHERE ordinal > 3")
con.commit()
client.post("/world/1/date_events", data={"model": HAIKU},
            follow_redirects=False)
assert con.execute("SELECT COUNT(*) c FROM runs").fetchone()["c"] == 1,     "three chapters is routine and must not be interrupted"
print("a small run is not interrupted OK")

# The settings card the refusal links to must exist, or the refusal is a
# dead end that names a remedy the author cannot reach.
assert 'id="preflight"' in client.get("/settings").text
print("the settings anchor the refusal points at exists OK")

print("test_preflight OK")
