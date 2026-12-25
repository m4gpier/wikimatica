"""Linked Google Docs, against a faked Google: read-only, credentials kept
out of the record, picked documents exported and read by the ordinary
ingest, and refreshed only when they changed."""
import io
import json
import re
import sys
import tempfile
import time
import urllib.parse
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
from wikimatica import gdocs                                 # noqa: E402
from docx import Document                                    # noqa: E402

c = TestClient(app, follow_redirects=False)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.commit()


def docx_bytes(chapters):
    d = Document()
    for title, body in chapters:
        d.add_heading(title, level=1)
        d.add_paragraph(body)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


GOOGLE = {
    "docA": {"name": "Book One", "mimeType": gdocs.DOC_MIME,
             "modifiedTime": "2026-12-01T10:00:00Z",
             "body": docx_bytes([("Chapter 1", "Eleanor rode out."),
                                 ("Chapter 2", "Alice stayed.")])},
    "sheetB": {"name": "Budget", "mimeType": "application/vnd.google-apps.spreadsheet",
               "modifiedTime": "2026-12-01T10:00:00Z", "body": b""},
}
CALLS = []


def fake_http(method, url, headers=None, data=None):
    CALLS.append((method, url, dict(data or {})))
    if url == gdocs.TOKEN_URL:
        if data.get("grant_type") == "authorization_code":
            assert data["code"] == "the-code" and data["code_verifier"]
            return 200, json.dumps({"access_token": "AT1", "expires_in": 3600,
                                    "refresh_token": "RT"}).encode()
        assert data["refresh_token"] == "RT"
        return 200, json.dumps({"access_token": "AT2",
                                "expires_in": 3600}).encode()
    assert headers["Authorization"].startswith("Bearer AT")
    if url.startswith(gdocs.DOCS_URL):
        fid = url[len(gdocs.DOCS_URL):].split("?")[0]
        doc = GOOGLE.get(fid)
        if doc is None:
            return 404, b"{}"
        return 200, json.dumps({"title": doc["name"],
                                "tabs": doc.get("tabs", [])}).encode()
    fid = url[len(gdocs.FILES_URL):].split("?")[0].split("/")[0]
    doc = GOOGLE.get(fid)
    if doc is None:
        return 404, b"{}"
    if "/export" in url:
        return 200, doc["body"]
    return 200, json.dumps({"id": fid, **{k: doc[k] for k in
                            ("name", "mimeType", "modifiedTime")}}).encode()


gdocs.HTTP = fake_http

# --- nothing configured: the screen asks for a client, Google is not called ---
page = c.get("/world/1/manuscripts").text
assert 'id="google"' in page and "Save client" in page
r = c.get("/world/1/gdocs/pick")
assert "Add the Google client first" in urllib.parse.unquote(r.headers["location"])
assert not gdocs.due(con, 1) and CALLS == []

# --- the client is kept beside the record, never in it ---
c.post("/google/client", data={"world_id": "1", "client_id": "CID.apps",
                               "client_secret": "S3CRET"})
assert (TMP / gdocs.CREDENTIALS).is_file()
assert gdocs.status() == {"client": True, "client_id": "CID.apps",
                          "connected": False}
con.commit()
for (value,) in con.execute("SELECT value FROM settings").fetchall():
    assert "S3CRET" not in value and "CID.apps" not in value
assert "S3CRET" not in c.get("/world/1/manuscripts").text
print("the Google client is stored outside the record OK")

# --- the sign-in link is Google's desktop picker, for drive.file only ---
r = c.get("/world/1/gdocs/pick")
url = r.headers["location"]
assert url.startswith(gdocs.AUTH_URL + "?")
q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
assert q["scope"] == "https://www.googleapis.com/auth/drive.file"
assert q["trigger_onepick"] == "true" and q["client_id"] == "CID.apps"
assert q["redirect_uri"].endswith("/google/callback")
assert q["code_challenge_method"] == "S256" and q["state"]
assert "S3CRET" not in url

# --- a callback this app did not start is refused, unexchanged ---
r = c.get("/google/callback?code=the-code&state=forged&picked_file_ids=docA")
assert "expired" in urllib.parse.unquote(r.headers["location"])
assert CALLS == [], "no code is exchanged for a state we did not issue"
r = c.get("/google/callback?error=access_denied")
assert "cancelled" in urllib.parse.unquote(r.headers["location"])

# --- the real callback: sign in, link the Doc, skip the spreadsheet ---
r = c.get(f"/google/callback?code=the-code&state={q['state']}"
          "&picked_file_ids=docA,sheetB,../../etc")
loc = urllib.parse.unquote(r.headers["location"])
assert "Linked — 1" in loc and "1 skipped" in loc, loc
assert gdocs.status()["connected"]
docs = gdocs.links(con, 1)["docs"]
assert [d["id"] for d in docs] == ["docA"] and docs[0]["name"] == "Book One"
local = Path(docs[0]["path"])
assert local.is_file() and local.parent == web.MANUSCRIPTS_DIR / "W"
chapters = con.execute("SELECT c.title, c.text FROM chapters c "
                       "ORDER BY c.ordinal").fetchall()
