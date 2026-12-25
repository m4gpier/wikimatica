"""Linked Google Docs: a manuscript that lives in Google Drive.

READ-ONLY. This module asks Google for a document's details and its exported
text, and nothing else: every Drive request it makes is a GET. It never
writes to a document, never syncs in the background beyond the hourly check,
and a world with no linked document never contacts Google at all.

HOW A DOCUMENT IS LINKED. Google's desktop picker is one sign-in link: the
author signs in, picks documents in Google's own page, and Google sends back
the picked file ids with an authorisation code. The only permission asked
for is `drive.file`, which covers the documents he picked and no others.

A linked document is EXPORTED as .docx into the world's manuscripts folder
and read by the ordinary ingest, so chapter splitting and change detection
are the ones every other manuscript gets. Refreshing asks Google when each
document last changed and exports only those that did. No model is asked
anything.

CREDENTIALS STAY OUT OF EVERY WORLD. The OAuth client and the sign-in live
in `google_credentials.json` beside the Library's record: not in the
database, not in a project folder. Which documents a world links is settings
key `drive:<world id>`: file ids and names, no secret.

TABS AS CHAPTERS. A document can be read one TAB to a chapter instead of
being split on its headings: the tab's title is the chapter's title, nested
tabs follow their parent in order, and any tab can be left out (author
notes, an outline). That reading asks the Docs API for the document's text
(a GET, under the same `drive.file` permission) and writes a .md file the
ordinary ingest reads. Headings inside a tab stay in its body.

NOT YET RUN AGAINST GOOGLE. It needs an OAuth client from his own Google
Cloud project (Picker API and Drive API enabled) and his sign-in. Every
Google call goes through `HTTP`, which the tests replace.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import ingest, project

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
FILES_URL = "https://www.googleapis.com/drive/v3/files/"
DOCS_URL = "https://docs.googleapis.com/v1/documents/"
MODES = ("document", "tabs")
SCOPE = "https://www.googleapis.com/auth/drive.file"
DOC_MIME = "application/vnd.google-apps.document"
DOCX_MIME = ("application/vnd.openxmlformats-officedocument."
             "wordprocessingml.document")
CREDENTIALS = "google_credentials.json"
CHECK_EVERY = 3600          # at most one automatic check an hour
STATE_KEEP = 900            # a sign-in link is good for fifteen minutes


class GoogleError(RuntimeError):
    """Why Google could not be reached or said no, in words for the screen."""


def _http(method: str, url: str, headers: dict | None = None,
          data: dict | None = None) -> tuple[int, bytes]:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers or {})
    try:
        from .providers.base import tls_context
        with urllib.request.urlopen(req, timeout=60,
                                    context=tls_context()) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise GoogleError(f"Google could not be reached: {exc}") from exc


HTTP = _http                 # tests replace this


# --- credentials, beside the Library's record --------------------------

def _path() -> Path:
    return project.home_dir() / CREDENTIALS


def _creds() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _store(data: dict) -> None:
    _path().write_text(json.dumps(data, indent=1), encoding="utf-8")


def status() -> dict:
    """What the screen needs to know. Never the secret or a token."""
    c = _creds()
    return {"client": bool(c.get("client_id")),
            "client_id": c.get("client_id", ""),
            "connected": bool(c.get("refresh_token"))}


def save_client(client_id: str, client_secret: str) -> None:
    """The OAuth client from his Google Cloud project. A new client drops
    the old sign-in: its tokens belong to the client that made them."""
    c = _creds()
    if client_id.strip() != c.get("client_id"):
        c = {}
    c["client_id"] = client_id.strip()
    if client_secret.strip():
        c["client_secret"] = client_secret.strip()
    _store(c)


def disconnect() -> None:
    c = _creds()
    _store({k: c[k] for k in ("client_id", "client_secret") if k in c})


def forget_client() -> None:
    p = _path()
    if p.exists():
        p.unlink()


# --- signing in and picking --------------------------------------------

def auth_url(world_id: int, redirect_uri: str) -> str:
    """The link that signs him in and opens Google's picker on documents."""
    c = _creds()
    if not c.get("client_id"):
        raise GoogleError("Add the Google client first.")
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(24)
    pending = {k: v for k, v in (c.get("pending") or {}).items()
               if time.time() - v.get("at", 0) < STATE_KEEP}
    pending[state] = {"world": world_id, "verifier": verifier,
                      "redirect": redirect_uri, "at": time.time()}
    c["pending"] = pending
    _store(c)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "scope": SCOPE,
        "redirect_uri": redirect_uri, "response_type": "code",
        "access_type": "offline", "prompt": "consent",
        "trigger_onepick": "true", "allow_multiple": "true",
        "mimetypes": DOC_MIME, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})


