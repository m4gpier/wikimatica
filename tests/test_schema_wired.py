"""Is the rebuilt schema WIRED UP? A guard, not a one-off sweep.

Seven things had been declared and never wired by 2026-09-03, and each was
found by accident while building something else:

  `citations.role`      written by nothing — the payoff/contradiction
                        vocabulary existed and every row said 'source'
  the contradiction     `continuity` wrote flags of one kind and `confidence`
  flag kind             read another, so the check never fired
  `cast_candidates`     `run_id` written and read by nothing, so a census run
                        could not say what it had done
  `uncontradicted`      a confidence signal that could never fire
  `search_terms`        a whole table: no shipped list, no reader (P7)
  `derivations`         a whole table: nothing ever inserted a row (P7)
  `events.voice`        the column, the queue's renderer and the reader all
                        existed; the event door never set it (this sweep)

The schema was written ahead of the code in one pass, so roughly one table in
eight and one column in twenty-five arrived with nothing on the other end. A
sweep finds them once. THIS fails the next one.

It cannot be exact — SQL here is built with f-strings and `TABLE[kind]`
lookups, and a column can be reached through `SELECT *` and `dict(row)` — so
every rule below is deliberately loose and every KNOWN gap is listed with the
reason it is allowed to stand. A new one is what fails.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import db_next

ROOT = Path(__file__).resolve().parent.parent / "wikimatica"
SRC = [p for p in list(ROOT.rglob("*.py")) + list((ROOT / "templates").rglob("*.html"))
       if p.name not in ("db_next.py", "db.py")]


def _sqlish(text: str) -> str:
    """Join string-concatenated SQL so a statement split across source lines
    is seen whole."""
    text = re.sub(r'"\s*\n\s*"', " ", text)
    text = re.sub(r"'\s*\n\s*'", " ", text)
    return re.sub(r"[ \t]+", " ", text)


BODY = _sqlish("\n".join(p.read_text(encoding="utf-8", errors="replace")
                         for p in SRC))
TABLES = re.findall(
    r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", db_next.SCHEMA, re.S)


# --------------------------------------------------------------------------
# WHAT IS KNOWINGLY NOT WIRED, and why. Anything not on these lists fails.
# --------------------------------------------------------------------------
# THE LAB (plan: "the shipped Opus benchmark and the run under test") is a
# designed feature nobody has built. Not a loose wire — an empty room.
UNBUILT_TABLES = {
    "lab_runs": "the Lab: designed, never built",
    "lab_scores": "the Lab: designed, never built",
    "lab_keep": "the Lab: designed, never built",
    # "Sections are rows. `pages` is assembled only when a plan finishes, so
    # it can never hold a half-written article." Also never built: `save_page`
    # writes `pages.html` whole, and only the snapshot and a cascade delete
    # name this table.
    "page_sections": "sections-as-rows: designed, never built",
}

# Columns the app never writes. Each is a decision, not an oversight.
UNWRITTEN = {
    # Dead: no code names either of these anywhere, in any form.
    "entities.shared_across_worlds": "no multi-world feature exists",
    "entities.important": "nothing marks an entity important",
    # ARMED 2026-09-03 for the four tables whose rows have more than one
    # machine-writable column — see `test_frozen_fields`. These two are the
    # remainder, and are deliberate: an alias and a fact each have ONE column
    # a machine can change, so pinning it and marking the row `authorial` are
    # the same act, and offering both would be two names for one thing.
    "facts.frozen_fields": "one writable column: the row badge already says it",
    "aliases.frozen_fields": "one writable column: the row badge already says it",
    # Provenance that stopped short. `entities.profile` and `aliases.profile`
    # came off this list on 2026-09-06: run 2 stamped `profile: ''` on every
    # row it made, and threading the scope through `new_entity` and the alias
    # door was part of that fix (`test_run2_fixes`).
    "pages.profile": "provenance gap: save_page takes no profile",
    # Notes are not sentence-split, so the three columns that record a split
    # have nothing to record.
    "notes.content_hash": "notes are not sentence-split",
    "notes.splitter_version": "notes are not sentence-split",
    "notes.sentences_built_at": "notes are not sentence-split",
    # Flags are listed newest-first by id, and no screen shows a flag's date.
    "flags.created_at": "no surface shows when a flag was raised",
}


def _writes() -> dict:
    """`{table: {columns}}` the app actually writes, plus a set of columns
    written through dynamic SQL against a table name it cannot see."""
    out: dict = {}
    for m in re.finditer(
            r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(\w+)\s*\(([^)]*)\)", BODY, re.I):
        out.setdefault(m.group(1).lower(), set()).update(
            c.strip().lower() for c in re.split(r"[,\s]+", m.group(2)) if c.strip())
    for m in re.finditer(r"UPDATE\s+(\w+)\s+SET\s+(.*?)(?:\bWHERE\b|\")",
                         BODY, re.I):
        out.setdefault(m.group(1).lower(), set()).update(
            c.lower() for c in re.findall(r"(\w+)\s*=", m.group(2)))
    dynamic: set = set()
    for m in re.finditer(r"UPDATE\s*\{[^}]*\}\s*SET\s+(.*?)(?:\bWHERE\b|\")",
                         BODY, re.I):
        dynamic |= {c.lower() for c in re.findall(r"(\w+)\s*=", m.group(1))}
    for m in re.finditer(
            r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s*\{[^}]*\}\s*\(([^)]*)\)",
            BODY, re.I):
        dynamic |= {c.strip().lower()
                    for c in re.split(r"[,\s]+", m.group(1)) if c.strip()}
    return out, dynamic


WRITES, DYNAMIC = _writes()


# --------------------------------------------------------- every table is used
dead = []
for table, _block in TABLES:
    if table in UNBUILT_TABLES:
        continue
    named = re.search(
        r"(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+[\"'\s]*%s\b" % re.escape(table),
        BODY, re.I)
    if not named:
        dead.append(table)
assert not dead, f"tables nothing touches: {dead}"
# ...and the unbuilt list stays honest: a table on it that HAS been built
# should come off, or the list becomes a place to hide things.
built = [t for t in UNBUILT_TABLES
         if re.search(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+%s\b" % t, BODY, re.I)]
assert not built, f"built after all, take them off the list: {built}"
print(f"all {len(TABLES) - len(UNBUILT_TABLES)} live tables are read or "
      f"written, and the {len(UNBUILT_TABLES)} unbuilt ones are still unbuilt "
      "OK")


# ------------------------------------------------------ every column is written
GENERATED = {"id"}
unwritten = []
for table, block in TABLES:
    if table in UNBUILT_TABLES:
        continue
    have = WRITES.get(table.lower(), set())
    if not have:
        continue
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith("--") or line.startswith(
                ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK", ")")):
            continue
        m = re.match(r"(\w+)\s+(INTEGER|TEXT|REAL|BLOB|NUMERIC)", line)
        if not m or m.group(1) in GENERATED:
            continue
        col = m.group(1)
        if col.lower() in have or col.lower() in DYNAMIC:
            continue
        if f"{table}.{col}" in UNWRITTEN:
            continue
        unwritten.append(f"{table}.{col}")
assert not unwritten, (
    "columns nothing writes — they will hold their default forever. Wire "
    f"them, or list them in UNWRITTEN with the reason: {unwritten}")
# The allow-list stays honest in the other direction too.
stale = [k for k in UNWRITTEN
         if k.split(".")[1].lower() in WRITES.get(k.split(".")[0], set())]
assert not stale, f"written after all, take them off UNWRITTEN: {stale}"
print(f"every column outside the {len(UNWRITTEN)} listed gaps is written by "
      "something OK")


# ------------------------------------- and the CHECK vocabularies are all used
# `citations.role` exactly: a column whose CHECK allows three values, where
# nothing ever wrote two of them.
unused = []
for table, block in TABLES:
    if table in UNBUILT_TABLES:
        continue
    for m in re.finditer(r"CHECK\((\w+) IN \(([^)]*)\)\)", block):
        for v in re.findall(r"'([^']+)'", m.group(2)):
            if not re.search(r"['\"]%s['\"]" % re.escape(v), BODY):
                unused.append(f"{table}.{m.group(1)}='{v}'")
assert not unused, (
    "a vocabulary the schema allows and the app never writes — the "
    f"`citations.role` defect, exactly: {unused}")
print("every value every CHECK allows is written somewhere OK")


# ------------------------------------------- THE ONE THIS SWEEP ITSELF FOUND
# `events.voice` and `events.speaker_id`: the column, the queue's renderer and
# `review.pending` all existed, and the event door never set either — so an
# event a character merely CLAIMED happened was recorded in the same ink as
# one the narration states.
from wikimatica import intake  # noqa: E402

import inspect  # noqa: E402

src = inspect.getsource(intake.take_events)
assert "_voice_for(" in src, "the event door must read the sentence for voice"
assert "voice, speaker_id" in src, "and write both columns"
print("the event door records whose account an event is, as the fact door "
      "does OK")

print("all schema-wiring tests passed")
