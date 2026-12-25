"""His five fixes of 2026-09-04: the article's own citations, the voice the
writer is handed, the batched verification read, what "outdated" counts, and
what the last rewrite changed.

ITEM 1. The prose prompt has ordered an inline "(Ch 12)" on every event since
it was written -- *"lets the author find the scene"* -- and nothing ever
turned one into a link. The fact appendix three scrolls down has pointed at
the exact sentence since 2026-08-30; the citations a reader actually reads,
inside the prose, were dead text.

ITEM 2. `generate_prose` was handed [LOCKED], [GUARDED] and the chapter, and
nothing about whose mouth a claim came out of, so a king's boast and the
narrator's account reached the writer in the same ink. Exactly the fault the
appendix was fixed for on 2026-09-03, one layer down -- and one layer down is
where it decides what the article SAYS rather than how a row is drawn.

ITEM 3. `checked` depth spends one verification call per section. `verify_batch`
puts several in one call, the same axis as `citation_batch`, `sweep_batch` and
`payoff_batch`, and 1 stays the default because one job per call is what a 24B
judges best.

ITEM 4. The mechanism was already right -- `outdated_counts` compares the
article's own `derivations` against canon and counts added PLUS removed. Only
the words still said "new facts", which is the half a timestamp could see.

ITEM 5. `prior_html` has been stored on every rewrite since the column was
declared and read by nothing.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import cite, dials, matrix, pages  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name, timeline, ord, sub) "
            "VALUES (1,1,'Main','main',1,'')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'Book',1)")
for cid, ordinal in ((10, 3), (11, 12), (12, 40)):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
                "VALUES (?,1,?,?,'x')", (cid, ordinal, f"Ch {ordinal}"))
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1,1,'Henrek','character','canon')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (2,1,'King Oldsman','character','canon')")
for cid in (10, 11, 12):
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (1,?,3)", (cid,))
NOW = time.time()
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status, "
            "confidence, created_at) VALUES "
            "(1,1,11,'Henrek burned the granary.','canon',0.9,?)", (NOW - 99,))
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status, "
            "confidence, created_at, voice, speaker_id) VALUES "
            "(2,1,11,'Dracons cannot swim.','canon',0.9,?,'spoken',2)",
            (NOW - 99,))
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status, "
            "confidence, created_at, voice) VALUES "
            "(3,1,10,'Henrek fears the water.','canon',0.9,?,'thought')",
            (NOW - 99,))
# A CHAPTER IS READ WHEN SOMETHING WAS EXTRACTED FROM IT (`pages.appears_in`),
# so chapter 12 needs a yield of its own before it can be what a citation
# means. An event is the cheapest one.
con.execute("INSERT INTO events (id, story_id, chapter_id, description) "
            "VALUES (1,1,12,'Henrek fled the keep.')")
con.commit()


# =========================================================== ITEM 1: THE MARKS
# ---------------------------------------------- A CITATION BECOMES A CITATION
body = "<p>He burned the granary (Ch 12). Later he fled (Ch 40).</p>"
out = pages.chapter_marks(con, 1, body, entity_id=1)
assert 'data-cite="chapter:11"' in out, out
assert 'data-cite="chapter:12"' in out, out
assert "/world/1/chapter/11" in out and "/world/1/chapter/12" in out
# THROUGH THE ONE MARK, so it carries the shared popup rather than a bare
# anchor -- which is the whole reason for doing this here.
assert out.count("<sup>") == 2, out
assert cite.glyph("chapter") in out, "the raised mark keeps its glyph"
assert "(Ch 12)" not in out, "the brackets go with it (his ruling, 2026-09-04)"
print("every inline (Ch N) becomes a raised chapter mark, glyph and all OK")

# ------------------------------------------------- AND ONLY WHERE IT IS ONE
# A range names a stretch and a mark points at one target, so a range would
# have to pick a chapter and lie about the other three.
assert "(Ch 3-6)" in pages.chapter_marks(
    con, 1, "<p>Across the siege (Ch 3-6) he held.</p>", entity_id=1)
# A heading is structure, not a claim -- and the linter reads those headings.
head = pages.chapter_marks(con, 1, "<h3>The siege (Ch 12)</h3>", entity_id=1)
assert head == "<h3>The siege (Ch 12)</h3>", head
# An existing link is left alone rather than nested inside a second one.
inside = '<p><a href="/x">see (Ch 12)</a></p>'
assert pages.chapter_marks(con, 1, inside, entity_id=1) == inside
# A chapter the world does not have cannot be pointed at.
assert "(Ch 99)" in pages.chapter_marks(con, 1, "<p>x (Ch 99)</p>", entity_id=1)
print("ranges, headings, existing links and unknown chapters are left as "
      "they are OK")

# ------------------------------------------------- THE BOOK'S OWN NUMBERS
# The writer counts positions. A book with a 7.5 puts its Chapter 8 ninth, so
# the article cited one number and the fact list below it another.
con.execute("UPDATE chapters SET label='7.5' WHERE id=11")
con.execute("UPDATE chapters SET label='13' WHERE id=12")
text = ("<h3>Siege (Ch 12-40)</h3><p>He fled (Ch 12). In Ch 12 and 40, then "
        "(Ch 40, 12 days later), and (Ch 3), (Ch 99), <b title='Ch 12'>x</b>.</p>")
own = pages.reader_numbers(con, 1, text, 1)
assert own == ("<h3>Siege (Ch 7.5-13)</h3><p>He fled (Ch 7.5). In Ch 7.5 and 13, "
               "then (Ch 13, 12 days later), and (Ch 3), (Ch 99), "
               "<b title='Ch 12'>x</b>.</p>"), own
assert pages.reader_numbers(con, 1, "<p>Set in Ch 7.5.</p>", 1) == "<p>Set in Ch 7.5.</p>"
raised = pages.chapter_marks(con, 1, text, entity_id=1)
assert "Siege (Ch 7.5-13)" in raised and "In Ch 7.5 and 13" in raised, raised
assert 'data-cite="chapter:11"' in raised and "Ch 12)" not in raised, raised
con.execute("UPDATE chapters SET label=''")
assert pages.reader_numbers(con, 1, text, 1) == text
print("an article gives each chapter the number the book gives it OK")

# ------------------------------------------- AN AMBIGUOUS NUMBER IS NOT GUESSED
# A CHAPTER NUMBER IS NOT UNIQUE IN A WORLD: his second world has 42 chapters
# and 38 distinct ordinals, because a side story starts again at 1. A mark
# that points at the wrong chapter is what `cite` exists to stop.
con.execute("INSERT INTO stories (id, world_id, name, timeline, ord, sub) "
            "VALUES (2,1,'Side','side',1,'A')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (2,2,'Side',1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (20,2,40,'Side 40','x')")
con.commit()
ids = pages.chapter_ids_by_ordinal(con, 1)
assert 40 not in ids, "two chapter 40s in one world, so neither is the answer"
assert ids.get(12) == 11, "an unambiguous one still resolves"
# ...unless the ENTITY settles it. Henrek is in exactly one chapter 40.
mine = pages.chapter_ids_by_ordinal(con, 1, entity_id=1)
assert mine.get(40) == 12, mine
print("an ambiguous chapter number is left unlinked unless the entity's own "
      "chapters settle it OK")

# ------------------------------------------------- THE POPUP BINDS TO A MARK
# `a.cite` does not match `class="cite-ref"`, so no raised mark in the app
# had ever opened -- Deep's and Lite's answer citations included, which were
# moved onto the shared helper on 2026-09-03 precisely so they would.
base = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
        / "base.html").read_text(encoding="utf-8")
assert "'a.cite[data-cite]'" not in base, \
    "the popup must bind to what a mark IS, not to one of its two shapes"
assert base.count("'a[data-cite]'") >= 3, base.count("'a[data-cite]'")
ref = cite.mark(1, "chapter", 7, "Ch 7", "/x", sup=True)
assert 'class="cite-ref"' in ref and "data-cite=" in ref
assert cite.glyph("chapter") not in ref, (
    "a raised mark still drops the glyph by default: an answer's citations "
    "are a run of reference numbers")
print("the citation popup binds to every mark, raised ones included OK")


# ============================================================ ITEM 2: THE VOICE
ctx = pages._entity_context(con, 1)
by_id = {f["id"]: f for f in ctx["facts"]}
assert by_id[2]["voice"] == "spoken" and by_id[2]["speaker_name"] == "King Oldsman"
assert pages._said(by_id[1]) == "", "narration is not marked: 130 of his 143"
assert pages._said(by_id[2]) == " (said aloud by King Oldsman)", pages._said(by_id[2])
# A voice with no speaker is still not narration.
assert pages._said(by_id[3]) == " (thought by a character, speaker unrecorded)"
# THE SAME VOCABULARY AS THE TOOLTIP. Two places deciding what `voice` means
# is how the writer and the appendix come to disagree about a claim.
assert cite.said_phrase("spoken", "goblin") == "said aloud by Goblin", \
    "and a speaker is an entity, so it is cased like one"
assert cite.said_phrase("", "Henrek") == ""
print("the writer's fact lines say whose claim each one is, in the same "
      "words the appendix's tooltip uses OK")

# THE VERIFIER READS THE SAME LINES. A section judged against facts stripped
# of their voice would rule a correctly-attributed claim unsupported.
lines = pages._fact_lines(ctx["facts"])
assert "(said aloud by King Oldsman)" in lines, lines
# ...AND THE PROMPT SAYS WHAT THE SUFFIX MEANS. A note the model cannot read
# is a note it cannot follow.
assert "said aloud by X" in pages.VOICE_RULE
assert "that CHARACTER'S" in pages.VOICE_RULE
# ...AND ONLY WHERE THERE IS ONE. The fixed prompt is a floor `_fit_prompt`
# cannot cut, so a paragraph about a kind of fact this article does not
# contain is manuscript the model never gets to read. His own rule: the
# signal is the exception.
assert "{voice_rule}" in pages.PROSE_PROMPT
# A PUBLISHED ARTICLE DOES NOT KNOW THERE IS A RECORD: asked for in the
# prompt, and found by the linter where the model did it anyway.
from wikimatica import linter, publish  # noqa: E402

assert pages.published(con, 1) is False
publish.save(con, 1, {"enabled": True})
assert pages.published(con, 1) is True
publish.save(con, 1, {"enabled": False})
SHOWS = "<h2>Overview</h2><p>He is recorded as a knight. The record gives no age.</p>"
assert linter.lint(con, SHOWS) == [], "an author's own article may say so"
assert len(linter.needs_rewrite(linter.lint(con, SHOWS, readers=True))) == 2
assert linter.lint(con, "<p>He broke the world record (Ch 3).</p>", readers=True) == []
# A row from elsewhere has no such column, and must not raise.
assert pages._said({"statement": "x"}) == ""
print("the verifier is handed the voice too, and the prompt explains it OK")


# ======================================================= ITEM 3: THE BATCH DIAL
assert "verify_batch" in dials.NAMES
assert matrix.DEFAULTS["verify_batch"] == 1, \
    "one section per call stays the default: one job per call"
d = dials.of("verify_batch")
assert d.area == "cost" and d.label == "Sections per call"
# EVERY PROFILE ANSWERS IT, as it answers the other three.
import json as _json  # noqa: E402

prof_dir = Path(__file__).resolve().parent.parent / "wikimatica" / "profiles"
for f in sorted(prof_dir.glob("*.json")):
    got = _json.loads(f.read_text(encoding="utf-8")).get("dials", {})
    if "payoff_batch" not in got:
        continue
    assert "verify_batch" in got, f.name
    assert got["verify_batch"] == got["payoff_batch"], \
        (f.name, "the batch dials are one axis")
minimal = _json.loads((prof_dir / "minimal.json").read_text(encoding="utf-8"))
assert minimal["dials"]["verify_batch"] == 0, \
    "Minimal Calls is the profile whose identity is batching"
# AND 'KEEP IT CHEAP' PINS IT with the other three, or the cheapest answer
# would leave the most expensive article pass unbatched.
import inspect  # noqa: E402

from wikimatica import profiles, runner  # noqa: E402

assert '"verify_batch"' in inspect.getsource(profiles.answer_first_run)
# AND A PROFILE CAN ACTUALLY SET IT. A dial declared in `dials.TABLE` and
# `matrix.DEFAULTS` but missing from `profiles.SETTABLE` is silently dropped
# by the profile loader -- the trap the six cost dials fell into on
# 2026-09-04, caught here by `test_call_depth` reading 1 from Minimal Calls.
assert "verify_batch" in profiles.SETTABLE
# It reaches the pass: the profile is read for it and it is handed over.
rsrc = inspect.getsource(runner)
assert 'layered(ncon, "verify_batch"' in rsrc
assert "verify_batch=verify_batch" in rsrc
psrc = inspect.getsource(pages.generate_prose)
assert "batch=verify_batch" in psrc, "and the pass is actually given it"
print("verify_batch is declared, defaulted, answered by every profile and "
      "carried from the profile to the pass OK")

# ---------------------------------------------------- THE ANSWER IS PER SECTION
# A batched read is only worth having if a wandering answer loses its own
# entry rather than being filed against the wrong section.
calls = []
repairs = []


# BOTH HALVES ON ONE DOOR since 2026-09-05: the READ asks for JSON and the
# REWRITE asks for HTML (`raw=True`), and both now go through `call.ask`.
# Telling them apart by `raw` is the honest test — it is exactly the
# distinction the call site makes.
def _fake_ask(con_, task, prompt, *, raw=False, **kw):
    usage = {"input_tokens": 1, "output_tokens": 1, "log_name": ""}
    if raw:
        # THE REWRITE IS STILL ITS OWN CALL, one per failing section. Failing
        # it here proves the batched read did not swallow the repair path.
        repairs.append(prompt)
        raise pages.ai.ClaudeError("no rewrite available")
    calls.append(prompt)
    return ({"sections": [
        {"section": 1, "problems": []},
        {"section": 2, "problems": ["says he was born in Ashford"]},
        {"section": 9, "problems": ["a section that does not exist"]},
    ]}, fakecall._Res(task), usage)


ARTICLE = ("<h2>Overview</h2><p>" + "Henrek held the line. " * 6 + "</p>\n"
           "<h2>History</h2><p>" + "He burned the granary. " * 6 + "</p>\n"
           "<h2>Legacy</h2><p>" + "He was remembered. " * 6 + "</p>\n")
e_row = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
_real_ask = pages.call_mod.ask
pages.call_mod.ask = _fake_ask
try:
    html_out, unresolved = pages.verify_sections(
        con, None, e_row, ARTICLE, ctx["facts"], "m", batch=0)
finally:
    pages.call_mod.ask = _real_ask
assert len(calls) == 1, f"three sections, one READ call at 0: {len(calls)}"
assert "--- SECTION 3 ---" in calls[0], "every section rode in it"
assert len(repairs) == 1, "the rewrite stays narrow: one call, one section"
assert "History" in repairs[0] and "Legacy" not in repairs[0], \
    "and it is handed only the section it is rewriting"
by_section = {u["section"]: u["problems"] for u in unresolved}
assert set(by_section) == {"History", "Legacy"}, by_section
# The answer naming section 9 is LOST rather than filed against a real one,
# which leaves Legacy unanswered -- and an unanswered section is ABSENT, not
# passed. Silence here would read as a pass.
assert by_section["Legacy"] == ["check did not run"], by_section
assert html_out == ARTICLE, "a section that could not be fixed is left alone"
print("three sections read in one call, rewritten one at a time; the answer "
      "that named a section outside the list is lost, and the section it "
      "left unanswered is reported ABSENT rather than passed OK")


# ==================================================== ITEM 4: WHAT OUTDATED IS
wiki = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
        / "wiki.html").read_text(encoding="utf-8")
assert "new facts)" not in wiki, \
    "the count is added PLUS removed, and the control must say so"
assert 'name="min_changes"' in wiki and "fact changes)" in wiki
ent_src = (Path(__file__).resolve().parent.parent / "wikimatica" / "routers"
           / "entities.py").read_text(encoding="utf-8")
assert "min_new_facts" not in ent_src
assert "fact changes." in ent_src
# AND THE MECHANISM WAS ALREADY THE RIGHT ONE: provenance, not a timestamp.
assert "staleness_of(con, r[\"entity_id\"])" in inspect.getsource(
    pages.outdated_counts)
print("the outdated control names what it counts: fact changes, both "
      "directions, off the article's own provenance OK")


# ==================================================== ITEM 5: THE LAST REWRITE
V1 = ("<h2>Overview</h2><p>Henrek held the line.</p>"
      "<p>He burned the granary (Ch 12).</p><p>Nothing here moves.</p>")
V2 = ("<h2>Overview</h2><p>Henrek held the line.</p>"
      "<p>He burned the granary (Ch 40).</p><p>Nothing here moves.</p>"
      "<p>A closing note.</p>")
pages.save_page(con, 1, V1, "prose", "m")
assert pages.page_changes(con, 1)["has_prior"] is False, \
    "one version is not a rewrite"
pages.save_page(con, 1, V2, "prose", "m")
ch = pages.page_changes(con, 1)
assert ch["has_prior"] is True
assert ch["counts"] == {"same": 3, "added": 1, "removed": 0, "changed": 1}, \
    ch["counts"]
changed = [r for r in ch["rows"] if r["op"] == "changed"][0]
# WORD LEVEL INSIDE A CHANGED BLOCK: a rewrite usually moves a sentence, and
# a diff that can only say "this paragraph differs" makes him find it himself.
assert [w["text"] for w in changed["was_parts"] if w["op"] == "moved"] == ["12)."]
assert [w["text"] for w in changed["now_parts"] if w["op"] == "moved"] == ["40)."]
same = [r for r in ch["rows"] if r["op"] == "same"]
assert sum(len(r["blocks"]) for r in same) == 3, "unchanged runs travel as one row"
assert len(same) == 2, "two runs of them, either side of the rewritten one"

# ONE STEP OF HISTORY, and the comparison always names the LAST rewrite.
pages.save_page(con, 1, V1, "prose", "m")
back = pages.page_changes(con, 1)
assert back["counts"]["removed"] == 1, back["counts"]
assert back["counts"]["changed"] == 1, back["counts"]
print("the rewrite comparison reads prior_html at last, says which words "
      "moved, and always compares against the version just replaced OK")

# Put V2 back so the screen below has the richer comparison to render.
pages.save_page(con, 1, V2, "prose", "m")

# ------------------------------------------------------------ ON THE SCREEN
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
page = c.get("/world/1/entity/1")
assert page.status_code == 200, page.status_code
assert "/world/1/entity/1/rewrite" in page.text, \
    "the article offers the comparison once there is something to compare"
rw = c.get("/world/1/entity/1/rewrite")
assert rw.status_code == 200, rw.status_code
for n in ("1 rewritten", "1 added", "0 removed", "3 unchanged"):
    assert n in rw.text, (n, "his rule: no number is hidden")
assert 'class="rw-new"' in rw.text and "40)." in rw.text, \
    "the word that moved is marked, not just the paragraph"
# The entity page renders the article's own citations as marks.
assert 'data-cite="chapter:' in page.text, "the prose citations are live"
print("the entity page links the comparison and renders its citations, and "
      "the comparison shows every number OK")

con.close()
print("all article-citation tests passed")
