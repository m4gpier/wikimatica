"""What a thread IS, and where its answer is allowed to be.

MEASURED ON HIS FIRST COMPLETE 48-CHAPTER RUN, 2026-09-04. 204 threads were
left open and the payoff check spent 194 calls and nine and a half minutes
closing exactly ONE of them. It was not failing to answer the questions; it
was being handed questions with no answer.

SIX STEMS PRODUCED 173 OF THE 204:

    62x  What is the significance of ...     23x  What is the nature of ...
    55x  What is the reason behind ...       18x  What is the full extent of
     9x  What is the impact of ...            6x  What are the implications

"What is the significance of Kinnby's motivation to impress Topman?" has no
answer anywhere in the book, ever. It is a comprehension question, and the
193 refusals the payoff returned were all correct.

AND THE THREADS PER CHAPTER CLUSTERED AT THE CAP: 22 of his 42 scanned
chapters produced exactly six. The ask said "At most 6 from this chapter" and
the model read a ceiling as a target.

TWO ENDS, and this pins both.

  THE ASK AND THE DOOR   a thread must ask for something the story can later
                         STATE. The ask says so, the door enforces it, and
                         the ceiling stops being advertised as a number to
                         reach. On his 204: 170 refused as interpretation, 1
                         as an orphaned pronoun, 33 kept - and the 33 read
                         like plot threads.

  THE PAYOFF             his report: "many of the questions could've been
                         answered within the same chapter as well." Right,
                         and structural - `_later_chapters`,
                         `payoff_candidates` and `payoff_fallback` all
                         filtered `ordinal > planted`, excluding the planting
                         chapter whole. His chapters run to a median of 88
                         sentences. Measured after the change: 128 of 204
                         threads (63%) gained same-chapter evidence, 421
                         lines of it.
"""
import inspect
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import (anchors, db_next as dn, extract, intake,  # noqa: E501
                        dials, matrix, runlog, scan, threadcheck)

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
import wikimatica.db as _db_iso  # noqa: E402

_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
dn.init()
con = dn.connect()
NL = chr(10)
TPL_DIR = (Path(__file__).resolve().parent.parent
           / "wikimatica" / "templates")


# ------------------------------------------- 1. THE DOOR KNOWS THE DIFFERENCE
# Real wording from his run, both sides. The kept ones are his - every one of
# the 33 survivors reads like this.
INTERPRETATION = [
    "What is the significance of Kinnby's motivation to impress Topman?",
    "What is the reason behind the demand to declare war on Oldser?",
    "What is the nature of the magical menu?",
    "What is the full extent of Henrek's knowledge about the Church?",
    "What is the impact of the ruling on the province?",
    "What are the implications of the Avoisan Testament?",
]
PLOT = [
    "What will happen to Julia now that she has been transformed?",
    "What will be the outcome of the public trial Henrek has announced?",
    "Who left the sealed letter under the gate?",
    "Why did Utarou leave instructions for handling surprise visits?",
    "What is the true purpose of Ghaeltifts' meeting with Utarou?",
    "How will Utarou ensure that Hope's children inherit the traits?",
]
for q in INTERPRETATION:
    assert intake._interpretive(q), q
for q in PLOT:
    assert not intake._interpretive(q), (
        "a question the story can answer must not be refused: " + q)
print(f"the door tells {len(INTERPRETATION)} interpretation questions from "
      f"{len(PLOT)} plot ones OK")

# A HALF THAT LOST ITS SUBJECT. `thread_split: both` keeps the tail of a
# compound question, and his record carried "how does it function?" as a row
# of its own - a question naming nothing, which nothing can ever answer.
assert intake._orphan("how does it function?")
assert intake._orphan("what responsibilities does it entail?")
# ...while a question that NAMES somebody stands up however it opens.
assert not intake._orphan("Why did Utarou leave instructions for them?")
assert not intake._orphan("Who left the sealed letter under the gate?")
print("a split tail whose subject is a pronoun is refused; a question that "
      "names somebody is kept OK")

# REFUSED, NOT DELETED - it goes through the same door every other kind uses,
# so a wrongly-refused question is visible in the run rather than gone.
door = inspect.getsource(intake.take_threads)
assert "_interpretive(" in door and "_orphan(" in door
assert "out.refused.append((item, why))" in door, \
    "a shape ruling must land in refused with its reason, like the others"
print("both guards rule at the door and their refusals carry a reason OK")


# ------------------------------------------------- 2. THE ASK SAYS THE SAME
ask = extract.ASKS["threads"] if hasattr(extract, "ASKS") else ""
if not ask:
    src = (Path(__file__).resolve().parent.parent / "wikimatica"
           / "extract.py").read_text(encoding="utf-8")
    ask = src.split('"threads": (', 1)[1].split('"aliases":', 1)[0]
for word in ("significance", "reason", "nature", "extent", "impact",
             "implications"):
    assert word in ask, f"the ask must name {word} as a shape it refuses"
assert "outcome" in ask and "identity" in ask, \
    "and it must say what a thread may ask for, not only what it may not"
# THE CEILING IS NO LONGER A TARGET.
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "extract.py").read_text(encoding="utf-8")
assert 'f". At most {cap} from this chapter"' not in src, (
    "22 of his 42 chapters produced exactly the cap: a number the model is "
    "shown as a limit is a number it fills")
# THE CAP SUPPRESSES, NOT THE PROMPT AS WELL (2026-09-04): "Most
# chapters plant NONE" beside a length-derived cap of one to four was
# two suppressions for one job, and against his framing of the feature
# as a reader asking ANY question they might have.
assert "Most chapters plant NONE" not in src
assert "At most {cap} from this chapter" in src, \
    "the true ceiling still has to be stated, just not as the goal"
assert "and fewer where the " in src, "the ceiling reads as a limit"
# AND THE ASK CARRIES NO EXAMPLE AT ALL - not one of his, and not a made-up
# one either. This is the THIRD time an example in the answer's own shape has
# been copied into the answer: the linter's messages carried a heading from
# his book, the article prompt carried a section, and this ask carried
# `"Who left the sealed letter?" is a thread` - which his run 8 duly recorded
# against chapter 1 of a book containing no sealed letter.
#
# CHECKING FOR HIS NAMES WAS NOT ENOUGH, and that is the lesson: the previous
# version of this assertion passed while the generic example sat in the ask
# untouched. A model copies the SHAPE, and a shape does not need his names.
for name in ("Utarou", "Henrek", "Julia", "Ghaeltifts", "Avoisan", "Kinnby"):
    assert name not in ask, f"his own book must not be an example: {name}"
_quoted = re.findall(r'"[^"]{8,80}\?"', ask)
assert not _quoted, (
    "a question quoted in the ask is a question the model reports back: "
    + str(_quoted))
assert "sealed letter" not in ask

# AND IT ASKS AFTER, NOT DURING (his ruling, 2026-09-04): *"phrased in a way
# to the LLM that it has the facts, like 'Based on these facts what are the
# biggest questions you have AFTER reading this chapter', not during"*.
assert "AFTER reading" in ask, ask[:120]
assert "not the ones you had while reading" in ask
# ...and it is SHOWN those facts. `_pack` runs events and facts before
# threads on any profile that gives them their own calls, so both are on the
# record by then - they were simply never put in front of it.
_src = (Path(__file__).resolve().parent.parent / "wikimatica"
        / "extract.py").read_text(encoding="utf-8")
