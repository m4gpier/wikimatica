"""Five things he found using the Appearance page (2026-08-29).

1. Following the system light/dark was the DEFAULT; it should be opt-in.
2. Shadows had no picture anywhere, and the colour well destroyed their alpha.
3. Only three hardcoded Google fonts ever loaded.
4. Every theme exported as its slug, so a folder of exports was all
   "new-theme.json".
5. An unrecognised font failed silently — the browser fell through to the
   fallback and nothing said so.
"""
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import themes
from wikimatica.app import app
from wikimatica.web import _alphaof, _hexof

c = TestClient(app)

# --- 1. following the system is a choice, not the default ----------------
page = c.get("/appearance").text
assert 'data-theme="light"' in page, \
    "with no cookie the app must NOT follow the system: a theme the author " \
    "chose should not turn into its dark variant at dusk on its own"
assert 'value="auto"' in page, "...but following the system must be offered"
# And choosing it must stick. follow_redirects=False, or the cookie is read
# off the page the 303 lands on rather than off the response that set it.
noredir = TestClient(app, follow_redirects=False)
r = noredir.post("/appearance/mode", data={"mode": "auto", "back": "/appearance"})
assert "theme_mode=auto" in r.headers.get("set-cookie", ""), dict(r.headers)
opted = noredir.get("/appearance").text
assert "data-theme=" not in opted.split("<head")[0], \
    "having opted in, no data-theme is set and the media query decides"
print("following the system is opt-in, and opting in works OK")

# --- 2a. the colour well no longer lies about alpha ----------------------
assert _hexof("rgba(0,0,0,0.06)") == "#000000", \
    "a shadow's well must show its real colour, not a grey placeholder"
assert _hexof("#4A6FA5") == "#4A6FA5"
assert _hexof("#abc") == "#aabbcc"
assert _hexof("nonsense") == "#888888", "and fall back safely"
assert _alphaof("rgba(0,0,0,0.06)") == 0.06, "the slider needs the alpha"
assert _alphaof("#4A6FA5") is None, "a solid colour gets no slider"
assert _alphaof("rgb(1,2,3)") is None
print("the colour well reads rgba instead of replacing it OK")

# --- 2b. shadows finally have a picture ----------------------------------
edit = c.get("/appearance?edit=parchment").text
assert "spec-shadows" in edit and "spec-backdrop" in edit, \
    "the specimen must SHOW the shadows, or there is nothing to judge"
for v in ("scrim-1", "scrim-2", "scrim-3", "backdrop"):
    assert v in edit, f"{v} must appear in the specimen"
assert "vin-a" in edit, "an rgba row must offer an opacity slider"
assert "pvAlpha" in edit, "...wired to something that preserves the RGB"
print("shadows have a specimen and an opacity control OK")

# --- 3. the fonts a theme names are the fonts that load ------------------
assert themes.google_families(
    {"fonts": {"display": "Cinzel, serif", "body": "system-ui",
               "mono": "Fira Code, monospace"}}) == ["Cinzel", "Fira Code"], \
    "a theme's own families must be requested"
# Generic and system families are never asked of Google.
assert themes.google_families({"fonts": {"display": "Georgia, serif",
                                         "body": "system-ui",
                                         "mono": "Consolas"}}) == []
# A junk name must not become a request. The other two slots still fall back
# to the defaults, which is correct — only the junk one is dropped.
junk = themes.google_families({"fonts": {"display": '"; DROP TABLE--'}})
assert not any("DROP" in f or '"' in f or ";" in f for f in junk), junk
links = re.findall(r"fonts\.googleapis\.com/css2\?family=([^:&\"]+)", page)
assert links, "the page must request the theme's fonts"
assert all("%2B" not in x for x in links), \
    "spaces are '+' in a Google family, not '%2B' — encoding them breaks it"
# One link per family, so an unknown name fails alone instead of taking the
# good fonts down with it.
assert page.count("fonts.googleapis.com") == len(links) >= 1
print(f"each font a theme names gets its own link {links} OK")