assert len(chapters) == 2 and "Eleanor rode out." in chapters[0]["text"]
assert not any("etc" in u for _, u, _ in CALLS), "a bad file id reaches no URL"
# The state is spent: the same callback again does nothing.
r = c.get(f"/google/callback?code=the-code&state={q['state']}&picked_file_ids=docA")
assert "expired" in urllib.parse.unquote(r.headers["location"])
print("a picked Google Doc is exported and read like any manuscript OK")

# --- refresh: unchanged costs one question and no export ---
CALLS.clear()
out = gdocs.refresh(con, dict(con.execute("SELECT * FROM worlds").fetchone()))
assert out["updated"] == [] and out["checked"] == 1
assert not any("/export" in u for _, u, _ in CALLS)

# --- changed: exported again and the chapter re-read ---
GOOGLE["docA"]["modifiedTime"] = "2026-12-19T09:00:00Z"
GOOGLE["docA"]["body"] = docx_bytes([("Chapter 1", "Eleanor rode out at dawn."),
                                     ("Chapter 2", "Alice stayed."),
                                     ("Chapter 3", "Marcus arrived.")])
r = c.post("/world/1/gdocs/refresh")
assert "1 updated" in urllib.parse.unquote(r.headers["location"])
rows = con.execute("SELECT text FROM chapters ORDER BY ordinal").fetchall()
assert len(rows) == 3 and "at dawn" in rows[0]["text"]
assert con.execute("SELECT COUNT(*) n FROM works").fetchone()["n"] == 1, \
    "the same work, not a second one"
print("refresh fetches only what changed and re-reads it OK")

# --- tabs as chapters: one tab a chapter, some left out, the same work ---
def para(text, style="NORMAL_TEXT"):
    return {"paragraph": {"elements": [{"textRun": {"content": text + "\n"}}],
                          "paragraphStyle": {"namedStyleType": style}}}


def tab(tid, title, paras, children=()):
    return {"tabProperties": {"tabId": tid, "title": title},
            "documentTab": {"body": {"content": [{"sectionBreak": {}}] + paras}},
            "childTabs": list(children)}


GOOGLE["docA"]["tabs"] = [
    tab("t1", "The Crossing", [para("Eleanor rode out at dawn."),
                               para("Chapter 9: a line that looks like a heading"),
                               para("She did not look back.")],
        [tab("t1a", "Interlude", [para("Alice waited.")])]),
    tab("t2", "Author notes", [para("Remember to fix the timeline.")]),
    tab("t3", "The Harbour", [para("Marcus arrived by sea.")]),
    tab("t4", "Empty", []),
]
work_before = con.execute("SELECT id FROM works").fetchone()["id"]
found = gdocs.tabs("docA")
assert [(t["id"], t["level"]) for t in found] == [
    ("t1", 0), ("t1a", 1), ("t2", 0), ("t3", 0), ("t4", 0)]
md = gdocs.tabs_markdown(found, ["t2"])
assert md.count("\n# ") + md.startswith("# ") == 3 and "Author notes" not in md
r = c.post("/world/1/gdocs/reading", data={"file_id": "docA", "mode": "tabs"})
assert "5 of 5 read" in urllib.parse.unquote(r.headers["location"]), r.headers
doc = gdocs.links(con, 1)["docs"][0]
assert doc["mode"] == "tabs" and doc["path"].endswith(".md")
assert not local.exists(), "the .docx copy is replaced, not left beside it"
assert [t["title"] for t in doc["tabs"]][:2] == ["The Crossing", "Interlude"]
# Now leave the notes out: the boxes shown are `known`, the ticked are read.
r = c.post("/world/1/gdocs/reading", data={
    "file_id": "docA", "mode": "tabs",
    "known": ["t1", "t1a", "t2", "t3", "t4"], "tab": ["t1", "t1a", "t3", "t4"]})
assert "4 of 5 read" in urllib.parse.unquote(r.headers["location"])
rows = con.execute("SELECT title, text FROM chapters ORDER BY ordinal").fetchall()
assert [r_["title"] for r_ in rows] == ["The Crossing", "Interlude", "The Harbour"], \
    [r_["title"] for r_ in rows]
assert "looks like a heading" in rows[0]["text"], "a heading-like line stays body"
assert not any("timeline" in r_["text"] for r_ in rows), "a skipped tab is not read"
works = con.execute("SELECT id, source_path FROM works").fetchall()
assert len(works) == 1 and works[0]["id"] == work_before, "the same manuscript"
assert works[0]["source_path"] == doc["path"]
page = c.get("/world/1/manuscripts").text
assert "Tabs as chapters" in page and "Author notes" in page
# A refresh keeps the mode and the skipped tab.
GOOGLE["docA"]["modifiedTime"] = "2026-12-20T09:00:00Z"
GOOGLE["docA"]["tabs"][2]["documentTab"]["body"]["content"].append(
    para("Fog came in."))
