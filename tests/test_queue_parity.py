"""The List Queue and the Card Queue do EVERYTHING the same.

His ruling, 2026-09-01: *"the List Queue and the One At A Time Queue (which we
should name in the UI as the 'Card Queue') need to be able to do EVERYTHING the
same, with the only feature locked in the list queue being bulk/group approval
and disapprovals."*

THE POINT OF THIS FILE IS THAT PARITY IS A STRUCTURE, NOT A PROMISE. A rule
that lives only in someone's head decays the first time one view gains a
control - and it decays invisibly, because each screen looks right on its own.
So `review.VERBS` and `review.OPTIONS` declare what a decision can be and
carry, `_queue_options.html` is the one implementation both views render, and
this walks the declaration against both templates.

Same move `test_db_next_schema.py` makes for dropped columns: a list plus a
test that fails when reality leaves it behind.

THE ONE EXEMPTION IS BULK, and it is exempt for a reason rather than by
oversight - ruling on a run of rows at once is what a LIST is, and a card has
nothing to select.
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp())
_db_iso.DB_PATH = _TMP / "next.db"
dn.DB_PATH = _TMP / "next.db"
dn.init()
_db_iso.init()

from wikimatica import review  # noqa: E402

T = Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
CARD = (T / "review_next.html").read_text(encoding="utf-8")
LIST = (T / "queue_all.html").read_text(encoding="utf-8")
DRAWER = (T / "_queue_options.html").read_text(encoding="utf-8")


# ------------------------------------------------- 1. ONE IMPLEMENTATION
for name, src in (("Card Queue", CARD), ("List Queue", LIST)):
    assert '{% include "_queue_options.html" %}' in src, \
        f"{name} must render the SHARED drawer, not its own copy"
    assert "wmQueueOptions(" in src, f"{name} must call it"
    assert "wmQueueChosen(" in src, \
        f"{name} must send what the drawer holds, or its controls do nothing"
print("both views render the one shared drawer OK")


# ------------------------------------------------- 2. EVERY VERB, BOTH VIEWS
for v in review.VERBS:
    key = v["key"]
    # A verb reaches a view through `data-a` (card) or `data-act` (list).
    assert re.search(rf'data-a="{key}"', CARD), \
        f"the Card Queue cannot {key}"
    assert re.search(rf'data-act="{key}"', LIST), \
        f"the List Queue cannot {key}"
# ...and the ONE thing the list keeps to itself.
assert "data-bulk=" in LIST, "the list must be able to rule on a run of rows"
assert "data-bulk=" not in CARD, \
    "bulk is the list's, and only because a card has nothing to select"
print(f"all {len(review.VERBS)} verbs are reachable in both views OK")


# ------------------------------------------------- 3. EVERY CONTROL, ONE PLACE
# Every control the declaration uses must be implemented in the shared drawer,
# and NEITHER view may hand-roll one - a bespoke `<select data-opt=` in a view
# is precisely how the two drift apart.
controls = {o["control"] for opts in review.OPTIONS.values() for o in opts}
for c in sorted(controls):
    assert f"'{c}'" in DRAWER, \
        f"the drawer declares the control {c!r} and does not render it"
for name, src in (("Card Queue", CARD), ("List Queue", LIST)):
    assert "data-opt=" not in src, \
        f"{name} hand-rolls an option control; it must come from the drawer"
print(f"all {len(controls)} control types live only in the shared drawer OK")


# ------------------------------------------------- 4. THE DECLARATION IS REAL
# An option nothing can apply is worse than a missing one: it renders, he
# chooses, and nothing happens.
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "review.py").read_text(encoding="utf-8")
#
# READ ANYWHERE THE RULING RUNS, not only in `_apply_options`. That function
# mutates the target row BEFORE the verb acts, which is right for a fact's
# "belongs to" and impossible for a cast candidate's kind: a candidate's
# ruling IS its kind — `census.overrule` takes it as an argument and creates
# the entity with it — so there is no row to set it on beforehand. The claim
# being checked is the one that matters either way: an option nothing reads
# renders, he chooses, and nothing happens.
#
# The OPTIONS declaration itself is cut out first, or every key would match
# the line that declares it and the check would be vacuous.
#
# BOTH FILES, because a ruling is dispatched across both: `review.py` holds
# what a verb DOES and the router holds what the browser sent it. `merge_into`
# is read only in the router, which is correct — it is the shape of the
# request, not of the record.
_decl = src.split("OPTIONS = {")[1].split("\ndef verbs_for")[0]
applied = src.replace(_decl, "") + (
    Path(__file__).resolve().parent.parent / "wikimatica" / "routers"
    / "review_next.py").read_text(encoding="utf-8")
for (kind, action), opts in review.OPTIONS.items():
    for o in opts:
        if o["applies"] in ("approve", "reject", "merge"):
            assert f'"{o["key"]}"' in applied or f"'{o['key']}'" in applied, \
                f"{kind}/{action}: nothing reads the option {o['key']!r}"
        # every option must name a verb that exists
        assert o["applies"] in {v["key"] for v in review.VERBS}, \
            f"{kind}/{action}: {o['key']!r} applies to no verb"
print("every declared option is applied by something OK")


# ------------------------------------------------- 5. AND IT SURVIVES A ROW
con = dn.connect()
con.executescript(
    "INSERT INTO worlds (id, name) VALUES (1, 'W');"
    "INSERT INTO entities (id, world_id, name, type, status, origin) "
    "VALUES (1,1,'Julia','character','canon','ai'),"
    "       (2,1,'Jhulia','character','provisional','ai');"
    "INSERT INTO aliases (id, entity_id, alias, approved) VALUES (1,1,'Jules',0);")
con.commit()

c = review.card(con, "entity", 2)
assert [v["key"] for v in c["verbs"]] == ["approve", "reject", "skip", "edit",
                                          "merge"], c["verbs"]
keys = {o["key"] for o in c["options"]}
assert keys == {"type", "merge_into", "misspelling"}, keys
types = [o for o in c["options"] if o["key"] == "type"][0]
assert ("character", "character") in types["choices"]
assert types["value"] == "character", "the control must show what it holds now"
# THE CAST, NOT THE QUEUE: offering one unruled row as the home for another is
# two guesses stacked, so only canon rows are targets - and never itself.
merge = [o for o in c["options"] if o["key"] == "merge_into"][0]
assert (1, "Julia") in merge["choices"]
assert not [x for x in merge["choices"] if x[0] == 2]

# A fact carries no merge verb: `review.VERBS` says merge is an entity's.
assert "merge" not in [v["key"] for v in review.verbs_for("fact")]

# The alias's kind is ONE question over the two columns that answer it.
a = review.card(con, "alias", 1)
kind_opt = [o for o in a["options"] if o["key"] == "alias_kind"][0]
assert kind_opt["value"] == "always"
review.approve(con, "alias", 1, world_id=1, propagate=False,
               options={"alias_kind": "situational"})
row = con.execute("SELECT scope, misspelling FROM aliases WHERE id=1").fetchone()
assert row["scope"] == "situational" and not row["misspelling"], dict(row)

# AND THE FORM IS UNTRUSTED. A value the drawer never offered must not be
# written because it arrived in a POST body.
con.execute("INSERT INTO entities (id, world_id, name, type, status, origin) "
            "VALUES (3,1,'Greylia','character','provisional','ai')")
con.commit()
review.approve(con, "entity", 3, world_id=1, propagate=False,
               options={"type": "wizard"})
assert con.execute("SELECT type FROM entities WHERE id=3").fetchone()["type"] \
    == "character", "a type outside this world's list must be refused"

# The fifth verb does the thing only the classic screen could do.
con.execute("INSERT INTO entities (id, world_id, name, type, status, origin) "
            "VALUES (4,1,'Juliaa','character','provisional','ai')")
con.commit()
out = review.merge(con, "entity", 4, world_id=1, into=1, misspelling=True)
assert out["merged"] == 1, out
assert con.execute("SELECT COUNT(*) n FROM entities WHERE id=4"
                   ).fetchone()["n"] == 0
assert con.execute("SELECT misspelling FROM aliases WHERE entity_id=1 "
                   "AND alias='Juliaa'").fetchone()["misspelling"] == 1
assert review.merge(con, "fact", 1, world_id=1, into=1)["merged"] == 0, \
    "merge is an entity verb and must refuse anything else"
assert review.merge(con, "entity", 1, world_id=1, into=1)["merged"] == 0, \
    "and nothing merges into itself"
con.close()
print("the verbs and options work on a real row, and refuse a bad one OK")


# ------------------------------------------------- 6. THE UI HAS HIS NAMES
web = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "web.py").read_text(encoding="utf-8")
# ONE NAME PER DESTINATION (his rule 1, 2026-09-03), which SUPERSEDES the
# 2026-09-01 ruling that the two views be named separately in the nav. Three
# entries — "List Queue", "Card Queue", "Classic queue" — were three names for
# one place, two of them describing a LAYOUT. The queue is the destination;
# list-or-cards is a view, and a view belongs on the page.
assert '"label": "Queue"' in web
for gone in ('"label": "Card Queue"', '"label": "List Queue"',
             '"label": "Classic queue"'):
    assert gone not in web, f"the nav still carries {gone}"
assert "one-at-a-time" not in LIST, "the old description of it"
# AND THE VIEW SWITCHES ON THE PAGE, on both halves, or dropping the nav
# entries would have made one of them unreachable.
for name, src in (("Card Queue", CARD), ("List Queue", LIST)):
    assert "sections(" in src, f"{name} has no view switch"
    assert "'Cards')" in src and "'List')" in src, name
print("one nav entry for the queue, and the view switches on the page OK")

# ------------------------------------------------- 7. THE LIST'S OWN HALF
# Bulk is the ONE thing the list keeps, and his ask of 2026-09-01 made it two
# shapes: over TICKED rows, and over a named GROUP ("all chapter 2 things").
# Both are list-only for the same reason - a card has nothing to select and no
# group to point at.
# HIS CORRECTION, 2026-09-01: a group is SELECTED with a checkbox, not ruled
# with its own buttons. Per-heading verbs meant four copies of the same three
# down the page and no single place to look; one header rules whatever is
# ticked, wherever the ticks came from.
assert "data-grp=" not in LIST,     "group verbs belong in the header, not on every heading"
assert 'data-pickall="block"' in LIST, "a chapter must be selectable in one tick"
assert 'data-pickall="kind"' in LIST, "and so must a kind within it"
assert "data-pickall" not in CARD
for verb in ("approve", "reject", "skip"):
    assert f'data-bulk="{verb}"' in LIST, f"a selection cannot be {verb}ed"
    assert f'data-bulk="{verb}"' not in CARD
# A selection is NOT edited or merged: both need one row's worth of attention,
# and `review.rule_group` refuses anything else rather than half-applying it.
for verb in ("edit", "merge"):
    assert f'data-bulk="{verb}"' not in LIST

# THE HEADER IS THE SHELL'S OWN PINNED ONE, so it stays at the top while the
# queue scrolls under it and sits below the mobile bar rather than behind it.
assert "page-head q-bar" in LIST,     "the verbs must live in the shared sticky header, not a strip this "     "screen invented"

# UNDO BELONGS TO BOTH. It was card-only, and a bulk ruling is the one that
# most needs it - a mis-pressed group is forty rows, not one.
assert 'id="q-undo"' in LIST, "the List Queue had no undo at all"
assert 'id="rv-undo"' in CARD

# THE ACTION BAR IS ALWAYS THERE. It used to hide itself until something was
# ticked, so the queue's verbs could not be learned and undo had nowhere to
# live. It dims instead.
assert "data-empty" in LIST and "display:none" not in LIST.split(".q-bar {")[1][:400]
print("bulk and group ruling are the list's, and undo is on both OK")


print("all queue-parity tests passed")


# ---------------------------------------- 6. ONE VERB PER ACTION, EVERYWHERE
# HIS RULE, 2026-09-03: *"whatever action is being done should have 1 specific
# verb or set of verbs attached to it."* Approving read "Yes" on the card
# queue, "Keep" in the list header and "Apply" on a proposal; rejecting read
# "No", "Throw out" and "Leave it". Three words for one ruling is three
# things to learn, and they drifted because four templates each wrote their
# own rather than rendering the declaration.
VERB_LABEL = {v["key"]: v["label"] for v in review.VERBS}
assert VERB_LABEL["approve"] == "Keep" and VERB_LABEL["reject"] == "Remove"
assert VERB_LABEL["skip"] == "Skip"
BANNED = ("Yes", "No", "Throw out", "Decide later", "Leave it", "Apply")
for name in ("review_next.html", "queue_all.html", "review_exceptions.html"):
    body = (Path(__file__).resolve().parent.parent / "wikimatica"
            / "templates" / name).read_text(encoding="utf-8")
    for verb in ("approve", "reject"):
        for bad in BANNED:
            assert f'data-a="{verb}">{bad}<' not in body, (name, verb, bad)
            assert f'data-act="{verb}" title="{bad}' not in body, (name, bad)
            assert f'data-bulk="{verb}">{bad}<' not in body, (name, bad)
        # AND IT SAYS THE DECLARED WORD, in whatever case the screen uses.
        want = VERB_LABEL[verb].lower()
        assert (f'data-a="{verb}">{VERB_LABEL[verb]}' in body
                or f'>{want}<' in body
                or f'data-bulk="{verb}">{VERB_LABEL[verb]}<' in body), \
            f"{name}: {verb} does not read {VERB_LABEL[verb]!r}"
# A PROPOSAL TAKES THE SAME WORDS. It used to relabel approve as "Apply" and
# reject as "Leave it", which made one ruling read three ways depending on
# what it was about.
_change = {v["key"]: v["label"] for v in review.verbs_for("fact", "update")}
assert _change == {"approve": "Keep", "reject": "Remove", "skip": "Skip"}, _change
print("one verb per action, on every screen and on a proposal too OK")


# ------------------------------------- 8. ONE NAME PER DESTINATION, EVERYWHERE
# HIS RULE 1, 2026-09-03: *"if something links to somewhere, it should use 1
# name."* The nav is not the only place a link is written — six templates
# pointed at `/review` under three different names, so the same destination
# read as three places depending on which screen you came from.
LINK_NAMES = {}
for f in sorted((Path(__file__).resolve().parent.parent / "wikimatica"
                 / "templates").glob("*.html")):
    body = f.read_text(encoding="utf-8")
    for dest, pat in (("review", r'/review">([^<]{1,30})<'),
                      ("queue", r'/queue">([^<]{1,30})<'),
                      ("settings", r'"/settings">(?:&larr;\s*)?([^<]{1,30})<')):
        for m in re.findall(pat, body):
            name = m.strip().strip("→← ")
            if name:
                LINK_NAMES.setdefault(dest, {}).setdefault(name, []).append(f.name)
for dest, names in sorted(LINK_NAMES.items()):
    assert len(names) == 1, \
        (f"/{dest} is linked under {len(names)} names: "
         + "; ".join(f"{n} ({', '.join(sorted(set(w)))})"
                     for n, w in names.items()))
print("every destination is linked under one name, on every screen OK")