assert 'if "threads" in kinds and chapter_id:' in _src, (
    "the threads call must be shown what the chapter established")
assert "What this chapter ESTABLISHED" in _src
print("the ask states the shape rule, the ceiling is no longer the goal, and "
      "nothing of his book is in it to copy OK")


# -------------------------- 3. THE PAYOFF READS THE REST OF ITS OWN CHAPTER
# One chapter: the question is raised at line 2 and answered at line 5, with
# a decoy at line 1 that comes BEFORE the question.
CH1 = ("The gate stood open every night that summer. "
       "A sealed letter lay under the gate one morning. "
       "Nobody in the house would admit to touching it. "
       "The rain went on for a week. "
       "Marta broke the seal and confessed she had left it herself. ")
CH2 = "Spring came, and the gate was mended at last. "
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1,1,1,?)", (CH1,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(2,1,2,?)", (CH2,))
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)
idx = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_kind='chapter' AND "
    "source_id=1")}

con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (1,1,?,1,'ai')",
            ("Who left the sealed letter under the gate?",))
con.commit()
anchors.cite(con, "thread", 1, idx[1], primary=True)   # the second sentence

# THE CUT IS THE SENTENCE. Everything after the line the question was drawn
# from is evidence; the line before it is not, because a question cannot be
# answered before it is asked.
assert threadcheck._planted_at(con, 1, 1) == 1
cands = threadcheck.payoff_candidates(con, 1)
texts = " | ".join(c["text"] for c in cands)
assert "Marta broke the seal" in texts, (
    "the answer is in the planting chapter, five lines after the question - "
    "this is the case his run could never close")
assert "The gate stood open" not in texts, (
    "a line BEFORE the question cannot answer it")
own = [c for c in cands if c["chapter_id"] == 1]
assert own, "the planting chapter must reach the shortlist at all"
print(f"the payoff sees {len(own)} line(s) from the rest of the planting "
      "chapter, and nothing from before the question OK")

# AND THE GATE THAT DECIDES WHETHER TO ASK counts that chapter too.
assert threadcheck._later_chapters(con, 1) >= 2, (
    "the rest of the planting chapter is book that comes after the question")
# AND AN UNAVAILABLE CHECK IS AN ABSENT CHECK, his standing rule. A
# thread with no cited sentence has no known place in its chapter, so
# "after the question" cannot be answered and the chapter stays out
# whole - reading unknown as "all of it" would offer the line that
# RAISED the question as the line that settles it.
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (2,1,?,1,'ai')",
            ("Who mended the gate?",))
con.commit()
assert threadcheck._planted_at(con, 2, 1) == -1
assert threadcheck._later_chapters(con, 2) == 1, (
    "with no line to cut at, only the chapters after it count")
assert not [c for c in threadcheck.payoff_candidates(con, 2)
            if c["chapter_id"] == 1], (
    "an unanchored thread must not be answered by its own chapter")
for fn in (threadcheck.payoff_candidates, threadcheck.payoff_fallback):
    s = inspect.getsource(fn)
    assert "c.ordinal > ?" not in s or "_after_planting" in s, (
        f"{fn.__name__} still excludes the planting chapter whole")
print("the answerable-yet gate counts the planting chapter, and neither "
       "candidate path excludes it whole OK")

# THE FALLBACK TOO - the events path, for a thread whose wording shortlists
# nothing. An event with no citation has no place in the chapter and is left
# out rather than guessed at.
fb_src = inspect.getsource(threadcheck.payoff_fallback)
assert "_after_planting" in fb_src
assert re.search(r"ev\.id IN", fb_src), \
    "the planting chapter's own later events are named explicitly"
print("the events fallback carries the planting chapter's later events OK")

# ------------------------ 4. A FULL RECHECK OF WHAT IS ALREADY ON THE RECORD
# The door guards NEW threads. His 204 existing ones are reached by the
# reread button, and two things had to change before pressing it was worth
# the calls.

# THE MECHANICS NOMINATE, THE MODEL RULES. A thread already on the record is
# his; retiring 170 of them on a regex is a verdict a regex has not earned.
# So the shape is a MARK on the line, from the same helper the door uses, and
# the reread decides.
assert threadcheck._shape_note(
    "What is the significance of the ruling?").startswith("asks what")
assert threadcheck._shape_note("how does it function?")
assert threadcheck._shape_note("Who left the sealed letter under the gate?") == ""
assert "intake" in inspect.getsource(threadcheck._shape_note), (
    "one implementation with the door, or the reread comes to disagree with "
    "what a scan admits")

shown = threadcheck.build_prompt(con, [1, 2])
assert "[shape:" not in shown.split("--- THREADS ---")[1], (
    "neither fixture thread is interpretation-shaped, so neither is marked")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (3,1,?,1,'ai')",
            ("What is the significance of the mended gate?",))
con.commit()
marked = threadcheck.build_prompt(con, [1, 3]).split("--- THREADS ---")[1]
assert "[3] What is the significance" in marked and "[shape:" in marked
assert "[1] Who left the sealed letter" in marked
assert marked.count("[shape:") == 1, "only the one that earned it is marked"
# AND THE ASK SAYS THE MARK IS A NOTE, not the answer - or the model stops
# reading the question and rules on the mark.
assert "the mark is a note, not the answer" in threadcheck.PROMPT
assert "significance" in threadcheck.PROMPT and "implications" in threadcheck.PROMPT
print("the reread is handed the shape as a cue on the line, and told it is a "
      "cue OK")

# AND THE PAYOFF NO LONGER ASKS ABOUT WHAT THE REREAD JUST SETTLED.
# `job_threads` hands both halves the SAME id list, so before this a thread
# retired sixty seconds earlier still cost a call - ~170 of them on his
# record, which is the whole saving this recheck exists for.
matrix.seed_calls(con)


class _Fake:
    """Answers every payoff with "no", and counts what it was asked."""

    supports_schema = True

    def __init__(self):
        self.asked = 0

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.asked += 1
        return {"text": json.dumps({"answered": False, "by": [], "why": ""}),
                "input_tokens": 1, "output_tokens": 1, "estimated": False}


con.execute("UPDATE threads SET status='obsolete' WHERE id=3")
con.execute("UPDATE threads SET thread_state='paid_off' WHERE id=2")
con.commit()
f = _Fake()
got = threadcheck.check_payoff(con, [1, 2, 3], world_id=1, model="m",
                               provider=f, profile="medium")
assert got["asked"] <= 1, (
    "a retired thread and a paid-off one must not buy a call: " + str(got))
assert f.asked <= 1, f.asked
print(f"the payoff asks about {got['asked']} of 3 - the retired and the "
      "already-answered cost nothing OK")

# THE HEADLINE QUOTES WHAT IT WILL SPEND, not what it was handed.
pay_src = inspect.getsource(threadcheck.check_payoff)
assert pay_src.index("still_open") < pay_src.index("question(s) to ask"), (
    "a headline naming a number the pass will not spend is worse than none")
print("and it says how many it will ask AFTER deciding, not before OK")

