"""P6b: the cast list's own layout, against his six UI rules (plan 19).

The screen this replaces opened with three paragraphs of prose. Four numbers
lived inside those sentences, four more were computed and never rendered, and
every one of two hundred rows carried three pickers and a button. This pins
what took their place:

  - OVERVIEW NUMBERS ARE SUMMARIES AND NO NUMBER IS HIDDEN. The four in the
    summary line are of the WORLD, they add up, and every part of each is one
    press below it.
  - ONE NAME PER RULING. The filter pill, the pill on the row and the option
    in the picker all read `census.RULING_LABELS`, so a ruling is called the
    same thing wherever it is met.
  - TWO OR THREE WORDS, NAMING THE THING. No label on this screen is a
    sentence, and the explanations that remain are on hover.
  - THE STATE OF A CONTROL IS ON THE SCREEN. The selected filter and a button
    that cannot be pressed both have a rule, which neither had before.
"""
import re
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

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import census, matrix  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1, 1, 'Rhiney', 'character', 'canon')")
# One row per ruling, plus one per ruler, so every count on the screen has a
# case behind it and none of them is zero by accident.
ROWS = [
    ("Rhiney", 40, 1.0, "entity", "character", None, "author"),
    ("Barney", 30, 0.98, "entity", "character", None, "mechanical"),
    ("Julia", 20, 0.95, "entity", None, None, "model"),
    ("Rhineys", 12, 0.90, "alias", None, 1, "mechanical"),
    ("Vicar", 9, 0.70, "title", None, None, "model"),
    ("Hmm", 8, 1.0, "word", None, None, "mechanical"),
    ("Urgh", 7, 1.0, "banished", None, None, "author"),
    ("Maybe", 6, 0.85, "pending", None, None, "none"),
]
for name, uses, cap, ruling, kind, owner, by in ROWS:
    con.execute(
        "INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
        "ruling, ruled_kind, ruled_owner, ruled_by, ruled_at) "
        "VALUES (1,?,?,?,?,?,?,?,1000.0)",
        (name, uses, cap, ruling, kind, owner, by))
con.commit()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
page = c.get("/world/1/cast")
assert page.status_code == 200
body = page.text


# ------------------------------------ THE SUMMARY IS OF THE WORLD, AND ADDS UP
# `Rhiney` has an entry of its own name and `Rhineys` resolves to one, so both
# are already there; the other six are not.
assert "<b>8 names</b>" in body, "the total is the headline"
assert "6 not in wiki" in body and "2 in wiki" in body
assert "1 undecided" in body
assert 6 + 2 == 8, "the parts of the total are the total"

# AND A FILTER DOES NOT MOVE IT. The old screen counted the two sections and
# called that the summary, so filtering to one ruling made the total drop.
one = c.get("/world/1/cast", params={"show": "word"}).text
assert "<b>8 names</b>" in one, "the summary counts the world, not the filter"
assert "Showing 1 of 8" in one, "and what the filter left is said separately"
print("the summary is four numbers of the whole world, they add up, and a "
      "filter does not move them OK")


# ------------------------------------------------------ NO NUMBER IS HIDDEN
# Every count the route computes reaches the screen. Each of these was worked
# out and thrown away before, or buried inside a sentence.
for key, n in (("all", 8), ("pending", 1), ("entity", 3), ("alias", 1),
               ("title", 1), ("word", 1), ("banished", 1), ("missing", 2)):
    assert re.search(rf'\?show={key}\b[^>]*>[^<]*<span class="muted">{n}</span>',
                     body), (key, n)
# The provenance breakdown, which existed on every row and was never totalled.
more = body[body.index("More info"):]
for word, n in (("You", 2), ("LLM", 2), ("Count", 3), ("Nobody", 1)):
    assert re.search(rf">{word}</span>\s*<span class=\"mono\">{n}</span>",
                     more), (word, n)
assert 2 + 2 + 3 + 1 == 8, "who ruled what accounts for every name"
# The three lines the count works to. They were inside a paragraph, and the
# paragraph did not carry the third one at all.
assert "≥ 80%" in more, "the line the count rules a name at"
assert "off" in more or "–80%" in more, "and where the LLM takes over"
assert re.search(r">Fewest uses</span>\s*<span class=\"mono\">3</span>", more)
print("every number the route works out is on the screen, and the breakdowns "
      "add up to the totals OK")


# ------------------------------------------------------- ONE NAME PER RULING
# The filter, the row and the picker are three renderings of one vocabulary.
for rid, label in census.RULING_LABELS.items():
    assert f">{label} <span" in body, f"the filter for {rid}"
    # Every ruling has a row in this fixture, so every label must also appear
    # as the pill on one — the filter and the row cannot drift apart.
    assert f">{label}</span>" in body, f"the row pill for {rid}"
