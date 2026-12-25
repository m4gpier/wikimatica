"""The public website build (`publish.py`) and its settings screen.

The four faults the old exporter had are each pinned here by building twice
on disk: stale files from an earlier build, unreviewed entities, the author's
own notes, and aliases or counts from past the publication cutoff.
"""
import json
import re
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
from wikimatica import themes, profiles  # noqa: E402

web.EXPORT_DIR = _ROOT / "export"
web.PORTRAITS_DIR = _ROOT / "portraits"
web.PORTRAITS_DIR.mkdir()
lib_routes.MANUSCRIPTS_DIR = _ROOT / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = _ROOT / "themes"
profiles.USER_DIR = _ROOT / "profiles"

from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import mentions, pages, publish, symbols  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Tide & Co')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'Main', 0)")
con.execute("INSERT INTO works (id, story_id, title, source_path, ord) "
            "VALUES (1, 1, 'Novel', 'x.docx', 0)")
CH = {1: "Mira Vale walked the harbour. Mira Vale met Old Tam at Saltgate. "
         "Old Tam laughed. Mira Vale laughed.",
      2: "Mira Vale, whom they now called the Tidewarden, left Saltgate. "
         "Corin arrived at Saltgate. Corin spoke to the Tidewarden. "
         "The Ghost Draft was mentioned by Corin."}
for cid, text in CH.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
                "VALUES (?, 1, ?, ?, ?, ?)", (cid, cid, f"Chapter {cid}", text, str(cid)))
now = time.time()
ENT = ((1, "Mira Vale", "character", "canon"), (2, "Old Tam", "character", "canon"),
       (3, "Saltgate", "location", "canon"), (4, "Corin", "character", "canon"),
       (5, "Ghost Draft", "concept", "provisional"))
for eid, name, etype, status in ENT:
    con.execute("INSERT INTO entities (id, world_id, name, type, status, summary, created_at) "
                "VALUES (?, 1, ?, ?, ?, ?, ?)",
                (eid, name, etype, status, f"{name} summary line.", now))
con.execute("INSERT INTO aliases (entity_id, alias, scope, approved) "
            "VALUES (1, 'Tidewarden', 'always', 1)")
con.execute("INSERT INTO aliases (entity_id, alias, scope, approved) "
            "VALUES (1, 'Mimi', 'situational', 1)")
con.execute("INSERT INTO facts (entity_id, statement, status, chapter_id, created_at) "
            "VALUES (1, 'Mira Vale walks the harbour.', 'canon', 1, ?)", (now,))
con.execute("INSERT INTO facts (entity_id, statement, status, chapter_id, created_at) "
            "VALUES (1, 'Mira Vale is called the Tidewarden.', 'canon', 2, ?)", (now,))
con.execute("INSERT INTO relationships (entity_a, entity_b, type, note, created_at) "
            "VALUES (1, 2, 'ally', '', ?)", (now,))
con.execute("INSERT INTO notes (world_id, target_kind, target_id, type, body, created_at) "
            "VALUES (1, 'entity', 1, 'intent', 'SECRETPLAN she dies in book three.', ?)", (now,))
con.commit()
mentions.reindex_world(con, 1)
for eid, *_ in ENT:
    pages.ensure_page(con, eid)
con.commit()
(web.PORTRAITS_DIR / "4.png").write_bytes(b"\x89PNG\r\n\x1a\n")

OUT = web.EXPORT_DIR / "Tide & Co"


def files():
    return sorted(str(p.relative_to(OUT)).replace("\\", "/")
                  for p in OUT.rglob("*") if p.is_file())


def text_of_site():
    return "\n".join(p.read_text(encoding="utf-8") for p in OUT.rglob("*")
                     if p.suffix in (".html", ".js", ".json", ".css"))


# ---- off by default
assert publish.settings(con, 1)["enabled"] is False
r = c.post("/world/1/export")
assert r.status_code == 303 and "/world/1/website" in r.headers["location"]
assert not OUT.exists(), "a build ran with publishing off"
print("publishing is off until switched on, and nothing is written OK")

r = c.post("/world/1/website", data={"only": "enabled", "enabled": "1"})
assert r.status_code == 303
con.commit()
assert publish.settings(con, 1)["enabled"] is True