# ------------------------------ 5. THE PASS SAYS WHETHER IT CLOSED OR ASKED
# HIS RUN, 2026-09-03, at profile `max` with `thread_apply: auto`:
#
#     lv=detail    payoff check over 194 thread(s): 1 CLOSED; ...
#     lv=headline  Payoff check over 194 open thread(s): 1 PROPOSED CLOSED
#                  - rule on them in the Queue
#
# Two summaries of one pass, and the TRUE one was the one hidden unless he
# ticks "every step". Thread 20 is `paid_off`/`canon` on his record with its
# proposal accepted and its payoff citation written - it HAD closed
# automatically - and the headline he reads said it was waiting for him. He
# asked for a behaviour he already had, which is what a wrong report costs.
class _Answers:
    """Says the story answered it, and names the first line shown."""

    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        return {"text": json.dumps({"answered": True, "by": [1],
                                    "why": "the seal is broken"}),
                "input_tokens": 1, "output_tokens": 1, "estimated": False}


def _payoff_says(apply_value):
    """Run the payoff over thread 1 and return (line, level)."""
    con.execute("UPDATE threads SET thread_state='open', status='provisional' "
                "WHERE id=1")
    con.execute("DELETE FROM proposals WHERE target_kind='thread'")
    con.commit()
    heard = []
    threadcheck.check_payoff(
        con, [1], world_id=1, model="m", provider=_Answers(),
        say=lambda m, lv=None: heard.append((m, lv)), profile="medium",
        run={"thread_apply": apply_value})
    return [(m, lv) for m, lv in heard if "payoff check over" in m][0]


line, level = _payoff_says("auto")
assert "1 closed" in line and "proposed" not in line, line
assert "rule on them in the Queue" not in line, (
    "it applied the close; there is nothing to rule on")
assert level == runlog.HEADLINE, (
    "the pass's own account was filed as detail, which is why he never saw "
    "it: a summary is a headline")
print(f"auto: {line.strip()[:70]} ... at {level} OK")

line, level = _payoff_says("queue")
assert "1 proposed closed" in line, line
assert "rule on them in the Queue" in line, (
    "when it only proposes, the line has to say what he does next")
assert level == runlog.HEADLINE
print(f"queue: {line.strip()[:70]} ... at {level} OK")

# AND THERE IS ONLY ONE SUMMARY. The call site's copy could not know whether
# `thread_apply` had let the pass apply, so it guessed, and guessed wrong on
# every Everything run there has ever been.
finish_src = inspect.getsource(scan.finish)
payoff_says = [ln for ln in finish_src.splitlines()
               if "say(" in ln and "Payoff check over" in ln]
assert not payoff_says, (
    "a second summary at the call site is how the log came to contradict "
    f"itself: {payoff_says}")
print("and scan.finish writes no second summary of its own OK")

# ------------------ 6. ONE NAME, ONE SETTING, ONE COUNT, FOR ONE PASS
# HIS REPORT, 2026-09-04: "This is a part of the UI, need to unify things a
# bit more. I'm running this from the 'Close answered threads' button in
# timeline right now." Two screens posted to ONE route under two names:
#
#   Timeline   CLOSE ANSWERED THREADS   "Closing every thread the book has
#                                        answered"      N still open, M closed
#   Threads    REREAD THE THREADS       "Rereading every thread mark"   N open
#
# `test_queue_parity` could not catch it: it walks LINKS, and this is a POST.
from wikimatica import secondlook  # noqa: E402

# EVERY JOB IS DECLARED, and nothing is declared that is not a job. `JOBS`
# was a bare tuple of seven keys, so nothing said what any of them was called
# or what pressing it needed set - the gap `dials.py` filled for the dials.
assert set(secondlook.PRESETS) == set(secondlook.JOBS), (
    set(secondlook.PRESETS) ^ set(secondlook.JOBS))
for key, spec in secondlook.PRESETS.items():
    for field in ("label", "modal", "help", "sets"):
        assert spec.get(field), f"{key} declares no {field}"
    # A PRESET SETS DIALS THAT EXIST, and names its own job.
    assert spec["sets"]["second_look_jobs"] == key, spec
    for dial in spec["sets"]:
        assert dials.of(dial), f"{key} sets an undeclared dial: {dial}"
# ...and an unknown job answers rather than raising: a stale button in a
# cached page must not take down the screen it is on.
assert secondlook.preset("nonesuch") == {}
print(f"all {len(secondlook.PRESETS)} second-look jobs are declared with a "
      "name, a modal, a help line and the settings they apply OK")

# NEITHER SCREEN WRITES ANY OF IT. Both call the shared macro, so a third
# surface cannot invent a third verb for the same POST.
for name in ("timeline.html", "threads.html"):
    src = (TPL_DIR / name).read_text(encoding="utf-8")
    assert 'pass_button(world.id, "threads"' in src, f"{name} bypasses the macro"
    assert "threads/reread" not in src, (
        f"{name} still posts to the old address by hand")
    for gone in ("CLOSE ANSWERED THREADS", "REREAD THE THREADS"):
        assert gone not in src, f"{name} still names the pass itself: {gone}"
base = (TPL_DIR / "base.html").read_text(encoding="utf-8")
assert "macro pass_button(" in base and "preset(job)" in base
print("both screens render the button from one macro and one declaration OK")

# THE OLD ADDRESS STILL WORKS, and delegates rather than duplicating - his
# rule: unify by porting, never by removing function.
from wikimatica.routers import misc, threads_notes as _tn  # noqa: E402

route = inspect.getsource(_tn.threads_reread)
assert "second_look_preset" in route, (
    "a bookmark on /threads/reread must still work, through the one launcher")
assert "start_second_look" not in route, "and must not be a second launcher"
print("the original address still answers, through the general launcher OK")

# ONE ANSWER TO "HOW MANY ARE OPEN". The Timeline ran its own COUNT and the
# Threads screen summed its own lists, so one record answered 203 and 215 on
# the same day - the twelve the reread had already ruled were never threads.
# `threads` carries TWO states and both decide.
rows = con.execute("SELECT id, status, thread_state FROM threads").fetchall()
got = threadcheck.counts(con, 1)
assert got["open"] == sum(1 for r in rows if r["status"] != "obsolete"
                          and r["thread_state"] == "open"), got
assert got["retired"] == sum(1 for r in rows if r["status"] == "obsolete"), got
# A RETIRED THREAD IS NEITHER OPEN NOR CLOSED. It was never ANSWERED, so
# counting it as closed would say the book resolved something it never raised.
assert got["open"] + got["closed"] + got["retired"] == len(rows), got
con.execute("UPDATE threads SET status='obsolete' WHERE id=1")
con.commit()
after = threadcheck.counts(con, 1)
assert after["open"] == got["open"] - 1 and after["retired"] == got["retired"] + 1
assert after["closed"] == got["closed"], "retiring is not answering"
con.execute("UPDATE threads SET status='provisional' WHERE id=1")
con.commit()

# AND NEITHER ROUTE COUNTS FOR ITSELF ANY MORE.
for mod, fn in ((misc, "timeline"), (_tn, "threads_view")):
    src = inspect.getsource(getattr(mod, fn))
    assert "counts(con, world_id)" in src, f"{fn} must read the one function"
    assert "thread_state='open'" not in src, (
        f"{fn} still has its own idea of open")
print(f"one function answers it - {got} - and both screens read it OK")

# ------------------- 7. TWO STATE COLUMNS, AND EVERY READER MUST USE BOTH
# HIS REPORT, 2026-09-04, after a mass approval: *"says there are 48 open
# threads, but also 213"*. Both were on screen at once, off one record:
#
#     215 threads = 165 obsolete/open + 48 canon/open + 2 obsolete/paid_off
#
#     48   status != obsolete AND thread_state = 'open'
#     213  thread_state = 'open', whatever the status
#
# Every reader that consults ONE of the two columns gets a different total,
# and four of them did.
from wikimatica import authority  # noqa: E402