# Positively: no screen-local synonym for a ruling anywhere in the template.
tpl = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
       / "cast.html").read_text(encoding="utf-8")
for gone in ("worth an entry ·", "another name for {{", "never create",
             "a title anyone can hold", "undecided</span>"):
    assert gone not in tpl, f"a second name for a ruling: {gone}"
assert "ruling_labels" in tpl and "ruling_help" in tpl, \
    "the template reads the vocabulary rather than repeating it"
# AND THE HELP IS WHERE THE CHOICE IS MADE. The picker renders `sub` under
# each option, so what a ruling DOES is on screen at the moment of choosing
# it rather than in a legend somewhere else.
from wikimatica.routers import cast as cast_router  # noqa: E402

assert [o["sub"] for o in cast_router.RULING_OPTIONS] == \
    [r["help"] for r in census.RULINGS]
assert all(o["label"] == r["label"] for o, r
           in zip(cast_router.RULING_OPTIONS, census.RULINGS))
print("a ruling is called the same thing in the filter, on the row and in the "
      "picker, and what it does is shown where it is chosen OK")


# ------------------------------------------------- NO LABEL IS A SENTENCE
# Two or three words naming the thing. A label that needs a clause is the
# wrong label; the clauses live in `title` and are not counted here.
labels = re.findall(r"<button[^>]*>([^<]{1,80})</button>", tpl)
labels += re.findall(r"<h2[^>]*>([^<{]{2,60})</h2>", tpl)
labels += re.findall(r"<th[^>]*>([^<{]{2,60})</th>", tpl)
labels += re.findall(r"<summary>([^<]{1,60})</summary>", tpl)
seen = 0
for raw in labels:
    # A value the row carries is not a word of the label: `Created — 47` and
    # `Rule undecided · 0` are structure doing the work of a clause.
    bare = re.sub(r"\{\{.*?\}\}", " ", raw, flags=re.S)
    words = [w for w in re.sub(r"[·—%]", " ", bare).split() if w]
    if not words:
        continue
    seen += 1
    assert len(words) <= 3, f"{len(words)} words is a sentence: {raw!r}"
    assert not raw.strip().endswith("."), raw
assert seen >= 8, f"only {seen} labels were checked"
# AND THE ROW IS ONE LINE. Three pickers on every row is three pickers times
# two hundred names; the form is one press down instead.
assert "cast-form" in tpl and "hidden" in tpl
assert tpl.index("cast-open") < tpl.index('<tr class="cast-form"'), \
    "the button that opens the form comes before the form"
print(f"all {seen} labels on the screen are three words or fewer, and the "
      "ruling form is one press down OK")


# --------------------------------------- THE STATE OF A CONTROL IS ON SCREEN
core = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
        / "_stylecore.html").read_text(encoding="utf-8")
# Both of these were written by templates and defined by nobody: which of
# eight filters was in force did not show, and `Rule undecided · 0` sat in
# full accent colour looking like the thing to press.
assert ".pill.on" in core, "the selected filter must be marked"
assert "button:disabled" in core, "a button that cannot be pressed must say so"
assert "<button disabled" not in body, \
    "with one name waiting, the button that spends is live"
con.execute("UPDATE cast_candidates SET ruling='word', ruled_by='mechanical' "
            "WHERE name='Maybe'")
con.commit()
empty = c.get("/world/1/cast").text
assert re.search(r"<button disabled", empty), \
    "with nothing waiting, the button that would spend is disabled"
assert "undecided · 0" in empty, "and still says the number"
print("the selected filter is marked and a button that cannot be pressed is "
      "styled as one OK")


# ------------------------------------------------------ THE MARK SURVIVES SCROLL
# His ruling of 2026-09-02: a name already in the wiki says so on its OWN row,
# not only by which half of the page it sits in. What it must NOT do is repeat
# a fact the section already carries — `Not created` sat on 66 of 71 rows of
# the other half saying what `Worth an entry` there already meant.
assert 'class="cast-here"' in empty, "the in-wiki mark is on the row"
assert "Not created</span>" not in empty, \
    "and the section's own meaning is not repeated on every row of it"
assert empty.index(">Not in wiki<") < empty.index(">In wiki<"), \
    "the new names come first: they are the only rows that change a scan"
print("what is already in the wiki is marked on its own row, and nothing "
      "restates the section it sits in OK")

con.close()
print("all cast-layout tests passed")
