"""Reader view, the icon tray, and the wiki index's grid and filter markup.

READER VIEW IS THE BUILT WEBSITE (his ruling 2026-12-26: "Reader View = The
HTML website that's built in full from now on"; "if you haven't agreed to
building the wiki it asks if you want to"). Until then it was a mode of the
app: the tray's square set a year-long cookie that hid the authoring controls
and left the workbench's own pages, and the app could not open the built
website at all.

What is pinned here:

  * the square opens the world's website, in a new tab, and is a plain link
    to the list of worlds where no world is open;
  * the old mode is gone, and a cookie left by an earlier version changes
    nothing;
  * where publishing is off, or nothing is built, the press ASKS, and a GET
    never builds or switches anything on;
  * saying yes turns publishing on, builds, and lands in the site;
  * the app serves the build exactly as it is on disk, and nothing outside it.

A BUILD WRITES FILES, so the website folder is redirected with everything
else before the app is imported.
"""
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db
from wikimatica import db_next as dn

_ROOT = Path(tempfile.mkdtemp())
db.DB_PATH = _ROOT / "t.db"
dn.DB_PATH = db.DB_PATH
db.init()
dn.init()

from wikimatica import web  # noqa: E402
import wikimatica.routers.library as lib_routes  # noqa: E402
from wikimatica import profiles, themes  # noqa: E402

web.EXPORT_DIR = _ROOT / "export"
web.PORTRAITS_DIR = _ROOT / "portraits"
web.PORTRAITS_DIR.mkdir()
lib_routes.MANUSCRIPTS_DIR = _ROOT / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = _ROOT / "themes"
profiles.USER_DIR = _ROOT / "profiles"

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import mentions, pages, publish  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica.routers import website as site_routes  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'Main', 0)")
con.execute("INSERT INTO works (id, story_id, title, source_path, ord) "
            "VALUES (1, 1, 'Novel', 'x.docx', 0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'One', 'Mira walked to Saltgate. Mira slept.', 'h')")
now = time.time()
for eid, name, etype in ((1, "Mira", "character"), (2, "Saltgate", "location")):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, summary, "
                "created_at) VALUES (?, 1, ?, ?, 'active', ?, ?)",
                (eid, etype, name, f"{name}, in a line.", now))
con.commit()
mentions.reindex_world(con, 1)
for eid in (1, 2):
    pages.ensure_page(con, eid)
con.commit()

OUT = web.EXPORT_DIR / "W"
HOME = "/world/1/site/index.html"


def tray(page: str) -> str:
    m = re.search(r'<div class="itray">(.*?)\n</div>', page, re.S)
    assert m, "no tray"
    return m.group(1)


def square(page: str) -> str:
    """The Reader view square's own tag."""
    m = re.search(r'<a class="ico"[^>]*title="Reader view"[^>]*>', tray(page))
    assert m, tray(page)[:300]
    return m.group(0)


# ------------------------------------------------ the square, and its target
wiki = c.get("/world/1/wiki").text
sq = square(wiki)
assert 'href="/world/1/reader-view"' in sq, sq
assert 'target="_blank"' in sq and 'rel="noopener"' in sq, \
    f"the website opens beside the workbench, not in place of it: {sq}"
lib = square(c.get("/").text)
assert 'href="/reader-view"' in lib and "target=" not in lib, lib
print("the square opens the world's website, or the list where no world is "
      "open OK")

# ------------------------------------------------------ the old mode is gone
for page in (wiki, c.get("/world/1/entity/1").text):
    assert 'class="mode-author"' in page
    for gone in ("mode-reader", "reader-mode", "Leave reader view",
                 "/toggle_reader"):
        assert gone not in page, f"{gone!r} survived"
# A cookie an earlier version left for a year changes nothing: the workbench
# is whole, with the authoring pages in its sidebar.
c.cookies.set("reader_mode", "1")
stale = c.get("/world/1/wiki").text
assert "Queue</a>" in stale and "mode-reader" not in stale
assert 'title="LLM backend"' in stale, "the other squares are all there"
# ...and the old address, from a page left open across the update, goes back
# where it was asked to and takes the cookie away.
r = c.get("/toggle_reader?back=/world/1/wiki")
assert r.status_code == 303 and r.headers["location"] == "/world/1/wiki"
gone = r.headers.get("set-cookie", "")
assert gone.startswith("reader_mode=") and "Max-Age=0" in gone, gone
c.cookies.clear()
for src in ("base.html", "entity.html", "chapter.html"):
    body = (Path(web.__file__).parent / "templates" / src).read_text(
        encoding="utf-8")
    assert "reader_mode" not in body, f"{src} still branches on the old mode"
assert "reader_mode" not in Path(web.__file__).read_text(encoding="utf-8")
print("the in-app reader mode is gone, and a cookie left behind does "
      "nothing OK")

