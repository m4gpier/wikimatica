"""The Model Lab's answer key, and sample runs scored against it.

`lab.py` shows what a model PRODUCED. This is the other half: what it should
have produced, so the Lab can say what it MISSED.

THE KEY is a list of entities, facts and relationships the author has
verified, over the opening N chapters. It is built from the rows he has
APPROVED (`from_record`), and it is stored where nothing that reads or
writes a chapter looks: settings key `lab:<world id>`, read by this module
and the Lab's routes only. A test fails if any other module names it. It is
keyed on NAMES, not ids, so a key made in one world scores another: export
it, import it there.

THREE MEASURES, never blended into one number:

    coverage    of what the key holds, how much was found
    accuracy    of what was made inside the key's chapters, how much the
                key holds. A row the key lacks is "not in the key", which
                is a wrong row or a key that is short. The Lab lists them.
    efficiency  calls, tokens and time, from the ledger

A SAMPLE RUN reads the opening N chapters with one model in a SANDBOX world:
a copy of those chapters' text and the world's own kinds, nothing else. The
real record is never touched. The sandbox is an ordinary world, so the scan
is the ordinary scan and what it made can be opened and read.

Nothing here asks a model anything. A sample run's scan does.
"""
from __future__ import annotations

import json
import sqlite3
import time

from . import mentions, nlp

FACT_MATCH = 0.6        # share of a key fact's content words a row must carry
ROW_MATCH = 0.8         # or: share of a row's own words the key fact holds
LIST_MAX = 40           # how many missed / unlisted rows a score carries
SECTIONS = ("entities", "names", "facts", "relationships")


def _key(world_id: int) -> str:
    return f"lab:{world_id}"


def _run_key(sandbox_id: int) -> str:
    return f"labrun:{sandbox_id}"


def _norm(name) -> str:
    """A name as it is compared: case, spacing and a leading article do not
    make a different name. Found live: `Marrow` was scored as a miss against
    the key's `the Marrow`."""
    n = " ".join(str(name or "").lower().split())
    for article in ("the ", "a ", "an "):
        if n.startswith(article) and len(n) > len(article):
            return n[len(article):]
    return n


def _text(value, limit: int = 400) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean(raw) -> dict:
    """A key from whatever was stored or uploaded. Anything malformed is
    dropped; nothing here raises on a bad file."""
    raw = raw if isinstance(raw, dict) else {}
    try:
        chapters = max(0, int(raw.get("chapters") or 0))
    except (TypeError, ValueError):
        chapters = 0
    out = {"chapters": chapters, "entities": [], "facts": [],
           "relationships": [], "made_at": raw.get("made_at") or 0}
    seen = set()
    for e in raw.get("entities") if isinstance(raw.get("entities"), list) else []:
        if not isinstance(e, dict) or not _norm(e.get("name")):
            continue
        if _norm(e["name"]) in seen:
            continue
        seen.add(_norm(e["name"]))
        aliases = [_text(a, 120) for a in (e.get("aliases") or [])
                   if isinstance(a, str) and _norm(a)]
        out["entities"].append({"name": _text(e["name"], 120),
                                "type": _text(e.get("type"), 60),
                                "aliases": aliases})
    for f in raw.get("facts") if isinstance(raw.get("facts"), list) else []:
        if (isinstance(f, dict) and _norm(f.get("entity")) in seen
                and _norm(f.get("statement"))):
            out["facts"].append({"entity": _text(f["entity"], 120),
                                 "statement": _text(f["statement"])})
    pairs = set()
    for r in (raw.get("relationships")
              if isinstance(raw.get("relationships"), list) else []):
        if not isinstance(r, dict):
            continue
        a, b = _norm(r.get("a")), _norm(r.get("b"))
        if a in seen and b in seen and a != b and (a, b) not in pairs:
            pairs.add((a, b))
            out["relationships"].append({"a": _text(r["a"], 120),
                                         "b": _text(r["b"], 120),
                                         "type": _text(r.get("type"), 60)})
    return out


def load(con: sqlite3.Connection, world_id: int) -> dict | None:
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_key(world_id),)).fetchone()
    if not row:
        return None
    try:
        return clean(json.loads(row["value"]))
    except (TypeError, ValueError):
        return None


