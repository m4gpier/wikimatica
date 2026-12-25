"""A world as a folder of its own.

    <folder>/
      wikimatica-project.json   what this is, and what it held when saved
      world.db                  the record, holding this one world
      portraits/                its artwork
      website/                  its built website, if it has one
      manuscripts/              its manuscripts, where Wikimatica kept them

`save` writes one. It copies the whole record, then removes every other
world FROM THE COPY, so the live record is never touched. Manuscripts linked
from somewhere else on disk stay where they are and are not copied.

A saved folder holds NO backend settings: no API key leaves with it.

OPENING ONE IS A RESTART. The Library keeps a register of project folders
(`projects.json`) and a pointer to the open one (`active_project.txt`), both
beside the Library's own record. `activate()` runs once, before the routers
import: where the pointer names a project it points the record, portraits,
website output and manuscripts folder at that folder for this run. Once
opened here, the folder's record holds this computer's backend settings.
Save a copy to hand to somebody else.

This is the architectural direction, not the whole of it: the Library still
keeps its worlds in one record, and a project is not merged back into it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

from . import __version__, db

log = logging.getLogger("wikimatica")

MANIFEST = "wikimatica-project.json"
RECORD = "world.db"
FORMAT = 1
POINTER = "active_project.txt"
REGISTER = "projects.json"

# Settings that describe this COMPUTER, not the world: backends and their
# keys, measured speeds, update state. Stripped from a saved copy, and copied
# in from the Library's record each time a project is opened here.
MACHINE_PREFIXES = ("provider_", "model_", "local_", "update_", "default_",
                    "preflight_", "prune_", "window_")
MACHINE_KEYS = ("ai_provider", "task_providers", "no_think_models",
                "anthropic_no_schema_models", "llm_concurrency",
                "max_thinking_tokens", "cap_percent", "setup_done", "theme")

ACTIVE: Path | None = None       # the project this run is open on
MISSING: str = ""                # a pointer that named no project
_HOME_DIR: Path | None = None    # where the Library's own record lives


class ProjectError(ValueError):
    """Why a folder was not saved or opened, in words for the screen."""


def _machine(key: str) -> bool:
    return key in MACHINE_KEYS or key.startswith(MACHINE_PREFIXES)


# --- the Library's side: the register and the pointer ------------------

def home_dir() -> Path:
    """Where the Library's record lives, whichever record is open."""
    return _HOME_DIR or db.DB_PATH.parent


def read(folder) -> dict | None:
    """A project folder's manifest, or None if it is not one."""
    folder = Path(folder)
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("world"), str):
        return None
    if not (folder / RECORD).is_file():
        return None
    return data