# ------------------------------------- publishing off: it ASKS, and only asks
assert publish.settings(con, 1)["enabled"] is False
r = c.get("/world/1/reader-view")
assert r.status_code == 200, r.status_code
ask = r.text
assert 'id="rv-ask"' in ask and "Publishing is off for this world." in ask
assert re.search(r'<form method="post" action="/world/1/reader-view"[^>]*>\s*'
                 r'<button>Build website</button>', ask), \
    "the yes is a button that posts, in the Website screen's own words"
assert 'href="/world/1/website">Website<' in ask
assert str(OUT) in ask, "it says where the website will be written"
con.commit()
assert publish.settings(con, 1)["enabled"] is False and not OUT.exists(), \
    "looking at the question switched publishing on or built something"
assert c.get(HOME).status_code == 404, "there is no site to serve yet"
print("with publishing off the press asks, and asking writes nothing OK")

# ------------------------------------------- yes: on, built, and into the site
r = c.post("/world/1/reader-view")
assert r.status_code == 303 and r.headers["location"] == HOME, r.headers
con.commit()
assert publish.settings(con, 1)["enabled"] is True
assert (OUT / "index.html").is_file() and (OUT / "a" / "mira.html").is_file()
# From here the press just opens it.
r = c.get("/world/1/reader-view")
assert r.status_code == 303 and r.headers["location"] == HOME, \
    (r.status_code, r.headers.get("location"))
print("saying yes turns publishing on, builds, and lands in the website OK")

# ---------------------------------------------- the build, served as it is
r = c.get(HOME)
assert r.status_code == 200 and r.content == (OUT / "index.html").read_bytes()
assert r.headers["content-type"].startswith("text/html")
assert r.headers["cache-control"] == "no-cache", \
    "a rebuild replaces these files under the same addresses"
assert c.get("/world/1/site/").content == r.content, "the folder is its home page"
r = c.get("/world/1/site")
assert r.status_code == 307 and r.headers["location"] == HOME, \
    "without the page name the site's relative links resolve a folder too high"
art = c.get("/world/1/site/a/mira.html")
assert art.status_code == 200 and "Mira" in art.text
css = c.get("/world/1/site/assets/site.css")
assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
# Every local address the two pages use resolves through the same door.
checked = 0
for at, page in (("/world/1/site/", c.get(HOME).text),
                 ("/world/1/site/a/", art.text)):
    for ref in set(re.findall(r'(?:href|src)="([^"#?]+)', page)):
        if re.match(r"[a-z]+:", ref) or ref.startswith("//"):
            continue
        url = str(c.base_url.join(at).join(ref))
        got = c.get(url)
        assert got.status_code == 200, (at, ref, got.status_code)
        checked += 1
assert checked > 6, checked
assert c.get("/world/1/site/a/no-such-page.html").status_code == 404
assert c.get("/world/9/site/index.html").status_code == 404
assert c.get("/world/9/reader-view").status_code == 404

# ONLY THE BUILD FOLDER. A file beside it, the database, and anything named
# by an absolute path or a drive letter are refused.
secret = web.EXPORT_DIR / "secret.txt"
secret.write_text("not part of any website", encoding="utf-8")
for bad in ("../secret.txt", "..\\secret.txt", "a/../../secret.txt",
            str(secret), str(db.DB_PATH), "../../t.db", "a/.."):
    try:
        got = site_routes.site_file(1, bad)
    except HTTPException as e:
        assert e.status_code == 404, (bad, e.status_code)
        continue
    # `a/..` is the build folder itself, which is its home page.
    assert bad == "a/.." and Path(got.path) == (OUT / "index.html").resolve(), \
        f"{bad!r} was served: {getattr(got, 'path', got)}"
assert c.get("/world/1/site/%2e%2e/secret.txt").status_code == 404
print("the app serves the build as it is on disk, and nothing outside it OK")

# ------------------------------------------ the two other reasons to ask
# Publishing switched off again: the build is still on disk and it still asks.
c.post("/world/1/website", data={"only": "enabled", "enabled": "0"})
con.commit()
r = c.get("/world/1/reader-view")
assert r.status_code == 200 and "Publishing is off for this world." in r.text
c.post("/world/1/website", data={"only": "enabled", "enabled": "1"})
con.commit()
# Publishing on and the folder gone: nothing has been built.
shutil.rmtree(OUT)
r = c.get("/world/1/reader-view")
assert r.status_code == 200 and "It has not been built." in r.text
assert "Publishing is off" not in r.text
assert not OUT.exists(), "a GET built the website"

# A REFUSED BUILD says why on the Website screen, where it can be put right.
publish.save(con, 1, {"nav": [
    {"kind": "embed", "label": "Read", "url": "https://example.com/a"},
    {"kind": "embed", "label": "Read", "url": "https://example.com/b"}]})
assert publish.nav_collisions(publish.settings(con, 1)["nav"])
r = c.post("/world/1/reader-view")
assert r.status_code == 303 and r.headers["location"].startswith(
    "/world/1/website?"), r.headers
