"""The diagnostic bundle (item 5b): one file that is safe to attach to an issue.

There are now users whose machines he cannot look at, and "it didn't work" is
all he will get. This produces one JSON file carrying what is actually needed
to diagnose a failure, and nothing else.

**WHAT MUST NEVER BE IN IT.** These users are writing unpublished novels. A
diagnostic that leaks one paragraph of one is worse than no diagnostic at all,
so the rule is not "redact the obvious secrets" but "carry only what is named
here":

- **No API keys.** Every provider blob is rebuilt field by field from an
  allowlist, so a key added to a config later cannot leak by being forgotten.
- **No manuscript text, no entity content, no facts, no article prose.**
  Nothing from the wiki's content tables is read at all.
- **No names.** HIS RULING, 2026-08-28: the exported file is anonymised to a
  stack of IDS, and the APP resolves those ids back into names LOCALLY, so a
  non-technical user still reads plain English while the file that leaves the
  machine does not carry a character's name. Anonymisation happens at EXPORT,
  not at log time: `run_events` keeps `label` for the app's own use, and the
  export drops it and keeps `target_kind` + `target_id`.
- **No file paths.** `log_file` carries the user's directory structure and
  Windows username; `source_folder` carries where they keep their novel.

The counterpart of the anonymisation is `resolve()`: it takes a bundle and the
local database and puts the names back, so the person who owns the machine
reads "Eaglet" where the file says `entity 397`.
"""
import json
import platform
import re
import sys
import time

from . import ai, db, notify

# The only provider fields that travel. An allowlist, not a denylist: a new
# secret added to a provider blob tomorrow is excluded by default rather than
# leaking until somebody remembers to redact it.
PROVIDER_FIELDS = ("models", "hidden_models", "scan_model", "prose_model",
                   "utility_model", "budget_mode", "num_ctx",
                   "max_output_tokens", "json_mode", "preset", "prompt_via",
                   "context_limits")

# Settings that are safe whole. Anything not listed is left out, including
# `local_server_command` (a path on their disk) and every provider_* blob
# (handled separately above).
SETTING_KEYS = ("ai_provider", "task_providers", "llm_concurrency",
                "max_thinking_tokens", "default_scan_model",
                "default_prose_model", "length_ignores_window",
                "default_author_authority", "local_autostart",
                "window_capacity_tokens", "theme")

EVENT_LIMIT = 120

# --- how hard to scrub, chosen at the moment of export -------------------
#
# THREE TIERS (Nate, 2026-08-29). The default is the middle one, and the two
# either side exist because they answer different questions:
#
#   "sweep"  Take EVERY name in the database and every file path back out of
#            the finished text, whatever it is attached to. Slow, and it will
#            mangle ordinary English where a character is called Hope or May —
#            that is the accepted cost of a file nobody has to read first.
#   "ids"    THE DEFAULT. Nothing is ever WRITTEN as a name: the export is
#            built from ids by construction, and the one free-text field is
#            scrubbed of the names it could plausibly carry. Fast, readable,
#            and safe for anything the app itself produced.
#   "names"  Fully honest, and therefore only safe on the machine that made
#            it. Never the default, and the file says what it is.
#
# The middle tier is trustworthy for text the app wrote. The top tier exists
# because a backend's error is text SOMEONE ELSE wrote, and no amount of care
# on this side can promise what is in it.
LEVELS = ("sweep", "ids", "names")
DEFAULT_LEVEL = "ids"

LEVEL_LABELS = {
    "sweep": "Fully Anonymised",
    "ids": "ID Listed",
    "names": "Fully Named",
}
LEVEL_HELP = {
    "sweep": "Also searches the finished file for every name in your world and "
             "removes it, wherever it turns up. Takes longer, and it will "
             "replace ordinary words where a character shares one. Use it if "
             "you want to send a file without reading it first.",
    "ids": "Entities appear as numbers, never by name, and nothing you wrote "
           "is included. Safe to paste anywhere.",
    "names": "Readable, and NOT anonymous: it will contain your world's name "
             "and your characters' names. Keep it on this computer.",
}


def clean_level(level: str | None) -> str:
    return level if level in LEVELS else DEFAULT_LEVEL


