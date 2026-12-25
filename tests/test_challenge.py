"""The Drowned Coast: the challenge manuscript and its answer key agree
with each other, install as a world of their own, and the key stays out of
the manuscript folder."""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles                 # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
web.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR = web.MANUSCRIPTS_DIR
web.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402
from wikimatica import labkey, mentions, ties, nlp           # noqa: E402
from wikimatica.routers import buildwiki                     # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
src = ROOT / "challenge" / buildwiki.CHALLENGE_NAME
text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(src.glob("*.md")))
raw = json.loads((ROOT / "challenge" / buildwiki.CHALLENGE_KEY)
                 .read_text(encoding="utf-8"))
key = labkey.clean(raw)

# --- the key is well formed: cleaning drops nothing ---
for part in ("entities", "facts", "relationships"):
    assert len(key[part]) == len(raw[part]), f"{part}: the key has a bad row"
assert len(key["entities"]) >= 20 and len(key["facts"]) >= 30

# --- every answer is in the text ---
low = text.lower()
for e in key["entities"]:
    for name in [e["name"]] + e["aliases"]:
        assert name.lower() in low, f"{name!r} never appears in the manuscript"
    assert e["type"] in ("", "character", "location", "faction", "item",
                         "concept"), e
for f in key["facts"]:
    words = nlp.content_words(f["statement"])
    have = {w for w in words if w in low}
    assert len(have) / len(words) >= 0.8, \
        f"the manuscript does not carry: {f['statement']}"
for r in key["relationships"]:
    assert r["type"] in ties.TYPES, r

# --- the traps the suite is for are really there ---
assert text.count("# Chapter ") == 6
assert "the Warden" in text and "Old Tam" in text and '"Tam,' in text
assert "Corin Hale the Younger" in text
assert "the drowned court" in text and "The Drowned Court" not in text
assert "Nine Tides" in text and "Seven Tides" in text
assert "Twelve Years Earlier" in text
names = {e["name"] for e in key["entities"]}
assert {"Corin Hale", "Corin Hale the Younger"} <= names
assert {"Marrowgate", "the Marrow"} <= names
by = {e["name"]: e for e in key["entities"]}
assert "the Warden" not in by["Ines Maro"]["aliases"] + by["Teodor Vance"]["aliases"]
assert "Tam" not in by["Tamar Quill"]["aliases"]
assert by["Saint Averil's Bell"]["aliases"] == ["the Bell"]
# A false claim and a moment are NOT answers.
assert not any("drowned on the Marrow" in f["statement"] for f in key["facts"])
assert not any("soaked" in f["statement"] for f in key["facts"])
assert not any("Nine Tides" in f["statement"] for f in key["facts"])
print("the manuscript and its key agree OK")

# --- the key is never inside the folder a scan reads ---
assert not list(src.glob("*.json")) and not list(src.rglob("*key*"))
pkg = ROOT / "wikimatica"
for path in pkg.rglob("*.py"):
    if path.name != "buildwiki.py":
        assert "drowned_coast" not in path.read_text(encoding="utf-8"), path.name

# --- installing makes a world with its chapters and its key ---
c = TestClient(app, follow_redirects=False)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Mine')")
con.commit()
assert "Challenge suite" in c.get("/world/1/lab").text
r = c.post("/lab/challenge")
assert r.status_code == 303
w = con.execute("SELECT * FROM worlds WHERE name=?",
                (buildwiki.CHALLENGE_NAME,)).fetchone()
assert w and r.headers["location"].startswith(f"/world/{w['id']}/lab")
order = mentions.reading_order(con, w["id"])
assert len(order) == 6, len(order)
titles = [con.execute("SELECT title FROM chapters WHERE id=?", (i,)
                      ).fetchone()["title"] for i in order]
assert titles[0] == "The Ferryman's Account" and titles[3] == "Twelve Years Earlier"
got = labkey.load(con, w["id"])
assert len(got["entities"]) == len(key["entities"])
copied = web.MANUSCRIPTS_DIR / buildwiki.CHALLENGE_NAME
assert list(copied.glob("*.md")) and not list(copied.glob("*.json"))
assert labkey.load(con, 1) is None, "another world's key is untouched"
# Unread, it scores nothing found and misses everything.
s = labkey.score(con, w["id"], got)
assert s["entities"]["found"] == 0 and s["entities"]["total"] == len(key["entities"])
# Twice is once.
c.post("/lab/challenge")
assert con.execute("SELECT COUNT(*) n FROM worlds WHERE name=?",
                   (buildwiki.CHALLENGE_NAME,)).fetchone()["n"] == 1
assert ">Open<" in c.get("/world/1/lab").text
print("all challenge tests passed")
