"""The settings surface of 2026-09-09: model rows, pricing rows, and the
popup's Use everywhere press.

Pins:

  * USE EVERYWHERE WORKS FROM THE POPUP. The select's value is the BARE
    model (the speed test shares that select), so the form carries a hidden
    `provider` naming the card. Without it the route read "gemma3:12b" as an
    unknown provider prefix and answered "Unknown model." on every press -
    the button was dead from 2026-09-06 to 2026-09-09, and its test passed
    because it posted a full selector straight to the route. This test posts
    what the RENDERED form posts.
  * the model ROW editor saves ids, nicknames and hidden flags; the first
    row wins a duplicate id; blank rows are dropped
  * the legacy textarea branch still parses, and dedupes now too
  * `provider_config` dedupes a stored duplicated list, so a blob the old
    editor let duplicates into renders ONE row per model everywhere
  * pricing rows become the pricing dict: blank-both rows are unpriced,
    a fragment key survives, and a scheduled "then" survives a row edit
"""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "next.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import ai  # noqa: E402
from wikimatica.app import app  # noqa: E402

c = TestClient(app)
con = db.connect()


# ------------------------------------------------------- the model rows save
r = c.post("/settings/provider/openai_compat", data={
    "base_url": "http://localhost:11434",
    "model_id": ["gemma3:12b", "gemma3:12b", "hf.co/x/y-GGUF:Q6_K", "  "],
    "model_nick": ["", "Twin", "Roci", ""],
    "model_hidden": ["", "1", "1", ""],
    "prose_model": "gemma3:12b",
}, follow_redirects=False)
assert r.status_code == 303, r.status_code
blob = json.loads(db.get_setting(con, "provider_openai_compat"))
assert blob["models"] == ["gemma3:12b", "hf.co/x/y-GGUF:Q6_K"], \
    ("first row wins a duplicate and blanks are dropped", blob["models"])
assert blob["hidden_models"] == ["hf.co/x/y-GGUF:Q6_K"], \
    ("the DROPPED duplicate row's hidden flag must not land", blob["hidden_models"])
assert blob["nicknames"] == {"hf.co/x/y-GGUF:Q6_K": "Roci"}, blob["nicknames"]
print("model rows: ids, nicknames, hidden; first row wins a duplicate OK")

# The row editor states every nickname, so an omitted one is a CLEARED one.
c.post("/settings/provider/openai_compat", data={
    "model_id": ["gemma3:12b", "hf.co/x/y-GGUF:Q6_K"],
    "model_nick": ["", ""], "model_hidden": ["", ""],
}, follow_redirects=False)
blob = json.loads(db.get_setting(con, "provider_openai_compat"))
assert blob["nicknames"] == {} and blob["hidden_models"] == [], blob
print("a row without a nickname clears it; shown clears hidden OK")


# ------------------------------------------- the legacy textarea still works
c.post("/settings/provider/openai_compat",
       data={"models": "mA = Ace\nmB\nmA\n- mB"}, follow_redirects=False)
blob = json.loads(db.get_setting(con, "provider_openai_compat"))
assert blob["models"] == ["mA", "mB"], \
    ("the textarea branch dedupes too now", blob["models"])
assert blob["hidden_models"] == [], \
    "a duplicate line's hidden flag must not land"
assert blob["nicknames"] == {"mA": "Ace"}
print("legacy textarea branch: parses and dedupes OK")


# --------------------------- a stored duplicated blob reads clean everywhere
blob["models"] = ["dup-a", "dup-a", "dup-b"]
db.set_setting(con, "provider_openai_compat", json.dumps(blob))
assert ai.provider_config(con, "openai_compat")["models"] == ["dup-a", "dup-b"], \
    "provider_config must dedupe what the old editor let in"
r = c.get("/settings")
assert r.text.count('name="model_id" value="dup-a"') == 1, \
    "a stored duplicate must render as ONE row"
print("a stored duplicated blob renders one row per model OK")


# ----------------------------------------------------------- pricing rows
seeded = {"dup-a": {"in": 1.0, "out": 2.0,
                    "then": {"from": "2099-01-01", "in": 9, "out": 9}},
          "frag": {"in": 3.0, "out": 4.0}}
blob = json.loads(db.get_setting(con, "provider_openai_compat"))
blob["pricing"] = seeded
db.set_setting(con, "provider_openai_compat", json.dumps(blob))
c.post("/settings/provider/openai_compat", data={
    "model_id": ["dup-a", "dup-b"], "model_nick": ["", ""],
    "model_hidden": ["", ""],
    "price_model": ["dup-a", "dup-b", "frag", "left-blank"],
    "price_in": ["5", "", "3", ""],
    "price_out": ["10", "", "4", ""],
}, follow_redirects=False)
pricing = json.loads(db.get_setting(con, "provider_openai_compat"))["pricing"]
assert pricing["dup-a"]["in"] == 5.0 and pricing["dup-a"]["out"] == 10.0
assert pricing["dup-a"]["then"] == {"from": "2099-01-01", "in": 9, "out": 9}, \
    "a scheduled price change must survive a row edit"
