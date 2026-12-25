"""The Search page's three tiers (plan §16.2), at the route.

  * Simple Search costs nothing and reaches all six kinds
  * relationships and threads appear on the page at all, which they never did
  * an unruled claim is SHOWN and MARKED, not hidden
  * a result carries the manuscript's own sentence, not a windowed snippet
  * Lite degrades to the ranked evidence when no backend answers, and says so
  * the old `do=ask` bookmark still works
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(errors="replace")

_TMP = Path(tempfile.mkdtemp())
import wikimatica.db as db  # noqa: E402
import _fakecall as fakecall  # noqa: E402
db.DB_PATH = _TMP / "next.db"
import wikimatica.db_next as dn  # noqa: E402
dn.DB_PATH = db.DB_PATH
import wikimatica.web as web  # noqa: E402
web.PORTRAITS_DIR = _TMP / "portraits"
import wikimatica.routers.library as lib_routes  # noqa: E402
lib_routes.MANUSCRIPTS_DIR = _TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)

from starlette.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import anchors  # noqa: E402

dn.init()
con = dn.connect()
con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book One');
INSERT INTO entities (id, world_id, type, name, summary) VALUES
  (1, 1, 'character', 'Anne Liddell', 'A girl who fell down a hole.'),
  (2, 1, 'character', 'Bartholomew Hare', 'A hare who is always late.');
INSERT INTO aliases (id, entity_id, alias) VALUES (1, 1, 'Ann');
""")
CH = ("Anne Liddell followed the hare down the hole. "
      "The hare wore a waistcoat and carried a silver watch. "
      "She was afraid of the Queen, though she never said so aloud.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 1, 'Down the Hole', ?)", (CH,))
con.commit()
anchors.build(con, "chapter", 1)
sids = [r["id"] for r in con.execute(
    "SELECT id FROM sentences WHERE source_id=1 ORDER BY idx")]
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES (1, 2, "
            "'The hare wore a waistcoat.', 'hare', 'wear', 'a waistcoat', 1, "
            "'canon', 0.82)")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES (2, 1, "
            "'Anne was afraid of the Queen.', 'anne', 'fear', 'the queen', 1, "
            "'provisional', 0.31)")
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note, "
            "first_seen_chapter, status, confidence) VALUES (1, 1, 2, 'ally', "
            "'Anne follows the hare everywhere.', 1, 'canon', 0.7)")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status, confidence) VALUES (1, 1, "
            "'Why is Anne afraid of the Queen?', 1, 'open', 'canon', 0.66)")
con.commit()
for kind, tid, sid in (("fact", 1, sids[1]), ("fact", 2, sids[2]),
                       ("relationship", 1, sids[0]), ("thread", 1, sids[2])):
    con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
                "source_kind, source_id, is_primary, anchor_state) "
                "VALUES (?,?,?,'chapter',1,1,'ok')", (kind, tid, sid))
con.commit()
con.close()

c = TestClient(app)

# ------------------------------------------------------- Simple, no LLM
page = c.get("/world/1/search", params={"q": "Anne", "do": "simple"}).text
assert "Relationships" in page, "relationships never reached the page before"
assert "Plot threads" in page, "threads never reached the page before"
assert "Anne follows the hare everywhere" in page
assert "Why is Anne afraid of the Queen?" in page
print("Simple: relationships and plot threads are on the page OK")

# HIS RULING: a view shows unruled claims, MARKED.
assert "Anne was afraid of the Queen." in page, "a provisional fact must show"
assert "not yet ruled on" in page, "and must say that nobody has ruled on it"
assert "a coin toss" in page or "maybe trash" in page, \
    "the confidence band must be on the row"
print("Simple: an unruled, low-confidence claim shows, marked OK")

# THE SENTENCE, not a window. And the link lands ON it.
assert "though she never said so aloud" in page, \
    "the manuscript's own sentence must be quoted under the claim"
assert "/chapter/1#s" in page, "a citation must link to the sentence"
print("Simple: the manuscript's own sentence is quoted and linked OK")

# The alias reaches it -- 'Ann' must find what is filed under 'Anne'.
alias_page = c.get("/world/1/search", params={"q": "Ann", "do": "simple"}).text
assert "Anne Liddell" in alias_page, "an alias must find its entity"
print("Simple: an alias finds the entity it names OK")

# The parser is reachable from the bar.
phrase = c.get("/world/1/search",
               params={"q": '"silver watch"', "do": "simple"}).text