SRC = Path(__file__).resolve().parent.parent / "wikimatica"

# `open` IS A `thread_state`, NOT A STATUS, and `library.py` asked for
# `t.status='open'` twice - a comparison that matches nothing, so the Health
# thread list and the dashboard tile were silently empty for as long as they
# existed. The column names are close enough to walk into, so this is a scan
# rather than two assertions.
# CODE ONLY. A comment explaining why this check exists necessarily quotes
# the thing it forbids, and a check that fires on its own documentation is one
# nobody keeps - the same lesson `test_article_cost` records about the linter's
# messages, learned again here the moment the fix was written.
bad = []
for py in sorted(SRC.rglob("*.py")):
    lines = py.read_text(encoding="utf-8").splitlines()
    text = NL.join("" if ln.lstrip().startswith("#") else ln for ln in lines)
    for m in re.finditer(r"status\s*=\s*'open'", text):
        window = text[max(0, m.start() - 400):m.end() + 200]
        if "threads" in window and "flags" not in window:
            line = text[:m.start()].count(NL) + 1
            bad.append(f"{py.name}:{line}")
assert not bad, (
    "`open` is a thread_state; a thread's `status` is provisional/canon/"
    "obsolete, so this matches nothing at all: " + ", ".join(bad))
print("no query compares a thread's status to a narrative state OK")

# A RETIRED THREAD IS NOT AN ARC and is not an open question, wherever it is
# read. The timeline drew all 213 as live bars while its own legend, four
# lines above, said 48.
#
# AND THEN IT DROPPED THEM ENTIRELY, which is the other way to be wrong about
# the same rows (2026-09-06). A 24B run retired 33 of 89 and the chart, which
# is the screen he reads threads on, simply had fewer bars and said nothing.
# So: still not live arcs, but counted on the surface and one press away -
# marked `retired`, hidden by CSS, and behind a toggle that names them.
arcs = inspect.getsource(misc.timeline)
assert "t.status != 'obsolete'" not in arcs, (
    "the arcs query drops retired threads, so the chart loses them silently")
assert '"retired": t["status"] == "obsolete"' in arcs, (
    "an arc must carry whether it is retired, or the chart cannot mark it")
assert 'arc_counts["retired"' in arcs and '"retired": 0' in arcs, (
    "retired is its own number: folding it into a narrative state says the "
    "book resolved something it never raised")
_tl = (SRC / "templates" / "timeline.html").read_text(encoding="utf-8")
assert ".chart-plot:not(.show-retired) .arc-row.retired { display:none; }" in _tl, (
    "retired arcs must be folded away by default, not drawn as live ones")
assert "arc_counts.retired" in _tl and "show-retired" in _tl, (
    "a toggle says what is behind it, and the count is on the surface")
# ...and the scan stops telling the model not to raise them again: that list
# is a suppression list, so a retired thread was silencing the very question
# a chapter might legitimately ask.
opens = inspect.getsource(extract.build_prompt)
assert "t.thread_state='open'" in opens and "t.status != 'obsolete'" in opens
print("the arcs and the scan's open-thread list both drop the retired OK")

# HIS ASK: A RETIRED THREAD TAKES ITS PROPOSALS WITH IT.
# *"when threads are invalidated they are just auto removed from the queue"*
con.execute("UPDATE threads SET status='provisional' WHERE id=1")
con.execute("DELETE FROM proposals")
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action,"
            " proposed, reason, status, created_at) VALUES "
            "(1,'thread',1,'sharpen','Who left it under the gate?','',"
            "'pending', 0)")
con.commit()
waiting = [p for p in authority.pending(con, 1) if p["target_kind"] == "thread"]
assert len(waiting) == 1, "a live thread's proposal must still be rulable"
con.execute("UPDATE threads SET status='obsolete' WHERE id=1")
con.commit()
gone = [p for p in authority.pending(con, 1) if p["target_kind"] == "thread"]
assert not gone, (
    "sharpening the wording of a question already ruled never to have been "
    "one is not a decision worth his time, and after a full recheck there "
    "are hundreds of them")
# THE ROW IS STILL THERE, because retiring is reversible and the Threads
# screen lists it for exactly that reason. It is the QUEUE it leaves.
assert con.execute("SELECT COUNT(*) c FROM threads WHERE id=1"
                   ).fetchone()["c"] == 1
con.execute("UPDATE threads SET status='provisional' WHERE id=1")
con.commit()
print("a retired thread leaves the queue and stays on the record OK")

# --------- 8. THE CHAPTER CLOSE, AND WHY 0.3.0's METHOD STOPPED WORKING
# HIS ASK, 2026-09-04: *"lots of open thread marks which should be closed"*
# and *"check how the pre migration method did it in 0.3.0"*.
#
# 0.3.0 showed the model its open threads WITH IDS inside the ordinary
# chapter call and asked for `threads_resolved` in the same breath - no extra
# call. The rebuild has exactly that as `thread_close: chapter`, Everything
# sets `both`, and every piece resolves: ids in the prompt, the instruction
# present, `resolved` in the schema, `_close_threads` checking the answer.
#
# IT CLOSED NOTHING IN 48 CHAPTERS. Both `update` proposals on his record
# came from the end-of-run payoff. The method did not change - the VOLUME
# did. 0.3.0 capped threads at 2 a chapter (~104 over 95 chapters, a window
# of 80 held nearly all); the rebuild caps at 6, and `ORDER BY id DESC
# LIMIT 60` then measured on his run:
#
#     by chapter 13    60 exist    the window still covers them
#     by chapter 20    95 exist    threads 1-35 invisible
#     by chapter 48   215 exist    threads 1-155 invisible
#
# A payoff comes LATER than its planting, so the list showed the threads
# least likely to be answerable and hid the ones most likely.
con.execute("DELETE FROM threads")
con.execute("DELETE FROM proposals")
for i in range(1, 121):
    con.execute("INSERT INTO threads (id, story_id, description, "
                "planted_chapter, thread_state, status, origin) VALUES "
                "(?,1,?,1,'open','provisional','ai')", (i, f"Question {i}?"))
con.commit()

_res = matrix.resolve(con, "extract", model="m", run={"thread_close": "both"})
shown, _schema = extract.build_prompt(con, "chapter", 1, 1, ("threads",),
                                      res=_res)
listed = set(int(n) for n in re.findall(r"^\s+- Question (\d+)\?",
                                        shown, re.M))
assert listed, "the open-thread list vanished"
assert len(listed) <= extract.OPEN_THREAD_WINDOW, len(listed)
# BOTH ENDS, for the one job this list has left - preventing a duplicate.
assert 1 in listed and 120 in listed, sorted(listed)[:3]
# AND NO IDS, NO `resolved`, ON ANY PROFILE (his ruling, 2026-09-04): the
# opening call is one job again. The close has its own call below.
assert "[1] Question 1?" not in shown
assert "resolved" not in shown and "resolved" not in _schema["properties"]
print(f"the opening call's list prevents duplicates from both ends "
      f"({len(listed)} of 120) and asks for no close OK")

# THE CLOSE CALL IS SHOWN WHAT THE CHAPTER TOUCHES, NOT A WINDOW BY AGE. The
# window hid every middle-aged question from every chapter; a question is
# answered by the chapter that talks about its SUBJECT. Two questions about
# Marta, ids 7 and 118, sit either side of the window's blind middle - and
# chapter 1 is where Marta breaks the seal.
con.execute("DELETE FROM entities")
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(1,1,'Marta','character','canon')")
con.execute("UPDATE threads SET description=? WHERE id=7",
            ("Where did Marta hide the letter?",))