assert "dup-b" not in pricing and "left-blank" not in pricing, \
    "both boxes blank means unpriced"
assert pricing["frag"] == {"in": 3.0, "out": 4.0}, "a fragment key survives"
print("pricing rows: edits, blanks, fragments, and the schedule survives OK")

r = c.get("/settings")
assert 'name="price_model"' in r.text and 'name="pricing"' not in r.text, \
    "the pricing JSON textarea must be gone"
assert 'name="model_id"' in r.text and 'name="models"' not in r.text, \
    "the models textarea must be gone"
print("the settings page renders rows, not syntax boxes OK")


# ------------------------------- Use everywhere, as the popup actually posts
db.set_setting(con, "ai_provider", "openai_compat")
r = c.get("/settings")
form = re.search(
    r'action="/settings/use_model".*?name="provider" value="([^"]+)"'
    r'.*?<option value="([^"]+)"', r.text, re.S)
assert form, "the popup's use_model form must carry the provider"
provider, model = form.group(1), form.group(2)
assert ":" not in f"{provider}" or provider in ai.PROVIDERS
r = c.post("/settings/use_model",
           data={"model": model, "provider": provider, "back": "/settings"},
           follow_redirects=False)
assert r.status_code == 303
assert "Unknown+model" not in r.headers["location"], \
    ("the press the popup renders must APPLY", r.headers["location"])
blob = json.loads(db.get_setting(con, f"provider_{provider}"))
assert blob["scan_model"] == blob["prose_model"] == blob["utility_model"] == model
assert db.get_setting(con, "ai_provider") == provider
assert json.loads(db.get_setting(con, "task_providers")) == \
    {"scan": "", "prose": "", "utility": ""}
print("Use everywhere, posted exactly as the popup renders it, applies OK")

# The bare-model shape on its own still refuses without a provider — the
# guard is a guard, not a fallback to whatever backend is active.
r = c.post("/settings/use_model",
           data={"model": "no-such:model", "provider": provider, "back": "/"},
           follow_redirects=False)
assert "Unknown+model" in r.headers["location"], \
    "a model the card does not list must still be refused"
print("an unlisted model is still refused OK")

# ------------------------------------------------------ banned-phrase rows
c.post("/settings", data={
    "banned_phrase_rows": "1",
    "banned_phrase": ["testament to", "  ", "tapestry", "testament to"],
}, follow_redirects=False)
assert json.loads(db.get_setting(con, "banned_phrases")) == \
    ["testament to", "tapestry"], "rows: order kept, blanks and repeats dropped"
c.post("/settings", data={"banned_phrase_rows": "1"}, follow_redirects=False)
assert json.loads(db.get_setting(con, "banned_phrases")) == [], \
    "deleting every row saves an empty list, not the old value"
c.post("/settings", data={"banned_phrases": '["fine"]'}, follow_redirects=False)
assert json.loads(db.get_setting(con, "banned_phrases")) == ["fine"]
c.post("/settings", data={"banned_phrases": "{not json"}, follow_redirects=False)
assert json.loads(db.get_setting(con, "banned_phrases")) == ["fine"], \
    "a legacy post that does not parse must never be stored raw"
print("banned phrases: rows in, empty list honest, raw JSON never stored OK")


# ------------------------------------------------------------- weight rows
c.post("/settings/provider/claude_cli", data={
    "weight_rows": "1",
    "weight_model": ["haiku", "sonnet", "opus", "frag"],
    "weight_value": ["0.5", "", "2.5", "1.5"],
}, follow_redirects=False)
w = json.loads(db.get_setting(con, "provider_claude_cli"))["weights"]
assert w == {"haiku": 0.5, "opus": 2.5, "frag": 1.5}, \
    ("a blank weight is NO entry, so the 1.0 default still answers", w)
print("model weights: rows in, blank means default OK")

r = c.get("/settings")
assert 'name="weight_model"' in r.text and 'name="weights"' not in r.text, \
    "the weights JSON textarea must be gone"
assert 'name="banned_phrase"' in r.text \
    and 'name="banned_phrases"' not in r.text, \
    "the banned-phrases JSON textarea must be gone"
print("no JSON textareas left on the settings page OK")

print("settings UI: all OK")