def finish(code: str, state: str, picked: str) -> tuple[int, list[str]]:
    """Google came back. Returns `(world id, picked file ids)`. A state this
    app did not issue is refused: the code is never exchanged."""
    c = _creds()
    want = (c.get("pending") or {}).pop(state, None) if state else None
    if not want or time.time() - want.get("at", 0) > STATE_KEEP:
        raise GoogleError("That sign-in link has expired. Start again.")
    data = {"code": code, "client_id": c["client_id"],
            "redirect_uri": want["redirect"], "grant_type": "authorization_code",
            "code_verifier": want["verifier"]}
    if c.get("client_secret"):
        data["client_secret"] = c["client_secret"]
    code_status, body = HTTP("POST", TOKEN_URL, None, data)
    tok = _json(body)
    if code_status != 200 or not tok.get("access_token"):
        _store(c)
        raise GoogleError("Google refused the sign-in: "
                          + str(tok.get("error_description")
                                or tok.get("error") or code_status))
    c["access_token"] = tok["access_token"]
    c["expires_at"] = time.time() + int(tok.get("expires_in") or 0) - 60
    if tok.get("refresh_token"):
        c["refresh_token"] = tok["refresh_token"]
    _store(c)
    ids = [i for i in (picked or "").split(",") if _file_id(i)]
    return int(want["world"]), ids


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _file_id(value: str) -> bool:
    """A Drive file id is letters, digits, - and _. Anything else never
    reaches a URL."""
    return bool(value) and len(value) < 200 and all(
        ch.isalnum() or ch in "-_" for ch in value)


def _token() -> str:
    c = _creds()
    if c.get("access_token") and time.time() < c.get("expires_at", 0):
        return c["access_token"]
    if not c.get("refresh_token"):
        raise GoogleError("Not connected to Google.")
    data = {"client_id": c["client_id"], "grant_type": "refresh_token",
            "refresh_token": c["refresh_token"]}
    if c.get("client_secret"):
        data["client_secret"] = c["client_secret"]
    code_status, body = HTTP("POST", TOKEN_URL, None, data)
    tok = _json(body)
    if code_status != 200 or not tok.get("access_token"):
        raise GoogleError("Google no longer accepts the sign-in. Connect again.")
    c["access_token"] = tok["access_token"]
    c["expires_at"] = time.time() + int(tok.get("expires_in") or 0) - 60
    _store(c)
    return c["access_token"]


def _get(url: str) -> tuple[int, bytes]:
    return HTTP("GET", url, {"Authorization": "Bearer " + _token()}, None)


# --- a world's linked documents ----------------------------------------

def _key(world_id: int) -> str:
    return f"drive:{world_id}"


def links(con: sqlite3.Connection, world_id: int) -> dict:
    """`{"docs": [{id, name, path, modified, fetched_at}], "checked_at"}`."""
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_key(world_id),)).fetchone()
    try:
        data = json.loads(row["value"]) if row else {}
    except (TypeError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    docs = [d for d in data.get("docs") or []
            if isinstance(d, dict) and _file_id(str(d.get("id") or ""))]
    return {"docs": docs, "checked_at": data.get("checked_at") or 0}


def _save_links(con, world_id: int, data: dict) -> None:
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_key(world_id), json.dumps(data)))
    con.commit()


def _meta(file_id: str) -> dict:
    code_status, body = _get(FILES_URL + file_id
                             + "?fields=id,name,mimeType,modifiedTime")
    if code_status != 200:
        raise GoogleError(f"Google would not describe a document ({code_status}).")
    return _json(body)


def _export(file_id: str, dest: Path) -> None:
    code_status, body = _get(FILES_URL + file_id + "/export?mimeType="
                             + urllib.parse.quote(DOCX_MIME, safe=""))
    if code_status != 200:
        raise GoogleError(
            f"Google would not export a document ({code_status})."
            + (" Exports stop at 10 MB." if code_status == 403 else ""))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".docx.part")
    tmp.write_bytes(body)
    tmp.replace(dest)


# --- tabs --------------------------------------------------------------