assert "same" in r.headers["location"] and not OUT.exists()
publish.save(con, 1, {"nav": []})
assert c.post("/world/1/reader-view").headers["location"] == HOME
print("it asks again with publishing off or the build gone, and a refused "
      "build says why OK")

# ----------------------------------------------------- where no world is open
r = c.get("/reader-view")
assert r.status_code == 303 and r.headers["location"] == "/world/1/reader-view", \
    "one world is nothing to choose between"
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Second World')")
con.commit()
r = c.get("/reader-view")
assert r.status_code == 200 and 'id="rv-worlds"' in r.text
rows = re.findall(r"<strong>([^<]+)</strong>.*?<span class=\"pill[^\"]*\">([^<]+)"
                  r"</span>\s*<a href=\"(/world/\d+/reader-view)\" "
                  r"target=\"_blank\" rel=\"noopener\">([^<]+)</a>", r.text, re.S)
assert [(n, u, label) for n, _, u, label in rows] == [
    ("Second World", "/world/2/reader-view", "Reader view"),
    ("W", "/world/1/reader-view", "Reader view")], rows
assert rows[0][1].strip() == "Publishing off" and rows[1][1].startswith("Built")
# ONE NAME PER DESTINATION: wherever a template links to it, it reads the same.
names = set()
for f in (Path(web.__file__).parent / "templates").glob("*.html"):
    names |= {n.strip() for n in re.findall(
        r'<a\b[^>]*href="[^"]*/reader-view"[^>]*>([^<{]{1,30})<',
        f.read_text(encoding="utf-8")) if n.strip()}
assert names == {"Reader view"}, names
# The Website screen offers it once there is a build to open.
assert '/world/1/reader-view" target="_blank" rel="noopener">Reader view<' in \
    c.get("/world/1/website").text
assert ">Reader view<" not in c.get("/world/2/website").text, \
    "a world with nothing built has only the tray's square"
print("with no world open it lists the worlds, under one name everywhere OK")

# ------------------------------- the wiki index: grid, categories, kind filter
r = c.get("/world/1/wiki")
assert "Queue</a>" in r.text
assert 'class="entry-grid"' in r.text
assert re.search(r'<details open class="wiki-cat" id="character"', r.text)
assert 'data-kind="stub"' in r.text
for probe in ('data-kind="all"', 'data-kind="article"', "setKind(", "applyFilters("):
    assert probe in r.text, f"missing {probe}"
print("grid + filter OK")


# ---------------------------------------------------- THE ICON TRAY
# HIS NOTE 2026-09-03: one universal tray where all the icon items live, all
# the same size. Reader view was a bordered pill at the bottom of the
# sidebar, the LLM backend a small pill by the brand, the profile a rounded
# `<details>` on its own row, and the world's doors bare glyphs on the world
# name — four shapes, four places, four sizes.
_page = c.get("/world/1/wiki").text
_tray = tray(_page)
_icons = re.findall(r'class="ico[^"]*"[^>]*title="([^"]*)"', _tray)
# FIVE SQUARES (2026-12-19): the profile square went when named profiles
# left the standard interface.
assert _icons[:2] == ["Reader view", "LLM backend"], _icons
assert not any(i.startswith("Profile:") for i in _icons), _icons
# SETTINGS, ALL FEATURES AND HELP ARE THERE AT ALL TIMES (his note
# 2026-09-03). Settings is not world-bound any more — it has sections — and a
# square that vanishes on the Library is a square that has to be learned
# twice. The world-scoped ones fall back to their app-wide page.
assert _icons[2:] == ["Settings", "All features", "Help"], _icons
_tray_home = tray(c.get("/").text)
_home = re.findall(r'class="ico[^"]*"[^>]*title="([^"]*)"', _tray_home)
assert _home == _icons, (_home, _icons)
# AND EACH POINTS SOMEWHERE THAT EXISTS in both cases.
for _want in ('href="/reader-view"', 'href="/settings"', 'href="/features"',
              'href="/help"'):
    assert _want in _tray_home, (_want, _tray_home[:200])
for _url in ("/reader-view", "/features", "/settings", "/help"):
    assert c.get(_url).status_code == 200, _url
# EVERY SQUARE IS THE SAME BOX. That is the whole ask, so it is asserted on
# the rule rather than on how any one item looks.
_css = re.search(r"\.ico \{([^}]*)\}", _page)
assert _css and "width:1.8rem" in _css.group(1).replace(" ", "")
assert "height:1.8rem" in _css.group(1).replace(" ", "")
# AND THE OLD SHAPES ARE GONE, not merely hidden.
for shape in ('class="pill"\n       title="Pure wiki view',
              '<span class="bolt">⚡</span>LLM', 'class="pfsw"',
              'class="world-ico'):
    assert shape not in _page, f"the old {shape!r} survived"
# THE ALARM SURVIVES THE RESHAPE. `llmAlarm` keys on `.llm-btn` and is the
# only warning that no backend can run — most often a local server that is
# not up, which is easy to miss until a run fails.
assert "llm-btn" in _tray
print("one tray, uniform squares, and the backend alarm still has its hook OK")
