"""What a call is charged: the weights proxy, the price schedule, the ETA tier.

Three constants that were wrong in ways nothing could notice. Weights are a
subscription proxy where there are no dollars to meter; pricing is real money;
the speed factor only skews an ETA. All three were keyed in a way that silently
matched almost nothing.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import budget

# --- weights: the shipped proxy against Sonnet's real price ratios ----------
# Sonnet 5 is $2/$10 per Mtok, Haiku 4.5 $1/$5, Opus 5 $5/$25 — so 0.5/1.0/2.5.
# It shipped 0.25/1.0/5.0: Haiku charged half what it costs, Opus double.
cli = json.loads(db.DEFAULT_SETTINGS["provider_claude_cli"])
assert cli["weights"]["haiku"] == 0.5
assert cli["weights"]["sonnet"] == 1.0
assert cli["weights"]["opus"] == 2.5
# The matcher falls back to SUBSTRING, so "sonnet" would have charged the older
# generation ($3/$15) at Sonnet 5's rate. Exact entries win.
assert budget._match_weight(cli["weights"], "claude-sonnet-4-6") == 1.5
assert budget._match_weight(cli["weights"], "claude-sonnet-5") == 1.0
print("claude_cli weights match the real price ratios OK")

# --- the migration corrects the mistake and NOTHING else --------------------
con = db.connect()


def weights_after(stored):
    blob = json.loads(db.DEFAULT_SETTINGS["provider_claude_cli"])
    blob["weights"] = stored
    con.execute("UPDATE settings SET value=? WHERE key='provider_claude_cli'",
                (json.dumps(blob),))
    con.commit()
    db._repair_claude_cli_weights(con)
    con.commit()
    return json.loads(con.execute(
        "SELECT value FROM settings WHERE key='provider_claude_cli'"
    ).fetchone()["value"])["weights"]


assert weights_after({"haiku": 0.25, "sonnet": 1.0, "opus": 5.0})["haiku"] == 0.5, \
    "the exact shipped mistake gets corrected"
tuned = {"haiku": 0.3, "sonnet": 1.0, "opus": 4.0}
assert weights_after(tuned) == tuned, \
    "a tuned weight is the author's, and must never be overwritten"
partial = {"haiku": 0.25, "sonnet": 1.0}
assert weights_after(partial) == partial, \
    "anything that is not the exact mistake is left alone"
print("weights migration corrects only the shipped mistake OK")

# --- pricing switches itself on the date the promotion ends -----------------
gem = json.loads(db.DEFAULT_SETTINGS["provider_gemini_api"])
flash = gem["pricing"]["gemini-3.7-flash"]
assert budget.scheduled_price(flash, "2026-12-31")["in"] == 0.75, "promo rate holds"
assert budget.scheduled_price(flash, "2027-01-01")["in"] == 1.50, "and doubles on the day"
assert budget.scheduled_price(flash, "2027-06-01")["out"] == 7.50
# An entry with no schedule is returned untouched, whatever the date.
lite = gem["pricing"]["gemini-3.5-flash-lite"]
assert budget.scheduled_price(lite, "2030-01-01") == lite
# And the meter itself uses it, not just the helper.
before = budget.dollars_for(gem, "gemini-3.7-flash", 1_000_000, 0)
assert round(before, 4) == 0.75, before
print("promotional pricing switches itself over OK")

changes = budget.price_changes(gem, "2026-08-28")
assert len(changes) == 1 and changes[0]["pending"] is True
assert changes[0]["date"] == "2027-01-01"
# Keys must not be "in"/"from": those are Jinja keywords and the settings card
# could only reach them by subscript.
assert "price_in" in changes[0] and "in" not in changes[0]
assert budget.price_changes(gem, "2027-02-01")[0]["pending"] is False
print("the settings card can say the change is coming OK")

# --- the ETA tier factor matched only the CLI's bare aliases ----------------
assert budget._speed_factor("haiku") == 0.6
assert budget._speed_factor("claude-haiku-4-5") == 0.6, \
    "a full model id used to fall through to Sonnet's 1.0"
assert budget._speed_factor("claude-opus-5") == 1.8
assert budget._speed_factor("gemini-3.5-flash-lite") == 0.5, \
    "flash-lite must beat flash: longest key wins"
assert budget._speed_factor("gemini-3.7-flash") == 0.7
assert budget._speed_factor("llama3:8b") == 1.0, "a local model has no tier"
print("speed factors match real model ids OK")


# --- a new provider key must reach an EXISTING install --------------------
# DEFAULT_SETTINGS reaches the database through INSERT OR IGNORE, which never
# touches an existing row. That is right for a value the author tuned, and
# wrong for a key that did not exist when they installed: every new provider
# setting would land on fresh installs only. `context_limits` exposed it —
# present in the defaults, absent from every real database including his.
import json as _json  # noqa: E402

con2 = db.connect()
blob = _json.loads(db.get_setting(con2, "provider_gemini_api"))
blob.pop("context_limits", None)          # an install that predates the key
blob["max_output_tokens"] = 999           # ...and a value the author tuned
blob["models"] = ["their-own-choice"]
db.set_setting(con2, "provider_gemini_api", _json.dumps(blob))
con2.commit()

db._merge_new_provider_keys(con2)
con2.commit()
after = _json.loads(db.get_setting(con2, "provider_gemini_api"))

assert "context_limits" in after, \
    "a key added in a later version must reach an install already running"
assert after["max_output_tokens"] == 999, \
    "a tuned value must NEVER be reverted by an upgrade"
assert after["models"] == ["their-own-choice"], "nor a chosen model list"
# Running it twice must change nothing further.
db._merge_new_provider_keys(con2)
con2.commit()
assert _json.loads(db.get_setting(con2, "provider_gemini_api")) == after
print("new provider keys reach existing installs, tuned values survive OK")

print("test_model_costs OK")