def tabs(file_id: str) -> list[dict]:
    """A document's tabs, flat and in reading order: `{id, title, level,
    text}`. Nested tabs follow their parent."""
    code_status, body = _get(DOCS_URL + file_id + "?includeTabsContent=true")
    if code_status != 200:
        raise GoogleError(
            f"Google would not give a document's tabs ({code_status}). "
            "The Docs API must be enabled for the client's project.")
    out: list[dict] = []

    def text_of(tab: dict) -> str:
        paras = []
        content = ((tab.get("documentTab") or {}).get("body") or {}
                   ).get("content") or []
        for block in content:
            para = block.get("paragraph") if isinstance(block, dict) else None
            if not isinstance(para, dict):
                continue
            line = "".join(
                (el.get("textRun") or {}).get("content") or ""
                for el in para.get("elements") or [] if isinstance(el, dict))
            line = " ".join(line.replace("\u000b", " ").split())
            if line:
                paras.append(line)
        return "\n\n".join(paras)

    def walk(items, level: int) -> None:
        for tab in items or []:
            if not isinstance(tab, dict):
                continue
            props = tab.get("tabProperties") or {}
            tid = str(props.get("tabId") or "")
            if tid:
                out.append({"id": tid, "level": level,
                            "title": " ".join(str(props.get("title") or "")
                                              .split()) or f"Tab {len(out) + 1}",
                            "text": text_of(tab)})
            walk(tab.get("childTabs"), level + 1)

    walk(_json(body).get("tabs"), 0)
    return out


def tabs_markdown(found: list[dict], skip) -> str:
    """The .md the ingest reads: one `#` heading per kept tab. A body line
    that would itself read as a heading is indented so it stays body."""
    skip = set(skip or ())
    parts = []
    for t in found:
        if t["id"] in skip or not t["text"].strip():
            continue
        body = []
        for para in t["text"].split("\n\n"):
            if ingest.MD_HEADING.match(para) or \
                    ingest.chapter_heading_title(para) is not None:
                para = "\u2060" + para          # a word joiner: not a space
            body.append(para)
        parts.append("# " + t["title"] + "\n\n" + "\n\n".join(body))
    return "\n\n".join(parts) + "\n"


def _reread(con, work_id: int, path: Path) -> int:
    """Re-read a tab-by-tab document. Its file says exactly which chapters
    exist, so a chapter whose tab was left out or deleted goes with it."""
    got = ingest.sync_work(con, work_id, path) or []
    keep = {g["chapter_id"] for g in got}
    gone = [r["id"] for r in con.execute(
        "SELECT id FROM chapters WHERE work_id=?", (work_id,))
        if r["id"] not in keep]
    ingest.delete_chapters(con, gone)
    con.commit()
    return len(got)


def _fetch(d: dict, path: Path) -> None:
    """Bring one linked document's local copy up to date, in its mode."""
    if d.get("mode") == "tabs":
        found = tabs(d["id"])
        known = {t["id"] for t in found}
        skip = [i for i in d.get("skip") or [] if i in known]
        text = tabs_markdown(found, skip)
        # AN EMPTY READING IS A REFUSAL, NOT A MANUSCRIPT WITH NO CHAPTERS.
        # `_reread` deletes every chapter the file no longer holds, with its
        # sentences and citations, so a reading that came back with nothing -
        # every tab left out, or Google answering with no tabs at all on an
        # hourly check - took the whole manuscript's record with it. Nothing
        # is written and nothing about the link is changed, so the tabs he
        # chose to leave out are still left out when the next reading works.
        if not text.strip():
            raise GoogleError(
                "No tab with text in it would be read, so nothing was "
                "changed. Keep at least one tab, or read the document whole.")
        d["tabs"] = [{"id": t["id"], "title": t["title"], "level": t["level"]}
                     for t in found]
        d["skip"] = skip
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".md.part")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    else:
        _export(d["id"], path)


def set_mode(con: sqlite3.Connection, world, file_id: str, mode: str,
             skip=None) -> dict:
    """Read a linked document whole, or one tab to a chapter, and choose the
    tabs left out. The same manuscript afterwards: its work keeps its id and
    is pointed at the new local copy."""
    if mode not in MODES:
        raise GoogleError("Unknown reading.")
    data = links(con, world["id"])
    d = next((x for x in data["docs"] if x["id"] == file_id), None)
    if d is None:
        raise GoogleError("That document is not linked.")
    old = Path(d["path"])
    suffix = ".md" if mode == "tabs" else ".docx"
    new = old.with_suffix(suffix)
    # NEVER ONTO A FILE THAT IS ALREADY THERE. Linking keeps the .docx name
    # free and nothing kept the other one free, so a world that held the
    # author's own `Book 1.md` beside a linked `Book 1.docx` had that
    # manuscript replaced by the Google copy the moment the document was read
    # by tabs. The linked copy takes a numbered name instead.
    n = 2
    while new != old and new.exists():
        new = old.with_name(f"{old.stem} {n}{suffix}")
        n += 1
    d["mode"] = mode
    d["skip"] = [str(i) for i in skip or []] if mode == "tabs" else []
    _fetch(d, new)
    work = con.execute("SELECT id FROM works WHERE source_path=?",
                       (str(old),)).fetchone()
    if new != old:
        if work:
            con.execute("UPDATE works SET source_path=? WHERE id=?",
                        (str(new), work["id"]))
        if old.is_file():
            old.unlink()
        d["path"] = str(new)
    d["fetched_at"] = time.time()
    _save_links(con, world["id"], data)
    chapters = _reread(con, work["id"], new) if work else 0
    con.commit()
    return {"mode": mode, "chapters": chapters,
            "tabs": len(d.get("tabs") or []), "skipped": len(d["skip"])}