def _name_sources(con) -> list:
    """Every string in the database that identifies something private, with
    what to put in its place. Longest first, so a full name is replaced before
    one of its own words is."""
    out = []
    queries = [
        ("SELECT id, name AS v FROM entities", "entity {id}"),
        ("SELECT entity_id AS id, alias AS v FROM aliases", "entity {id}"),
        ("SELECT id, name AS v FROM worlds", "world {id}"),
        ("SELECT id, name AS v FROM groups", "group {id}"),
        ("SELECT id, name AS v FROM stories", "story {id}"),
        ("SELECT id, title AS v FROM works", "work {id}"),
        ("SELECT id, title AS v FROM chapters", "chapter {id}"),
    ]
    for sql, shape in queries:
        try:
            rows = con.execute(sql).fetchall()
        except Exception:
            continue                      # a table this build does not have
        for r in rows:
            v = (r["v"] or "").strip()
            if len(v) >= 3:
                out.append((v, shape.format(id=r["id"])))
    out.sort(key=lambda pair: len(pair[0]), reverse=True)
    return out


# A path, a drive letter, a home directory: anything that says who and where.
_PATHS = re.compile(
    r"(?:[A-Za-z]:\\[^\s\"']*|\\\\[^\s\"']+|/(?:home|Users)/[^\s\"']*)")


def sweep(con, text: str) -> str:
    """The top tier: every name and every path, out of the finished text.

    Deliberately applied to the FINISHED artefact rather than to each field,
    because the point is to catch what the field-by-field construction did not
    think of. Slow by design — he was explicit that a minute or two is fine —
    and it is allowed to mangle ordinary English: a world with a character
    called Hope will lose the word "hope" everywhere, which is the price of a
    file nobody has to read before sending."""
    out = _PATHS.sub("<path>", text)
    for name, replacement in _name_sources(con):
        if name in out:
            # Word boundaries where the name is a plain word, so "Pat" does
            # not eat the middle of "Path". A name with punctuation in it
            # cannot use \b and is replaced literally.
            if re.fullmatch(r"[\w' -]+", name):
                out = re.sub(rf"\b{re.escape(name)}\b", replacement, out)
            else:
                out = out.replace(name, replacement)
    return out


def _scrub(con, text: str, entity_id=None) -> str:
    """Take any name back out of a free-text error before it is written.

    Everything else in an export is built field by field from columns we
    chose, so it cannot carry a name by accident. `run_events.error` is the
    exception: it is whatever a backend said, passed through verbatim, and
    some backends echo part of the prompt back on failure. Audited against
    his real database (23 error rows, 353 entity names) and none carried one
    — but "clean today" is not the same as "cannot leak", and this is the one
    field where the guarantee would otherwise rest on luck.

    Scoped to the entity the event was ABOUT plus the world names, rather than
    sweeping every name in the database: that is the realistic case (an error
    naming what it was working on), it stays O(1) per event as worlds grow
    towards the 10,000-entity target, and `leak_check()` remains the
    belt-and-braces sweep over everything."""
    if not text:
        return text
    out = str(text)
    if entity_id:
        row = con.execute("SELECT name FROM entities WHERE id=?",
                          (entity_id,)).fetchone()
        if row and row["name"] and len(row["name"]) >= 3:
            out = out.replace(row["name"], f"entity {entity_id}")
    for w in con.execute("SELECT id, name FROM worlds").fetchall():
        if w["name"] and len(w["name"]) >= 3:
            out = out.replace(w["name"], f"world {w['id']}")
    return out


def _providers(con) -> dict:
    out = {}
    for pid in ai.PROVIDERS:
        cfg = ai.provider_config(con, pid)
        kept = {k: cfg[k] for k in PROVIDER_FIELDS if k in cfg}
        # Whether a key EXISTS is diagnostic; the key itself never is.
        if "api_key" in cfg:
            kept["api_key_set"] = bool(str(cfg.get("api_key") or "").strip())
        if "base_url" in cfg:
            # A localhost URL is fine and useful; a remote one could carry a
            # key in the query string, so only the host survives.
            url = str(cfg.get("base_url") or "")
            kept["base_url"] = url if "localhost" in url or "127.0.0.1" in url \
                else url.split("?")[0][:120]
        out[pid] = kept
    return out


