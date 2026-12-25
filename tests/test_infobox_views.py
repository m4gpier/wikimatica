"""Infobox views: every entity has one mechanical view; further views are
the author's. A view overrides, hides and adds fields, owns portraits and
names up to three key relationships. Nothing here asks a model."""
import io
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

web.PORTRAITS_DIR = _ROOT / "portraits"
web.EXPORT_DIR = _ROOT / "export"
lib_routes.MANUSCRIPTS_DIR = _ROOT / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = _ROOT / "themes"
profiles.USER_DIR = _ROOT / "profiles"

from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import infobox, mentions, pages, pictures, publish  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'One', 'Eleanor met Alice, Marcus, Richard and Tom.', 'a')")
now = time.time()
for eid, name in ((1, "Eleanor"), (2, "Alice"), (3, "Marcus"), (4, "Richard"),
                  (5, "Tom")):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, created_at) "
                "VALUES (?, 1, 'character', ?, 'canon', ?)", (eid, name, now))
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status, "
            "property, value) VALUES (1, 1, 1, 'Eleanor is a duchess.', 'canon', "
            "'Occupation', 'Duchess')")
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status, "
            "property, value) VALUES (2, 1, 1, 'Eleanor lives at Westmere.', 'canon', "
            "'Residence', 'Westmere Hall')")
for rid, other, kind in ((11, 2, "family"), (12, 3, "ally"), (13, 4, "parent"),
                         (14, 5, "rival")):
    con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note) "
                "VALUES (?, 1, ?, ?, '')", (rid, other, kind))
con.commit()
mentions.reindex_world(con, 1)

# --- one view, without anybody making it ---
box = infobox.resolve(con, 1)
assert not box["multi"] and len(box["views"]) == 1
v = box["views"][0]
assert v["name"] == "Default"
assert {r["label"]: r["value"] for r in v["rows"]} == {
    "Occupation": "Duchess", "Residence": "Westmere Hall"}
assert len(v["rels"]) == infobox.KEY_RELATIONSHIPS and v["rels_auto"]
assert v["portrait"] is None and not v["portraits"]
assert not infobox.customised(con, 1)
page = c.get("/world/1/entity/1").text
assert "ib-tabs" not in page.split("</style>")[-1], "no tabs for one view"
assert "/world/1/entity/1/infobox" in page
assert page.count("data-view=\"v1\"") >= 5, "two fields and three relationships"
print("every entity has one mechanical view OK")

# --- a second view: overrides, a hidden field, an own field, named ties ---
r = c.post("/world/1/entity/1/infobox/view/add", data={"name": "Officer"})
assert r.status_code == 303 and "view=v2" in r.headers["location"]
r = c.post("/world/1/entity/1/infobox/save", data={
    "view": "v2", "name": "Officer", "first": "on",
    "value_occupation": "Captain", "label_occupation": "Rank held",
    "hide_residence": "on",
    "custom_label": ["Regiment", ""], "custom_value": ["Third Lancers", ""],
    "rel": ["14", "13", "12", "11"], "default_portrait": ""})
assert r.status_code == 303
box = infobox.resolve(con, 1)
assert box["multi"] and [x["name"] for x in box["views"]] == ["Officer", "Default"], \
    "the view marked first leads"
off = box["views"][0]
assert {r["label"]: r["value"] for r in off["rows"]} == {
    "Rank held": "Captain", "Regiment": "Third Lancers"}
assert [r["id"] for r in off["rels"]] == [14, 13, 12], "three, in his order"
assert not off["rels_auto"]
# The other view is untouched: the facts still speak there.
assert {r["value"] for r in box["views"][1]["rows"]} == {"Duchess", "Westmere Hall"}
page = c.get("/world/1/entity/1").text
assert 'class="ib-tab on" data-ibview="v2"' in page and ">Captain<" in page
ed = c.get("/world/1/entity/1/infobox?view=v2").text
assert 'value="Captain"' in ed and "Third Lancers" in ed and "Duplicate view" in ed
print("a view overrides, hides, adds and names its relationships OK")

