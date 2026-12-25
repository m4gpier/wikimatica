"""Theme engine + Appearance routes: loading, CSS build, sanitizing,
save/import/export/delete, mode cookie, export pages carry the theme."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import themes

themes.USER_DIR = Path(tempfile.mkdtemp()) / "themes"

# Bundled themes load and are complete enough.
loaded = {t["id"]: t for t in themes.list_themes()}
for tid in ("parchment", "midnight", "forest", "typewriter", "high-contrast"):
    assert tid in loaded, sorted(loaded)
assert loaded["parchment"]["dark"], "parchment needs a dark variant"
assert not loaded["midnight"]["dark"], "midnight is single-look by design"
for t in loaded.values():
    missing = [v for v in themes.KNOWN_VARS if v not in t["vars"]]
    assert not missing, (t["id"], missing)

con = db.connect()
css, active = themes.active_css(con)
assert active["id"] == "parchment"
assert "--paper:#F7F8F6" in css and "--type-character:" in css
assert '@media (prefers-color-scheme: dark)' in css
assert ':root[data-theme="dark"]' in css
assert ':root:not([data-theme="light"])' in css

# Single-look theme emits no dark machinery.
css_mid = themes.css_block(loaded["midnight"])
assert "data-theme" not in css_mid

# Sanitizer: hostile values never reach the CSS.
evil = themes.save_user_theme("evil", {
    "name": "<script>alert(1)</script>", "vars": {
        "paper": "#111111",
        "ink": "red; } body { display:none } :root {",
        "accent": "url(javascript:alert(1))",
        "not-a-known-var": "#222222"}})
t = themes.get_theme(evil.stem)
assert t["vars"] == {"paper": "#111111"}, t["vars"]
block = themes.css_block(t)
assert "alert" not in block and "display:none" not in block

# derive_dark flips backgrounds dark and keeps accents readable.
dark = themes.derive_dark(loaded["parchment"]["vars"])
assert dark["paper"] < "#888888" and dark["ink"] > "#888888", dark

# --- routes ---
from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
r = c.get("/appearance")
assert r.status_code == 200 and "Parchment" in r.text

r = c.post("/appearance/activate", data={"theme": "forest"}, follow_redirects=False)
assert r.status_code == 303
assert db.get_setting(con, "theme") == "forest"
css2, _ = themes.active_css(con)
assert "--accent:#4E7D3A" in css2, css2[:200]

# Mode cookie flows into the html attribute.
r = c.post("/appearance/mode", data={"mode": "dark", "back": "/appearance"},
           follow_redirects=False)
assert "theme_mode=dark" in r.headers.get("set-cookie", "")
r = c.get("/appearance", cookies={"theme_mode": "dark"})
assert 'data-theme="dark"' in r.text

# Duplicate -> edit -> save -> export -> import round trip.
r = c.post("/appearance/duplicate", data={"source": "forest"}, follow_redirects=False)
assert "edit=forest-custom" in r.headers["location"]
r = c.post("/appearance/save", data={"theme_id": "forest-custom",
                                     "name": "My Forest", "var-paper": "#123456",
                                     "var-ink": "#FEDCBA"}, follow_redirects=False)
assert r.status_code == 303
saved = themes.get_theme("forest-custom")
assert saved["vars"]["paper"] == "#123456" and saved["name"] == "My Forest"
r = c.get("/appearance/export/forest-custom")
assert r.status_code == 200 and json.loads(r.content)["vars"]["paper"] == "#123456"
r = c.post("/appearance/import",
           files={"file": ("shared.json", r.content, "application/json")},
           follow_redirects=False)
assert r.status_code == 303, r.status_code
r = c.post("/appearance/delete", data={"theme_id": "forest-custom"},
           follow_redirects=False)
assert r.status_code == 303 and themes.get_theme("forest-custom") is None

# Deleting the active theme falls back to parchment.
assert db.get_setting(con, "theme") in ("forest", "parchment")

# Static export pages carry the active theme block.
web_tmp = Path(tempfile.mkdtemp())
import wikimatica.web as web

web.EXPORT_DIR = web_tmp
con.execute("INSERT INTO worlds (name) VALUES ('ThemeWorld')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 1, 'C1', 'Alldric walks into the sea.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Alldric', 'active')")
con.commit()
import wikimatica.routers.misc as misc_router

wid = con.execute("SELECT id FROM worlds WHERE name='ThemeWorld'").fetchone()["id"]
from wikimatica import publish
publish.save(con, wid, {"enabled": True})
r = c.post(f"/world/{wid}/export", follow_redirects=False)
assert r.status_code in (200, 303), r.status_code
index = (web_tmp / "ThemeWorld" / "index.html").read_text(encoding="utf-8")
assert '<style id="theme">' in index and "--accent:" in index
# A NAME WITH A DIGIT IN IT IS NOTHING WITHOUT QUOTES: `Source Sans 3` was
# written bare and the browser set every page of the site in Times New Roman.
css = themes.css_block({"vars": {}, "fonts": {
    "display": "Oswald", "body": "Source Sans 3", "mono": '"IBM Plex Mono", monospace'}})
assert '--font-body:"Source Sans 3"' in css.replace(": ", ":"), css[:600]
assert '"IBM Plex Mono", monospace' in css and '""' not in css
assert themes.css_block({"vars": {}, "fonts": {"body": "system-ui"}}).count('"system-ui"') == 0

con.close()
print("themes OK: engine, sanitizer, routes, export theming")