def save(con: sqlite3.Connection, world_id: int, key: dict) -> dict:
    key = clean(key)
    key["made_at"] = key["made_at"] or time.time()
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_key(world_id), json.dumps(key)))
    con.commit()
    return key


def remove(con: sqlite3.Connection, world_id: int) -> None:
    con.execute("DELETE FROM settings WHERE key=?", (_key(world_id),))
    con.commit()


def sample_chapters(con: sqlite3.Connection, world_id: int, n: int) -> list[int]:
    """The opening `n` chapters in reading order; all of them for 0."""
    order = mentions.reading_order(con, world_id)
    return order[:n] if n and n > 0 else order


def from_record(con: sqlite3.Connection, world_id: int, chapters: int = 0) -> dict:
    """A key from what he has APPROVED: canon entities, their reliable other
    names, canon facts and canon relationships, inside the opening chapters.
    His approval is the verification; nothing unruled goes in."""
    scope = set(sample_chapters(con, world_id, chapters))
    ents = {}
    for e in con.execute(
            "SELECT id, name, type FROM entities WHERE world_id=? "
            "AND status='canon' ORDER BY name", (world_id,)).fetchall():
        if chapters and not con.execute(
                "SELECT 1 FROM mentions WHERE entity_id=? AND chapter_id IN (%s) "
                "LIMIT 1" % ",".join("?" * len(scope)),
                (e["id"], *scope)).fetchone():
            continue
        ents[e["id"]] = {"name": e["name"], "type": e["type"], "aliases": [
            a["alias"] for a in con.execute(
                "SELECT alias FROM aliases WHERE entity_id=? AND scope='always' "
                "AND status='canon' AND COALESCE(misspelling, 0)=0 ORDER BY alias",
                (e["id"],))]}
    facts = []
    for f in con.execute(
            "SELECT f.entity_id, f.statement, f.chapter_id FROM facts f "
            "JOIN entities e ON e.id=f.entity_id WHERE e.world_id=? "
            "AND f.status='canon' ORDER BY f.id", (world_id,)).fetchall():
        if f["entity_id"] in ents and (not chapters or f["chapter_id"] in scope):
            facts.append({"entity": ents[f["entity_id"]]["name"],
                          "statement": f["statement"]})
    rels = []
    for r in con.execute(
            "SELECT entity_a, entity_b, type FROM relationships "
            "WHERE status='canon' ORDER BY id").fetchall():
        if r["entity_a"] in ents and r["entity_b"] in ents:
            rels.append({"a": ents[r["entity_a"]]["name"],
                         "b": ents[r["entity_b"]]["name"], "type": r["type"]})
    return clean({"chapters": chapters, "entities": list(ents.values()),
                  "facts": facts, "relationships": rels,
                  "made_at": time.time()})


# --- scoring -----------------------------------------------------------

def _pct(part: int, whole: int):
    return round(100 * part / whole) if whole else None


def _section(found: int, total: int, matched: int, made: int,
             missed: list, extra: list) -> dict:
    return {"found": found, "total": total, "coverage": _pct(found, total),
            "matched": matched, "made": made, "accuracy": _pct(matched, made),
            "missed": missed[:LIST_MAX], "missed_n": len(missed),
            "extra": extra[:LIST_MAX], "extra_n": len(extra)}


def _same_fact(key_words: set, row_words: set) -> bool:
    """A row states a key fact when it carries most of the key's content
    words, OR when nearly all of its own are in the key: a key fact often
    holds two details ("chief pilot, a man past sixty") and a scan that
    records them as two rows has found it. Found live on the first scored
    run, where "is the ferryman" missed "is the Marrowgate ferryman"."""
    if not key_words or not row_words:
        return False
    both = len(key_words & row_words)
    if both / len(key_words) >= FACT_MATCH:
        return True
    return both / len(row_words) >= ROW_MATCH and both >= min(2, len(row_words))


