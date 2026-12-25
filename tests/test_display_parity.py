"""P7, plan 12.2: one citation mark and one voice mark, on every surface.

Two rules, and a test that fails when a new screen breaks either:

  1. EVERY citation mark comes from `cite.mark`. A hand-rolled one looks the
     same and does not behave the same — `deep.py` built its own and was the
     one mark in the app with no `data-cite`, so Deep Search, the most
     expensive of the three, had the only citations you could not open.
  2. EVERY "who said this" comes from `cite.voice`. `facts.voice` and
     `facts.speaker_id` were computed by P4b and rendered by NOTHING for a
     week; the queue had a second, prose version of it glued onto the end of
     the claim text, so the card showed a sentence the record does not hold.

Measured on his record 2026-09-03: 13 of 143 facts are `spoken` and 10 name a
speaker. Four of those are King Oldsman describing Dracons — in the scene
where he is unloading the province on Utarou. A wiki that prints those in the
narrator's ink cannot be trusted about a liar, which is what this is for.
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

from wikimatica import cite, matrix, review  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent / "wikimatica"
TPL = ROOT / "templates"
NL = chr(10)


# ------------------------------------------------- NARRATION IS NOT MARKED
assert cite.voice("narrator") == ""
assert cite.voice("") == "" and cite.voice(None) == ""
# It is 130 of his 143 facts. A pill on every row saying `Narrator` is noise
# that hides the thirteen that matter — the signal is the exception.
said = cite.voice("spoken", "King Oldsman")
assert "Said" in said and "King Oldsman" in said
assert cite.voice("thought", "Utarou").startswith("<span class=\"voice")
# A speaker with a page is a link to it; one without is still named.
assert 'href="/world/1/entity/4"' in cite.voice("spoken", "May", "/world/1/entity/4")
assert "May" in cite.voice("spoken", "May")
print("narration is unmarked, speech and thought are, and a known speaker is "
      "a link OK")


# --------------------------------------------- ONE IMPLEMENTATION OF EACH
# No template and no module builds its own version of either mark.
offenders = []
for path in list(TPL.glob("*.html")) + list(ROOT.glob("*.py")):
    if path.name in ("cite.py", "_stylecore.html"):
        continue
    # COMMENTS DO NOT COUNT. The note explaining why `deep.py` must not build
    # its own mark quotes the markup it must not build, and a check that fires
    # on its own documentation is a check nobody will keep.
    body = "\n".join(
        ln for ln in path.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith(("#", "//", "*", "{#")))
    # A citation mark is `class="cite"` or `class="cite-ref"` on an anchor.
    if re.search(r'<(?:sup>)?<a[^>]*class="cite(?:-ref)?"', body):
        offenders.append((path.name, "hand-rolled citation mark"))
    if 'class="voice' in body:
        offenders.append((path.name, "hand-rolled voice mark"))
assert not offenders, offenders
# And positively: the two helpers are reachable from Jinja, so a template
# never has a reason to build one.
assert web.jinja_env.globals["cite_mark"] is cite.mark
assert web.jinja_env.globals["voice_mark"] is cite.voice
print("nothing outside cite.py builds either mark, and both are Jinja globals "
      "OK")


# ------------------------------- THE CLAIM IS THE CLAIM, NOT THE CLAIM PLUS
import inspect  # noqa: E402

assert not hasattr(review, "_voice_note"), \
    "the second, prose implementation must be gone, not merely unused"
# The behavioural half of this is asserted below, once there is a spoken fact
# to run it on: `_claim_text` must hand back the record's own sentence.


# ---------------------------------------------- AND IT IS ON EVERY SURFACE
con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'W',1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) VALUES "
            "(1,1,1,'One','Dracons has zero natural resources, said the King.')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(1,1,'Dracons','location','canon'),"
            "(2,1,'King Oldsman','character','canon')")
# One spoken fact with a named speaker, one plain narration, so every surface
# is checked for BOTH: the mark where it belongs and silence where it does not.
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "status, confidence, chapter_id, voice, speaker_id, origin) VALUES "
            "(1,1,'Dracons has zero natural resources.','dracons','have',"
            "'zero natural resources','canon',0.9,1,'spoken',2,'ai')")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "status, confidence, chapter_id, voice, origin) VALUES "
            "(2,1,'Dracons is a province.','dracons','be','a province',"
            "'canon',0.9,1,'narrator','ai')")
# And one waiting to be ruled on, so the queue has something to show.
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "status, confidence, chapter_id, voice, speaker_id, origin) VALUES "
            "(3,1,'Dracons is useless to develop.','dracons','be','useless',"
            "'provisional',0.5,1,'spoken',2,'ai')")
# A REAL CITED SENTENCE, so the appendix's mark can resolve to it. Without
# one the mark falls back to the chapter — correct behaviour, and not what
# this is checking.
# A sentence is a SPAN of its chapter, not a copy of the words: the text is
# sliced back out with start_char/end_char.
con.execute("INSERT INTO sentences (id, source_kind, source_id, idx, "
            "start_char, end_char, hash) VALUES "
            "(1,'chapter',1,1,0,52,'h')")
for fid in (1, 2, 3):
    con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
                "source_kind, source_id, is_primary) VALUES "
                "('fact',?,1,'chapter',1,1)", (fid,))
con.commit()

# THE CLAIM IS THE CLAIM, NOT THE CLAIM PLUS. It used to come back as
# `Dracons has zero natural resources.  — according to King Oldsman`, so the
# card showed a sentence the record does not hold and an edit started from it.
spoken = con.execute("SELECT * FROM facts WHERE id=1").fetchone()
assert review._claim_text(con, "fact", spoken) == \
    "Dracons has zero natural resources.", review._claim_text(con, "fact", spoken)
print("the queue's claim text is the record's claim, with voice as its own "
      "field OK")

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
MARK = 'class="voice voice-spoken"'

surfaces = {
    "search": c.get("/world/1/search", params={"q": "Dracons"}).text,
    "entity article": c.get("/world/1/entity/1").text,
    "queue list": c.get("/world/1/queue", params={"view": "list"}).text,
}

# A READING SURFACE CARRIES THE SENTENCE; WHO SAID IT IS ONE HOVER AWAY.
# His ruling, 2026-09-03: "move the said to live entirely in the tool tip".
# It rides on the citation mark as `data-derived` and the popup draws it
# under its own heading, so the page stays one thing per line.
for name in ("search", "entity article"):
    body = surfaces[name]
    assert 'data-derived="Said · King Oldsman"' in body,         f"{name} does not carry who said it into its citation"
    assert MARK not in body,         f"{name} still shows the voice mark beside the claim"

# A RULING SURFACE STILL SHOWS IT. The queue is where a claim is judged, and
# whether it is the book speaking or a character is the judgement — there is
# no citation box on a queue row to hover instead.
queue = surfaces["queue list"]
assert MARK in queue and "King Oldsman" in queue,     "the queue must say whose claim it is on the row"

# AND NARRATION IS SILENT EVERYWHERE. A test that only checked the mark
# appears would pass on a page that marked everything.
for name, body in surfaces.items():
    assert "voice-narrator" not in body, f"{name} marks narration"
print("the reading surfaces carry who said it into the citation popup, the "
      "queue says it on the row, and nothing marks narration OK")

# THE CARD VIEW builds its DOM in JavaScript, so its mark is rendered on the
# server and handed over — one implementation, two renderers.
card = review.card(con, "fact", 3)
assert card["voice"] == "spoken" and card["speaker_name"] == "King Oldsman"
assert MARK in card["voice_html"]
assert review.card(con, "fact", 2)["voice_html"] == "", "narration, unmarked"
assert "voice_html" in (TPL / "review_next.html").read_text(encoding="utf-8"), \
    "the card view must render the server's mark, not build its own"
# And the LIST rows carry the same three fields, or the two views disagree.
rows = {r["id"]: r for r in review.pending(con, 1, kind="fact")}
assert rows[3]["voice"] == "spoken" and rows[3]["speaker_name"] == "King Oldsman"
print("the card and the list carry the same voice, from the same helper OK")


# ----------------------------------------- DEEP'S CITATIONS OPEN LIKE THE REST
from wikimatica import deep  # noqa: E402

from wikimatica import ask as ask_mod  # noqa: E402

# ONE HELPER FOR AN ANSWER'S CITATION (his note, 2026-09-03: the citations in
# Deep Search must use the same thing). They had assembled their own `mark`
# calls with different arguments, so the two most expensive screens in the app
# disagreed about what a citation points at — Lite resolved to the SENTENCE
# and Deep to the CHAPTER, whose popup shows the chapter's opening lines
# rather than the sentence that was actually cited.
for mod in (deep, ask_mod):
    src = inspect.getsource(mod)
    assert "answer_mark(" in src, f"{mod.__name__} must use the shared helper"
    assert 'class="cite-ref" href' not in src, \
        f"{mod.__name__} must not build its own mark"
# PREFERRING THE SENTENCE IS THE WHOLE OF THE DIFFERENCE, and it lives in one
# place now.
by_sentence = cite.answer_mark(1, "Ch 3", "/x", sentence_id=42,
                               kind="chapter", target_id=7)
assert 'data-cite="sentence:42"' in by_sentence
# ...and a passage with no sentence still resolves, to its chapter.
by_chapter = cite.answer_mark(1, "Ch 3", "/x", kind="chapter", target_id=7)
assert 'data-cite="chapter:7"' in by_chapter
assert "<sup>" in by_sentence and "<sup>" in by_chapter, \
    "an answer's citation is a superscript reference, on both"
print("Lite and Deep make an answer's citation with one helper, and it "
      "resolves to the sentence on both OK")


# ------------------------------- ONE THING ON THE LINE, THE REST ON HOVER
# His ruling, 2026-09-03, settled over three passes: the citation on its own
# line under the claim, and who said it "living entirely in the tool tip".
art = surfaces["entity article"]
assert 'class="prov-cite"' in art
assert 'class="prov-voice"' not in art, \
    "who said it is not on the line any more"
assert 'data-derived="Said · King Oldsman"' in art, \
    "the mark carries it into its own popup instead"
# The appendix points at the SENTENCE, not merely its chapter: a chapter
# popup shows the chapter's opening lines, which is not the cited sentence.
assert 'data-cite="sentence:' in art, \
    "the appendix mark must resolve to the sentence it cites"
# The popup renders it in its own block, styled unlike the quotation — dashed
# against the blockquote's solid rule — and in STANDARD CASE, because inside a
# popup it already has the reader's whole attention.
base_js = (TPL / "base.html").read_text(encoding="utf-8")
assert "cp-derived" in base_js and "data-derived" in base_js
core = (TPL / "_stylecore.html").read_text(encoding="utf-8")
assert ".citepop .cp-derived" in core and "border-top:1px dashed" in core
derived_rule = core.split(".citepop .cp-derived-val {")[1].split("}")[0]
assert "text-transform" not in derived_rule, \
    "the derived value reads in standard case, not the mark's capitals"
# ONE VOCABULARY EITHER WAY: the popup's words and the queue's mark are the
# same words, from the same place.
assert cite.said_note("spoken", "King Oldsman") == "Said · King Oldsman"
assert cite.said_note("narrator") == "" and cite.said_note("spoken") == "Said"
for kind, label in cite.VOICE_LABELS.items():
    assert cite.said_note(kind).startswith(label)
    assert label in cite.voice(kind), "both read the one vocabulary"
print("the citation is the only thing on the line, and who said it is in the "
      "popup, in standard case OK")

con.close()
# --------------------------------------------------------------- NAME CASING
# HIS RULING, 2026-09-04: "ALL entries use their capitalized form of their
# name and aliases as if it's the first thing in a sentence, nothing to do
# with how it's actually used, just a visual thing for my own sake."
#
# WHY IT NEEDED A TEST RATHER THAN A FIX. `display_name` had existed since
# plan 4.2 and was called from THREE templates out of twenty, so lower-case
# titles kept reaching the wiki from the other seventeen. A helper nobody is
# obliged to call is a convention, not a rule; this is the rule.
from wikimatica.web import display_name  # noqa: E402

# Rule 1, the 4.2 ruling unchanged: an entirely lower-case name is
# title-cased, and the small words stay small unless they open it.
assert display_name("skill tree") == "Skill Tree"
assert display_name("green slime") == "Green Slime"
assert display_name("the duke of dracons") == "The Duke of Dracons"
assert display_name("goblin") == "Goblin"
# Rule 2, his 2026-09-04 addition: everything else keeps its own casing and
# gains a capital, as though it opened a sentence.
assert display_name("the Duke of Dracons") == "The Duke of Dracons"
assert display_name("the King") == "The King"
# ...and a name that ALREADY opens with a capital is returned untouched, so
# the author's own spelling is never rewritten.
for kept in ("Pinklia", "McDonald", "Ai-Megle", "Duke of DRACONS"):
    assert display_name(kept) == kept, kept
# `capitalize()` would have failed that last one by lower-casing the tail.
assert display_name("") == "" and display_name(None) == ""
print("a lower-case name is title-cased, every other name gains a capital, "
      "and his own casing is never rewritten OK")

# ONE SPELLING IN A TEMPLATE, and it is the filter. The global was the reason
# seventeen screens could forget: `{{ e.name }}` and `{{ display_name(e.name)
# }}` both read fine at a glance, and only one of them is right.
assert "named" in web.jinja_env.filters
assert "display_name" not in web.jinja_env.globals, (
    "two ways to spell one rule is how the rule gets missed")

# WHAT COUNTS AS RENDERING A NAME, and what is exempt. The scan is
# DENY-BY-DEFAULT: a new screen that prints `{{ e.name }}` fails here until
# somebody either pipes it through `named` or declares below why it is not an
# entity. That is the mechanical part of "mechanical enforcement" - the next
# template cannot quietly reopen this.
NAME_EXPR = re.compile(r"\{\{[^}]*(?:\.name|\.alias\b|_name|aliases)[^}]*\}\}")

# Expressions that LOOK like a name and are not one. Keyed by file, because
# `m.name` is an entity on wiki.html and a MODEL on base.html, and a blanket
# exemption would have let the real one through.
NOT_A_NAME = {
    # worlds, works and stories: his own titles, typed by him
    ("base.html", "w.name"), ("library.html", "w.name"),
    ("carry.html", "w.name"),
    ("reader.html", "s.name"), ("timeline.html", "s.name"),
    # the machinery: models, profiles, dials, themes, backends, tasks
    ("base.html", "m.name"), ("base.html", "pr.name"),
    ("profiles.html", "p.name"), ("profiles.html", "cat.name"),
    ("_profile_questions.html", "by_key"),
    ("appearance.html", "t.name"), ("appearance.html", "editing.name"),
    ("settings_dials.html", "d.name"), ("scan.html", "d.name"),
    ("settings_calls.html", "r.name"), ("setup.html", "c.name"),
    # files and snapshots on disk
    ("logs.html", "f.name"), ("manuscripts.html", "s.name"),
    ("manuscripts.html", "wk.source_name"), ("manuscripts.html", "d.name"),
    ("housekeeping.html", "s.name"), ("restore.html", "s.name"),
    ("restore.html", "chosen.name"),
    # the bundled challenge manuscript's title
    ("lab.html", "challenge_name"),
    # an infobox view's name: his own title for it, typed by him
    ("site_article.html", "v.name"), ("entity.html", "iv.name"),
    ("infobox.html", "v.name"), ("infobox.html", "current.name"),
    # a failed step's task name, not an entity
    ("diagnostics.html", "e.name or"),
    # form field names and counts, which are never drawn as a name
    ("_picker.html", "{{ name }}"), ("base.html", "field_name"),
    ("logs.html", "entry_name"),
    ("cast.html", "new_names"), ("dashboard.html", "parts.aliases"),
    ("queue.html", "pending_aliases"), ("run_detail.html", "stats.aliases"),
    ("queue.html", "e.dup_name or e.spinoff"),
    # the profile in use, which is machinery again
    ("secondlook.html", "profile_name"), ("settings_dials.html", "profile_now.name"),
    # CASED BY THE CALLEE, not skipped. `said_note` and `voice_mark` case the
    # speaker inside `cite`, so every surface that shows one gets it from
    # the same place. Piping here as well would case an already-cased name.
    ("search.html", "said_note("),
}


def _exempt(fname: str, expr: str) -> bool:
    if "| lower" in expr or "|lower" in expr:
        return True          # a client-side search haystack, cased to match
    if "world.name" in expr or "world_name" in expr or "story_name" in expr:
        return True          # the world and story titles he typed himself
    if "attribute='name'" in expr:
        return True          # a map() inside a haystack
    return any(f == fname and k in expr for f, k in NOT_A_NAME)


raw = []
for path in sorted(TPL.glob("*.html")):
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for m in NAME_EXPR.finditer(line):
            expr = m.group(0)
            if "named" in expr or _exempt(path.name, expr):
                continue
            raw.append(f"{path.name}:{i}  {expr}")
assert not raw, (
    "these render a name without the `named` filter - pipe it through, or "
    "declare it in NOT_A_NAME if it is not an entity:" + NL + NL.join(raw))
print(f"every name render in {len(list(TPL.glob('*.html')))} templates goes "
      "through one filter, and a new one cannot skip it OK")

# THE SURFACES A FILTER CANNOT REACH, each fixed at the last point Python
# holds the row: the review stream draws its cards in JavaScript, the queue
# listing reads the claim column directly, the speaker rides inside the voice
# mark, and an Obsidian note's name IS its link target.
import wikimatica.obsidian as _obs  # noqa: E402

assert "display_name" in inspect.getsource(review._shown)
assert "display_name" in inspect.getsource(review._claim_text)
assert "display_name" in inspect.getsource(_obs.note_names), (
    "case the [[link]] without casing the file and the vault loses every "
    "connection")
assert review.NAME_CLAIM_KINDS == {"entity", "alias", "cast"}
assert cite.said_note("spoken", "the King") == "Said · The King"
assert "The King" in cite.voice("spoken", "the King")
# ...and a claim that is PROSE is never touched, because capitalising the
# book's own sentence would be editing the manuscript to draw a name.
assert "fact" not in review.NAME_CLAIM_KINDS
print("the JavaScript stream, the queue listing, the speaker mark and the "
      "Obsidian note name all take the same casing OK")

print("all display-parity tests passed")