# ---- the settings screen renders and saves
page = c.get("/world/1/website")
assert page.status_code == 200, page.text[:400]
assert "Build website" in page.text and "Publishing on" in page.text
r = c.post("/world/1/website", data={
    "title": "Tide", "welcome": "Hello.", "corner": "", "spotlight_count": "2",
    "pinned": ["3"], "nav_kind": ["embed", "link", "link"],
    "nav_label": ["Read it", "Shop", "Bad"],
    "nav_url": ["https://example.com/read", "https://example.com/shop",
                "javascript:alert(1)"],
    "cat_key": ["character", "location"], "cat_label": ["People", ""],
    "cat_symbol": ["", "star"], "cat_ord": ["2", "1"],
    "custom_css": ".x{color:red}", "base_url": "https://tide.example/wiki",
    "theme": ""})
assert r.status_code == 303 and "dropped" in r.headers["location"], r.headers
cfg = publish.settings(con, 1)
assert [n["label"] for n in cfg["nav"]] == ["Read it", "Shop"], cfg["nav"]
assert cfg["category_order"][:2] == ["location", "character"]
assert cfg["category_labels"] == {"character": "People"}
assert cfg["category_symbols"] == {"location": "star"}
assert cfg["pinned"] == [3] and cfg["spotlight_count"] == 2
print("the screen saves; an address that is not http(s) is dropped and said OK")

# ---- the full build
r = c.post("/world/1/export")
assert r.status_code == 303 and "Website+built" in r.headers["location"].replace("%20", "+") \
    or "Website built" in r.headers["location"].replace("%20", " "), r.headers
got = files()
for want in ("index.html", "all.html", "a/mira-vale.html", "a/old-tam.html",
             "a/saltgate.html", "a/corin.html", "p/read-it.html",
             "assets/site.css", "assets/site.js", "assets/site-data.js",
             "assets/custom.css", "assets/portraits/corin.png", "site.json"):
    assert want in got, (want, got)
assert "a/ghost-draft.html" not in got, "an unreviewed entity was published"
site = text_of_site()
assert "Ghost Draft" not in site, "an unreviewed entity is named in the site"
assert "SECRETPLAN" not in site, "an author note was published"
assert "Author&#39;s layer" not in site and "Author's layer" not in site
assert 'href="/world/' not in site and 'href="/' not in site
mira = (OUT / "a/mira-vale.html").read_text(encoding="utf-8")
assert "Tidewarden" in mira and "Mimi" not in mira, "alias scope ignored"
assert "Stub article" in mira
assert "Made with Wikimatica" in mira and publish.CREDIT_URL in mira
assert 'data-first="0"' in mira
assert "old-tam.html" in mira, "the relationship does not link to its page"
home = (OUT / "index.html").read_text(encoding="utf-8")
assert "Tide" in home and "Hello." in home and "People" in home
assert home.index("Saltgate") < home.index("spot") or "Saltgate" in home
assert "https://example.com/shop" in home and "p/read-it.html" in home
embed = (OUT / "p/read-it.html").read_text(encoding="utf-8")
assert '<iframe' in embed and "https://example.com/read" in embed
meta = json.loads((OUT / "site.json").read_text(encoding="utf-8"))
assert meta["search_template"] == "https://tide.example/wiki/all.html?q={query}", meta
allp = (OUT / "all.html").read_text(encoding="utf-8")
assert 'name="q"' in allp and 'id="wm-q"' in allp
js = (OUT / "assets/site.js").read_text(encoding="utf-8")
assert "URLSearchParams" in js and "innerHTML" not in js.split("wm-q")[1][:1500] \
    or "textContent" in js
print("the build holds the reviewed record only, with relative links OK")

# ---- a lower cutoff removes what it must, on disk
publish.save(con, 1, {"cutoff_chapter_id": 1})
out = publish.build(con, 1)
got = files()
assert "a/corin.html" not in got, "a page past the cutoff survived the rebuild"
assert "assets/portraits/corin.png" not in got, "its portrait survived"
site = text_of_site()
assert "Corin" not in site, "a name past the cutoff is in the site"
assert "Tidewarden" not in site, "an alias first used past the cutoff is shown"
assert "summary line" not in site, "a whole-book summary is shown under a cutoff"
mira = (OUT / "a/mira-vale.html").read_text(encoding="utf-8")
assert "walks the harbour" in mira and "is called the" not in mira
assert out["previous"] and Path(out["previous"]).is_dir()
assert (Path(out["previous"]) / "a/corin.html").exists(), "the last good build was not kept"
print("a rebuild under a cutoff leaves no stale page, portrait, alias or summary OK")