def score(con: sqlite3.Connection, world_id: int, key: dict,
          model: str = "") -> dict:
    """`world_id`'s record against `key`. With `model`, only the rows that
    model made. Retired and flagged rows are not counted as made."""
    key = clean(key)
    scope = set(sample_chapters(con, world_id, key["chapters"]))
    live = "status NOT IN ('obsolete','flagged')"
    by_model = " AND origin='ai' AND model=?" if model else ""
    margs = (model,) if model else ()

    # Every name the record answers to, and which entity it means.
    ents = {e["id"]: e for e in con.execute(
        f"SELECT id, name, type FROM entities WHERE world_id=? AND {live}"
        + by_model, (world_id, *margs)).fetchall()}
    index: dict[str, int] = {}
    alias_of: dict[int, set] = {i: set() for i in ents}
    for i, e in ents.items():
        index.setdefault(_norm(e["name"]), i)
        alias_of[i].add(_norm(e["name"]))
    if ents:
        for a in con.execute(
                "SELECT entity_id, alias FROM aliases WHERE entity_id IN (%s) "
                "AND status NOT IN ('obsolete','flagged')"
                % ",".join("?" * len(ents)), tuple(ents)).fetchall():
            index.setdefault(_norm(a["alias"]), a["entity_id"])
            alias_of[a["entity_id"]].add(_norm(a["alias"]))

    # ENTITIES. Found: the key's name, or one of its other names, is known.
    resolved: dict[str, int] = {}
    missed, type_right = [], 0
    for ke in key["entities"]:
        hit = next((index[n] for n in [_norm(ke["name"])]
                    + [_norm(a) for a in ke["aliases"]] if n in index), None)
        if hit is None:
            missed.append(ke["name"])
            continue
        resolved[_norm(ke["name"])] = hit
        if ke["type"] and ents[hit]["type"] == ke["type"]:
            type_right += 1
    in_scope = []
    for i in ents:
        if not key["chapters"] or (scope and con.execute(
                "SELECT 1 FROM mentions WHERE entity_id=? AND chapter_id IN (%s) "
                "LIMIT 1" % ",".join("?" * len(scope)), (i, *scope)).fetchone()):
            in_scope.append(i)
    keyed = set(resolved.values())
    extra = [ents[i]["name"] for i in in_scope if i not in keyed]
    out = {"entities": _section(len(resolved), len(key["entities"]),
                                len([i for i in in_scope if i in keyed]),
                                len(in_scope), missed, extra)}
    out["entities"]["type_right"] = type_right
    out["entities"]["typed"] = len([k for k in key["entities"]
                                    if k["type"] and _norm(k["name"]) in resolved])

    # NAMES. Each other name the key gives an entity: on the right entity,
    # on a different one, or nowhere.
    right, wrong, absent = 0, [], []
    for ke in key["entities"]:
        owner = resolved.get(_norm(ke["name"]))
        for a in ke["aliases"]:
            n = _norm(a)
            if owner is not None and n in alias_of[owner]:
                right += 1
            elif n in index:
                wrong.append(f"{a} → {ents[index[n]]['name']}, "
                             f"not {ke['name']}")
            else:
                absent.append(f"{a} ({ke['name']})")
    total_names = right + len(wrong) + len(absent)
    out["names"] = _section(right, total_names, right, right + len(wrong),
                            absent, wrong)

    # FACTS. A key fact is found when a row on the same entity carries most
    # of its content words; the entity's own names are not evidence.
    rows_by: dict[int, list] = {}
    for i in keyed:
        own = set()
        for n in alias_of[i]:
            own |= nlp.content_words(n)
        rows_by[i] = [
            {"statement": f["statement"],
             "words": nlp.content_words(f["statement"]) - own,
             "in_scope": not key["chapters"] or f["chapter_id"] in scope,
             "hit": False, "own": own}
            for f in con.execute(
                f"SELECT statement, chapter_id FROM facts WHERE entity_id=? "
                f"AND {live}" + by_model, (i, *margs)).fetchall()]
    found_f, missed_f = 0, []
    for kf in key["facts"]:
        owner = resolved.get(_norm(kf["entity"]))
        rows = rows_by.get(owner, [])
        own = rows[0]["own"] if rows else set()
        kw = nlp.content_words(kf["statement"]) - own
        hits = [r for r in rows if _same_fact(kw, r["words"])]
        if hits:
            found_f += 1
            for r in hits:
                r["hit"] = True
        else:
            missed_f.append(kf["statement"])
    scoped = [r for rows in rows_by.values() for r in rows if r["in_scope"]]
    out["facts"] = _section(found_f, len(key["facts"]),
                            len([r for r in scoped if r["hit"]]), len(scoped),
                            missed_f,
                            [r["statement"] for r in scoped if not r["hit"]])

    # RELATIONSHIPS. The pair is what is found; the type is counted apart.
    pairs: dict[frozenset, set] = {}
    if ents:
        for r in con.execute(
                f"SELECT entity_a, entity_b, type FROM relationships WHERE {live}"
                + by_model + " AND entity_a IN (%s)" % ",".join("?" * len(ents)),
                (*margs, *ents)).fetchall():
            if r["entity_b"] in ents:
                pairs.setdefault(frozenset((r["entity_a"], r["entity_b"])),
                                 set()).add(r["type"] or "")
    found_r, type_r, missed_r, key_pairs = 0, 0, [], set()
    for kr in key["relationships"]:
        a, b = resolved.get(_norm(kr["a"])), resolved.get(_norm(kr["b"]))
        pair = frozenset((a, b)) if a is not None and b is not None else None
        if pair and pair in pairs:
            found_r += 1
            key_pairs.add(pair)
            if kr["type"] and kr["type"] in pairs[pair]:
                type_r += 1
        else:
            missed_r.append(f"{kr['a']} · {kr['b']}")
    among = [p for p in pairs if p <= keyed]
    out["relationships"] = _section(
        found_r, len(key["relationships"]),
        len([p for p in among if p in key_pairs]), len(among), missed_r,
        [" · ".join(sorted(ents[i]["name"] for i in p))
         for p in among if p not in key_pairs])
    out["relationships"]["type_right"] = type_r

    # EFFICIENCY, from the ledger.
    led = con.execute(
        "SELECT COUNT(*) calls, COALESCE(SUM(input_tokens),0) tin, "
        "COALESCE(SUM(output_tokens),0) tout, COALESCE(SUM(seconds),0) secs "
        "FROM token_log WHERE world_id=?" + (" AND model=?" if model else ""),
        (world_id, *margs)).fetchone()
    out["efficiency"] = dict(led)
    out["chapters"] = len(scope)
    return out