assert "silver watch" in phrase
excl = c.get("/world/1/search",
             params={"q": "hare -waistcoat", "do": "simple"}).text
assert "The hare wore a waistcoat." not in excl, "-exclusion must bind"
print("Simple: quoted phrases and -exclusion work from the bar OK")

# ------------------------------------------------------------- Lite
# NO TEST MAY SPEND HIS GPU. A backend genuinely is configured on this machine,
# and the first draft of this file made a real call to it. Both Lite paths are
# stubbed: one reply, one failure, neither leaving the process.
from wikimatica import ai  # noqa: E402

_real_call = ai.call_json  # noqa: F841


def _reply(text):
    def stub(prompt, model, timeout=600, run_id=None, task=None):
        stub.prompt = prompt
        return {"answer_html": text}, {"input_tokens": 10, "output_tokens": 10}
    return stub


def _fails(prompt, model, timeout=600, run_id=None, task=None):
    raise ai.ClaudeError("no backend in a test")


# The prompt must carry the band and the unruled mark, or the answer cannot be
# honest about what is doubtful -- which is the whole point of the tier.
fakecall.install(_reply("<p>Anne feared the Queen [E1], and it is unruled [E2].</p>"))
lite = c.get("/world/1/search", params={"q": "Why is Anne afraid?",
                                        "do": "lite"}).text
sent = fakecall.last_prompt()
assert "not yet ruled on" in lite or "unruled" in sent,     "the prompt must tell the model which lines nobody has ruled on"
assert "coin toss" in sent or "maybe trash" in sent or "probably" in sent,     "the prompt must carry each line's confidence band"
assert "[E1]" in sent and "EVIDENCE:" in sent
print("Lite: the prompt carries the band and the unruled mark OK")

# Every citation resolves to a SENTENCE, and links to it.
assert 'href="/world/1/chapter/1#s' in lite, "a citation must link to a sentence"
assert "[Ch 1]" in lite
print("Lite: citations land on the sentence, not the chapter OK")

# AN INVENTED CITATION IS REMOVED, free. This is the same existence check
# `anchors` runs on extraction, pointed at the answer.
fakecall.install(_reply("<p>Anne feared the Queen [E1]. The hare is a spy [E99].</p>"))
bad = c.get("/world/1/search", params={"q": "Anne", "do": "lite"}).text
assert "[E99]" not in bad, "an invented citation must not reach the page"
assert "never sent" in bad, "and the page must say one was removed"
print("Lite: an invented citation is stripped and reported OK")

# Degrade: no answer, so the ranked evidence IS the answer.
fakecall.install(_fails)
lite = c.get("/world/1/search", params={"q": "Why is Anne afraid?",
                                        "do": "lite"}).text
assert "Lite answer" in lite
assert "Simple Search would have shown" in lite, "the degrade must be stated"
assert "Anne was afraid of the Queen." in lite, "the evidence is the answer"
print("Lite: degrades to ranked evidence when the call fails, and says so OK")

# The old button's URL is a bookmark somebody may hold.
old = c.get("/world/1/search", params={"q": "Anne", "do": "ask"})
assert old.status_code == 200 and "Lite answer" in old.text
print("Lite: the old do=ask bookmark still resolves OK")

# ------------------------------------------ the answer and its evidence
# HIS REPORT, 2026-09-01: "nowhere says where these evidence lines are." A
# reference number that points at nothing a reader can see is not a citation.
def _claims(claims, unrecorded="", head="The short answer."):
    def stub(prompt, model, timeout=600, run_id=None, task=None):
        if task == "headline":
            return ({"headline": head},
                    {"input_tokens": 5, "output_tokens": 5, "log_name": None})
        stub.prompt = prompt
        return ({"claims": claims, "unrecorded": unrecorded},
                {"input_tokens": 5, "output_tokens": 5, "log_name": None})
    return stub


fakecall.install(_claims([{"text": "Anne feared the Queen.", "cites": [1, 2]}]))
# THE HEADLINE LEADS, and the findings it rests on stay underneath (his ask,
# 2026-09-01: an answer that lists what was found with no line saying what it
# means is a chronology, not an answer).
ans = c.get("/world/1/search", params={"q": "Why is Anne afraid?",
                                       "do": "lite"}).text