# ---- addresses are kept across a rename
slug_before = publish.settings(con, 1)["slugs"]["2"]
con.execute("UPDATE entities SET name='Tam the Elder' WHERE id=2")
con.commit()
publish.build(con, 1)
assert publish.settings(con, 1)["slugs"]["2"] == slug_before == "old-tam"
assert (OUT / "a/old-tam.html").exists()
print("an address survives a rename OK")

# ---- two pages claiming one address: refused, last build intact
before = files()
stamp = (OUT / "index.html").read_text(encoding="utf-8")
publish.save(con, 1, {"nav": [
    {"kind": "embed", "label": "Read it", "url": "https://example.com/a"},
    {"kind": "embed", "label": "Read It!", "url": "https://example.com/b"}]})
try:
    publish.build(con, 1)
    raise AssertionError("a clashing address built")
except publish.PublishError as exc:
    assert "p/read-it.html" in str(exc), exc
assert files() == before and (OUT / "index.html").read_text(encoding="utf-8") == stamp
r = c.post("/world/1/export")
assert r.status_code == 303 and "sev=error" in r.headers["location"], r.headers
print("a clashing address is refused and the last build is untouched OK")

# ---- "Menu / Label" puts a page in a menu, under its own name and address
publish.save(con, 1, {"nav": [
    {"kind": "embed", "label": "Games / Dice", "url": "https://example.com/d"},
    {"kind": "link", "label": "Shop", "url": "https://example.com/s"},
    {"kind": "embed", "label": "Games / Cards", "url": "https://example.com/c"}]})
publish.build(con, 1)
bar = (OUT / "index.html").read_text(encoding="utf-8").split('<nav class="bar"')[1].split("</nav>")[0]
menu = bar.split("<summary>Games</summary>")[1].split("</details>")[0]
assert 'href="p/dice.html"' in menu and 'href="p/cards.html"' in menu, bar
assert "Shop" not in menu and "Games /" not in bar and bar.count("Games") == 1, bar
assert "<title>Cards" in (OUT / "p/cards.html").read_text(encoding="utf-8")
# THE BAR AS DESIGNED (16 December): All articles, then the categories, each
# opening on its best known articles, then the author's own pages.
assert bar.index("All articles") < bar.index("<summary>") < bar.index('class="own"') < bar.index("Shop"), bar
people = bar.split("People</summary>")[1].split("</details>")[0]
assert 'href="a/mira-vale.html"' in people and re.search(r">All \d+<", people), people
# Three guides, each with artwork: a picture where there is one, else the symbol.
home = (OUT / "index.html").read_text(encoding="utf-8")
assert "More to explore" in home and 'class="art drawn"' not in home
assert '<a class="art"' in home, "a category with no picture shows its symbol"
print("pages share a menu and keep their own names OK")
publish.save(con, 1, {"nav": []})
publish.build(con, 1)
before = files()
stamp = (OUT / "index.html").read_text(encoding="utf-8")

# ---- a build that fails midway leaves the last one and no staging folder
publish.save(con, 1, {"nav": []})
real = publish._validate


def broken(stage):
    raise publish.PublishError("forced")


publish._validate = broken
try:
    publish.build(con, 1)
    raise AssertionError("a failed check built")
except publish.PublishError:
    pass
finally:
    publish._validate = real
assert files() == before, "a failed build changed the folder"
assert not [p for p in web.EXPORT_DIR.iterdir() if "staging" in p.name]
print("a failed build leaves the last one, and no staging folder OK")

# ---- the checker itself refuses a dead or absolute link
bad = _ROOT / "bad"
(bad / "a").mkdir(parents=True)
(bad / "index.html").write_text('<a href="a/gone.html">x</a>', encoding="utf-8")
try:
    publish._validate(bad)
    raise AssertionError("a dead link passed")
except publish.PublishError:
    pass
(bad / "index.html").write_text('<a href="/world/1/entity/2">x</a>', encoding="utf-8")
try:
    publish._validate(bad)
    raise AssertionError("an app link passed")
except publish.PublishError:
    pass
print("the link check refuses dead and absolute links OK")

# ---- symbols
assert len(symbols.SHAPES) == 40, len(symbols.SHAPES)
assert symbols.for_type("character") == "characters"
assert symbols.for_type("zzz-own-kind") in symbols.GENERAL
assert symbols.for_type("zzz-own-kind") == symbols.for_type("zzz-own-kind")
assert symbols.for_type("character", "star") == "star"
assert "<svg" in symbols.svg("characters")
print("forty symbols; an unknown kind takes a general one, the same each time OK")