# --- 4. an export is named after the theme, not its slug -----------------
for t in themes.list_themes():
    r = c.get(f"/appearance/export/{t['id']}")
    assert r.status_code == 200
    fn = r.headers["content-disposition"].split("filename=")[-1].strip('"')
    assert fn.startswith(t["name"]), \
        f"{t['id']} exported as {fn}, not as its name {t['name']!r}"
print("themes export under their own name OK")

# --- 5. an unrecognised font is caught in the field ----------------------
assert "pvFontCheck" in edit, "the font field must be checked"
assert "font-bad" in edit and "Unrecognised font" in edit, \
    "...and say so, in red, in the field the author just typed in"
assert "pvFontRenders" in edit, \
    "the check must measure whether the font RENDERS: document.fonts.check " \
    "answers true for a family the browser has never heard of"
assert "if (event.key === 'Enter')" in edit, "on Enter, as he asked"
print("an unrecognised font lights up and says so OK")


# --- 6. a theme DECLARES what it is (his call, 2026-08-29) ---------------
# It used to be derived: a theme got light/dark switching if and only if it
# happened to carry a `dark` block. That got two cases wrong — a theme built
# dark with no second palette was called "light" and offered a toggle it
# could not honour, and a theme with a dark block could never say "only use
# the light one".
assert themes.THEME_MODES == ("light", "dark", "both")
assert themes.get_theme("midnight")["mode"] == "dark", \
    "midnight is a dark theme with no second palette: it must SAY so"
assert themes.get_theme("parchment")["mode"] == "both"

# A one-look theme emits one palette, whatever else is in the file.
dark_only = {"vars": {"paper": "#111", "accent": "#7FA8DC"},
             "dark": {"paper": "#000"}, "fonts": {}, "mode": "dark"}
css = themes.css_block(dark_only)
assert 'data-theme="dark"' not in css, \
    "a theme declared single-look must not emit a switch, even with a dark " \
    "block left over from an earlier edit"
assert "prefers-color-scheme" not in css
# The same file declared "both" does switch.
assert 'data-theme="dark"' in themes.css_block({**dark_only, "mode": "both"})
print("a theme's declared mode decides whether it switches OK")

# An old file with no `mode` is read the only way that cannot be wrong.
assert themes.clean_mode(None, {"dark": {"paper": "#000"}}) == "both"
assert themes.clean_mode(None, {}) == "light"
assert themes.clean_mode("nonsense", {}) == "light"
print("a theme file predating the field is read sensibly OK")

# --- the declaration beats the viewer's preference -----------------------
# Asking a dark-only theme to be light used to put a light attribute over a
# dark palette: nothing changed, and the control looked broken.
db.set_setting(db.connect(), "theme", "midnight")
for want in ("light", "dark", "auto"):
    head = TestClient(app, follow_redirects=False).get(
        "/appearance", cookies={"theme_mode": want}).text.split("<head")[0]
    assert 'data-theme="dark"' in head, \
        f"a dark-only theme must stay dark when the viewer asks for {want}"
print("a one-look theme overrides the viewer's light/dark choice OK")

# --- and it survives being shared ----------------------------------------
import json as _j  # noqa: E402

assert _j.loads(c.get("/appearance/export/midnight").text)["mode"] == "dark", \
    "an exported theme must carry what it declares, or sharing loses it"
print("the declaration survives export OK")


# --- 7. declaring a theme dark MAKES it dark (his report, 2026-08-29) ----
# "Edge is having an issue where despite having the darkmode theme I want it
# to use, it is inaccessible." Saying "dark only" and then rendering the LIGHT
# palette was the worst of both: the theme announced itself as dark, showed
# light colours, and the dark palette the author had written became
# unreachable — there was no mode in which anything used it.
t = {"vars": {"paper": "#FFFFFF", "ink": "#111111", "accent": "#4A6FA5"},
     "dark": {"paper": "#14181C", "ink": "#E4E8EA"}, "fonts": {}}


def root_of(theme):
    block = themes.css_block(theme).split("}")[0]
    return dict(re.findall(r"--([\w-]+):([^;]+);", block))