con.execute("UPDATE threads SET description=? WHERE id=118",
            ("Why did Marta break the seal?",))
con.commit()
_p, _s, _c = extract.close_prompt(con, 1, world_id=1, story_id=1, res=_res)
_ids = [t["id"] for t in _c]
assert 7 in _ids and 118 in _ids, (
    "a question whose subject this chapter mentions must be offered, "
    "whatever its id: " + str(_ids))
assert not any(1 <= i <= 6 for i in _ids), (
    "a question naming nothing the chapter carries is not offered: "
    + str(_ids))
assert len(_c) <= extract.CLOSE_WINDOW
assert "[7] Where did Marta" in _p and "[118] Why did Marta" in _p
assert "resolved" in _s["properties"], (
    "a constrained decoder cannot answer with a field the schema omits")
assert _p.rindex("[7] Where did Marta") > _p.rindex("--- CHAPTER ---"), \
    "the list sits below the chapter, sharing the prefix with the six calls"
# THE SAME PREFIX as the opening call, so a backend's cache holds. Built
# again here because Marta joined the roster since `shown` was built.
_marker = "--- CHAPTER ---"
_again, _ = extract.build_prompt(con, "chapter", 1, 1, ("threads",),
                                 res=_res)
assert _p.split(_marker)[0] == _again.split(_marker)[0], \
    "the close call diverges from the shared prefix before the chapter"
# ...and the dial gates the CALL, not the list.
assert extract.close_threads_chapter(
    con, 1, world_id=1, story_id=1, ids={},
    res=matrix.resolve(con, "extract", model="m",
                       run={"thread_close": "off"})) == (0, 0)
print(f"the close call is shown the {len(_c)} question(s) chapter 1 touches, "
      "including ids 7 and 118, below the shared prefix OK")

# ---------------- 9. THE PAYOFF IS A SEARCH, AND IT USES THE APP'S SEARCH
# MEASURED ACROSS HIS RUNS 1-3, 2026-09-04: 246 payoff questions asked, ONE
# thread closed. Four faults, all in what the model was SHOWN.
#
#   * EIGHT LINES, ALWAYS - min 8, median 8, max 8 across all 48 live
#     threads - to settle a question about a fifty-thousand-word book.
#   * HALF THE BOOK INVISIBLE: 0 of 384 lines came from chapters 49-95,
#     because the chapter shortlist rode on the `mentions` index and
#     mentions exist only for chapters a scan has read.
#   * WHAT IT PICKED MERELY MENTIONED THE SUBJECT.
#   * IT HAD ITS OWN PRIVATE RETRIEVAL, while `retrieval.py` - what BOTH
#     Search tiers stand on - sat unused.
#
# On one of his threads the sieve returned 8 lines and `gather` returns 156.
src = inspect.getsource(threadcheck.payoff_candidates)
assert "retrieval.gather" in src and "retrieval.pack" in src, (
    "the payoff must ask the app's own search, not a private sieve")
assert "question=True" in src, (
    "a natural-language question rarely contains every word of the claim "
    "that answers it, so an AND search comes back empty")
assert "PAYOFF_CHAPTER_FLOOR" not in src, "the word-overlap sieve is gone"
# ONE CALL PER THREAD BY DEFAULT, his ruling: the improvement is spent on
# the evidence, not on the number of asks. Since 2026-09-04 batching the
# questions is a PROFILE OPTION (`payoff_batch`, his ruling on the cost
# axis) - so the pin moved from the loop's text to the default that keeps
# the shipped behaviour, and to the single path still existing.
from wikimatica import matrix as _mx  # noqa: E402

assert _mx.DEFAULTS["payoff_batch"] == 1, "one question per thread by default"
pay = inspect.getsource(threadcheck.check_payoff)
assert "for n, tid in enumerate(one_by_one" in pay, "the single path stands"

# A THREAD IS NOT EVIDENCE ABOUT ITSELF - `gather` returns matching threads,
# and twelve of one question's hits were its own near-duplicates.
assert 'hit.get("kind") == "thread"' in src

# BOTH THE BOOK'S WORDS AND THE RECORD'S ROWS REACH THE MODEL. Ranked
# together the record wins on weight alone - 659 facts to 84 lines of prose
# on his 48 threads - and a question the record never turned into a fact is
# then unanswerable by construction.
assert src.count("retrieval.pack(") == 2, (
    "prose and record rows are packed separately, or one starves the other")
print("the payoff searches through retrieval, once per thread, and the "
      "book's own words are guaranteed a share OK")

# AND A CHAPTER HIT BRINGS ITS PASSAGE. Proven behaviourally in block 3: the
# Marta line shares one content word with the question and is found by
# proximity, which is the only signal left when a payoff rewords.
assert "anchors.neighbours" in src
assert threadcheck.PAYOFF_NEIGHBOURS >= 4

# ------------------------------------- A THREAD IS A QUESTION AND AN ANSWER
# His ruling of 2026-09-01, filed settled-and-unbuilt since: closing a thread
# wrote a state flag that said a question had been settled without saying
# what it was settled WITH.
assert "answer" in threadcheck.PAYOFF_SCHEMA["properties"]
assert "as a statement rather" in threadcheck.PAYOFF_PROMPT, (
    "the answer is a CLAIM a later pass can question, not an explanation of "
    "the reasoning")
cols = {r[1] for r in con.execute("PRAGMA table_info(threads)")}
assert "answer" in cols, "the column the whole ruling rests on"


class _WithAnswer:
    """Answers, names a line, and states what the book said."""

    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        return {"text": json.dumps({"answered": True, "by": [1],
                                    "answer": "Marta left it herself."}),
                "input_tokens": 1, "output_tokens": 1, "estimated": False}


# Back to the letter question block 3 built the chapter for - block 8
# replaced every thread with 120 numbered stand-ins to exercise the window.
con.execute("DELETE FROM threads WHERE id > 1")
con.execute("UPDATE threads SET description=?, planted_chapter=1, "
            "thread_state='open', status='provisional', answer=NULL, "
            "resolved_chapter=NULL WHERE id=1",
            ("Who left the sealed letter under the gate?",))
con.execute("DELETE FROM proposals")
con.execute("DELETE FROM citations WHERE target_kind='thread'")
con.commit()
anchors.cite(con, "thread", 1, idx[1], primary=True)
assert threadcheck.payoff_candidates(con, 1), \
    "the evidence has to reach it before the answer can be recorded"
threadcheck.check_payoff(con, [1], world_id=1, model="m",
                         provider=_WithAnswer(), profile="medium",
                         run={"thread_apply": "auto"})
row = con.execute("SELECT thread_state, answer FROM threads WHERE id=1"
                  ).fetchone()
assert row["thread_state"] == "paid_off", dict(row)
assert row["answer"] == "Marta left it herself.", (
    "a closed thread has to carry what closed it: " + str(dict(row)))
# WRITTEN BY `authority.resolve`, the one implementation of what accepting a
# proposal means - not by the pass that proposed it.
assert "answer" in inspect.getsource(authority.resolve)
# AND THE SCREEN SHOWS IT.
assert "t.answer" in (TPL_DIR / "threads.html").read_text(encoding="utf-8")
print("a closed thread records WHAT the book answered, written at the one "
      "door, and the screen reads it as a pair OK")

