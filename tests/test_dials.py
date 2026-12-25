"""Every dial is declared, every profile states every dial (plan 11 and 9.5).

HIS RULE, plan 11.1: **every profile JSON states every dial. Omission is a
test failure, not a default.** Before this, `medium` stated 19 of them and
`max` stated 52, so what a profile actually did depended on a chain of
fallbacks nobody could read off the file — and "why did Balanced behave like
that" was answerable only by reading three modules.

AND THE OTHER HALF, 9.5: every dial is a visible control. A dial with no
declaration cannot be rendered, so it cannot be one.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

from wikimatica import dials, matrix, profiles  # noqa: E402

DECLARED = set(dials.NAMES)
TIER = {k for t in matrix.TIER_TABLE.values() for k in t}
# Resolved by `oversight.dials()` rather than by the matrix, so they are not
# in `matrix.DEFAULTS` and never should be — the level expands into them.
OVERSIGHT = {n for n in DECLARED
             if n.startswith("oversight") or n == "block_scope"}


# ------------------------------------------------- NOTHING REAL IS UNDECLARED
missing = (set(matrix.DEFAULTS) | TIER) - DECLARED
assert not missing, ("a dial the app resolves has no declaration, so no "
                     f"screen can show it: {sorted(missing)}")
# AND NOTHING DECLARED REACHES NOTHING. A control that reaches nothing is
# worse than no control: it tells a writer the app can do something it
# cannot. Five of the plan's own dial names were dropped for exactly this —
# `name_gate`, `kind_unsure`, `alias_speakers`, `split_nominate` and
# `finish_after_scan` are things the app DOES, by other means, and declaring
# a setting for them would have put five dead switches on the screen.
dead = DECLARED - set(matrix.DEFAULTS) - TIER - OVERSIGHT
assert not dead, f"a declared dial nothing resolves: {sorted(dead)}"
print(f"{len(DECLARED)} dials, each declared exactly where it is resolved OK")


# ------------------------------------------- AND NOTHING RESOLVED IS UNSETTABLE
# THE FOURTH HALF, and the one that had no test (2026-09-05). A dial declared
# in `dials.TABLE` and defaulted in `matrix.DEFAULTS` but MISSING from
# `profiles.SETTABLE` is silently dropped by `profiles._load_file` - so it can
# be written into all nine profile files, rendered on Settings, and still be
# unsettable by any of them. The block below asserts every profile STATES
# every settable dial, and it cannot see this: a dial outside SETTABLE is
# outside the set it iterates.
#
# It has cost three separate builds: the six cost dials (`citation_batch`,
# `sweep_batch`, `payoff_batch`, `think`, `empty_reask`, `words_per_thread`),
# then `known_facts`, then `verify_batch`. Every one was found by hand, and
# `known_facts: full` was unreachable from every profile in the app for as
# long as the dial existed.
#
# GUARANTEES ARE THE ONE EXEMPTION, and they are exempt BY NAME rather than by
# a rule, so adding one is a deliberate act. `quote_gate` decides what ENTERS
# the record; a profile that could open it could put an unbacked claim on the
# record, which is the one thing this rebuild is for. The tier moves it.
GUARANTEES = {"quote_gate"}
unsettable = ((set(matrix.DEFAULTS) | TIER)
              - set(profiles.SETTABLE) - OVERSIGHT - GUARANTEES)
assert not unsettable, (
    "a dial the app resolves that NO profile can set - add it to "
    f"`profiles.SETTABLE`, or to GUARANTEES here if it is deliberate: "
    f"{sorted(unsettable)}")
print(f"every resolved dial but {sorted(GUARANTEES)} is settable by a "
      "profile OK")


# ---------------------------------------------------- EVERY ONE READS AS ENGLISH
for d in dials.TABLE:
    assert d.label and d.label[0].isupper(), d.name
    assert d.help.endswith("."), (d.name, d.help)
    assert d.area in dials.AREA_KEYS, (d.name, d.area)
    # TWO OR THREE WORDS, ALWAYS (his rule, 2026-09-03). This used to forbid a
    # label that restates the column name, on the reasoning that "Payoff
    # reach" teaches nobody anything. His rule beats that: where the terse
    # name IS the column name humanised, "Type check" is simply what a type
    # check is called, and inventing a longer label to avoid the collision
    # would be writing for the test. Only where the column name explains
    # nothing does the label depart from it — `lore_reach` is "Vague
    # subjects", `payoff_reach` is "Payoff search".
    assert 1 <= len(d.label.split()) <= 3, (d.name, d.label)
    if isinstance(d.values, tuple):
        assert len(d.values) >= 2, d.name
assert len(dials.grouped()) == len(
    [k for k in dials.AREA_KEYS if dials.in_area(k)])
# THE SURFACE IS SMALLER THAN THE REACH, which is his UI philosophy made
# checkable: an ordinary writer meets a handful, a power user finds all 66.
plain = sum(len(g[3]) for g in dials.grouped(advanced=False))
assert 0 < plain < len(DECLARED) / 2, plain
print(f"every dial has a label and a line of help; {plain} of {len(DECLARED)} "
      "sit on the surface and the rest are a drawer away OK")


# ------------------------------------------------------- A VALUE IS CHECKED
assert dials.clean("granularity", "4") == 4
assert dials.clean("granularity", "99") is None, "outside the range is not a value"
assert dials.clean("granularity", "nonsense") is None
assert dials.clean("census_cap", "0.8") == 0.8
assert dials.clean("census_cap", "1.5") is None
assert dials.clean("cleanup", "full") == "full"
assert dials.clean("cleanup", "everything") is None, \
    "a value outside the vocabulary is refused rather than written"
# BLANK MEANS "SAY NOTHING", not zero. A dial cleared on a screen hands the
# decision back to the profile; writing 0 would pin it to a value the profile
# then cannot override, which is the trap `matrix.set_dial` already documents.
assert dials.clean("granularity", "") is None
assert dials.clean("granularity", None) is None
assert dials.clean("no_such_dial", "x") is None
print("a value outside a dial's vocabulary or range is refused, and blank "
      "hands the decision back OK")


# ------------------------------------ EVERY PROFILE STATES EVERY DIAL IT MAY
# `model` IS THE ONE DIAL A PROFILE MUST NOT BE MADE TO STATE. Its unset
# state is a real and distinct answer — "use whatever model this install is
# configured for" — and a shipped profile pinning one would override his
# choice on every world that selected it. A profile MAY name a model
# deliberately; plan 11.1's rule is about omission being invisible, and this
# omission means something.
#
# THE OVERSIGHT EXPANSIONS ARE THE SAME CASE, and filling them was a real
# regression before this exclusion existed: `oversight_bar`, `_protect`,
# `_audit` and the six per-kind bars are what the LEVEL expands into, so a
# profile that states them PINS them — and changing `oversight` from medium
# to high would then move nothing, because the expansion it is meant to
# drive is already nailed down. A profile states one of these only where it
# deliberately departs from its level, which is exactly what Everything does
# with its six 0.50 bars.
STATE_ANYWAY = {"model", "oversight_bar", "oversight_protect",
                "oversight_audit"} | {
    f"oversight_bar_{k}" for k in ("fact", "event", "relationship", "thread",
                                   "entity", "alias")}
SETTABLE = set(profiles.SETTABLE) - STATE_ANYWAY
gaps = {}
for p in profiles.all_profiles():
    stated = set(profiles.dials_of(p["key"]))
    unknown = stated - DECLARED
    assert not unknown, (p["key"], "names a dial that does not exist", unknown)
    silent = SETTABLE - stated
    if silent:
        gaps[p["key"]] = sorted(silent)
assert not gaps, (
    "plan 11.1: every profile states every dial. Omission is a test failure, "
    "not a default:\n  "
    + "\n  ".join(f"{k}: {len(v)} unstated — {', '.join(v[:6])}"
                  + ("…" if len(v) > 6 else "") for k, v in gaps.items()))
print(f"all {len(profiles.all_profiles())} profiles state every one of the "
      f"{len(SETTABLE)} dials they may set OK")


# ---------------------------------------------- AND WHAT THEY STATE IS VALID
bad = []
for p in profiles.all_profiles():
    for name, value in profiles.dials_of(p["key"]).items():
        if dials.clean(name, value) is None and value not in ("", None):
            bad.append(f"{p['key']}.{name} = {value!r}")
assert not bad, ("a profile states a value its dial does not accept:\n  "
                 + "\n  ".join(bad))
print("and every value they state is one its dial accepts OK")



# ------------------------------------------ AND EVERY ONE IS A REAL CONTROL
# Plan 9.5: every dial is a visible control, grouped by area, with the
# profile's value shown and a per-world override. A declaration nothing
# renders is the same dead-end as a route with no button.
import tempfile as _tf  # noqa: E402

from wikimatica import web as _web  # noqa: E402

_web.PORTRAITS_DIR = Path(_tf.mkdtemp())
profiles.USER_DIR = Path(_tf.mkdtemp())

from wikimatica import matrix as _matrix  # noqa: E402

_con = db.connect()
_matrix.seed_calls(_con)
_con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
_con.commit()
_con.close()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

_c = TestClient(app)
_page = _c.get("/world/1/settings/dials")
assert _page.status_code == 200, _page.status_code
_body = _page.text[_page.text.index('<div class="page-head">'):]
_everyday = _body.count('class="dial-row"')
_all = _c.get("/world/1/settings/dials?advanced=1").text
_all = _all[_all.index('<div class="page-head">'):]
# HIS UI PHILOSOPHY, MADE CHECKABLE: the page opens on what an ordinary
# writer might change and everything else is one press away. Not two modes,
# and not a compromise — the default wins the surface, the power user wins
# the reach.
assert _everyday == len([d for d in dials.TABLE if not d.advanced]), _everyday
assert _all.count('class="dial-row"') == len(dials.TABLE)
assert _everyday < _all.count('class="dial-row"')
# EVERY DIAL HAS A FIELD, so the form posts all of them and a cleared box
# genuinely clears — FastAPI hands an ABSENT field its default, so "blank
# means clear" only works if the form posted the field at all.
for d in dials.TABLE:
    assert f'name="dial_{d.name}"' in _all, d.name
print(f"{_everyday} settings on the surface, all {len(dials.TABLE)} one press "
      "away, and every one posts its own field OK")

# AND THE PAGE SAYS WHERE EACH VALUE CAME FROM. That is the whole point of a
# six-layer matrix — "why did this run behave that way" is meant to be a
# lookup — and the trail was stored and shown nowhere until now.
#
# NO SOURCE LINE UNDER EVERY CONTROL (his note 2026-09-03). Sixty-five rows
# reading "Profile" underneath told him nothing; the one that is NOT the
# profile is the whole point, so a control that differs says so in colour and
# the word moved to the hover. `profile_file` and `tier:strict` are the
# matrix's own layer names and never reach the screen either way.
assert "dial-from" not in _body, "the source line must be gone, not restyled"
assert 'class="dial-ctl' in _body
assert "profile_file" not in _body and "tier:strict" not in _body
assert 'title="Profile"' in _body, "the word is on the hover"

_saved = _c.post("/world/1/settings/dials",
                 data={"dial_granularity": "2", "dial_cleanup": "full",
                       "dial_thread_cap": "", "dial_census_cap": "9"},
                 follow_redirects=False)
assert _saved.status_code == 303
_con = db.connect()
_stored = {r["name"]: r["value"] for r in _con.execute(
    "SELECT name, value FROM dials WHERE layer='profile'")}
_con.close()
assert _stored.get("granularity") == "2" and _stored.get("cleanup") == "full"
# A BLANK HANDS THE DIAL BACK rather than pinning it to nothing.
assert "thread_cap" not in _stored, _stored
# AND A VALUE THE DIAL DOES NOT ACCEPT IS DROPPED, not stored for the matrix
# to trip over later: 9 is not a ratio. A form is untrusted, and `dials.clean`
# is the one place that knows what each dial takes.
assert "census_cap" not in _stored, _stored
print("saving writes what is valid, clears what is blank, and refuses what "
      "the dial does not accept OK")

print("all dial tests passed")


# ----------------------------------- NO NUMBER IS HIDDEN (his rule 2026-09-03)
# *"Overview numbers need to be summaries, and all numbers need to be visible
# somewhere, no hidden numbers."* A toggle that conceals a count without
# saying how big it is hides one; the run log's own "N more steps" note is
# the shape this follows.
# COUNTED, NOT WRITTEN OUT. Every dial added since moved these numbers, and
# a test carrying the old pair fails on the addition rather than on the rule
# - which is that the toggle SAYS how many it hides.
_every = len(dials.TABLE)
_basic = len([d for d in dials.TABLE if not d.advanced])
assert f"{_basic}/{_every}" in _body, \
    f"the toggle must say how many settings it is hiding ({_basic}/{_every})"
assert f"{_every}/{_every}" in _all
print("the settings toggle says what is behind it OK")


# ------------------------------------------------- THE PROFILE NAMES ITSELF
# It rendered the KEY — `medium` — which is the internal word. `Balanced` is
# the one on the card, and the two vocabularies existing on purpose is
# exactly why that collision is a trap rather than a typo. And it explained
# nothing, on the page where every row says "Profile" as its source.
# SCOPED TO THE HEADER, because `medium` is also a legitimate VALUE of the
# oversight dial further down the page — asserting on the whole document
# would be asserting that a real setting is missing.
_head = _body[:_body.index("Save")]
assert ">medium<" not in _head, "the internal key must not reach the screen"
assert "Balanced" in _head, "the profile's own name does"
assert "A working wiki in one pass" in _head, \
    "and what it promises, because every row on this page defers to it"
# CHANGING IT IS THE TRAY'S SQUARE. This names it and links to the
# comparison rather than being a third profile control.
assert 'href="/profiles"' in _head
print("the profile is named as a writer knows it, and says what it promises "
      "OK")


# ------------------------------------------------------------- NO DEAD SPACE
# A grid row is as tall as its TALLEST box, so a three-row box beside a
# five-row one left two rows of nothing under it — and with nine boxes of
# unequal length that is most of the page. Multi-column packing puts each box
# in the shortest column, so the only vertical space is the gutter.
_css = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
        / "settings_dials.html").read_text(encoding="utf-8")
assert "columns:24rem auto" in _css, "the boxes must PACK, not sit on a grid"
assert "break-inside:avoid" in _css, \
    "or a box splits across the column boundary"
assert "grid-template-columns:repeat(auto-fit" not in _css
print("the boxes pack rather than sitting on a grid that pads them OK")


# ------------------------------- A CHANGED CONTROL SAYS SO, AND ONLY THAT ONE
# The signal is the exception, not the rule: one row differing from the
# profile is worth seeing, and sixty-five rows agreeing with it are not.
_con2 = db.connect()
_matrix.set_dial(_con2, "profile", profiles.active(_con2, 1), "second_pass",
                 "on" if profiles.dials_of(
                     profiles.active(_con2, 1)).get("second_pass") != "on"
                 else "off")
_con2.commit()
_con2.close()
_after = _c.get("/world/1/settings/dials").text
_after = _after[_after.index('<div class="page-head">'):]
assert _after.count("dial-ctl changed") == 1, \
    (_after.count("dial-ctl changed"), "exactly the overridden one")
# AND THE TRAIL IS STILL REACHABLE, on the hover, with the profile's own
# value beside it — but only where it DIFFERS. "Profile · profile says off"
# on a row showing `off` is the page reading itself aloud.
assert "profile says" in _after
import re as _re2  # noqa: E402
for _t in _re2.findall(r'class="dial-ctl"[^>]*title="([^"]*)"', _after):
    assert "profile says" not in _t, (_t, "unchanged rows restate themselves")
print("only a control that differs from the profile is marked, and the trail "
      "stays on the hover OK")
