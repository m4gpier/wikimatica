"""The two first-run questions, and carrying a profile between machines.

What these tests pin:

  * the questions describe the PERSON, and each answer lands on a real profile
  * answering picks the profile AND records the budget on EVERY profile, so
    switching mood later does not throw the budget answer away
  * the questions are offered until answered, then stop being offered but stay
    reachable
  * a profile exports as the file it would be, and re-imports
  * an imported profile always lands in the user directory, so an import can
    never overwrite a bundled definition
  * a file that is not a profile is a message, not a crash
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

from wikimatica import matrix, profiles  # noqa: E402
from wikimatica.app import app  # noqa: E402

profiles.USER_DIR = _tmp / "profiles"
profiles._CACHE.clear()

c = TestClient(app)
old = db.connect()
old.execute("INSERT INTO worlds (name) VALUES ('W')")
old.commit()
old.close()

con = dn.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1,'One')")
con.commit()


# ------------------------------------------------------- the two questions
assert not profiles.first_run_answered(con)
r = c.get("/profiles")
assert "Answer them" in r.text, "the questions must be offered when unanswered"
print("the questions are offered on the grid until they are answered OK")

r = c.get("/profiles/start")
assert r.status_code == 200
for i in profiles.INTENTS:
    assert i["answer"] in r.text, i["answer"]
    assert profiles.get(i["key"]), f"intent {i['key']} names no profile"
    # The card name is shown beside the sentence, so the answer is not a
    # guess about what it will do.
    assert profiles.get(i["key"])["name"] in r.text
print(f"three answers, each landing on a real profile: "
      f"{[profiles.get(i['key'])['name'] for i in profiles.INTENTS]} OK")

r = c.post("/profiles/start", data={"intent": "strict", "budget": "high"},
           follow_redirects=False)
assert r.status_code == 303, r.status_code
assert profiles.first_run_answered(con)
assert profiles.active(con, 1) == "strict"
print("answering picks the profile OK")

# THE BUDGET IS A FACT ABOUT THE MACHINE, not about the mood: it goes on every
# profile, so changing mood later does not silently discard the answer.
#
# IT USED TO ASSERT `token`, WHICH NOTHING READ (2026-09-05). The dial is
# gone and the property is unchanged — what the answer buys is the batch pin,
# and it is written to EVERY profile or not at all. Asserting the pin instead
# of the dead dial is the same test against something that happens.
BATCH = ("citation_batch", "sweep_batch", "payoff_batch", "verify_batch",
         "durability_batch")

# "Spend what it takes" CLEARS the pin, handing every profile back its own
# batching — which is why Minimal Calls' own 0 has to survive this answer.
for key in ("strict", "medium", "fast"):
    for name in BATCH:
        _v, layer = matrix.layered(con, name, profile=key)
        assert layer != "profile", (key, name, "high pinned a batch dial")
assert profiles.dials_of("minimal")["citation_batch"] == 0, \
    "the profile whose identity is batching lost its own answer"

# "Keep it cheap" pins it, on every profile, so switching mood keeps it.
r = c.post("/profiles/start", data={"intent": "medium", "budget": "low"},
           follow_redirects=False)
assert r.status_code == 303, r.status_code
for key in ("strict", "medium", "fast", "max", "minimal"):
    for name in BATCH:
        v, layer = matrix.layered(con, name, profile=key)
        assert (int(v), layer) == (0, "profile"), (key, name, v, layer)
print("and records the budget on every profile, so switching mood keeps it OK")

# Put it back, so what follows sees the shipped batching rather than the pin.
r = c.post("/profiles/start", data={"intent": "strict", "budget": "high"},
           follow_redirects=False)
assert r.status_code == 303, r.status_code
assert profiles.active(con, 1) == "strict"

r = c.get("/profiles")
assert "Answer them" not in r.text
assert "Answer the two questions again" in r.text
print("once answered they stop being offered but stay reachable OK")


# ------------------------------------------------------------ export/import
text = profiles.export_json("strict")
data = json.loads(text)
assert data["key"] == "strict" and data["name"] == "Exacting"
assert data["dials"]["oversight"] == "maximum"
assert set(data["stars"]) == set(profiles.STAR_KEYS)
print("a profile exports as the file it would be OK")

r = c.get("/profiles/strict/export")
assert r.status_code == 200
assert "attachment" in r.headers.get("content-disposition", "")
assert json.loads(r.text)["key"] == "strict"
print("and downloads as a file rather than a page OK")

# Round trip, with an edit in the middle - which is the whole point.
data["name"] = "Exacting (mine)"
data["dials"]["oversight"] = "high"
# COUNTED BEFORE, not written down: the invariant is that an import SHADOWS
# rather than adds, and a literal number here just breaks every time a profile
# ships. It did, when the focused three landed.
_was = len(profiles.all_profiles())
back = profiles.import_json(json.dumps(data))
assert back["name"] == "Exacting (mine)"
assert back["source"] == "user", back["source"]
assert profiles.get("strict")["dials"]["oversight"] == "high"
_n = len(profiles.all_profiles())
assert _n == _was, f"an import must not add a card; was {_was}, got {_n}"
print("re-imports as a USER profile that shadows the bundled one OK")

# The bundled file must be untouched underneath.
bundled = json.loads((profiles.BUNDLED_DIR / "strict.json").read_text(
    encoding="utf-8"))
assert bundled["name"] == "Exacting", bundled["name"]
(profiles.USER_DIR / "strict.json").unlink()
profiles._CACHE.clear()
assert profiles.get("strict")["name"] == "Exacting"
print("the bundled definition was never written to, and reappears when the "
      "import is deleted OK")

r = c.post("/profiles/import",
           files={"file": ("x.json", b"not a profile at all", "application/json")},
           follow_redirects=False)
assert r.status_code == 303 and "sev=warn" in r.headers["location"], \
    r.headers.get("location")
print("a file that is not a profile is a message, not a crash OK")

shutil.rmtree(_tmp / "profiles", ignore_errors=True)


# --------------------------------------- no profile switch in the shell
# NAMED PROFILES LEFT THE STANDARD INTERFACE (2026-12-19). The shell carried
# a profile square on every page; Build wiki asks one question instead. The
# picker stays at /profiles, linked from Settings, and choosing still works.
for path in ("/", "/review", "/settings"):
    r = c.get(path)
    assert r.status_code == 200, (path, r.status_code)
    assert "pfsw-panel" not in r.text, f"the profile switch is back on {path}"
assert 'href="/profiles"' in c.get("/settings").text, \
    "profiles are reachable from nowhere"
assert c.get("/profiles").status_code == 200
print("no profile switch in the shell; the picker is under Settings OK")

# Switching from a page returns you to THAT page, not to the picker.
r = c.post("/profiles/choose", data={"key": "fast", "next": "/review"},
           follow_redirects=False)
assert r.status_code == 303
assert r.headers["location"].startswith("/review?"), r.headers["location"]
assert profiles.active(con, 1) == "fast"
print("switching from a page comes back to that page OK")

# A `next` that is not a path on this app is ignored - an open redirect in a
# one-click control is a real one.
for bad in ("https://example.com/", "//example.com/", "javascript:1"):
    r = c.post("/profiles/choose", data={"key": "medium", "next": bad},
               follow_redirects=False)
    assert r.headers["location"].startswith("/profiles"), (bad, r.headers)
print("and an off-site `next` is refused rather than followed - including the "
      "protocol-relative one that startswith('/') would have let through OK")


# ------------------------------------------------- the wizard asks first
r = c.get("/setup?step=2")
assert r.status_code == 200
assert "How should Wikimatica work for you?" in r.text
for i in profiles.INTENTS:
    assert i["answer"] in r.text, i["answer"]
assert "2 · Profile" in r.text and "3 · LLM backend" in r.text
print("the wizard asks about the profile at step 2, before the backend OK")

con.close()
print("all profile setup tests passed")