def link(con: sqlite3.Connection, world, file_ids: list[str]) -> dict:
    """Link the picked documents to a world and read them in. A file that is
    not a Google Doc is skipped and named."""
    from . import web
    data = links(con, world["id"])
    have = {d["id"] for d in data["docs"]}
    folder = web.world_folder(con, world)
    added, skipped = [], []
    for fid in file_ids:
        if not _file_id(fid) or fid in have:
            continue
        meta = _meta(fid)
        name = meta.get("name") or fid
        if meta.get("mimeType") != DOC_MIME:
            skipped.append(name)
            continue
        stem = ingest.safe_filename(name, "Google Doc")
        dest = folder / f"{stem}.docx"
        n = 2
        while dest.exists():
            dest = folder / f"{stem} {n}.docx"
            n += 1
        _export(fid, dest)
        data["docs"].append({"id": fid, "name": name, "path": str(dest),
                             "modified": meta.get("modifiedTime") or "",
                             "fetched_at": time.time()})
        have.add(fid)
        added.append(name)
    data["checked_at"] = time.time()
    _save_links(con, world["id"], data)
    if added:
        ingest.discover_world(con, world["id"], folder)
        # Registering a file is not reading it: read each new one now.
        for d in data["docs"]:
            work = con.execute("SELECT id FROM works WHERE source_path=?",
                               (d["path"],)).fetchone()
            if work and not con.execute(
                    "SELECT 1 FROM chapters WHERE work_id=? LIMIT 1",
                    (work["id"],)).fetchone():
                ingest.sync_work(con, work["id"], Path(d["path"]))
        con.commit()
    return {"added": added, "skipped": skipped}


def unlink(con: sqlite3.Connection, world_id: int, file_id: str) -> bool:
    """Stop following a document. The local copy and what was read from it
    stay: removing a manuscript is the Manuscripts screen's own action."""
    data = links(con, world_id)
    keep = [d for d in data["docs"] if d["id"] != file_id]
    if len(keep) == len(data["docs"]):
        return False
    data["docs"] = keep
    _save_links(con, world_id, data)
    return True


def due(con: sqlite3.Connection, world_id: int) -> bool:
    """Is an automatic check owed: linked documents, a sign-in, and an hour
    since the last one."""
    data = links(con, world_id)
    return bool(data["docs"]) and status()["connected"] \
        and time.time() - data["checked_at"] >= CHECK_EVERY


def refresh(con: sqlite3.Connection, world) -> dict:
    """Fetch every linked document that changed since it was last fetched,
    and re-read it. Returns `{checked, updated: [names], chapters, failed}`.
    One document failing does not stop the others."""
    data = links(con, world["id"])
    updated, failed, chapters = [], [], 0
    for d in data["docs"]:
        try:
            meta = _meta(d["id"])
            path = Path(d["path"])
            if meta.get("modifiedTime") == d.get("modified") and path.is_file():
                continue
            _fetch(d, path)
            d["modified"] = meta.get("modifiedTime") or ""
            d["name"] = meta.get("name") or d["name"]
            d["fetched_at"] = time.time()
            work = con.execute("SELECT id FROM works WHERE source_path=?",
                               (str(path),)).fetchone()
            if work and d.get("mode") == "tabs":
                chapters += _reread(con, work["id"], path)
            elif work:
                chapters += len(ingest.sync_work(con, work["id"], path) or [])
            updated.append(d["name"])
        except GoogleError as exc:
            failed.append(f"{d['name']}: {exc}")
    data["checked_at"] = time.time()
    _save_links(con, world["id"], data)
    if updated:
        from . import web
        ingest.discover_world(con, world["id"], web.world_folder(con, world))
        con.commit()
    return {"checked": len(data["docs"]), "updated": updated,
            "chapters": chapters, "failed": failed}