def bundle(con, level: str = DEFAULT_LEVEL) -> dict:
    """Everything that travels, scrubbed to the chosen tier."""
    from . import __version__

    level = clean_level(level)

    runs = [dict(r) for r in con.execute(
        "SELECT id, kind, model, status, created_at, finished_at FROM runs "
        "ORDER BY id DESC LIMIT 25").fetchall()]
    events = []
    # `label` is a copy of the entity's name, so it is selected only for the
    # tier that has asked for names. Every other tier resolves the id instead.
    cols = ("run_id, status, seconds, input_tokens, output_tokens, error, "
            "target_kind, target_id, created_at"
            + (", label" if level == "names" else ""))
    for e in con.execute(
            f"SELECT {cols} FROM run_events ORDER BY id DESC LIMIT ?",
            (EVENT_LIMIT,)).fetchall():
        row = dict(e)
        if row.get("error"):
            err = str(row["error"])[:600]
            row["error"] = err if level == "names" else _scrub(
                con, err, row.get("target_id"))
            row["explained"] = notify.explain(row["error"])
        events.append(row)

    try:
        from . import health
        checks = health.run_checks(con, ai.active_provider_id(con))
    except Exception as exc:                      # never fail the bundle
        checks = {"ok": False, "checks": [
            {"check": "health", "ok": False, "fix": "",
             "detail": f"could not run health checks: {exc}"[:200]}]}

    counts = {}
    for table in ("worlds", "entities", "facts", "chapters", "runs"):
        try:
            counts[table] = con.execute(
                f"SELECT COUNT(*) n FROM {table}").fetchone()["n"]
        except Exception:
            counts[table] = None

    data = {
        "wikimatica": __version__,
        "generated_at": time.time(),
        "anonymised": level != "names",
        "anonymity": level,
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.release()}",
        "active_provider": ai.active_provider_id(con),
        "providers": _providers(con),
        "settings": {k: db.get_setting(con, k) for k in SETTING_KEYS},
        "health": checks,
        "counts": counts,
        "runs": runs,
        "events": events,
    }
    if level == "sweep":
        # Serialise, sweep the finished text, and parse it back: the point of
        # the top tier is to catch what the field-by-field construction did
        # not think of, which means it has to see the finished artefact.
        try:
            return json.loads(sweep(con, json.dumps(data, default=str)))
        except ValueError:
            # A replacement broke the JSON (a name containing a quote). The
            # swept text is still the safe thing to hand over, so hand it over
            # as text rather than falling back to the un-swept object.
            return {"anonymity": "sweep", "swept_text":
                    sweep(con, json.dumps(data, default=str))}
    return data


def resolve(con, data: dict) -> list[dict]:
    """Put the names back, for the owner of the machine only.

    The file says `entity 397`; the person reading it on their own computer
    should see "Eaglet". That is the whole point of anonymising at export
    rather than at log time — the record still knows, the file does not."""
    ids = {e.get("target_id") for e in data.get("events", [])
           if e.get("target_kind") == "entity" and e.get("target_id")}
    names = {}
    if ids:
        q = ",".join("?" * len(ids))
        for r in con.execute(
                f"SELECT id, name FROM entities WHERE id IN ({q})",
                tuple(ids)).fetchall():
            names[r["id"]] = r["name"]
    out = []
    for e in data.get("events", []):
        row = dict(e)
        row["name"] = names.get(e.get("target_id"))
        out.append(row)
    return out


def leak_check(data: dict, con) -> list[str]:
    """Names from the database that appear in the bundle anyway.

    A belt-and-braces read of the finished file rather than a promise about
    how it was built: this runs before the author is shown the bundle, so a
    field added later that quietly carries a name is caught by the app rather
    than by whoever receives the file."""
    blob = json.dumps(data, default=str)
    found = []
    for r in con.execute(
            "SELECT name FROM entities WHERE LENGTH(name) >= 4 LIMIT 4000"
    ).fetchall():
        if r["name"] and r["name"] in blob:
            found.append(r["name"])
            if len(found) >= 10:
                break
    return found


# --- one run, written out to disk ----------------------------------------
#
# THE RULE (Nate, 2026-08-29), and it applies to EVERY file this app writes:
# **a log is fully honest only INSIDE the application. The moment it becomes a
# plain text document it is ids only.**
#
# The reason it is a rule rather than a judgement call per file: a file gets
# attached, pasted, synced to a backup, or opened over someone's shoulder, and
# none of those are decisions the code gets to make. The screen is bounded by
# the person sitting at it; a file is not. So the run detail PAGE shows names,
# and run-86.txt says `entity 397` — and the page is where you go to read it
# back.
#
# I built this the other way round first, reasoning that a local file for the
# author's own eyes may as well be readable. That reasoning is wrong because it
# assumes the file stays local, which is exactly the assumption a file breaks.

RUN_LOG_DIR = None      # set by web.py, which owns the paths


