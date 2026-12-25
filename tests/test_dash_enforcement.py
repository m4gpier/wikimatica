"""Em-dashes are mechanical, so they never reach the lint-retry call: the
generator rewrites them, every model reply is scrubbed on the way out of
ai.call_json, and world cleanup fixes the pages written before any of that
existed. Author-owned text is never touched."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ai, extraction, linter, pages
import _fakecall as fakecall  # noqa: E402

# --- the substitution table -------------------------------------------------
# Every case is (input, expected). The four marked (flag) are the dashes off
# the real "page failed lint after retry" flag this pass was built for.
CASES = [
    # (flag) a gerund continues the sentence: a comma
    ("<p>Julia dissolved into a puddle of blue slime—becoming the first "
     "confirmed mutation.</p>",
     "<p>Julia dissolved into a puddle of blue slime, becoming the first "
     "confirmed mutation.</p>"),
    # (flag) a pronoun subject starts a whole clause: a semicolon
    ("<p>She lost all points despite earning them—she gained 8 points.</p>",
     "<p>She lost all points despite earning them; she gained 8 points.</p>"),
    # (flag x2) a pair inside one sentence is an aside: commas
    ("<p>All of Julia's banked XP—roughly a lifetime's worth—flooded in.</p>",
     "<p>All of Julia's banked XP, roughly a lifetime's worth, flooded in.</p>"),
    # a bare noun phrase is an appositive until an auxiliary says otherwise
    ("<p>A decision—a costly one she would regret—followed.</p>",
     "<p>A decision, a costly one she would regret, followed.</p>"),
    ("<p>The wall held—the city was gone by morning.</p>",
     "<p>The wall held; the city was gone by morning.</p>"),
    # a coordinator can only continue: a comma, never a semicolon
    ("<p>Not a battle but a slaughter — and the drama landed.</p>",
     "<p>Not a battle but a slaughter, and the drama landed.</p>"),
    # digits either side make it a range, not punctuation
    ("<p>The siege of 1914–1918 ended it.</p>",
     "<p>The siege of 1914-1918 ended it.</p>"),
    # the other spellings a model reaches for
    ("<p>He never said it out loud &mdash; the city was already gone.</p>",
     "<p>He never said it out loud; the city was already gone.</p>"),
    ("<p>A plan -- reckless, as ever -- that worked.</p>",
     "<p>A plan, reckless, as ever, that worked.</p>"),
    # at a block edge a dash is punctuating nothing: drop it
    ("<p>— Julia, Ch 12</p>", "<p>Julia, Ch 12</p>"),
    ("<p>She waited—</p><p>Then she left.</p>",
     "<p>She waited</p><p>Then she left.</p>"),
    # markup is not prose: a CSS custom property keeps its dashes
    ('<div style="--side-bg:#111">no dash in the prose</div>',
     '<div style="--side-bg:#111">no dash in the prose</div>'),
    # sentences are found across tags and newlines, and each dash judged alone
    ("<h2>Overview</h2>\n<p>Pinklia—the first split—was born.\n"
     "Julia retired—there was nothing left.</p>",
     "<h2>Overview</h2>\n<p>Pinklia, the first split, was born.\n"
     "Julia retired; there was nothing left.</p>"),
    ("", ""),
    ("nothing to do here", "nothing to do here"),
]
for src, want in CASES:
    got = linter.fix_dashes(src)
    assert got == want, f"\n  in   {src!r}\n  got  {got!r}\n  want {want!r}"
    assert linter.fix_dashes(got) == got, f"not idempotent: {got!r}"
print("dash substitution table OK")

# --- lint and fix agree on what a dash IS ------------------------------------
con = db.connect()
dashed = "<p>Julia fell—she rose again.</p>"
assert any("em-dash" in v for v in linter.lint(con, dashed))
assert not linter.lint(con, linter.fix_dashes(dashed)), "the fix must lint clean"
# Nothing may be flagged that the fixer then refuses to touch, or the page
# would flag forever: markup dashes are invisible to both.
assert not [v for v in linter.lint(con, '<p style="--x:1">fine</p>')
            if "em-dash" in v]
print("lint and fix agree on dash spans OK")

# --- scrub reaches every string in a reply, and only strings ----------------
reply = {"article_html": "<p>a—b was gone</p>",
         "summary": "One line—two clauses are here",
         "obsolete_fact_ids": [3, 7],
         "relationships": [{"type": "ally", "note": "close — for now"}],
         "spinoff_articles": None, "count": 4, "ok": True}
out = linter.scrub(reply)
assert "—" not in out["article_html"] and "—" not in out["summary"]
assert "—" not in out["relationships"][0]["note"]
assert out["obsolete_fact_ids"] == [3, 7] and out["count"] == 4
assert out["ok"] is True and out["spinoff_articles"] is None
print("scrub covers nested strings, leaves structure OK")

# --- ai.call_json scrubs at the boundary, for every task ---------------------
raw = ('{"article_html": "<p>x\\u2014y is here</p>", '
       '"facts": ["Julia\\u2014the original\\u2014retired at Ch 25."]}')
with patch("wikimatica.ai.call", return_value={
        "text": raw, "input_tokens": 1, "output_tokens": 1, "log_name": None}):
    parsed, _ = ai.call_json("p", "m")
assert parsed["article_html"] == "<p>x; y is here</p>", parsed["article_html"]
assert parsed["facts"] == ["Julia, the original, retired at Ch 25."], parsed["facts"]
print("ai.call_json scrubs every string it returns OK")

# --- the headline change: a dashed draft costs no retry call and no flag -----
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 1, 'C1', 'Julia fought.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (1, 1, 'Julia fought at the gate.', ?)", (time.time(),))
con.commit()

calls = []
def draft_with_dashes(prompt, model, timeout=600, **kwargs):
    usage = {"input_tokens": 5, "output_tokens": 5, "log_name": None}
    if "choose the" in prompt[:200]:                    # fact-rank pre-call
        return ([], usage)
    calls.append(prompt)
    return ({"article_html": "<p>Julia fought at the gate—she never "
                             "left it.</p>",
             "summary": "A fighter—of the gate", "relationships": [],
             "obsolete_fact_ids": []}, usage)

with fakecall.patched(draft_with_dashes):
    html, violations = pages.generate_prose(con, None, 1, "sonnet")
assert len(calls) == 1, f"a dash must not buy a lint-retry call, got {len(calls)}"
assert violations == [], violations
assert html == "<p>Julia fought at the gate; she never left it.</p>", html
assert not con.execute("SELECT 1 FROM flags WHERE kind='style'").fetchone()
saved = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "—" not in saved, saved
print("dashed draft: no retry call, no style flag OK")

# --- world cleanup fixes what predates the generator, and clears its flag ----
# Pages written before this pass existed, plus the flag the old retry left.
con.execute("INSERT INTO entities (world_id, type, name, status, authority) "
            "VALUES (1, 'character', 'Pinklia', 'active', 'ai')")
con.execute("INSERT INTO entities (world_id, type, name, status, authority) "
            "VALUES (1, 'character', 'Henrek', 'active', 'authorial')")
old_html = "<p>Pinklia split off—she was her own person by Ch 36.</p>"
pages.save_page(con, 2, old_html, "prose", "sonnet")
mine = "<p>My own words—kept exactly as typed.</p>"
pages.save_page(con, 3, mine, "manual")
con.execute("UPDATE entities SET summary='Split—and stayed split' WHERE id=2")
con.execute("UPDATE entities SET summary='Mine—untouched' WHERE id=3")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at, "
            "curated) VALUES (3, 1, 'Henrek stayed—he always does.', ?, 1)",
            (time.time(),))
con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) VALUES "
            "('style', 'page failed lint after retry: em-dash at position 20', "
            "2, 1)")
con.commit()

stats = extraction.world_cleanup(con, 1)
# Pinklia's page and summary, plus Julia's summary: the generate_prose test
# above stubbed out ai.call_json, so nothing scrubbed the summary riding
# along with that draft. Exactly the shape of a page written before this pass.
assert stats["dashes_fixed"] == 3, stats
assert con.execute("SELECT summary FROM entities WHERE id=1").fetchone()["summary"]     == "A fighter, of the gate"
fixed = con.execute("SELECT html FROM pages WHERE entity_id=2").fetchone()
assert fixed["html"] == \
    "<p>Pinklia split off; she was her own person by Ch 36.</p>", fixed["html"]
# The rewrite is punctuation, not a regeneration: the author's undo point
# stands and the page still reads as last generated.
assert con.execute("SELECT prior_html FROM pages WHERE entity_id=2"
                   ).fetchone()["prior_html"] is None
assert not con.execute("SELECT 1 FROM flags WHERE kind='style'").fetchone(), \
    "flagcheck must settle the lint flag in the same sweep"
# Author-owned text survives untouched: a manual page, an authorial summary,
# a curated fact.
assert con.execute("SELECT html FROM pages WHERE entity_id=3").fetchone()["html"] == mine
assert con.execute("SELECT summary FROM entities WHERE id=3").fetchone()["summary"] \
    == "Mine—untouched"
assert "—" in con.execute("SELECT statement FROM facts WHERE entity_id=3"
                               ).fetchone()["statement"]
print("world cleanup fixes app-written text, spares the author's OK")

print("all dash-enforcement tests passed")