assert root_of({**t, "mode": "light"})["paper"] == "#FFFFFF"
assert root_of({**t, "mode": "dark"})["paper"] == "#14181C", \
    "a dark-only theme must RENDER its dark palette, not merely claim it"
assert root_of({**t, "mode": "dark"})["ink"] == "#E4E8EA"
# Anything the dark block does not name keeps the light value, so a partial
# dark palette does not leave holes.
assert root_of({**t, "mode": "dark"})["accent"] == "#4A6FA5"
# "both" still starts from light and switches.
assert root_of({**t, "mode": "both"})["paper"] == "#FFFFFF"
print("declaring a theme dark makes it look dark OK")

# The editor's preview follows the declaration, and a one-look theme stops
# offering a light/dark toggle it cannot honour.
edit2 = c.get("/appearance?edit=parchment").text
assert "pvDecl" in edit2, "picking the mode must drive the live preview"
assert "PV_DECL === 'dark'" in edit2, \
    "...and a dark-only theme must preview as dark"
assert 'data-pv-mode="dark"' in edit2, \
    "the preview buttons must be addressable so they can be disabled"
print("the editor's preview follows the declaration OK")


# --- 8. a mark only where there is something to say ----------------------
# "Both" is the ordinary case and gets nothing; a single-look theme says
# which look it is. The old ☾ was shown for "carries a dark block", which is
# the derived guess the declared mode replaced.
listing = c.get("/appearance").text
assert "☾" not in listing, "the old derived marker must be gone"
assert "🌙" in listing, "a dark-only theme is marked"
for t in themes.list_themes():
    seg = listing[listing.find(">" + t["name"] + "<"):][:400]
    if t["mode"] == "dark":
        assert "🌙" in seg, f"{t['name']} is dark-only and needs the moon"
    elif t["mode"] == "light":
        assert "☀" in seg, f"{t['name']} is light-only and needs the sun"
    else:
        assert "🌙" not in seg and "☀" not in seg, \
            f"{t['name']} carries both looks and must be unmarked"
print("sun, moon, or nothing, per what the theme declares OK")


# --- 9. an explicit choice MOVES THEME; auto never does ------------------
# His call, 2026-08-29. Asking for light while a dark-only theme is active is
# a request that theme cannot answer, and leaving it there made the button
# look broken. The app moves to its own default theme, which can — a real
# answer rather than a silent refusal.
#
# Following the system is different in kind: it is not a request for a
# particular look, it is a standing instruction to track the machine. A
# locked theme keeps its one look under it, and swapping someone's theme out
# for that would be an overreach.
from urllib.parse import unquote_plus  # noqa: E402


def pick(theme_id, mode):
    db.set_setting(db.connect(), "theme", theme_id)
    r = TestClient(app, follow_redirects=False).post(
        "/appearance/mode", data={"mode": mode, "back": "/appearance"})
    loc = r.headers.get("location", "")
    msg = unquote_plus(loc.split("msg=")[1].split("&")[0]) if "msg=" in loc else ""
    return db.get_setting(db.connect(), "theme"), msg


# A dark-only theme, asked for light: move, and say so.
now, msg = pick("midnight", "light")
assert now == themes.DEFAULT_THEME_ID, \
    f"an explicit light on a dark-only theme must move to the default, got {now}"
assert "Midnight" in msg and "dark only" in msg and "Parchment" in msg, \
    f"and must say what it did and why: {msg!r}"
# Asking for the look it already has is no conflict at all.
assert pick("midnight", "dark")[0] == "midnight"
# FOLLOWING THE SYSTEM NEVER MOVES THEME.
assert pick("midnight", "auto")[0] == "midnight", \
    "auto is a standing instruction, not a request: it must not swap themes"
# A theme carrying both looks is never moved, whatever is picked.
for m in ("light", "dark", "auto"):
    assert pick("parchment", m)[0] == "parchment"
print("an explicit light/dark moves a locked theme; auto never does OK")

print("test_appearance_fixes OK")