def registered() -> list[dict]:
    """Every project the Library knows, newest save first. A folder that has
    gone is still listed, marked `missing`, so it can be forgotten."""
    try:
        paths = json.loads((home_dir() / REGISTER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        paths = []
    out, seen = [], set()
    for p in paths if isinstance(paths, list) else []:
        if not isinstance(p, str) or p in seen:
            continue
        seen.add(p)
        m = read(p)
        out.append({"path": p, "missing": m is None,
                    "world": (m or {}).get("world", ""),
                    "saved_at": (m or {}).get("saved_at", 0),
                    "counts": (m or {}).get("counts", {}),
                    "open": ACTIVE is not None and Path(p) == ACTIVE})
    out.sort(key=lambda r: -(r["saved_at"] or 0))
    return out


def _write_register(paths: list[str]) -> None:
    (home_dir() / REGISTER).write_text(json.dumps(paths, indent=1),
                                       encoding="utf-8")


def register(folder) -> None:
    p = str(Path(folder))
    paths = [r["path"] for r in registered()]
    if p not in paths:
        _write_register(paths + [p])


def forget(folder) -> None:
    """Take a folder off the register. The folder itself is not touched."""
    p = str(Path(folder))
    _write_register([r["path"] for r in registered() if r["path"] != p])


def pointed() -> str:
    """The folder the next start will open, or '' for the Library."""
    try:
        return (home_dir() / POINTER).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def set_active(folder) -> None:
    """Choose what the NEXT start opens. None is the Library."""
    ptr = home_dir() / POINTER
    if folder is None:
        if ptr.exists():
            ptr.unlink()
        return
    folder = Path(folder)
    if read(folder) is None:
        raise ProjectError("That folder is not a Wikimatica project.")
    ptr.write_text(str(folder), encoding="utf-8")
    register(folder)


def pending() -> str:
    """'' when this run is on what the pointer names; else what a restart
    will open: a folder path, or 'library'."""
    want = pointed()
    now = str(ACTIVE) if ACTIVE else ""
    if want == now or (want and MISSING == want and not ACTIVE):
        return ""
    return want or "library"


# --- opening -----------------------------------------------------------

def activate() -> Path | None:
    """Point this run at the project the pointer names. Called once, before
    the routers import. Anything wrong with the folder leaves the Library
    open and says why in the log; it never stops the app starting."""
    global ACTIVE, MISSING, _HOME_DIR
    want = pointed()
    if not want:
        return None
    folder = Path(want)
    if read(folder) is None:
        MISSING = want
        log.warning("project folder not found or not a project: %s", want)
        return None
    from . import diagnostics, web
    home_db = db.DB_PATH
    _HOME_DIR = home_db.parent
    try:
        _machine_settings(home_db, folder / RECORD)
        _rebase(folder)
    except (sqlite3.Error, OSError) as exc:
        _HOME_DIR = None
        MISSING = want
        log.warning("project %s could not be opened: %s", want, exc)
        return None
    db.DB_PATH = folder / RECORD
    web.PORTRAITS_DIR = folder / "portraits"
    web.EXPORT_DIR = folder / "website"
    web.RUN_LOG_DIR = web.EXPORT_DIR / "run logs"
    web.MANUSCRIPTS_DIR = folder / "manuscripts"
    diagnostics.RUN_LOG_DIR = web.RUN_LOG_DIR
    for d in (web.PORTRAITS_DIR, web.MANUSCRIPTS_DIR):
        d.mkdir(exist_ok=True)
    ACTIVE = folder
    log.info("open on project %s", folder)
    return folder


def _machine_settings(home_db: Path, record: Path) -> None:
    """This computer's backend settings, copied into the project's record."""
    if not home_db.is_file():
        return
    src = sqlite3.connect(home_db)
    try:
        rows = [(k, v) for k, v in src.execute("SELECT key, value FROM settings")
                if _machine(k)]
    except sqlite3.Error:
        rows = []
    finally:
        src.close()
    dst = sqlite3.connect(record)
    try:
        with dst:
            dst.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", rows)
    finally:
        dst.close()


def _rebase(folder: Path) -> None:
    """A folder that MOVED since it was saved: its manuscripts moved with
    it, so the paths the record holds are re-pointed at where they are now."""
    m = read(folder) or {}
    was = m.get("path") or ""
    now = str(folder)
    if not was or was == now:
        return
    con = sqlite3.connect(folder / RECORD)
    try:
        with con:
            for table, col in (("worlds", "source_folder"),
                               ("works", "source_path")):
                for rowid, val in con.execute(
                        f"SELECT rowid, {col} FROM {table} "
                        f"WHERE {col} IS NOT NULL").fetchall():
                    if val == was or val.startswith(was + os.sep) \
                            or val.startswith(was + "/"):
                        con.execute(f"UPDATE {table} SET {col}=? WHERE rowid=?",
                                    (now + val[len(was):], rowid))
    finally:
        con.close()
    m["path"] = now
    (folder / MANIFEST).write_text(json.dumps(m, indent=1), encoding="utf-8")


# --- saving ------------------------------------------------------------

def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def check_destination(dest: Path, world_name: str) -> None:
    """Refuse a destination that would damage something or be misread."""
    from . import web
    if not dest.is_absolute():
        raise ProjectError("Give the folder's full path.")
    for owned, what in ((web.MANUSCRIPTS_DIR, "the manuscripts folder"),
                        (web.PORTRAITS_DIR, "the portraits folder"),
                        (web.EXPORT_DIR, "the website output folder"),
                        (db.DB_PATH.parent / "backups", "the backups folder")):
        if _inside(dest, owned):
            raise ProjectError(f"Choose a folder outside {what}.")
    if dest.is_file():
        raise ProjectError("That path is a file.")
    if dest.is_dir() and any(dest.iterdir()):
        m = read(dest)
        if m is None:
            raise ProjectError("That folder is not empty and is not a "
                               "Wikimatica project.")
        if m["world"] != world_name:
            raise ProjectError(f"That folder is the project for {m['world']}.")


def save(con: sqlite3.Connection, world_id: int, dest) -> dict:
    """Write `world_id` out as a project folder. Returns its manifest.

    The live record is read, never written. A folder that already holds this
    world's project is replaced; anything else in the way is refused."""
    from . import infobox, publish, search, web
    from .routers import library
    world = con.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
    if world is None:
        raise ProjectError("No such world.")
    dest = Path(str(dest).strip().strip('"')).expanduser()
    check_destination(dest, world["name"])
    dest.mkdir(parents=True, exist_ok=True)

    # 1. The record: a whole copy, then everything that is not this world
    #    removed from the copy.
    con.commit()
    tmp = dest / (RECORD + ".new")
    for stale in (tmp, Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm")):
        if stale.exists():
            stale.unlink()
    src = sqlite3.connect(db.DB_PATH)
    out = sqlite3.connect(tmp)
    try:
        with out:
            src.backup(out)
    finally:
        src.close()
        out.close()
    pc = sqlite3.connect(tmp)
    pc.row_factory = sqlite3.Row
    pc.create_function("WM_WORDS", 1, db.word_count, deterministic=True)
    pc.execute("PRAGMA foreign_keys = ON")
    try:
        others = [r["id"] for r in pc.execute(
            "SELECT id FROM worlds WHERE id != ?", (world_id,)).fetchall()]
        for other in others:
            library.remove_world_rows(pc, other)
        gone = set(others)
        for (key,) in pc.execute("SELECT key FROM settings").fetchall():
            tail = re.search(r"[:_](\d+)$", key)
            if _machine(key) or (tail and int(tail.group(1)) in gone):
                pc.execute("DELETE FROM settings WHERE key=?", (key,))
        # Manuscripts Wikimatica kept in its own folder travel with the
        # project; ones linked from elsewhere stay where they are.
        moved = ""
        sf = world["source_folder"] or ""
        if sf and Path(sf).is_dir() and _inside(Path(sf), web.MANUSCRIPTS_DIR):
            target = dest / "manuscripts" / Path(sf).name
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(sf, target)
            moved = str(target)
            pc.execute("UPDATE worlds SET source_folder=? WHERE id=?",
                       (moved, world_id))
            for r in pc.execute(
                    "SELECT k.id, k.source_path FROM works k JOIN stories s "
                    "ON s.id=k.story_id WHERE s.world_id=? AND "
                    "k.source_path IS NOT NULL", (world_id,)).fetchall():
                val = r["source_path"]
                if _inside(Path(val), Path(sf)):
                    pc.execute("UPDATE works SET source_path=? WHERE id=?",
                               (moved + val[len(sf):], r["id"]))
        pc.commit()
        search._rebuild(pc)
        pc.commit()
        counts = {
            "chapters": pc.execute("SELECT COUNT(*) FROM chapters").fetchone()[0],
            "entities": pc.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
            "facts": pc.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
            "articles": pc.execute(
                "SELECT COUNT(*) FROM pages WHERE kind != 'stub'").fetchone()[0],
        }
        eids = [r["id"] for r in pc.execute("SELECT id FROM entities").fetchall()]
        pc.execute("PRAGMA journal_mode = DELETE")
        pc.execute("VACUUM")
    finally:
        pc.close()
    for side in ("-wal", "-shm"):
        for base in (tmp, dest / RECORD):
            p = Path(str(base) + side)
            if p.exists():
                p.unlink()
    os.replace(tmp, dest / RECORD)

    # 2. Artwork.
    pdir = dest / "portraits"
    if pdir.is_dir():
        shutil.rmtree(pdir)
    pdir.mkdir()
    portraits = 0
    for eid in eids:
        for pid in infobox.portrait_ids(eid):
            f = infobox.portrait_path(eid, pid)
            if f and f.is_file():
                shutil.copy2(f, pdir / f.name)
                portraits += 1

    # 3. The built website, if there is one.
    site = publish.output_dir(dict(world))
    wdir = dest / "website"
    if wdir.is_dir():
        shutil.rmtree(wdir)
    if site.is_dir():
        shutil.copytree(site, wdir / site.name)

    manifest = {"format": FORMAT, "app": __version__, "world": world["name"],
                "world_id": world_id, "saved_at": time.time(),
                "path": str(dest), "counts": {**counts, "portraits": portraits},
                "manuscripts": "copied" if moved else (
                    "linked" if sf else "none")}
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=1),
                                 encoding="utf-8")
    register(dest)
    return manifest


# --- cleaning keys & importing back to the Library ---------------------

def strip_keys(folder) -> int:
    """Remove this computer's backend settings and keys from a closed project
    folder's record. Returns how many setting rows were removed."""
    folder = Path(str(folder).strip().strip('"')).expanduser()
    if read(folder) is None:
        raise ProjectError("That folder is not a Wikimatica project.")
    if ACTIVE is not None and folder.resolve() == ACTIVE.resolve():
        raise ProjectError("Close the project before stripping keys from it, "
                           "or save a fresh copy from World settings.")
    con = sqlite3.connect(folder / RECORD)
    removed = 0
    try:
        with con:
            for (key,) in con.execute("SELECT key FROM settings").fetchall():
                if _machine(key):
                    con.execute("DELETE FROM settings WHERE key=?", (key,))
                    removed += 1
        con.execute("VACUUM")
    finally:
        con.close()
    return removed


def _unique_world_name(con: sqlite3.Connection, base: str) -> str:
    known = {r[0].lower() for r in con.execute("SELECT name FROM worlds")}
    if base.lower() not in known:
        return base
    cand = f"{base} (imported)"
    n = 2
    while cand.lower() in known:
        cand = f"{base} (imported {n})"
        n += 1
    return cand


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


def _cols(con: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()]


def import_into_library(con: sqlite3.Connection, folder,
                        *, new_name: str = "") -> dict:
    """Copy a project folder's world into the open Library record under fresh
    IDs. Refuses while a project is open, and never overwrites an existing
    world."""
    from . import infobox, mentions, pages, search, web
    if ACTIVE is not None:
        raise ProjectError("Close the open project first, then import from "
                           "the Library.")
    folder = Path(str(folder).strip().strip('"')).expanduser()
    if read(folder) is None:
        raise ProjectError("That folder is not a Wikimatica project.")

    src = sqlite3.connect(folder / RECORD)
    src.row_factory = sqlite3.Row
    try:
        w = src.execute("SELECT * FROM worlds ORDER BY id LIMIT 1").fetchone()
        if w is None:
            raise ProjectError("That project holds no world.")
        old_wid = w["id"]
        name = _unique_world_name(con, (new_name or w["name"]).strip() or w["name"])

        def common(table: str) -> list[str]:
            if not _has_table(src, table) or not _has_table(con, table):
                return []
            sc = set(_cols(src, table))
            return [c for c in _cols(con, table) if c in sc]

        def copy_mapped(table: str, remap: dict[str, dict | int],
                        *, where: str = "", args: tuple = (),
                        keep_id: bool = True) -> dict[int, int]:
            cols = common(table)
            if not cols:
                return {}
            ins_cols = [c for c in cols if c != "id"] if keep_id else cols
            ph = ",".join("?" * len(ins_cols))
            sql = f"SELECT {', '.join(cols)} FROM {table}"
            if where:
                sql += f" WHERE {where}"
            id_map: dict[int, int] = {}
            for r in src.execute(sql, args).fetchall():
                row = dict(r)
                vals = []
                skip = False
                for c in ins_cols:
                    v = row[c]
                    if c in remap:
                        m = remap[c]
                        if isinstance(m, dict):
                            if v is not None:
                                if v not in m:
                                    skip = True
                                    break
                                v = m[v]
                        else:
                            v = m
                    vals.append(v)
                if skip:
                    continue
                cur = con.execute(
                    f"INSERT OR IGNORE INTO {table} ({', '.join(ins_cols)}) "
                    f"VALUES ({ph})", vals)
                if keep_id and "id" in row and cur.rowcount:
                    id_map[row["id"]] = cur.lastrowid
            return id_map

        # World
        wcols = [c for c in common("worlds") if c != "id"]
        wvals = [name if c == "name" else w[c] for c in wcols]
        new_wid = con.execute(
            f"INSERT INTO worlds ({', '.join(wcols)}) "
            f"VALUES ({','.join('?' * len(wcols))})", wvals).lastrowid

        story_map = copy_mapped("stories", {"world_id": new_wid},
                                where="world_id=?", args=(old_wid,))
        work_map = copy_mapped("works", {"story_id": story_map, "relation_to": None})
        # Patch work relation_to once all works exist
        if _has_table(src, "works") and "relation_to" in common("works"):
            for r in src.execute("SELECT id, relation_to FROM works "
                                 "WHERE relation_to IS NOT NULL"):
                if r["id"] in work_map and r["relation_to"] in work_map:
                    con.execute("UPDATE works SET relation_to=? WHERE id=?",
                                (work_map[r["relation_to"]], work_map[r["id"]]))

        chap_map = copy_mapped("chapters", {"work_id": work_map})
        ent_map = copy_mapped("entities", {"world_id": new_wid},
                              where="world_id=?", args=(old_wid,))
        alias_map = copy_mapped("aliases", {
            "entity_id": ent_map,
            "first_seen_chapter": chap_map,
            "last_seen_chapter": chap_map,
        })
        fact_map = copy_mapped("facts", {
            "entity_id": ent_map,
            "chapter_id": chap_map,
            "speaker_id": ent_map,
        })
        event_map = copy_mapped("events", {
            "world_id": new_wid,
            "chapter_id": chap_map,
        })
        rel_map = copy_mapped("relationships", {
            "entity_a": ent_map,
            "entity_b": ent_map,
            "directed_from": ent_map,
            "first_seen_chapter": chap_map,
            "as_of_chapter": chap_map,
        })
        copy_mapped("mentions", {"entity_id": ent_map, "chapter_id": chap_map},
                    keep_id=False)
        copy_mapped("pages", {"entity_id": ent_map}, keep_id=False)
        thread_map = copy_mapped("threads", {
            "world_id": new_wid,
            "story_id": story_map,
            "planted_chapter": chap_map,
            "resolved_chapter": chap_map,
        })
        group_map = copy_mapped("groups", {"world_id": new_wid},
                                where="world_id=?", args=(old_wid,))
        copy_mapped("group_members", {"group_id": group_map, "entity_id": ent_map},
                    keep_id=False)
        copy_mapped("entity_types", {"world_id": new_wid},
                    where="world_id=?", args=(old_wid,))
        for tbl in ("tombstones", "term_ignores", "rejections"):
            copy_mapped(tbl, {"world_id": new_wid},
                        where="world_id=?", args=(old_wid,),
                        keep_id="id" in common(tbl))

        # Sentences & citations
        sent_map = copy_mapped("sentences", {"source_id": chap_map},
                               where="source_kind='chapter'")
        target_maps = {
            "fact": fact_map, "event": event_map, "relationship": rel_map,
            "entity": ent_map, "alias": alias_map, "thread": thread_map,
        }
        ccols = common("citations")
        if ccols:
            ins_c = [c for c in ccols if c != "id"]
            ph = ",".join("?" * len(ins_c))
            for r in src.execute(f"SELECT {', '.join(ccols)} FROM citations"):
                row = dict(r)
                tmap = target_maps.get(row.get("target_kind"))
                if not tmap or row.get("target_id") not in tmap:
                    continue
                if row.get("sentence_id") not in sent_map:
                    continue
                if row.get("source_kind") == "chapter":
                    if row.get("source_id") not in chap_map:
                        continue
                    row["source_id"] = chap_map[row["source_id"]]
                row["target_id"] = tmap[row["target_id"]]
                row["sentence_id"] = sent_map[row["sentence_id"]]
                con.execute(
                    f"INSERT OR IGNORE INTO citations ({', '.join(ins_c)}) "
                    f"VALUES ({ph})", [row[c] for c in ins_c])

        # Notes
        ncols = common("notes")
        if ncols:
            ins_n = [c for c in ncols if c != "id"]
            ph = ",".join("?" * len(ins_n))
            for r in src.execute(f"SELECT {', '.join(ncols)} FROM notes "
                                 f"WHERE world_id=?", (old_wid,)):
                row = dict(r)
                row["world_id"] = new_wid
                tk = row.get("target_kind")
                if tk == "entity" and row.get("target_id") is not None:
                    if row["target_id"] not in ent_map:
                        continue
                    row["target_id"] = ent_map[row["target_id"]]
                elif tk == "chapter" and row.get("target_id") is not None:
                    if row["target_id"] not in chap_map:
                        continue
                    row["target_id"] = chap_map[row["target_id"]]
                con.execute(
                    f"INSERT INTO notes ({', '.join(ins_n)}) VALUES ({ph})",
                    [row[c] for c in ins_n])

        # Lazy tables: section_owned, infobox_views, name_rulings, entity_separate
        if _has_table(src, "section_owned"):
            pages._owned_table(con)
            copy_mapped("section_owned", {"entity_id": ent_map}, keep_id=False)
        if _has_table(src, "infobox_views"):
            con.execute(infobox.TABLE)
            for r in src.execute("SELECT entity_id, data FROM infobox_views"):
                if r["entity_id"] not in ent_map:
                    continue
                try:
                    doc = json.loads(r["data"])
                    for v in doc.get("views", []):
                        v["relationships"] = [rel_map[x] for x in v.get("relationships", [])
                                              if x in rel_map]
                    raw = json.dumps(doc)
                except Exception:
                    raw = r["data"]
                con.execute(
                    "INSERT OR REPLACE INTO infobox_views (entity_id, data) "
                    "VALUES (?, ?)", (ent_map[r["entity_id"]], raw))
        if _has_table(src, "name_rulings"):
            con.execute(mentions.NAME_RULINGS)
            copy_mapped("name_rulings", {
                "world_id": new_wid, "chapter_id": chap_map, "entity_id": ent_map,
            }, where="world_id=?", args=(old_wid,), keep_id=False)
        if _has_table(src, "entity_separate"):
            con.execute(mentions.SEPARATE_TABLE)
            copy_mapped("entity_separate", {
                "world_id": new_wid, "a_id": ent_map, "b_id": ent_map,
            }, where="world_id=?", args=(old_wid,), keep_id=False)

        # World-scoped settings (never machine keys)
        for key, val in src.execute("SELECT key, value FROM settings").fetchall():
            if _machine(key):
                continue
            m = re.match(r"^(site|build|kinds_off|article|props|lab|words):(\d+)$", key)
            if m and int(m.group(2)) == old_wid:
                if m.group(1) in ("site", "article"):
                    data = json.loads(val)
                    if m.group(1) == "site":
                        cutoff = data.get("cutoff_chapter_id")
                        if cutoff is not None:
                            # An orphaned cutoff must still block publication.
                            data["cutoff_chapter_id"] = (chap_map.get(cutoff, -1)
                                                         if type(cutoff) is int else -1)
                        data["pinned"] = [ent_map[i] for i in data.get("pinned", [])
                                          if i in ent_map]
                    field = "slugs" if m.group(1) == "site" else "articles"
                    old = data.get(field, {})
                    data[field] = {str(new): old[str(i)] for i, new in ent_map.items()
                                   if str(i) in old}
                    val = json.dumps(data)
                con.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (f"{m.group(1)}:{new_wid}", val))
        con.commit()
    finally:
        src.close()

    # Portraits: copy and remap entity id prefix
    portraits = 0
    pdir = folder / "portraits"
    if pdir.is_dir():
        web.PORTRAITS_DIR.mkdir(parents=True, exist_ok=True)
        for f in pdir.iterdir():
            if not f.is_file():
                continue
            m = re.match(r"^(\d+)((?:_\d+|__[^.]+)?\.[^.]+)$", f.name)
            if not m:
                continue
            old_eid = int(m.group(1))
            if old_eid in ent_map:
                shutil.copy2(f, web.PORTRAITS_DIR / f"{ent_map[old_eid]}{m.group(2)}")
                portraits += 1

    try:
        search._rebuild(con)
        con.commit()
    except Exception:
        pass

    return {
        "world_id": new_wid, "world": name,
        "chapters": len(chap_map), "entities": len(ent_map),
        "facts": len(fact_map), "portraits": portraits,
    }
