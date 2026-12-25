"""Profiles (wikimatica/profiles.py) and the card grid.

What these tests pin:

  * bundled profiles load, group into categories, and order as a SPECTRUM
    rather than alphabetically
  * a user profile with a bundled key SHADOWS it - the theme mechanism reused,
    not paralleled
  * the profile's file is the SEVENTH matrix layer, beneath a stored override:
    clearing an override hands the dial back to the profile, not to nothing
  * the chosen profile is PER WORLD with an app-wide default, and a new world
    inherits the last choice
  * a stored key naming a profile that no longer exists degrades to the shipped
    one rather than raising
  * the grid renders every profile with its symbol, its five-star trade-offs
    and its spec, and choosing one takes effect
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "old.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import matrix, oversight, profiles  # noqa: E402
from wikimatica.app import app  # noqa: E402

# The user directory is the real one; point it somewhere disposable before a
# single test writes to it.
profiles.USER_DIR = _tmp / "profiles"
profiles._CACHE.clear()

c = TestClient(app)
old = db.connect()
old.execute("INSERT INTO worlds (name) VALUES ('W')")
old.commit()
old.close()

con = dn.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1,'One')")
con.execute("INSERT INTO worlds (id, name) VALUES (2,'Two')")
con.commit()
matrix.seed_calls(con)


# ------------------------------------------------------------------ loading
cats = profiles.categories()
# `default` holds the three MOODS and comes first, always. Wide Pass sits
# in its own category because it is not an answer to "which of these is
# you" - it is the shape the tool had before the rebuild, kept so a run
# can be compared against it. The first-run question reads the default
# category alone, which is what keeps it a clean three-way choice.
assert [x["name"] for x in cats][0] == "default", cats
assert "compatibility" in [x["name"] for x in cats], cats
names = [p["name"] for p in cats[0]["profiles"]]
# THE SHIPPED SPECTRUM, left to right. `Everything` joined it 2026-08-31 -
# his coverage profile, which reads each chapter twice and then asks about
# every person it named and said nothing of.
assert names == ["Quick", "Balanced", "Exacting", "Everything"], names
assert [p["name"] for p in cats[1]["profiles"]] == ["Wide Pass"], cats[1]
print(f"the mood spectrum, ordered: {names}; Wide Pass filed apart OK")

# THE SECOND AXIS, added 2026-08-31 on his note that "eventually when more
# profiles land we'll have strict free form, strict guided, etc etc". They go
# in their own category rather than on the end of the spectrum, because the
# spectrum is what the first-run question maps onto and four answers cannot
# choose between seven cards.
_focused = [c for c in cats if c["name"] == "focused"]
assert _focused, [c["name"] for c in cats]
assert [p["name"] for p in _focused[0]["profiles"]] == [
    "Thorough", "Who's Who", "Careful Draft", "Minimal Calls"], _focused[0]
print("the focused category holds the four job-shaped profiles OK")

# A SHAPE PER PROFILE, or the card grid says two of them are the same thing.
# `Everything` shipped declaring `dodecagon`, which is not a shape this knows,
# so it silently fell back to `circle` and drew Balanced's symbol.
_shapes = [p["shape"] for p in profiles.all_profiles()]
assert all(s in profiles.SHAPES for s in _shapes), _shapes
assert len(set(_shapes)) == len(_shapes), f"two profiles share a symbol: {_shapes}"
print(f"every profile draws its own symbol: {sorted(_shapes)} OK")

# MERGE CHECK IS A THREE-WAY DIAL and every profile declares where it stands,
# because this is the setting that folded `Barney` into `Barney Junior`. The
# cheap profiles decline the guess; the accurate ones read before they rule.
_mc = {p["key"]: p["dials"].get("merge_check") for p in profiles.all_profiles()}
assert set(_mc.values()) <= {"off", "ask", "evidence"}, _mc
assert None not in _mc.values(), f"a profile says nothing about names: {_mc}"
assert _mc["fast"] == "off" and _mc["legacy"] == "off", _mc
assert _mc["strict"] == "evidence" and _mc["max"] == "evidence", _mc
print(f"and each says what it will do with a name: {_mc} OK")

for p in cats[0]["profiles"]:
    assert p["promise"] and p["gain"] and p["give_up"], p["key"]
    assert p["shape"] in profiles.SHAPES
    assert set(p["stars"]) == set(profiles.STAR_KEYS)
    assert all(0 <= v <= 5 for v in p["stars"].values()), p["stars"]
print("each owes a name, a promise, both halves of the trade-off, a symbol "
      "and five-star ratings OK")

# The star ratings have to disagree, or they are decoration.
speeds = {p["key"]: p["stars"]["speed"] for p in cats[0]["profiles"]}
acc = {p["key"]: p["stars"]["accuracy"] for p in cats[0]["profiles"]}
assert speeds["fast"] > speeds["medium"] > speeds["strict"], speeds
assert acc["strict"] > acc["medium"] > acc["fast"], acc
print(f"and they trade off honestly: speed {speeds}, accuracy {acc} OK")


# --------------------------------------------------- a user profile shadows
profiles.USER_DIR.mkdir(parents=True, exist_ok=True)
(profiles.USER_DIR / "medium.json").write_text(json.dumps({
    "key": "medium", "name": "Mine", "category": "default", "shape": "star",
    "order": 2, "stars": {"speed": 4, "accuracy": 4, "hands_off": 4,
                          "detail": 4},
    "dials": {"length": "brief", "oversight": "high"}}), encoding="utf-8")
profiles._CACHE.clear()
assert profiles.get("medium")["name"] == "Mine"
assert profiles.get("medium")["source"] == "user"
assert len(profiles.all_profiles()) == 9, "a shadow must not add a card"
print("a user profile with a bundled key shadows it rather than doubling it OK")

(profiles.USER_DIR / "medium.json").unlink()
profiles._CACHE.clear()
assert profiles.get("medium")["name"] == "Balanced"
print("and removing it uncovers the bundled one again OK")


# -------------------------------------------------- the file is layer seven
v, layer = matrix.layered(con, "call_depth", profile="strict")
assert (v, layer) == ("checked", "profile_file"), (v, layer)
matrix.set_dial(con, "profile", "strict", "call_depth", "quick")
v, layer = matrix.layered(con, "call_depth", profile="strict")
assert (v, layer) == ("quick", "profile"), (v, layer)
con.execute("DELETE FROM dials WHERE layer='profile' AND scope='strict' "
            "AND name='call_depth'")
con.commit()
v, layer = matrix.layered(con, "call_depth", profile="strict")
assert (v, layer) == ("checked", "profile_file"), (v, layer)
print("an override beats the profile's file, and clearing it hands the dial "
      "back to the profile OK")


# ------------------------------------------------------- per world, with a default
assert profiles.active(con) == profiles.DEFAULT_PROFILE
profiles.choose(con, "strict", world_id=1)
assert profiles.active(con, 1) == "strict"
assert profiles.active(con, 2) == "strict", "world 2 inherits the app default"
profiles.choose(con, "fast", world_id=2)
assert profiles.active(con, 1) == "strict" and profiles.active(con, 2) == "fast"
print("each world keeps its own, and a world never chosen for inherits the "
      "last choice OK")

# And oversight resolves under it, which is the whole point of the bridge.
assert oversight.dials(con, **oversight.scopes(con, world_id=1))["level"] \
    == "maximum"
assert oversight.dials(con, **oversight.scopes(con, world_id=2))["level"] \
    == "low"
print("oversight resolves per world through the profile: Exacting -> maximum, "
      "Quick -> low OK")

con.execute("UPDATE settings SET value='ghost' WHERE key LIKE 'active_profile%'")
con.commit()
assert profiles.active(con, 1) == profiles.DEFAULT_PROFILE
print("a stored key naming a profile that no longer exists falls back rather "
      "than raising OK")
profiles.choose(con, "medium", world_id=1)


# ------------------------------------------------------------- the card grid
r = c.get("/profiles")
assert r.status_code == 200, r.status_code
for name in ("Quick", "Balanced", "Exacting", "Everything"):
    assert name in r.text, name
assert "<svg" in r.text and "polygon" in r.text
assert r.text.count("<use") >= 9, "the symbol lost one of its walls"
assert "pf-pip on" in r.text
# The two halves of the trade-off are HEADINGS now, not inline labels.
assert "What you get" in r.text and "What you give up" in r.text
assert "in use" in r.text
print("the grid renders every card with its symbol, its pips and both halves "
      "of the trade-off OK")

# The spec chips speak the card's language, not the code's.
assert "asks you" in r.text and "article work" in r.text
print("and its spec chips are labelled for a reader, not for the schema OK")

r = c.post("/profiles/choose", data={"key": "strict"}, follow_redirects=False)
assert r.status_code == 303, r.status_code
assert profiles.active(con, 1) == "strict"
print("choosing a card takes effect OK")

r = c.post("/profiles/choose", data={"key": "nonsense"},
           follow_redirects=False)
assert r.status_code == 303 and "No+such" in r.headers["location"]
assert profiles.active(con, 1) == "strict", "a bad key must change nothing"
print("and a key that names nothing changes nothing OK")

shutil.rmtree(_tmp / "profiles", ignore_errors=True)
con.close()


# ------------------------------------------- a profile carries NO colour
# His rule: "we don't want any non-theme elements sneaking in where we can help
# it." A profile had `accent`, then `shade`; both are gone. Everything a mark
# draws comes from the theme, and the SHAPE is what tells profiles apart.
for _p in profiles.all_profiles():
    assert not ({"accent", "shade", "colour", "color"} & set(_p)), _p["key"]
assert "shade" not in profiles.export_json("strict")
print("no profile declares a colour, and none exports one OK")

_r = c.get("/profiles")
# HIS PORTFOLIO'S HERO TREATMENT, ported rather than reinvented: four
# alternating ink bands, a white lip below and a cool line above.
# THEME-AGNOSTIC, his correction: his own file inverts the lip by hand
# (white in light, black in dark). Taken from `--paper` it inverts itself, and
# no literal colour may survive here.
assert "rgba(255,255,255" not in _r.text, "a hardcoded white lip came back"
assert "rgba(11,127,176" not in _r.text, "a hardcoded blue came back"
assert 'stroke="var(--paper)"' in _r.text, "the lip stopped tracking the page"
# THE BUTTON COLOUR, his call: shapes and stars both carry `--accent`, and
# FLAT - the site has no gradients anywhere else, and one here read as
# borrowed. The depth is the two offset lips, not the fill.
assert 'stroke="var(--accent)"' in _r.text, "the line left the accent"
assert "background:var(--accent)" in _r.text, "the stars left the accent"
assert "linearGradient" not in _r.text, "a gradient came back"
assert "translate(0 2)" in _r.text and "translate(0 -2)" in _r.text
# The lips must be WIDER than the line or they never clear it.
assert _r.text.count('stroke-width="9.5"') >= 6
print("the symbols are flat accent with both offset lips OK")

# The wizard's question and the grid must agree about which end is which.
assert [i["key"] for i in profiles.INTENTS] == \
    [p["key"] for p in profiles.categories()[0]["profiles"]], \
    "the question and the grid disagree about the spectrum"
print("the wizard's question runs in the same order as the cards OK")

print("all profile tests passed")
