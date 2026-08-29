"""The diagnostic bundle, and what must never be in it (item 5b).

These users are writing unpublished novels. A diagnostic that leaks one
paragraph of one is worse than no diagnostic at all, so most of this file is
about what the bundle does NOT contain.

The acceptance case is his own run 86: four entities in a row failed and each
showed the same wall of Google's prose, and nowhere in it did the words "you
have used up your free allowance" appear.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import diagnostics, notify
from wikimatica.app import app

SECRET_KEY = "sk-not-a-real-key-9f3a2b7c1d4e"
CHARACTER = "Rellandra Voss"
QUOTA_429 = (
    "HTTP 429: You exceeded your current quota, please check your plan and "
    "billing details. For more information on this error, head to: "
    "https://ai.google.dev/gemini-api/docs/rate-limits."
)

con = db.connect()
con.execute("INSERT INTO worlds (id, name, source_folder) "
            "VALUES (1, 'Monster Girls', 'C:\\\\Users\\\\Nate\\\\novel')")
con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
            "VALUES (397, 1, ?, 'character', 'active', ?)",
            (CHARACTER, time.time()))
con.execute("INSERT INTO facts (entity_id, statement, status, created_at) "
            "VALUES (397, 'She carried the ledger out of the burning hall.', "
            "'canon', ?)", (time.time(),))
con.execute("INSERT INTO runs (id, kind, model, world_id, status, created_at) "
            "VALUES (86, 'generate', 'gemini_api:gemini-3.5-flash-lite', 1, "
            "'done', ?)", (time.time(),))
con.execute(
    "INSERT INTO run_events (run_id, label, status, seconds, error, "
    "target_kind, target_id, log_file, created_at) "
    "VALUES (86, ?, 'failed', 1.2, ?, 'entity', 397, ?, ?)",
    (CHARACTER, QUOTA_429,
     r"C:\Users\Nate\Desktop\Projects\Wikimatica\call_logs\x.json", time.time()))
# A real API key in the provider config, exactly as a user's would be.
cfg = json.loads(db.get_setting(con, "provider_gemini_api"))
cfg["api_key"] = SECRET_KEY
db.set_setting(con, "provider_gemini_api", json.dumps(cfg))
db.set_setting(con, "local_server_command", r"C:\Users\Nate\llm\start.bat")
con.commit()

data = diagnostics.bundle(con)
blob = json.dumps(data, default=str)

# --- what must NEVER be in it ---------------------------------------------
assert SECRET_KEY not in blob, "an API key must never travel"
assert CHARACTER not in blob, \
    "a character's name must never travel: the file is anonymised to ids"
assert "burning hall" not in blob, "no fact text, ever"
assert "Desktop\\Projects" not in blob and "call_logs" not in blob, \
    "log_file paths carry the user's directory structure and username"
assert r"C:\Users\Nate\novel" not in blob, "nor where they keep the novel"
assert "start.bat" not in blob, "nor local_server_command"
print("no keys, no names, no prose, no paths OK")

# The allowlist is the mechanism, so a secret invented tomorrow is excluded by
# default rather than leaking until somebody remembers to redact it.
cfg2 = json.loads(db.get_setting(con, "provider_gemini_api"))
cfg2["some_future_token"] = "tok-abcdef123456"
db.set_setting(con, "provider_gemini_api", json.dumps(cfg2))
con.commit()
assert "tok-abcdef123456" not in json.dumps(diagnostics.bundle(con), default=str), \
    "a field nobody thought about must be excluded by DEFAULT"
print("an unknown provider field is excluded by default OK")

# --- what IS in it, because it is what diagnoses a problem ----------------
assert data["providers"]["gemini_api"]["api_key_set"] is True, \
    "whether a key exists is diagnostic; the key itself is not"
assert data["active_provider"] and data["python"] and data["platform"]
assert data["counts"]["entities"] == 1
ev = [e for e in data["events"] if e["run_id"] == 86][0]
assert ev["target_kind"] == "entity" and ev["target_id"] == 397, \
    "the id travels so the owner can resolve it"
assert "label" not in ev, "the denormalised NAME does not"
print("the bundle carries what is needed to diagnose OK")

# --- THE ACCEPTANCE CASE: run 86 in plain English ------------------------
assert ev["explained"], "an unexplained 429 is the failure this item exists for"
assert "allowance" in ev["explained"]["text"]
assert ev["explained"]["severity"] == "blocked", \
    "a quota wall is a refusal with a remedy, not a breakage"
assert "billing" in ev["explained"]["remedy"]
# The backend's own words are kept, never replaced — only led with.
assert QUOTA_429[:40] in ev["error"]
print("run 86 reads as 'you have used up your allowance' OK")

# --- the owner still reads names, locally --------------------------------
resolved = diagnostics.resolve(con, data)
named = [e for e in resolved if e.get("name")]
assert named and named[0]["name"] == CHARACTER, \
    "the app puts the name back on the owner's own machine"
print("ids resolve back to names locally OK")

# --- the leak check is a read of the FINISHED file ------------------------
assert diagnostics.leak_check(data, con) == []
assert diagnostics.leak_check({"events": [{"x": CHARACTER}]}, con) == [CHARACTER], \
    "the guard must actually catch a name that slipped through"
print("the leak check catches a name that slipped through OK")

# --- the page shows the file, and the file downloads ----------------------
c = TestClient(app)
page = c.get("/diagnostics").text
assert "The whole file" in page, "his rule: show exactly what is in the file"
assert CHARACTER in page, "the SCREEN resolves names, being the owner's own"
assert "used up your allowance" in page, "and leads with the explanation"
assert SECRET_KEY not in page

dl = c.get("/diagnostics.json")
assert dl.status_code == 200
assert "attachment" in dl.headers.get("content-disposition", "")
assert CHARACTER not in dl.text, "the FILE carries no names, unlike the screen"
assert SECRET_KEY not in dl.text
print("the page shows it, the file stays anonymous OK")

# Reachable from Health, which is where an author goes when something is wrong.
assert "/diagnostics" in c.get("/world/1/health").text
print("reachable from Health OK")


# --- EXPORT LOG on a run page (his ask, 2026-08-29) ----------------------
# "Export a log, or find one already on file" — so a second press on an
# unchanged run must not claim to have made something it merely found.
import wikimatica.web as web  # noqa: E402

LOGS = Path(tempfile.mkdtemp()) / "run logs"
web.RUN_LOG_DIR = LOGS
# NEVER let a test open a file-manager window on the developer's desktop.
opened = []
web.reveal = lambda p: (opened.append(p), True)[1]

# THE RULE (his correction, 2026-08-29): a log is fully honest only INSIDE
# the app. The moment it becomes a plain text document it is ids only —
# because a file gets attached, pasted, synced and read over a shoulder, and
# none of that is a decision the code gets to make.
text = diagnostics.run_log(con, 86)
assert CHARACTER not in text, "a written file must never carry a name"
assert "Monster Girls" not in text, "a world's name is a name like any other"
assert "entity 397" in text, "the id is what identifies the step"
assert "open run #86 in Wikimatica" in text, \
    "...and the file has to say where the names can be read"
assert "used up your allowance" in text, "it leads with the plain reading"
assert QUOTA_429[:40] in text, "and keeps the backend's own words underneath"
assert "run #86" in text and "generate" in text
# A path in log_file would carry the directory structure and username.
assert "Desktop" not in text and "C:\\Users" not in text
print("the written log is anonymised to ids OK")

path, created = diagnostics.write_run_log(con, 86, LOGS)
assert created and path.is_file()
_, again = diagnostics.write_run_log(con, 86, LOGS)
assert not again, "an unchanged run is FOUND, not rewritten"
print("a second export finds the file rather than claiming to write it OK")

nav = TestClient(app, follow_redirects=False)
page86 = nav.get("/world/1/runs/86").text
assert "EXPORT LOG" in page86, "the button belongs on the run page, with the pills"
# The PAGE is inside the application, so it is allowed to be fully honest.
# This is the other half of the rule: on screen names, in the file ids.
assert CHARACTER in page86, "the run page still shows the real name"
r = nav.post("/world/1/runs/86/export_log")
assert r.status_code == 303 and "msg=" in r.headers["location"]
assert opened, "the folder is shown to the author"
r = nav.post("/world/1/runs/99999/export_log")
assert "gone" in r.headers["location"], "a missing run says so, not a 500"
print("the EXPORT LOG button writes, reveals, and handles a missing run OK")


# --- the one free-text field, scrubbed (2026-08-29) ----------------------
# Everything else in an export is built field by field from columns we chose,
# so it cannot carry a name by accident. `run_events.error` is whatever the
# backend said, passed through verbatim — and some backends echo part of the
# prompt back on failure. Audited against the real database and none carried a
# name, but "clean today" is not "cannot leak".
con.execute(
    "INSERT INTO run_events (run_id, label, status, seconds, error, "
    "target_kind, target_id, created_at) VALUES (86, 'x', 'failed', 1.0, "
    "?, 'entity', 397, ?)",
    (f"Backend echoed the prompt: could not write about {CHARACTER} "
     f"in Monster Girls.", time.time()))
con.commit()

leaky_bundle = json.dumps(diagnostics.bundle(con), default=str)
leaky_log = diagnostics.run_log(con, 86)
for where, text in (("bundle", leaky_bundle), ("run log", leaky_log)):
    assert CHARACTER not in text, f"a name echoed by a backend leaked into the {where}"
    assert "Monster Girls" not in text, f"a world name leaked into the {where}"
assert "entity 397" in leaky_log, "the name is replaced by its id, not deleted"
print("a name echoed back inside an error is scrubbed from both exports OK")

# The screen is still allowed to be honest about it.
assert CHARACTER in TestClient(app).get("/world/1/runs/86").text
print("...while the run page still shows it OK")


# --- THREE TIERS on export (his ask, 2026-08-29) -------------------------
# The default is the middle one. The two either side answer different
# questions: "sweep" is for sending a file without reading it first; "names"
# is for reading it yourself.
assert diagnostics.DEFAULT_LEVEL == "ids", "the safe-and-readable tier is default"
assert set(diagnostics.LEVELS) == {"sweep", "ids", "names"}
# An unknown level must land on the DEFAULT, never on the revealing one.
assert diagnostics.clean_level("names-please") == "ids"
assert diagnostics.clean_level(None) == "ids"

for level, expect_names in (("ids", False), ("sweep", False), ("names", True)):
    text = diagnostics.run_log(con, 86, level)
    blob = json.dumps(diagnostics.bundle(con, level), default=str)
    for where, body in (("run log", text), ("bundle", blob)):
        got = CHARACTER in body
        assert got is expect_names, \
            f"level {level!r} in the {where}: names present={got}"
    assert SECRET_KEY not in blob, f"no tier ever carries a key ({level})"
print("all three tiers do what they say OK")

# The tier that asked for names says so in the file itself, unmissably.
named_log = diagnostics.run_log(con, 86, "names")
assert "NOT ANONYMISED" in named_log
assert "anything public" in named_log     # the sentence wraps; the phrase does not
assert "Keep it on this computer" in named_log
print("the with-names file warns inside itself OK")

# "sweep" reads the FINISHED text, so it catches what construction missed.
# Proved on a string the field-by-field build would never have produced.
swept = diagnostics.sweep(
    con, "stray " + CHARACTER + " and " + r"C:\Users\Nate\Desktop\x.json" + " here")
assert CHARACTER not in swept, "the sweep must catch a name nothing else saw"
assert r"C:\Users" not in swept and "<path>" in swept, "and every file trace"
print("the sweep catches names and paths the build never wrote OK")

# The tier is in the FILENAME: three files differing only in whether they name
# the author's characters is the exact mix-up this feature prevents.
paths = {}
for level in diagnostics.LEVELS:
    p, _ = diagnostics.write_run_log(con, 86, LOGS, level)
    paths[level] = p.name
assert len(set(paths.values())) == 3, f"each tier gets its own file: {paths}"
assert "WITH-NAMES" in paths["names"], "and the revealing one is obvious"
print(f"each tier writes its own file ({paths['names']}) OK")

# Through the routes, including a junk level.
for q, expect_names in (("", False), ("?level=ids", False),
                        ("?level=sweep", False), ("?level=names", True),
                        ("?level=nonsense", False)):
    dl = c.get("/diagnostics.json" + q)
    assert dl.status_code == 200
    assert (CHARACTER in dl.text) is expect_names, f"level query {q!r}"
    assert SECRET_KEY not in dl.text
assert "WITH-NAMES" in c.get(
    "/diagnostics.json?level=names").headers["content-disposition"]
print("the routes honour the tier, and junk falls back to the default OK")

# The page offers the choice and warns on the revealing one.
page = c.get("/diagnostics?level=names").text
assert "will name your world and your characters" in page
for lbl in ("Fully Anonymised", "ID Listed", "Fully Named"):
    assert lbl in page, f"{lbl} must be offered"
print("the page offers all three and warns on the revealing one OK")

print("test_diagnostics OK")