# --- duplicate and remove; the last view cannot go ---
c.post("/world/1/entity/1/infobox/view/add", data={"name": "Rook", "copy_of": "v2"})
data = infobox.load(con, 1)
rook = next(x for x in data["views"] if x["name"] == "Rook")
assert rook["fields"]["occupation"]["value"] == "Captain" and not rook["first"]
c.post("/world/1/entity/1/infobox/view/remove", data={"view": rook["id"]})
c.post("/world/1/entity/1/infobox/view/remove", data={"view": "v2"})
assert len(infobox.load(con, 1)["views"]) == 1
r = c.post("/world/1/entity/1/infobox/view/remove", data={"view": "v1"})
assert len(infobox.load(con, 1)["views"]) == 1, "an entity keeps one view"
print("views duplicate and remove, and one always remains OK")

# --- portraits: several, captions, a default, else random ---
PNG = (b"\x89PNG\r\n\x1a\n" + b"0" * 32)
for cap in ("State portrait", "Westmere Hall", "In uniform"):
    r = c.post("/world/1/entity/1/infobox/portrait", data={"caption": cap},
               files={"portrait": ("p.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 303
assert infobox.portrait_ids(1) == ["0", "1", "2"], infobox.portrait_ids(1)
assert web.portrait_file(1) is not None, "the first is the original portrait"
assert c.get("/portraits/1/2").status_code == 200
assert c.get("/portraits/1/9").status_code == 404
assert c.get("/portraits/1/..%2F..%2Ft.db").status_code == 404
picks = {infobox.resolve(con, 1)["views"][0]["portrait"] for _ in range(60)}
assert picks == {"0", "1", "2"}, "no default: any of them, at random"
c.post("/world/1/entity/1/infobox/save", data={
    "view": "v1", "portrait_0": "on", "portrait_2": "on",
    "default_portrait": "2", "caption_0": "State portrait",
    "caption_2": "In uniform"})
v = infobox.resolve(con, 1)["views"][0]
assert [p["id"] for p in v["portraits"]] == ["0", "2"] and v["portrait"] == "2"
assert not v["random"]
assert infobox.load(con, 1)["captions"] == {"0": "State portrait", "2": "In uniform"}
# Removing a portrait takes it out of every view.
c.post("/world/1/entity/1/infobox/portrait/delete", data={"pid": "2"})
v = infobox.resolve(con, 1)["views"][0]
assert [p["id"] for p in v["portraits"]] == ["0"] and v["portrait"] == "0"
bad = c.post("/world/1/entity/1/infobox/portrait",
             files={"portrait": ("p.exe", io.BytesIO(b"x"), "application/x")})
assert infobox.portrait_ids(1) == ["0", "1"], "an unsupported type is not stored"
print("portraits: several, captioned, a default or a random one OK")

# --- a damaged document degrades to one blank view ---
con.execute("UPDATE infobox_views SET data='{not json' WHERE entity_id=1")
con.commit()
assert len(infobox.load(con, 1)["views"]) == 1
assert infobox.clean({"views": "nonsense"})["views"][0]["id"] == "v1"
assert c.get("/world/1/entity/1").status_code == 200
print("a damaged document does not break the page OK")

# --- the website shows the views, under its own limits ---
infobox.add_view(con, 1, "Officer")
data = infobox.load(con, 1)
data["views"][1]["fields"] = {"occupation": {"value": "Captain"}}
infobox.save(con, 1, data)
con.execute("UPDATE entities SET status='provisional' WHERE id=5")
con.commit()
publish.save(con, 1, {"enabled": True})
world = dict(con.execute("SELECT * FROM worlds WHERE id=1").fetchone())
out = publish.build(con, 1)
site = publish.output_dir(world)
html = (site / "a" / "eleanor.html").read_text("utf-8")
assert 'class="views"' in html and ">Officer<" in html and ">Captain<" in html
assert "Tom" not in html, "an unpublished entity is no key relationship"
assert len(list((site / "assets" / "portraits").glob("eleanor*"))) == 1, "one picture, one file"
assert html.count("assets/portraits/eleanor.png") >= 4, "and every place links to it"
assert "data-random" in html, "no default: the page picks one per visit"
print("the website carries the views and every portrait OK")

# --- a portrait placed in the article stands beside its paragraph ---
import struct
import zlib


def png(w, h, alpha):
    """A real picture: one colour, see-through or not."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + bytes((9, 9, 9, alpha)) * w) * h))
            + chunk(b"IEND", b""))


for name, blob, want in (("cut", png(3, 5, 0), (3, 5, True)), ("scene", png(8, 4, 255), (8, 4, False))):
    (_ROOT / name).write_bytes(blob)
    seen = pictures.look(_ROOT / name)
    assert (seen["w"], seen["h"], seen["cut"]) == want, (name, seen)
assert pictures.look(_ROOT / "nothing") == {"w": 0, "h": 0, "cut": False}
pages.save_page(con, 1, "<h2>History</h2><h3>At Westmere (Ch 1)</h3><p>One.</p>"
                "<p>Two.</p><h2>Later</h2><p>Three.</p>", "prose", "m")
infobox.remove_portraits(1)
con.execute("DELETE FROM infobox_views WHERE entity_id=1")
con.commit()
for blob in (png(3, 5, 0), png(8, 4, 255), png(4, 8, 255)):
    assert c.post("/world/1/entity/1/infobox/portrait", data={}, files={
        "portrait": ("p.png", io.BytesIO(blob), "image/png")}).status_code == 303
form = {"view": "v1", "portrait_0": "on", "portrait_1": "on", "portrait_2": "on",
        "caption_1": "The hall at night", "section_1": "At Westmere", "paragraph_1": "2",
        "caption_2": "Lost", "section_2": "A heading since renamed"}
c.post("/world/1/entity/1/infobox/save", data=form)
v = infobox.resolve(con, 1)["views"][0]
assert [p["id"] for p in v["portraits"]] == ["0"], "a placed portrait leaves the box"
editor = c.get("/world/1/entity/1/infobox").text
assert '<option value="At Westmere" selected>' in editor, "a section goes by its name"
assert '<option value="A heading since renamed" selected>' in editor
page = c.get("/world/1/entity/1").text
assert page.index("<p>One.</p>") < page.index("The hall at night</figcaption>") < page.index("<p>Two.</p>")
assert page.index("<p>Three.</p>") < page.index('<div class="gallery">') < page.index("Lost</figcaption>")
publish.build(con, 1)
html = (site / "a" / "eleanor.html").read_text("utf-8")
prose, box = html.split('<aside class="box">')
assert prose.index("<p>One.</p>") < prose.index('<figure class="pic wide">') < prose.index("<p>Two.</p>")
assert '<h2>Gallery</h2>' in prose and '<figure class="pic tall">' in prose
assert 'width="8" height="4"' in prose and "The hall" not in box and 'class="cut"' in box
assert "The hall" not in html.split("</head>")[0], "a caption is not the page's description"
# An edit made on that page saves the words and not the picture.
shown = page[page.index("<h2>History</h2>"):page.index("<h2>Later</h2>")]
assert "<figure" in shown
c.post("/world/1/entity/1/section", data={"section_index": "1", "html_body": shown})
kept = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "<figure" not in kept and "<p>Two.</p>" in kept, kept
# A cutoff holds back the article, so it holds back the article's pictures.
publish.save(con, 1, {"cutoff_chapter_id": 1})
publish.build(con, 1)
assert "<figure class=\"pic" not in (site / "a" / "eleanor.html").read_text("utf-8")
assert len(list((site / "assets" / "portraits").glob("eleanor*"))) == 1
publish.save(con, 1, {"cutoff_chapter_id": None})
c.post("/world/1/entity/1/infobox/portrait/delete", data={"pid": "1"})
assert "1" not in infobox.load(con, 1)["placed"], "a deleted portrait leaves the article"
assert infobox.clean({"placed": [1], "views": []})["placed"] == {}
assert infobox.clean({"placed": {"1": {"section": "S", "paragraph": "x"}}})["placed"]["1"]["paragraph"] == 1
print("a placed portrait stands beside its paragraph, and an edit never saves it OK")

# --- deleting the entity takes its views and its portraits ---
con.execute("DELETE FROM relationships WHERE entity_a=1 OR entity_b=1")
con.execute("DELETE FROM facts WHERE entity_id=1")
con.execute("DELETE FROM mentions WHERE entity_id=1")
con.commit()
r = c.post("/world/1/entity/1/delete", data={})
assert not con.execute("SELECT 1 FROM entities WHERE id=1").fetchone(), r.text[:200]
assert not con.execute("SELECT 1 FROM infobox_views WHERE entity_id=1").fetchone()
assert infobox.portrait_ids(1) == []
print("all infobox-view tests passed")
