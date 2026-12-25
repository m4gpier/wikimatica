"""One vocabulary for everything the app says (item 4).

The flash used to print a green tick over EVERY message, refusals included,
and twenty-seven failure paths returned a bare `<p>` with no styling, no
sidebar, and often no way back at all — which after a POST means the only exit
is a back button that re-posts the action.

The distinction these tests exist to defend is BLOCKED (refused on purpose,
there is a remedy) versus ERROR (something broke). They used to render
identically.

Probe the rendered element's class attribute, never a bare "tone-danger"
substring: base.html carries a CSS rule for every tone, so the plain word is
always somewhere on the page.
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: the speed test it presses is
# a real call on a backend with no key.
import _offline  # noqa: E402,F401

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

# The speed test at the end of this file is a real call, and its failure was
# logged into the real call_logs/ on every run (found 2026-12-25).
from wikimatica.providers import base as _pbase_iso  # noqa: E402

_pbase_iso.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"

from fastapi.testclient import TestClient

from wikimatica import notify
from wikimatica.app import app

c = TestClient(app)

# --- the vocabulary is one object, shared with 13c's Undo ------------------
assert set(notify.SEVERITIES) == {"info", "success", "warning", "blocked", "error"}
for name, s in notify.SEVERITIES.items():
    assert s["tone"] in ("ok", "info", "warn", "blocked", "danger"), (name, s["tone"])
    assert s["icon"] and s["word"], name
# Blocked and error must not look the same. That is the whole point.
assert notify.SEVERITIES["blocked"]["tone"] != notify.SEVERITIES["error"]["tone"]
assert notify.SEVERITIES["blocked"]["icon"] != notify.SEVERITIES["error"]["icon"]
print("severity vocabulary is coherent OK")

# --- severity survives a redirect, and cannot smuggle anything ------------
assert notify.flash_url("/x", "hi") == "/x?msg=hi", "the common case stays short"
assert notify.flash_url("/x?a=1", "hi", "error") == "/x?a=1&msg=hi&sev=error"
assert notify.clean("evil") == "success" and notify.clean(None) == "success"
print("flash_url and severity cleaning OK")

# --- the flash carries its real severity into the stack -------------------
# It is no longer painted into the page flow: a message rendered into a page
# dies with that page, which is wrong for anything the author has not read
# yet. It is handed to wmNotify instead, which carries it across the next
# navigation.
page = c.get("/settings?msg=Nothing+was+selected.&sev=warning").text
assert 'wmNotify("warning", "Nothing was selected.")' in page, \
    "the flash goes to the stack, at its real severity"
assert 'wmNotify("success"' in c.get("/settings?msg=Saved.").text
# An unknown severity is not trusted through.
assert 'wmNotify("evil"' not in c.get("/settings?msg=x&sev=evil").text
assert 'wmNotify("success"' in c.get("/settings?msg=x&sev=evil").text
# And it must not ALSO be painted into the page: that was the duplicate.
# Counted rather than "the page contains no notice markup", because a page is
# allowed to carry its own standing notices -- Settings has one telling a
# developer's checkout to update with git. The bug this guards against was
# base.html rendering the FLASH through two channels, so the thing to count is
# the flash's own text.
assert page.count("Nothing was selected.") == 1,     "the flash reaches the page through exactly one channel"
# A reload must not re-fire it.
assert "searchParams.delete('msg')" in page
print("the flash reaches the stack at its real severity OK")

# --- and it survives the next page ----------------------------------------
for probe in ("sessionStorage", "wm.notices", "alive.forEach(render)"):
    assert probe in page, f"notices must survive navigation ({probe})"
# Per-tab, never shared: a notice belongs to the tab that earned it, and
# firing it into every other open tab would be worse than losing it.
stack = page.split("const KEY = 'wm.notices'")[1][:2500]
assert "localStorage" not in stack, \
    "localStorage would fire one tab's notice into every other tab"
print("notices persist per-tab across navigation OK")

# --- a dead end lands inside the app, and offers a way out ----------------
r = c.get("/appearance/export/does-not-exist")
assert r.status_code == 404
assert 'class="wm-notice tone-danger' in r.text, "a missing thing is an error"
assert "Back to Appearance" in r.text, "a dead end MUST offer an exit"
print("missing-thing dead end renders as an Error with an exit OK")

# --- a refusal is not an error, and names the remedy ----------------------
r = c.post("/appearance/import",
           files={"file": ("x.json", b"not json", "application/json")})
assert r.status_code == 400
assert 'class="wm-notice tone-blocked' in r.text, "a refusal is BLOCKED"
assert 'class="wm-notice tone-danger' not in r.text, "...and NOT an error"
assert 'class="wm-notice tone-warn' not in r.text, "...and NOT a mere warning"
assert "Export one from Appearance" in r.text, \
    "blocked has to say what to do about it"
print("a refusal renders as Blocked and names the remedy OK")

# --- no bare dead ends left anywhere --------------------------------------
bare = []
for path in (Path(__file__).resolve().parent.parent / "wikimatica").rglob("*.py"):
    if "__pycache__" in str(path):
        continue
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if re.search(r'HTMLResponse\(f?"<', line):
            bare.append(f"{path.name}:{i}")
assert not bare, "bare HTML dead ends are back: " + ", ".join(bare)
print("no bare HTMLResponse dead ends remain OK")

# --- every severity has its own colour, and a new one costs no migration --
from wikimatica import themes  # noqa: E402

for s in notify.SEVERITIES.values():
    assert s["tone"] in themes.KNOWN_VARS, \
        f"severity tone --{s['tone']} must be a real theme variable"
assert len({s["tone"] for s in notify.SEVERITIES.values()}) == 5, \
    "five severities, five distinct colours"
# `stale` is content staleness and must NOT have been recycled as a severity.
assert "stale" not in {s["tone"] for s in notify.SEVERITIES.values()}

# Every bundled theme carries every known variable.
for t in themes.list_themes():
    if t["source"] != "bundled":
        continue
    missing = [v for v in themes.KNOWN_VARS if v not in t["vars"]]
    assert not missing, f"{t['id']} is missing {missing}"

# THE STANDING RULE: a theme that has never heard of a variable falls back to
# the generic button colour, so adding the next one needs no theme edited.
old = {"vars": {"accent": "#c00", "paper": "#fff", "ink": "#000"},
       "dark": {"accent": "#f88"}, "fonts": {}}
css = themes.css_block(old)
assert "--ok:var(--accent);" in css.replace(" ", ""), \
    "an unknown semantic var must fall back to the button colour"
# ...but never the page itself, which would paint text on its own colour.
assert "--paper:var(--accent)" not in css.replace(" ", "")
assert "--ink:var(--accent)" not in css.replace(" ", "")
# A complete theme is untouched by any of this.
full = themes.css_block(themes.get_theme("parchment"))
assert "var(--accent)" not in full, "fallbacks must not leak into a full theme"
print("severity colours are real theme vars, and additions are free OK")

# --- the Appearance specimen shows every severity -------------------------
# A theme is edited against the specimen, so a severity missing from it is a
# colour nobody ever looks at until it fires in anger.
assert set(notify.SPECIMEN) == set(notify.SEVERITIES),     "every severity needs specimen copy, or the theme editor cannot show it"
spec = c.get("/appearance").text
for name, meta in notify.SEVERITIES.items():
    assert f'class="wm-notice tone-{meta["tone"]}' in spec,         f"{name} is missing from the Appearance specimen"
    assert notify.SPECIMEN[name][0][:30] in spec, f"{name} sample text missing"
# The samples are REAL messages, not lorem ipsum: they are there to be read,
# so the reader can tell what each severity is for. His call, 2026-08-28.
assert not any(t.lower().startswith("lorem ipsum")
               for t, _r in notify.SPECIMEN.values())
# The article body IS lorem ipsum, for the opposite reason: it is there to be
# looked at, and real sentences make the eye read instead of judge the type.
assert "Lorem ipsum dolor sit amet, consectetur adipiscing elit" in spec
print("the Appearance specimen carries every severity OK")


# --- timing a model is a notification too (his ask, 2026-08-29) -----------
# It is a REAL generation and can take three minutes: an inline note beside
# the button cannot survive being scrolled away from, let alone read.
page = c.get("/settings").text
assert "const pending = wmNotify('info'" in page, \
    "a three-minute wait needs to say it is happening"
assert "{ persist: false }" in page, \
    "the progress notice must NOT be stored: the request dies with the " \
    "page, so a stored deathless one would follow the author around the " \
    "app announcing work that is not happening"
assert "pending.remove()" in page, "and it must be cleared on both outcomes"
assert "wmNotify(data.sev" in page, "the result uses the severity the SERVER chose"
print("the speed test announces itself and its result OK")

# The server picks the severity rather than the client sniffing a string.
import wikimatica.routers.misc as misc_router  # noqa: E402

src = Path(misc_router.__file__).read_text(encoding="utf-8")
speed = src[src.index('@router.post("/settings/test_speed")'):]
speed = speed[:speed.index("@router.get")]
assert speed.count('"sev"') >= 5, "every exit from the speed test names a severity"
# A missing model is the author's to fix; a dead backend is not.
assert '"sev": "blocked"' in speed and '"sev": "error"' in speed, \
    "config problems are refusals, breakages are errors"
print("the speed test's severities are chosen server-side OK")


# --- the speed test refuses while a run is going (his call, 2026-08-29) ---
# He hit this: a speed test started mid-refine. The harm is not the
# inconvenience, it is the STORED NUMBER — timing a model while a refine is
# hammering the same backend measures the contention, and the result goes into
# model_speeds and drives every run ETA afterwards.
#
# INTERIM. What he actually wants is the test QUEUED behind the run (item 25);
# refusing is what stops the bad number being recorded until that exists.
import time as _t  # noqa: E402

con_ = db.connect()
con_.execute("INSERT INTO worlds (id, name) VALUES (7, 'Monster Girls')")
con_.execute(
    "INSERT INTO runs (id, kind, model, world_id, status, created_at) "
    "VALUES (500, 'refine', 'haiku', 7, 'running', ?)", (_t.time(),))
con_.commit()

got = c.post("/settings/test_speed", data={"provider_id": "gemini_api"}).json()
assert got["ok"] is False
assert got["sev"] == "blocked", \
    "a deliberate refusal is BLOCKED, not an error: nothing is broken"
assert "refine run is going" in got["detail"], "it must name what is in the way"
assert "Monster Girls" in got["detail"], "...and where"
assert "stop it" in got["detail"], "blocked must name the remedy (item 4)"
# The reason has to be the stored number, or the refusal reads as fussiness.
assert "time estimate" in got["detail"]
print("the speed test refuses during a run, and says why OK")

# With nothing running it gets past the guard and fails on its own merits.
con_.execute("UPDATE runs SET status='done' WHERE id=500")
con_.commit()
got = c.post("/settings/test_speed", data={"provider_id": "gemini_api"}).json()
assert "run is going" not in got.get("detail", ""), \
    "the guard must not fire when nothing is running"
print("...and steps aside when nothing is running OK")

# --- every severity a route names is one the vocabulary has ---------------
# `notify.clean` turns a word it does not know into SUCCESS, so a route that
# wrote "warn" for "warning" showed its refusal under a green tick. Found
# 2026-12-25: twenty-four of them, across Google Docs linking, the Model Lab
# and project folders, plus two notices whose headline had been passed where
# the severity goes. Read from the source, so the next one fails here.
import ast  # noqa: E402

PKG = Path(misc_router.__file__).resolve().parent.parent
strays = []
for src_file in sorted(PKG.rglob("*.py")):
    for node in ast.walk(ast.parse(src_file.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        called = node.func.attr if isinstance(node.func, ast.Attribute) \
            else getattr(node.func, "id", "")
        at = {"flash": 2, "flash_url": 2, "notice": 1}.get(called)
        if at is None or len(node.args) <= at:
            continue
        sev = node.args[at]
        for word in ([sev.body, sev.orelse] if isinstance(sev, ast.IfExp)
                     else [sev]):
            if isinstance(word, ast.Constant) and isinstance(word.value, str) \
                    and word.value not in notify.SEVERITIES:
                strays.append(f"{src_file.name}:{node.lineno} {word.value!r}")
assert not strays, f"severities outside the vocabulary: {strays}"
print("every severity a route names is in the vocabulary OK")

print("test_notice OK")