# ------------- 10. THE ONE WORD THAT IDENTIFIES A QUESTION IS WORTH MOST
# MEASURED ON HIS THREAD 89, 2026-09-04: "How does the 'Humility' skill
# specifically affect Utarou's healing abilities?"
#
#     the whole question   107 hits, NONE mentioning Humility
#     "Humility" alone       4 hits, ALL FOUR the answer
#
# The answer was on the record twice over - a fact and an event, both naming
# the skill and what it does - and the search never showed either. `skill`,
# `healing`, `abilities` and `Utarou` are everywhere in this book, so a loose
# OR match scores a hundred lines on them while the one word that says WHICH
# skill adds nothing. Humility appears in one chapter of ninety-five.
con.execute("DELETE FROM threads")
con.execute("DELETE FROM citations WHERE target_kind='thread'")
con.execute("DELETE FROM proposals")
# A chapter of common words, and one line carrying a word found nowhere else.
COMMON = ("The knight walked the road again that morning. "
          "The knight spoke to the healer about the road. "
          "The healer walked away from the knight. "
          "The knight used the Quillomancy charm and the road healed. "
          "The healer walked the road once more. ")
con.execute("UPDATE chapters SET text=? WHERE id=2", (COMMON,))
con.commit()
anchors.build(con, "chapter", 2)
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (1,1,?,1,'ai')",
            ("What does the Quillomancy charm do to the road?",))
con.commit()
anchors.cite(con, "thread", 1, idx[1], primary=True)

rare = threadcheck.rare_terms(con, 1, "What does the Quillomancy charm do "
                                      "to the road?")
assert "quillomancy" in rare, rare
# AND `road` IS NOT A CANDIDATE AT ALL. Since 2026-09-04 the search follows
# what the question NAMES - words it capitalises mid-sentence - because
# counting chapters made the boost land on `absence`, `origin` and `concerns`:
# question scaffolding, rare in prose precisely because it is abstract, and
# identifying nothing. 17 of 40 of his threads got no evidence line
# containing their own top term.
assert "road" not in rare, (
    f"a common noun the question does not capitalise is not what it names "
    f"- {rare}")
# A WORD NOTHING MATCHES IS NOT THE RAREST OF ALL. A name he has since
# changed, or one the model invented, would otherwise become the whole search.
assert "zzzznotaword" not in threadcheck.rare_terms(
    con, 1, "What did zzzznotaword do?")

found = threadcheck.payoff_candidates(con, 1)
assert any("Quillomancy" in c["text"] for c in found), (
    "the line carrying the question's own distinctive word must reach the "
    "model: " + str([c["text"][:40] for c in found]))
assert threadcheck.RARE_BOOST > 0
print(f"the rarest words get their own search - {rare} - and the line that "
      "answers beats the lines that are merely about it OK")

# TWO FAULTS THE CALL LOG SHOWED BESIDE IT.
# A line with no chapter cannot be LATER than anything, and 66 of 1125
# candidates rendered as "(chapter None)" - entity rows, and facts whose
# citation is gone.
pay_src = inspect.getsource(threadcheck.check_payoff)
assert 'c.get("ordinal")' in pay_src, "a line with no chapter is not evidence"
# And the prompt carries NO shape example at all (2026-09-06, run 2's 0 of
# 83): the rendered example for a boolean ask IS a worked "no", and 72 of
# the run's 83 payoff replies were it echoed byte-for-byte. `call.ask`
# appends `call.shape_of`'s rendering only where no grammar constrains the
# reply, so a template writing its own is the drift this pins against.
assert '"why": ""' not in pay_src, (
    "the shape must come from call.with_shape, not be written out again")
assert "shape=" not in pay_src, (
    "no template renders its own shape example any more")
from wikimatica import call as _call_mod  # noqa: E402

assert _call_mod.SHAPE_LINE not in threadcheck.PAYOFF_PROMPT
assert _call_mod.SHAPE_LINE not in threadcheck.PAYOFF_BEFORE_PROMPT
assert _call_mod.SHAPE_LINE not in threadcheck.VERIFY_PROMPT
print("no evidence line lacks a chapter, and no payoff prompt carries a "
      "worked answer to copy OK")

# ==========================================================================
# THE HANDOVER OF 2026-09-04: seven things the review found and the rest of
# the day built. Each block states the RULE; the numbers are the record's.
# ==========================================================================
from wikimatica import matrix as _mx, profiles  # noqa: E402

idx2 = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_kind='chapter' AND "
    "source_id=2")}


def _reset_threads():
    con.execute("DELETE FROM threads")
    con.execute("DELETE FROM proposals")
    con.execute("DELETE FROM citations WHERE target_kind='thread'")
    con.execute("DELETE FROM instrument_events")
    con.commit()


def _letter_thread(tid=1, chapter=1, at=None):
    con.execute("INSERT INTO threads (id, story_id, description, "
                "planted_chapter, thread_state, status, origin) VALUES "
                "(?,1,?,?,'open','provisional','ai')",
                (tid, "Who left the sealed letter under the gate?", chapter))
    con.commit()
    anchors.cite(con, "thread", tid, idx[1] if at is None else at,
                 primary=True)


# ----------- 11. THE CHAPTER CLOSE RECORDS WHAT ANSWERED THE QUESTION
# Path A named a thread NUMBER and nothing else, so Python guessed the line
# by rarity and the close carried no answer - against his ruling of
# 2026-09-01 that a close without the answer says a question was settled
# and not what it was settled with. Worse, the payoff pass skips anything
# already paid off, so the guess was never upgraded. The model is reading
# numbered sentences already: it names the line and states the answer.
_reset_threads()
_letter_thread()
made = extract._close_threads(
    con, [{"id": 1, "sentence": 5, "answer": "Marta left the letter herself."}],
    world_id=1, story_id=1, chapter_id=1, auto=True,
    sentence_ids={5: idx[5]})
assert made == 1
row = con.execute("SELECT thread_state, answer FROM threads WHERE id=1"
                  ).fetchone()
assert row["thread_state"] == "paid_off" and row["answer"], dict(row)
pay = con.execute("SELECT sentence_id, cited_by FROM citations WHERE "
                  "target_kind='thread' AND target_id=1 AND role='payoff'"
                  ).fetchone()
assert pay and pay["sentence_id"] == idx[5], "the line the model named"
assert pay["cited_by"] == "model", (
    "a line the model pointed at is read, not guessed: " + str(dict(pay)))
# A BARE NUMBER STILL WORKS - an older or unconstrained reply - and is
# labelled as the guess it is.
_reset_threads()
_letter_thread()
assert extract._close_threads(con, [1], world_id=1, story_id=1, chapter_id=1,
                              auto=True) == 1
pay = con.execute("SELECT cited_by FROM citations WHERE target_kind='thread' "
                  "AND target_id=1 AND role='payoff'").fetchone()
assert pay and pay["cited_by"] == "rarity", dict(pay)
# A LINE FROM ANOTHER CHAPTER IS NOT THIS CHAPTER'S ANSWER: checked as a
# citation is, and the guess stands in its place.
_reset_threads()
_letter_thread()
extract._close_threads(con, [{"id": 1, "sentence": 1, "answer": "x"}],
                       world_id=1, story_id=1, chapter_id=1, auto=True,
                       sentence_ids={1: idx2[1]})
pay = con.execute("SELECT cited_by FROM citations WHERE target_kind='thread' "
                  "AND target_id=1 AND role='payoff'").fetchone()