# A public preview and a build must agree, including on the less obvious
# disclosures in the infobox and the article's own citation numbers.
from wikimatica import infobox
con.execute("UPDATE chapters SET label='7.5', title='First' WHERE id=1")
con.execute("UPDATE relationships SET status='provisional', first_seen_chapter=2, "
            "note='UNREVIEWED',type='enemy'")
con.commit()
was = con.execute("SELECT html, kind FROM pages WHERE entity_id=1").fetchone()
pages.save_page(con, 1, "<h2>Overview</h2><p>She walked the harbour (Ch 1).</p>",
                "prose", "m")
con.commit()
infobox.add_portrait(1, ".png", b"first")
pid = infobox.add_portrait(1, ".png", b"second")
views = infobox.load(con, 1)
views["views"][0]["default_portrait"] = pid
infobox.save(con, 1, views)
publish.save(con, 1, {"cutoff_chapter_id": None})
publish.build(con, 1)
article = OUT / "a/mira-vale.html"
mira = article.read_text(encoding="utf-8")
assert "UNREVIEWED" not in mira and "Is an enemy" not in mira
assert "Ch 7.5" in mira and "Chapter 7.5 · First" in mira
assert "She walked the harbour (Ch 7.5)." in mira, "the article used the position"
home = (OUT / "index.html").read_text(encoding="utf-8")
assert 'class="art drawn"' in home and home.count("assets/portraits/mira-vale") >= 2, "a guide shows its people"
pages.save_page(con, 1, was["html"], was["kind"], "")
con.commit()
assert 'figure hidden' in mira.split('mira-vale.png" alt=')[0]
assert 'figure hidden' not in mira.split('mira-vale-1.png" alt=')[0].split("<figure")[-1]
con.execute("UPDATE relationships SET status='canon'")
con.commit()
publish.save(con, 1, {"cutoff_chapter_id": 1})
publish.build(con, 1)
stamp = article.read_text(encoding="utf-8")
assert "Is an enemy" not in stamp and "UNREVIEWED" not in stamp
preview = c.get("/world/1/entity/1/reader-preview")
assert "Ch 7.5" in preview.text and "Is an enemy" not in preview.text
assert "/portraits/1/1" in preview.text
assert "outside" in c.get("/world/1/entity/4/reader-preview").text
assert article.read_text(encoding="utf-8") == stamp
c.post("/world/1/chapter/1/role", data={"role": "reference"})
assert "sev=error" in c.post("/world/1/export").headers["location"]
assert "publication cutoff is no longer" in c.get("/world/1/website").text
assert article.read_text(encoding="utf-8") == stamp and "a/corin.html" not in files()
c.post("/world/1/website", data={"title": "Edited"})
assert publish.settings(con, 1)["cutoff_chapter_id"] == 1
c.post("/world/1/website", data={"cutoff_clear": "1"})
assert publish.settings(con, 1)["cutoff_chapter_id"] is None
# ---- A SIDE STORY STARTS AGAIN AT CHAPTER 1, and says whose chapter it is
con.execute("UPDATE chapters SET role='manuscript', label='' WHERE id IN (1, 2)")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) VALUES "
            "(2, 1, 'Side', 1, 'A', 'side'), (3, 1, 'Odd', 0, 'B', 'supplemental')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES "
            "(2, 2, 'Tide Diaries', 0), (3, 3, 'Far Away', 0)")
for cid, work, n, text in ((11, 2, 1, "Mira Vale rested."), (12, 2, 2, "Mira Vale slept."),
                           (13, 3, 1, "Yue saw Mira Vale once.")):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)", (cid, work, n, f"T{cid}", text, f"h{cid}"))
con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
            "VALUES (20, 1, 'Yue', 'character', 'canon', ?)", (now,))
for eid, cid, said in ((1, 11, "Mira Vale rests."), (20, 13, "Yue saw Mira Vale."),
                       (1, 1, "Mira Vale knows the harbour.")):
    con.execute("INSERT INTO facts (entity_id, statement, status, chapter_id, created_at) "
                "VALUES (?, ?, 'canon', ?, ?)", (eid, said, cid, now))
