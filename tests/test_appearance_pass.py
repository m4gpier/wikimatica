"""Appearance pass (plan item (p)): every theme is editable, every variable
carries BOTH a light and a dark field, the editor previews either mode against
a specimen article, and a dark override can be ADDED rather than only edited
where one already existed."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import themes
from wikimatica.app import app
from wikimatica.routers import appearance as ap

# Custom themes are written to disk; keep the repo's themes/ folder out of it.
themes.USER_DIR = Path(tempfile.mkdtemp())
themes._CACHE.clear()

c = TestClient(app)

# --- (1) Edit is offered on every card, bundled ones included ---
page = c.get("/appearance").text
assert '/appearance?edit=forest' in page, "bundled themes hid Edit behind Duplicate"
assert page.count(">Edit</button>") == len(themes.list_themes())
print("edit offered on every theme OK")

# --- (2) the specimen is on the gallery, and its palettes come from the vars ---
assert 'id="specimen"' in page and "wiki-body" in page and 'class="infobox"' in page
for probe in ('class="pill ok"', 'class="pill warn"', 'class="pill bad"',
              'class="meter"', "fill hot", "stale-num", "spec-chip"):
    assert probe in page, probe
pals = ap._spec_palettes()
assert [p[1] for p in pals] == ["type-", "rel-", "evc-"], pals
# Every colour in those groups is drawn, so adding one to VAR_GROUPS shows up
# here without anyone hand-editing the specimen.
for _label, prefix, keys in pals:
    for k in keys:
        assert "var(--%s%s)" % (prefix, k) in page, prefix + k
print("specimen article OK")

# --- (3) both modes have an input for EVERY variable ---
edit = c.get("/appearance?edit=forest").text
n_vars = len(themes.KNOWN_VARS)
assert edit.count('class="vin light"') == n_vars, edit.count('class="vin light"')
assert edit.count('class="vin dark"') == n_vars, "a dark override must be addable anywhere"
for v in themes.KNOWN_VARS:
    assert 'name="var-%s"' % v in edit and 'name="dark-%s"' % v in edit, v
# A colour well AND a text field per input: the 7-char-hex heuristic is gone.
assert edit.count('type="color"') == n_vars * 2
assert "pvMode(" in edit and "pv-tabs" in edit, "no light/dark preview toggle"
print("light + dark fields for every var OK")

# --- (4) editing a bundled theme forks; a dark override can be added ---
before = {t["id"] for t in themes.list_themes()}
r = c.post("/appearance/save", data={"theme_id": "forest-custom", "name": "Forest mine",
                                     "var-accent": "#123456", "dark-accent": "#abcdef"},
           follow_redirects=False)
assert r.status_code == 303 and "edit=forest-custom" in r.headers["location"]
themes._CACHE.clear()
made = themes.get_theme("forest-custom")
assert made and made["source"] == "user" and "forest-custom" not in before
assert made["vars"]["accent"] == "#123456" and made["dark"]["accent"] == "#abcdef"

# A theme with NO dark block gains one from the editor, and loses it again
# when the last override is cleared.
c.post("/appearance/save", data={"theme_id": "plain", "name": "Plain",
                                 "var-accent": "#111111"})
themes._CACHE.clear()
assert not themes.get_theme("plain")["dark"], "starts single-look"
c.post("/appearance/save", data={"theme_id": "plain", "name": "Plain",
                                 "var-accent": "#111111", "dark-accent": "#eeeeee"})
themes._CACHE.clear()
assert themes.get_theme("plain")["dark"] == {"accent": "#eeeeee"}
c.post("/appearance/save", data={"theme_id": "plain", "name": "Plain",
                                 "var-accent": "#111111", "dark-accent": ""})
themes._CACHE.clear()
assert not themes.get_theme("plain")["dark"], "clearing the last override removes it"
print("bundled fork + addable dark variant OK")

# --- (5) a theme can start from nothing, not only from a duplicate ---
assert 'action="/appearance/new"' in page and 'class="plus"' in page
r = c.post("/appearance/new", follow_redirects=False)
assert r.status_code == 303 and "edit=new-theme" in r.headers["location"]
themes._CACHE.clear()
made = themes.get_theme("new-theme")
assert made and made["source"] == "user"
# Complete in BOTH modes: css_block emits only what a theme names, so a
# partial seed would render an unstyled page.
for v in themes.KNOWN_VARS:
    assert made["vars"].get(v), "light " + v
    assert made["dark"].get(v), "dark " + v
# Clicking + twice makes two themes rather than overwriting the first.
r2 = c.post("/appearance/new", follow_redirects=False)
assert "edit=new-theme-2" in r2.headers["location"], r2.headers["location"]
print("new theme from scratch OK")

# --- (6) the file input is themed, in the SHARED core so every upload
#         control gets it (Appearance import, entity media, library) ---
core = Path("wikimatica/templates/_stylecore.html").read_text(encoding="utf-8")
assert "::file-selector-button" in core, "file inputs must follow the theme"
assert "-webkit-file-upload-button" in core, "older engines use the alias"
assert "input[type=file] {" in core
# The button matches button.quiet: transparent on --accent-ink over --line.
btn = core.split("::file-selector-button,")[1].split("}")[0]
assert "var(--accent-ink)" in btn and "var(--line)" in btn, btn
print("themed file inputs OK")

# --- (7) item (s3): one drawer helper, not three ---
base = Path("wikimatica/templates/base.html").read_text(encoding="utf-8")
assert "function wmMenu(" in base, "the shared drawer helper lives in base.html"
for name in ("entity", "notes", "search"):
    t = Path(f"wikimatica/templates/{name}.html").read_text(encoding="utf-8")
    assert "wmMenu(this)" in t, name
    assert "d.hidden = !d.hidden" not in t, f"{name} still hand-rolls the toggle"
assert "function fxMenu(" not in Path(
    "wikimatica/templates/search.html").read_text(encoding="utf-8")
print("shared edge-action drawer OK")   # the console here is cp1252

print("all appearance-pass tests passed")