assert pay and pay["cited_by"] == "rarity", dict(pay)
print("the chapter close carries the line and the answer, cited as read; a "
      "bare number still closes, cited as a guess OK")


# --------------- 12. A CLOSE IS READ ONCE MORE BEFORE IT LANDS, AND CAN BE
# REFUSED. Lexical overlap cannot do this: of his eight closes the worst
# scored 1.00 because the answer quoted the line exactly - the line simply
# did not answer the question. So it is one small call, given only the
# line and the answer, and a no REFUSES the close where he can see it.
assert "ONLY the line" in threadcheck.VERIFY_PROMPT
assert threadcheck.payoff_verify(con, profile="max")
assert threadcheck.payoff_verify(con, profile="strict")
assert not threadcheck.payoff_verify(con, profile="medium"), \
    "a reading costs a call, so it is bought"
assert _mx.DEFAULTS["payoff_verify"] == "off"

# NOT ON THE CHAPTER CLOSE, his ruling of 2026-09-04 after run 13 refused
# all 70 of its closes: that call asks the reader whether the chapter
# answered the question, and its citation is a rough one Python derives -
# so a second reading of one line would refuse it by design. A stub that
# would say no to any reading proves no reading is asked for.
_reset_threads()
_letter_thread()
_seen = []


class _CloseOnly:
    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        _seen.append(prompt[:40])
        if "Read ONLY the line" in prompt:
            reply = {"stated": False, "answers": False, "why": "no"}
        else:
            reply = {"resolved": [{"id": 1,
                                   "answer": "Marta left the letter herself."}]}
        return {"text": json.dumps(reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


_max = matrix.resolve(con, "extract", model="m", profile="max",
                      run={"thread_apply": "auto", "thread_close": "both",
                           "thread_cap": 6})
assert extract.close_threads_chapter(
    con, 1, world_id=1, story_id=1, model="m", provider=_CloseOnly(),
    res=_max, ids={i: idx[i] for i in idx}) == (1, 1)
assert len(_seen) == 1, "one call: the chapter judgement, and no reading of it"
row = con.execute("SELECT thread_state, answer FROM threads WHERE id=1"
                  ).fetchone()
assert row["thread_state"] == "paid_off" and row["answer"], dict(row)
# THE ROUGH CITATION is derived from the ANSWER, and labelled as a guess.
pay = con.execute("SELECT sentence_id, cited_by FROM citations WHERE "
                  "target_kind='thread' AND target_id=1 AND role='payoff'"
                  ).fetchone()
assert pay and pay["cited_by"] == "rarity", dict(pay)
assert pay["sentence_id"] == idx[5], (
    "the line sharing the answer's words - Marta, seal - not the question's")


# Path B, on Everything, with a model that finds the answer and a reading
# that refuses it.
class _Refuser:
    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        if "Read ONLY the line" in prompt:
            reply = {"stated": False, "answers": False,
                     "why": "the line is about the gate, not the letter"}
        else:
            reply = {"answered": True, "by": [1], "answer": "Marta left it."}
        return {"text": json.dumps(reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


_reset_threads()
_letter_thread()
got = threadcheck.check_payoff(con, [1], world_id=1, model="m",
                               provider=_Refuser(), profile="max")
assert got["refused"] == 1 and got["proposed"] == 0, got
assert con.execute("SELECT thread_state FROM threads WHERE id=1").fetchone()[
    "thread_state"] == "open"
assert con.execute("SELECT COUNT(*) c FROM instrument_events WHERE "
                   "kind='rejected'").fetchone()["c"] == 1
print("a stubbed reading that says no leaves the thread open, and the "
      "refusal is in the log with its reason OK")


# ---------------------- 13. THE REREAD BATCHES BY SUBJECT, NOT BY ID
# `duplicate_of` is judged within a batch, so two threads asking the same
# thing from chapters 3 and 19 - forty ids apart - never met. The subject is
# DERIVED through `anchor_entities` (names and aliases; 40 of 40 of his open
# threads resolve, ~1 ms each), never stored.
_reset_threads()
con.execute("DELETE FROM aliases")
con.execute("DELETE FROM entities")
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(1,1,'Beatrice','character','canon')")
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES "
            "(1,'Bea',1)")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (1,1,?,1,'ai')",
            ("Where did Beatrice hide the letter?",))
for i in range(2, 31):
    con.execute("INSERT INTO threads (id, story_id, description, "
                "planted_chapter, origin) VALUES (?,1,?,1,'ai')",
                (i, f"Question number {i} about nothing in particular?"))
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter,"
            " origin) VALUES (31,1,?,1,'ai')",
            ("Why did Bea leave the house at dawn?",))
con.commit()
parts = threadcheck.batches(con, 1, list(range(1, 32)))
assert all(len(p) <= threadcheck.CHECK_BATCH for p in parts), parts
assert sorted(t for p in parts for t in p) == list(range(1, 32)), \
    "every thread is checked exactly once"
together = [p for p in parts if 1 in p and 31 in p]
assert together, (
    "two threads about one person, thirty ids apart, must share a prompt "
    "or duplicate_of can never fire: " + str(parts))
assert 2 in [t for p in parts for t in p], \
    "a thread naming nobody is still checked"
# AND `check` CUTS ITS OWN BATCHES - neither caller can go round it. It
# batches the LIVE ones: a closed or already-retired thread never reaches a
# prompt (block 19), so the filter and the batching sit behind the same door.
assert "batches(con, world_id, live)" in inspect.getsource(threadcheck.check)
print(f"threads 1 and 31 share a batch of {len(together[0])}; "
      f"{len(parts)} batches for 31 threads OK")


# -------------- 14. THE DOOR NOMINATES A DUPLICATE; THE MODEL RULES ON IT
# A sketch match folded the later question into the earlier one as a
# citation and nothing he could act on ever saw it. Now the pair is a
# question for the model where the profile bought the reread; a no admits
# the row. Either way the fold is RECORDED as an accepted proposal on the
# earlier thread rather than a line in the instrument log.
_reset_threads()
_letter_thread()
_res = matrix.resolve(con, "extract", model="m",
                      run={"thread_answered": "off", "thread_cap": 10,
                           "thread_shape": "refuse"})
same_q = {"description": "Who left the sealed letter under the gate?",
          "sentence_id": idx2[1], "planted_chapter": 2}
out = intake.take_threads(con, [same_q], res=_res, story_id=1,
                          same=lambda later, earlier: False)
assert out.created and not out.sourced and not out.collided, out
assert not con.execute("SELECT 1 FROM proposals WHERE action='fold'"
                       ).fetchone(), "the model said two questions: no fold"
con.execute("DELETE FROM threads WHERE id != 1")
con.execute("DELETE FROM citations WHERE target_kind='thread' AND "
            "target_id != 1")
con.commit()
out = intake.take_threads(con, [dict(same_q, sentence_id=idx2[2])],
                          res=_res, story_id=1,
                          same=lambda later, earlier: True)
assert out.sourced == [1] and not out.created, out
fold = con.execute("SELECT status, reason, proposed FROM proposals WHERE "
                   "action='fold' AND target_id=1").fetchone()
assert fold and fold["status"] == "accepted", "recorded, never queued"
assert "the model agreed" in fold["reason"], fold["reason"]
assert fold["proposed"] == same_q["description"], "the folded wording kept"
# WITHOUT THE REREAD the fold stands as it always did, and still says so.
con.execute("DELETE FROM proposals")
con.commit()
out = intake.take_threads(con, [dict(same_q, sentence_id=idx2[3])],
                          res=_res, story_id=1)
assert out.sourced == [1], out
fold = con.execute("SELECT reason FROM proposals WHERE action='fold'"
                   ).fetchone()
assert fold and "by wording alone" in fold["reason"], fold
# The queue has a name for it.
from wikimatica import review as _review  # noqa: E402
assert ("thread", "fold") in _review.KIND_ACTION_LABEL
print("a nominated duplicate is ruled on by the model where the profile "
      "bought it, and every fold is a recorded decision OK")


# -------- 15. A QUESTION ANSWERED BEFORE IT WAS ASKED CAN STILL CLOSE
# The payoff cuts all evidence before the planting line - right for the
# forward case - so a question the book had ALREADY settled, which the
# door's answered check missed, stayed open for ever. `payoff_before` reads
# the earlier text as a second question, and a close found there says so.
_reset_threads()
con.execute("DELETE FROM entities")
con.commit()
_letter_thread(chapter=2, at=idx2[1])      # asked in chapter 2 ...
fwd = threadcheck.payoff_candidates(con, 1)
assert not [c for c in fwd if c["chapter_id"] == 1], \
    "forward, chapter 1 is before the question and stays out"
back = threadcheck.payoff_candidates(con, 1, before=True)
assert any("Marta broke the seal" in c["text"] for c in back), (
    "... and the answer is in chapter 1: " + str([c["text"][:30] for c in back]))
assert not [c for c in back if c["chapter_id"] == 2 and
            con.execute("SELECT idx FROM sentences WHERE id=?",
                        (c["sentence_id"],)).fetchone()["idx"] > 1], \
    "reading backwards, nothing after the question is evidence"
assert threadcheck.payoff_before(con, profile="max")
assert not threadcheck.payoff_before(con, profile="medium")


class _Earlier:
    """Not answered later; answered earlier, by the Marta line."""

    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        if "Read ONLY the line" in prompt:
            reply = {"stated": True, "answers": True}
        elif "Had you already been told" in prompt:
            m = re.search(r"\[(\d+)\] \(chapter 1\) Marta broke", prompt)
            reply = {"answered": bool(m), "by": [int(m.group(1))] if m else [],
                     "answer": "Marta left the letter herself."}
        else:
            reply = {"answered": False, "by": []}
        return {"text": json.dumps(reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


got = threadcheck.check_payoff(con, [1], world_id=1, model="m",
                               provider=_Earlier(), profile="max")
assert got["before"] == 1 and got["proposed"] == 1, got
row = con.execute("SELECT thread_state, resolved_chapter, planted_chapter, "
                  "answer FROM threads WHERE id=1").fetchone()
assert row["thread_state"] == "paid_off" and row["resolved_chapter"] == 1, \
    dict(row)
assert row["answer"] == "Marta left the letter herself."
card = con.execute("SELECT reason FROM proposals WHERE target_id=1").fetchone()
assert "answered earlier" in card["reason"] and "before it was asked" in \
    card["reason"], card["reason"]
# THE SCREENS READ THE CHAPTERS, not a flag: resolved before planted is the
# whole of what "answered before it was asked" means.
assert "answered before it was asked" in (
    TPL_DIR / "threads.html").read_text(encoding="utf-8")
assert "before it was asked" in (
    TPL_DIR / "timeline.html").read_text(encoding="utf-8")
print("a question the book answered two chapters before it was asked closes, "
      "and the card says so rather than claiming a payoff OK")


# ------------------------------- 16. THE SOONNESS DECAY IS A DIAL
# The objection - the biggest questions are answered latest - stands in
# principle; the measurement on his book cut the other way (right closes 0
# to 6 chapters apart, two of three wrong ones at 14 and 31). So it stays,
# a book of long arcs widens it, and 0 turns it off.
assert "payoff_soon" in _mx.DEFAULTS and "payoff_soon" in dials.NAMES
assert _mx.DEFAULTS["payoff_soon"] == threadcheck.PAYOFF_SOON
assert threadcheck.payoff_soon(con, run={"payoff_soon": 30}) == 30.0
assert threadcheck.payoff_soon(con, run={"payoff_soon": 0}) == 0.0
_cands = inspect.getsource(threadcheck.payoff_candidates)
assert "gap / half" in _cands and "gap / PAYOFF_SOON" not in _cands, \
    "the decay reads the dial, not the constant"
_reset_threads()
_letter_thread()
_flat = threadcheck.payoff_candidates(con, 1, soon=0)
assert _flat, "0 is no decay, not a crash"
assert any("Marta broke the seal" in c["text"] for c in _flat)
print("the soonness decay is a dial a book of long arcs can widen OK")


# --------------- 17. THE SHAPE GUARD: ONE TEST, AND THE PROFILE SAYS WHO RULES
# The same six-word test was a hard refusal at the door and a soft cue at
# the reread. His ruling: depends on profile. `thread_shape: refuse` keeps
# the verdict (170 of 204 junk, earned); `ask` makes it a nomination and
# the model rules in one question per chapter. An absent ruling leaves the
# refusal standing - admitting the junk because a model was down would be
# the cue deciding the opposite of what it says.
assert profiles.get("max")["dials"]["thread_shape"] == "ask"
assert profiles.get("strict")["dials"]["thread_shape"] == "ask"
assert profiles.get("medium")["dials"]["thread_shape"] == "refuse"
junk = {"description": "What is the significance of the sealed letter?",
        "sentence_id": idx2[1], "planted_chapter": 2}
_refuse = matrix.resolve(con, "extract", model="m",
                         run={"thread_answered": "off", "thread_cap": 10,
                              "thread_shape": "refuse"})
_ask = matrix.resolve(con, "extract", model="m",
                      run={"thread_answered": "off", "thread_cap": 10,
                           "thread_shape": "ask"})
_reset_threads()
out = intake.take_threads(con, [junk], res=_refuse, story_id=1,
                          shape=lambda qs: [True] * len(qs))
assert out.refused and "interpretation" in out.refused[0][1], out
out = intake.take_threads(con, [junk], res=_ask, story_id=1,
                          shape=lambda qs: [True] * len(qs))
assert out.created, "the model overruled the cue: admitted"
assert con.execute("SELECT 1 FROM instrument_events WHERE kind='overruled'"
                   ).fetchone()
_reset_threads()
out = intake.take_threads(con, [junk], res=_ask, story_id=1,
                          shape=lambda qs: None)
assert out.refused and "did not run" in out.refused[0][1], out
out = intake.take_threads(con, [junk], res=_ask, story_id=1,
                          shape=lambda qs: [False] * len(qs))
assert out.refused and "the model agreed" in out.refused[0][1], out
# ONE QUESTION A CHAPTER, not one a candidate.
calls = []
intake.take_threads(con, [junk, dict(junk, description="What is the nature "
                                     "of the gate?")],
                    res=_ask, story_id=1,
                    shape=lambda qs: calls.append(list(qs)) or [False] * len(qs))
assert len(calls) == 1 and len(calls[0]) == 2, calls
# AND THE REREAD'S CUE IS THE SAME TEST, still a note rather than the answer.
assert threadcheck._shape_note("What is the significance of the gate?")
print("the shape test nominates on Everything and Exacting, rules elsewhere, "
      "and an absent ruling leaves the refusal standing OK")

con.close()
print("all thread-shape tests passed")