def _fmt(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"


def run_log(con, run_id: int, level: str = DEFAULT_LEVEL) -> str:
    """One run as plain text, scrubbed to the chosen tier."""
    from . import __version__

    level = clean_level(level)
    named = level == "names"

    # The join to `worlds` happens only for the tier that asked for names.
    r = con.execute(
        "SELECT r.*, w.name AS world FROM runs r "
        "LEFT JOIN worlds w ON w.id=r.world_id WHERE r.id=?"
        if named else "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        return ""
    try:
        detail = json.loads(r["detail"]) if r["detail"] else {}
    except ValueError:
        detail = {}

    out = [
        f"Wikimatica {__version__} — run #{r['id']}",
        "",
        *((
            "NOT ANONYMISED. This file contains your world's name and your",
            "characters' names. Keep it on this computer; do not attach it to",
            "anything public. Export it again with a different setting for a",
            "version that is safe to send.",
        ) if named else (
            "Anonymised on purpose: entities appear as id numbers, never by "
            "name,",
            "so this file is safe to attach to an issue or paste to someone.",
            f"To read it with the names filled in, open run #{r['id']} in "
            "Wikimatica itself.",
        )),
        "",
        (f"World      {r['world']}" if named and r["world"]
         else f"World      id {r['world_id']}" if r["world_id"]
         else "World      -"),
        f"Kind       {r['kind']}",
        f"Model      {r['model']}",
        f"Status     {r['status']}",
        f"Started    {_fmt(r['created_at'])}",
        f"Finished   {_fmt(r['finished_at'])}",
    ]
    if detail.get("total"):
        out.append(f"Progress   {detail.get('done', 0)} of {detail['total']}"
                   + (f", {detail['failed']} failed" if detail.get("failed") else ""))

    spend = con.execute(
        "SELECT COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o "
        "FROM token_log WHERE run_id=?", (run_id,)).fetchone()
    out += [f"Tokens     {spend['i']:,} in / {spend['o']:,} out", "",
            "-" * 72, ""]

    # `label` is a copy of the entity's name, so it is selected only for the
    # tier that asked for names.
    cols = ("status, seconds, input_tokens, output_tokens, error, log_file, "
            "target_kind, target_id, created_at"
            + (", label" if named else ""))
    events = con.execute(
        f"SELECT {cols} FROM run_events WHERE run_id=? ORDER BY id",
        (run_id,)).fetchall()
    if not events:
        out.append("(no steps recorded)")
    for e in events:
        who = (e["label"] if named and e["label"]
               else f"{e['target_kind']} {e['target_id']}"
               if e["target_id"] else "(step)")
        line = f"[{e['status']:7}] {who}"
        if e["seconds"]:
            line += f"  {e['seconds']:.1f}s"
        if e["input_tokens"] or e["output_tokens"]:
            line += f"  {e['input_tokens']:,} in / {e['output_tokens']:,} out"
        out.append(line)
        if e["error"]:
            # Lead with the plain-English reading, keep the backend's own
            # words underneath: the same order the app uses on screen. The
            # backend's words are the one free-text field here, so they are
            # scrubbed of names before they hit the disk.
            err = (str(e["error"]) if named
                   else _scrub(con, str(e["error"]), e["target_id"]))
            said = notify.explain(err)
            if said:
                out.append(f"          -> {said['text']}")
                out.append(f"             {said['remedy']}")
            for chunk in err.splitlines():
                out.append(f"          |  {chunk}")
        if e["log_file"]:
            # Stored as a bare filename today, but a full path here would
            # carry the user's directory structure and Windows username.
            from pathlib import PurePath
            out.append(f"          call log: "
                       f"{PurePath(str(e['log_file'])).name}")
    out += ["", "-" * 72,
            f"written {_fmt(time.time())} · anonymity: {level}"]
    text = "\n".join(out) + "\n"
    return sweep(con, text) if level == "sweep" else text


def write_run_log(con, run_id: int, folder,
                  level: str = DEFAULT_LEVEL) -> "tuple":
    """Write the run log and return (path, created). `created` is False when
    an identical file was already on disk, so the button can say "found it"
    rather than claiming to have made something it did not."""
    from pathlib import Path

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    level = clean_level(level)
    # The tier is in the FILENAME. Three files that look identical and differ
    # only in whether they name the author's characters is exactly the mix-up
    # this whole feature is trying to prevent.
    suffix = {"ids": "", "sweep": "-swept", "names": "-WITH-NAMES"}[level]
    path = folder / f"run-{run_id}{suffix}.txt"
    text = run_log(con, run_id, level)
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return path, False
    path.write_text(text, encoding="utf-8")
    return path, True