# --- sample runs -------------------------------------------------------

def _copy_row(con, table: str, row, **changes) -> int:
    cols = [c for c in row.keys() if c != "id"]
    vals = [changes.get(c, row[c]) for c in cols]
    cur = con.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join('?' * len(cols))})", vals)
    return cur.lastrowid


def make_sandbox(con: sqlite3.Connection, world_id: int, chapters: int,
                 model: str) -> int:
    """A new world holding the opening chapters' TEXT and the world's own
    kinds. No file is linked, so nothing re-reads the whole book into it."""
    world = con.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
    if world is None:
        raise ValueError("no such world")
    keep = sample_chapters(con, world_id, chapters)
    if not keep:
        raise ValueError("This world has no chapters to read.")
    n = 1 + len(samples(con, world_id))
    name = f"{world['name']} · Lab {n}"
    while con.execute("SELECT 1 FROM worlds WHERE name=?", (name,)).fetchone():
        n += 1
        name = f"{world['name']} · Lab {n}"
    sandbox = _copy_row(con, "worlds", world, name=name, source_folder=None,
                        created_at=time.time())
    marks = ",".join("?" * len(keep))
    works_done: dict[int, int] = {}
    stories_done: dict[int, int] = {}
    for ch in con.execute(f"SELECT * FROM chapters WHERE id IN ({marks}) "
                          "ORDER BY id", keep).fetchall():
        if ch["work_id"] not in works_done:
            work = con.execute("SELECT * FROM works WHERE id=?",
                               (ch["work_id"],)).fetchone()
            if work["story_id"] not in stories_done:
                story = con.execute("SELECT * FROM stories WHERE id=?",
                                    (work["story_id"],)).fetchone()
                stories_done[story["id"]] = _copy_row(
                    con, "stories", story, world_id=sandbox,
                    time_base_chapter=None)
            works_done[work["id"]] = _copy_row(
                con, "works", work, story_id=stories_done[work["story_id"]],
                source_path=None, relation="", relation_to=None,
                relation_at="")
        _copy_row(con, "chapters", ch, work_id=works_done[ch["work_id"]],
                  last_extracted_hash=None, sentences_built_at=None,
                  splitter_version=None)
    for t in con.execute("SELECT * FROM entity_types WHERE world_id=?",
                         (world_id,)).fetchall():
        _copy_row(con, "entity_types", t, world_id=sandbox)
    for src, dst in ((f"kinds_off:{world_id}", f"kinds_off:{sandbox}"),
                     (f"active_profile:world:{world_id}",
                      f"active_profile:world:{sandbox}")):
        row = con.execute("SELECT value FROM settings WHERE key=?",
                          (src,)).fetchone()
        if row:
            con.execute("INSERT OR REPLACE INTO settings (key, value) "
                        "VALUES (?, ?)", (dst, row["value"]))
    con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (_run_key(sandbox), json.dumps(
                    {"of": world_id, "model": model, "chapters": len(keep),
                     "made_at": time.time(), "run_id": None})))
    con.commit()
    return sandbox