con.commit()
mentions.reindex_world(con, 1)
no = {c: b["n"] for c, b in pages.books(con, 1).items()}
assert no == {1: 1, 2: 2, 11: 101, 12: 102, 13: 201}, no
rows = pages.numbered(con, 1, con.execute("SELECT chapter_id, 1 AS ordinal FROM facts "
                                          "WHERE entity_id=1").fetchall())
assert [r["ordinal"] for r in rows] == sorted(r["ordinal"] for r in rows) and rows[-1]["ordinal"] == 101
assert "Ch 101 T11 [in another book, Tide Diaries]" in pages.chapter_timeline(con, 1)
pages.save_page(con, 1, "<h2>History</h2><h3>Rest (Ch 2-101)</h3><p>She walked (Ch 1). She rested "
                "(Ch 101), then (Ch 101-102), and met Yue (Ch 201).</p>", "prose", "m")
con.commit()
publish.save(con, 1, {"cutoff_chapter_id": None})
publish.build(con, 1)
mira, yue = ((OUT / f"a/{s}.html").read_text(encoding="utf-8") for s in ("mira-vale", "yue"))
assert "She walked (Ch 1). She rested (Tide Diaries Ch 1), then (Tide Diaries Ch 1-2), " \
       "and met " in mira and "Yue</a> (Far Away)." in mira, mira
assert "Rest (Ch 2; Tide Diaries Ch 1)" in mira
assert '<li>Is an enemy of <a href="old-tam.html">' in mira and "<h2>Connections</h2>" in mira, "a tie in words"
assert mira.index("knows the harbour") < mira.index("Mira Vale rests")
assert '<span class="ch">Tide Diaries Ch 1</span>' in mira and '<span class="ch">Ch 1</span>' in mira
assert '<span class="ch">Far Away</span>' in yue and "<dd>Far Away</dd>" in yue, yue
assert "<strong>Far Away</strong>" in yue and "Chapter 1" not in yue.split("Appearances")[1]
chapters = json.loads((OUT / "assets/site-data.js").read_text(encoding="utf-8")
                      .split("= ", 1)[1].rstrip(";\n"))["chapters"]
assert chapters == ["Chapter 1", "Chapter 2", "Tide Diaries \u00b7 Chapter 1",
                    "Tide Diaries \u00b7 Chapter 2", "Far Away"], chapters
print("a side story's chapters are cited by its title, and come after the book OK")
con.execute("UPDATE entities SET name='The Moon Woman' WHERE id=20")
con.commit()
mentions.reindex_world(con, 1)
publish.build(con, 1)
assert "<dd>Far Away</dd>" in (OUT / "a/yue.html").read_text(encoding="utf-8")
print("a page the text never names appears where its facts are from OK")
for invalid in (False, True, "1"):
    publish.save(con, 1, {"cutoff_chapter_id": invalid})
    assert publish.settings(con, 1)["cutoff_chapter_id"] == -1

# ---- THE AUTHOR'S NOTE FILES ARE NOT A SIDE STORY (found 2026-12-25).
# A file under `_notes/` is registered as a work of a supplemental story, the
# same shape as a one-shot side story, so listing supplemental chapters on the
# website listed the note files too: their names under Appearances and in the
# site's chapter list, for anybody to read.
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) VALUES "
            "(4, 1, 'Notes', 0, '', 'supplemental')")
con.execute("INSERT INTO works (id, story_id, title, source_path, ord) VALUES "
            "(4, 4, 'Unrevealed Endings', ?, 0)",
            (str(_ROOT / "manuscripts" / "Tide & Co" / "_notes"
                 / "Unrevealed Endings.md"),))
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (14, 4, 1, '', 'Mira Vale drowns at Saltgate. Old Tam knew.', 'h14')")
con.commit()
mentions.reindex_world(con, 1)
publish.save(con, 1, {"cutoff_chapter_id": None})
publish.build(con, 1)
built = {f.relative_to(OUT).as_posix(): f.read_text(encoding="utf-8")
         for f in OUT.rglob("*") if f.suffix in (".html", ".js")}
leaks = sorted(name for name, text in built.items() if "Unrevealed Endings" in text)
assert not leaks, f"a note file is named on the public website: {leaks}"
assert "<dd>Far Away</dd>" in built["a/yue.html"], \
    "a real side story is still listed where somebody appears only in it"
print("the author's note files are not listed on the website; a side story "
      "still is OK")
con.close()
print("all publish tests passed")