out = gdocs.refresh(con, dict(con.execute("SELECT * FROM worlds").fetchone()))
assert out["updated"] == ["Book One"]
rows = con.execute("SELECT text FROM chapters ORDER BY ordinal").fetchall()
assert "Fog came in." in rows[2]["text"] and len(rows) == 3
assert gdocs.links(con, 1)["docs"][0]["skip"] == ["t2"]

# AN EMPTY READING CHANGES NOTHING (found 2026-12-25). A re-read deletes every
# chapter the file no longer holds, so a reading with no text in it - Google
# answering an hourly check with no tabs, or every box unticked - deleted the
# whole manuscript's chapters, and the citations with them.
kept_tabs = GOOGLE["docA"]["tabs"]
GOOGLE["docA"]["tabs"] = []
GOOGLE["docA"]["modifiedTime"] = "2026-12-21T09:00:00Z"
out = gdocs.refresh(con, dict(con.execute("SELECT * FROM worlds").fetchone()))
assert out["updated"] == [] and len(out["failed"]) == 1, out
assert "nothing was changed" in out["failed"][0]
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 3, \
    "an empty answer from Google must not delete the chapters already read"
assert gdocs.links(con, 1)["docs"][0]["skip"] == ["t2"], \
    "and the tab he left out is still left out when the next reading works"
GOOGLE["docA"]["tabs"] = kept_tabs
r = c.post("/world/1/gdocs/reading", data={
    "file_id": "docA", "mode": "tabs",
    "known": ["t1", "t1a", "t2", "t3", "t4"]})
assert "nothing was changed" in urllib.parse.unquote(r.headers["location"]) \
    and "sev=warning" in r.headers["location"], r.headers["location"]
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 3
assert gdocs.links(con, 1)["docs"][0]["skip"] == ["t2"]
out = gdocs.refresh(con, dict(con.execute("SELECT * FROM worlds").fetchone()))
assert out["updated"] == ["Book One"] and not out["failed"], out
print("a reading with nothing in it deletes nothing and forgets nothing OK")

# THE AUTHOR'S OWN FILE IS NEVER WRITTEN OVER. Reading the document whole
# again saves its copy as a .docx, and a file of that name is already there.
doc = gdocs.links(con, 1)["docs"][0]
own = Path(doc["path"]).with_suffix(".docx")
own.write_bytes(b"MY OWN MANUSCRIPT, NOT GOOGLE'S")
# And back to the whole document.
c.post("/world/1/gdocs/reading", data={"file_id": "docA", "mode": "document"})
doc = gdocs.links(con, 1)["docs"][0]
assert doc["mode"] == "document" and doc["path"].endswith(".docx")
assert own.read_bytes() == b"MY OWN MANUSCRIPT, NOT GOOGLE'S", \
    "switching how a linked document is read replaced a file that was his"
assert Path(doc["path"]) != own and Path(doc["path"]).name == own.stem + " 2.docx"
own.unlink()
local = Path(doc["path"])
assert local.is_file() and con.execute(
    "SELECT COUNT(*) n FROM works").fetchone()["n"] == 1
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 3
print("tabs are read as chapters, with tabs left out OK")

# --- the hourly check: not owed straight after one, owed an hour on ---
assert not gdocs.due(con, 1)
data = gdocs.links(con, 1)
data["checked_at"] = time.time() - gdocs.CHECK_EVERY - 5
gdocs._save_links(con, 1, data)
assert gdocs.due(con, 1)
from wikimatica.routers import gdrive                        # noqa: E402
assert gdrive.check_in_background(1) is True
assert gdrive.check_in_background(1) is False, "one check, not two"

# --- a document Google will not give is reported, the rest go on ---
time.sleep(0.5)
del GOOGLE["docA"]
out = gdocs.refresh(con, dict(con.execute("SELECT * FROM worlds").fetchone()))
assert out["updated"] == [] and len(out["failed"]) == 1
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 3

# --- unlinking keeps the copy and what was read ---
c.post("/world/1/gdocs/unlink", data={"file_id": "docA"})
assert gdocs.links(con, 1)["docs"] == [] and local.is_file()
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 3
c.post("/google/disconnect", data={"world_id": "1"})
assert gdocs.status() == {"client": True, "client_id": "CID.apps",
                          "connected": False}
c.post("/google/disconnect", data={"world_id": "1", "forget": "1"})
assert not (TMP / gdocs.CREDENTIALS).exists()

# --- READ-ONLY, in the source: Drive is only ever asked with GET ---
src = (Path(gdocs.__file__)).read_text(encoding="utf-8")
drive_calls = re.findall(r'HTTP\(\s*"(\w+)",\s*(\w+)', src)
assert drive_calls and all(
    (verb == "GET") or (verb == "POST" and target == "TOKEN_URL")
    for verb, target in drive_calls), drive_calls
assert "drive.file" in gdocs.SCOPE and "auth/drive\"" not in src
for verb, url, _ in CALLS:
    assert verb == "GET" or url == gdocs.TOKEN_URL
print("all google-docs tests passed")