def start_sample(con: sqlite3.Connection, world_id: int, chapters: int,
                 model: str, launch) -> dict:
    """Make the sandbox and start its scan. `launch(sandbox_id, deltas)`
    returns the run id; if it raises, the sandbox is removed again."""
    from . import scan
    sandbox = make_sandbox(con, world_id, chapters, model)
    try:
        run_id = launch(sandbox, scan.deltas(con, sandbox))
    except Exception:
        delete_sample(con, world_id, sandbox, force=True)
        raise
    info = json.loads(con.execute("SELECT value FROM settings WHERE key=?",
                                  (_run_key(sandbox),)).fetchone()["value"])
    info["run_id"] = run_id
    con.execute("UPDATE settings SET value=? WHERE key=?",
                (json.dumps(info), _run_key(sandbox)))
    con.commit()
    return {"sandbox": sandbox, "run_id": run_id}


def samples(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """This world's sample runs, newest first, each with its run's status."""
    out = []
    for row in con.execute("SELECT key, value FROM settings "
                           "WHERE key LIKE 'labrun:%'").fetchall():
        try:
            info = json.loads(row["value"])
            sandbox = int(row["key"].split(":", 1)[1])
        except (ValueError, TypeError):
            continue
        if not isinstance(info, dict) or info.get("of") != world_id:
            continue
        w = con.execute("SELECT name FROM worlds WHERE id=?",
                        (sandbox,)).fetchone()
        if w is None:
            continue
        run = con.execute("SELECT status FROM runs WHERE id=?",
                          (info.get("run_id"),)).fetchone() \
            if info.get("run_id") else None
        out.append({"sandbox": sandbox, "name": w["name"],
                    "model": info.get("model") or "",
                    "chapters": info.get("chapters") or 0,
                    "made_at": info.get("made_at") or 0,
                    "run_id": info.get("run_id"),
                    "status": run["status"] if run else "not started"})
    out.sort(key=lambda s: -s["made_at"])
    return out


def delete_sample(con: sqlite3.Connection, world_id: int, sandbox: int,
                  force: bool = False) -> bool:
    """Remove a sample run's sandbox world. Only a world this module made
    for `world_id` can be removed here; a run still going is left alone."""
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_run_key(sandbox),)).fetchone()
    try:
        info = json.loads(row["value"]) if row else None
    except (TypeError, ValueError):
        info = None
    if not isinstance(info, dict) or info.get("of") != world_id:
        return False
    if not force and con.execute(
            "SELECT 1 FROM runs WHERE world_id=? AND status IN "
            "('running','stopping') LIMIT 1", (sandbox,)).fetchone():
        return False
    from . import search
    from .routers import library
    library.remove_world_rows(con, sandbox)
    con.execute("DELETE FROM settings WHERE key=?", (_run_key(sandbox),))
    con.commit()
    search._rebuild(con)
    return True