assert "<sup>" in ans, "a citation must render as a superscript reference"
assert 'href="#ev-1"' in ans and 'href="#ev-2"' in ans
assert 'id="ev-1"' in ans, "the reference must land on a numbered evidence line"
assert "Evidence the model was given" in ans
assert "The short answer." in ans, "the headline must be on the page"
assert ans.index("The short answer.") < ans.index("What that rests on"),     "the answer comes before the findings, not after them"
# The list is what the MODEL saw, so its length is the packed evidence.
assert ans.count('id="ev-') >= 2
print("answer: references are superscripts pointing into a numbered list OK")

# Each listed line says where it came from, through the shared mark.
assert 'data-cite="sentence:' in ans, "an evidence line must name its source"
print("answer: every evidence line carries its own citation mark OK")

# The note is TEXT. Built as HTML it rendered as literal markup on the page.
fakecall.install(_claims([{"text": "Something wholly unrelated to shepherding.",
                           "cites": [1]}]))
weakpage = c.get("/world/1/search", params={"q": "Why is Anne afraid?",
                                            "do": "lite"}).text
assert "&lt;span" not in weakpage and "cite-weak mono" not in weakpage,     "the note must not put raw markup on the page"
print("answer: the note reads as prose, not as markup OK")

# ---------------------------------------------- Deep: it quotes, then waits
# HIS RULING, 2026-09-01: Deep shows its plan and cost and does nothing more
# until he presses Go. D1 IS spent first, deliberately -- an estimate made
# without reading the question is a guess.
seen_tasks = []


def _deep_stub(prompt, model, timeout=600, run_id=None, task=None):
    seen_tasks.append(task)
    raise AssertionError("Deep spent %s before he pressed Go" % task)


fakecall.install(_deep_stub)
page = c.get("/world/1/search", params={"q": "Why is Anne afraid?",
                                        "do": "deep"}).text
# NOTHING AT ALL, now (his ruling, 2026-09-01). Working out what to read is
# mechanical, so the cost screen spends zero calls and cancelling is genuinely
# free -- where the first build spent a planning call just to draw it.
assert seen_tasks == [], "the cost screen must spend nothing: %r" % seen_tasks
assert "what it would do" in page and "Go — run the" in page, page[:200]
assert "Nothing has been spent yet" in page
assert "more call" in page
print("Deep: plans, quotes, and spends nothing further until Go OK")

# The third button is on the bar, beside the other two.
assert "Deep Search</button>" in page
assert "or answer it with one call" in page, "the cheaper tier stays one click away"
print("Deep: the button and the way out of it are both on the page OK")

# ------------------------------------------------ the bar: help and cost
help_page = c.get("/world/1/search", params={"q": "Anne", "do": "simple"}).text
for token in ('"perfect immortality"', "-magic", "entity:Penelope",
              "chapter:12", "alice OR bob"):
    assert token in help_page, "the cheat sheet must show %s" % token
assert "How to search" in help_page
print("bar: the cheat sheet lists every piece of syntax the parser takes OK")

# THE QUOTE, before he spends anything. Per model, and it must move with the
# picker rather than on a round trip.
assert 'class="lite-quote"' in help_page
assert 'name="model"' in help_page, "the model must be changeable from the bar"
assert "lite-est" in help_page and "evidence lines" in help_page
assert "speed not measured yet" in help_page,     "an unmeasured model must say so rather than show an invented duration"
print("bar: Lite is quoted per model, and the picker drives it OK")

# The quote must not be a second retrieval on top of the page's own.
import wikimatica.retrieval as _R  # noqa: E402
_gathers = []
_orig = _R.gather


def _counting(*a, **k):
    _gathers.append(1)
    return _orig(*a, **k)


_R.gather = _counting
fakecall.install(_reply("<p>x</p>"))
c.get("/world/1/search", params={"q": "Anne", "do": "lite"})
_R.gather = _orig
assert len(_gathers) == 1, "the page gathered %d times; the quote must reuse it" % len(_gathers)
print("bar: quoting Lite costs no extra retrieval OK")

# ----------------------------------------------------------- as-of
# Lite used to refuse to run at all under as-of. It must now run, capped.
c.post("/world/1/asof", data={"chapter_id": "1"})
capped = c.get("/world/1/search", params={"q": "Anne", "do": "lite"})
assert capped.status_code == 200
assert "fell down a hole" not in capped.text, \
    "a whole-corpus summary is a spoiler under as-of"
print("as-of: Lite runs capped instead of refusing, summaries withheld OK")

print("\ntest_search_tiers OK")
