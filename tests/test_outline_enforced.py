"""The article's shape is the PLAN's, not the model's.

`plan_sections` exists so "the writing call fills a shape it does not get to
invent" — and nothing checked that it had. His Henrek article, 2026-09-03,
written by qwen3:14b:

    <h2>Overview</h2>                          94 words
    <h2>History</h2>                            0 words   <- empty
    <h2>A Woman Called Hope (Ch 3-6)</h2>       0 words   <- empty, invented,
                                                             spans the next 3
    <h2>Protecting Hope (Ch 3-4)</h2>          78 words
    <h2>Promotion and New Quarters (Ch 5)</h2> 45 words
    <h2>Knight's Origins (Ch 6)</h2>           52 words
    <h2>Hometown and the Duke (Ch 7-8)</h2>    70 words
    <h2>Relationships</h2>                    107 words
    <h2>Narrative function</h2>                51 words

Nine siblings, no <h3> anywhere, no hierarchy, two headings over nothing. The
run log shows the planner did its job perfectly — four sections, consecutive,
no overlap — so every one of those faults is the writing call ignoring it.

WHERE THE INVENTED HEADING CAME FROM, which is the part worth keeping: it was
not invention. `PROSE_PROMPT` carried a one-line EXAMPLE of an h3 heading,
taken from his own book, sitting directly above the real outline in the same
shape and unmarked as an example. A 14B model reading two lists of headings
wrote both. The example is gone; this is the guard that means it would not
have mattered.

IT ALSO COST HIM MONEY. The verifier priced NINE sections and paid to rewrite
seven — several of which were not sections. Enforcement runs before it.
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

from wikimatica import pages  # noqa: E402

# HIS ARTICLE, to the heading. Shortened bodies; the shape is the fixture.
HENREK = (
    "<p>Henrek is a knight with no noble house.</p>"
    "<h2>Overview</h2><p>Henrek is a peasant-turned-knight from Dryholm.</p>"
    "<h2>History</h2>"
    "<h2>A Woman Called Hope (Ch 3-6)</h2>"
    "<h2>Protecting Hope (Ch 3-4)</h2><p>He intervenes in Ch 3.</p>"
    "<h2>Promotion and New Quarters (Ch 5)</h2><p>Promoted in Ch 5.</p>"
    "<h2>Knight's Origins (Ch 6)</h2><p>A peasant from Dryholm.</p>"
    "<h2>Hometown and the Duke (Ch 7-8)</h2><p>Dryholm again.</p>"
    "<h2>Relationships</h2><ul><li>Hope</li></ul>"
    "<h2>Narrative function</h2><p>Contrast with Utarou.</p>")
PLAN = [{"title": "Protecting Hope", "from": 3, "to": 4},
        {"title": "Promotion and New Quarters", "from": 5, "to": 5},
        {"title": "Knight's Origins", "from": 6, "to": 6},
        {"title": "Hometown and the Duke", "from": 7, "to": 8}]


def shape(html):
    return [(m.group(1).lower(),
             re.sub(r"<[^>]+>", "", m.group(2)).strip())
            for m in re.finditer(r"<(h[1-6])[^>]*>(.*?)</\1>", html, re.S)]


out, changed = pages.enforce_outline(HENREK, PLAN)
got = shape(out)

# ------------------------------------------------ THE PLANNED ONES ARE h3
for s in PLAN:
    match = [g for g in got if s["title"] in g[1]]
    assert match, f"the planned section {s['title']!r} is gone"
    assert match[0][0] == "h3", f"{s['title']!r} is {match[0][0]}, not h3"
print("every planned stretch is an h3 under History OK")


# ---------------------------------------------- THE INVENTED ONE IS GONE
assert not [g for g in got if "A Woman Called Hope" in g[1]], \
    "the heading the model invented is still there"
# ...and `History` is NOT, because its four stretches now live under it. The
# first version of this dropped History too: emptiness was judged before the
# levels were fixed, so its children were still siblings at that moment.
assert ("h2", "History") in got, \
    "History parents the stretches and must survive"
print("the invented heading is dropped and History survives to parent the "
      "four OK")


# ------------------------------------------------- AND THE SHAPE IS RIGHT
assert [g[0] for g in got] == ["h2", "h2", "h3", "h3", "h3", "h3", "h2", "h2"], got
assert [g[1] for g in got][:2] == ["Overview", "History"]
# NO PROSE WAS LOST. Only the two empty headings' own words went.
before = len(re.sub(r"<[^>]+>", " ", HENREK).split())
after = len(re.sub(r"<[^>]+>", " ", out).split())
assert before - after <= 8, f"{before - after} words lost"
print(f"the article is Overview / History(4) / Relationships / Narrative "
      f"function, and {after} of {before} words survive OK")


# ------------------------------------------- A HEADING OVER NOTHING GOES
bare = ("<h2>Overview</h2><p>Something.</p><h2>Relationships</h2>"
        "<h2>Narrative function</h2><p>A purpose.</p>")
out2, ch2 = pages.enforce_outline(bare, PLAN)
assert ("h2", "Relationships") not in shape(out2), \
    "a heading with nothing under it is a promise the article does not keep"
assert ("h2", "Overview") in shape(out2)
print("a heading with no prose and no subheading is dropped OK")


# ----------------------------------------- BUT IT NEVER DEMOTES TO NOTHING
# An article whose headings are ALL unplanned would lose every h2, and the
# section editor, the splicer and the on-this-page list are h2-based: it would
# be structurally correct and unusable.
topics = ("<p>lead</p><h2>Early</h2><p>a b c</p><h2>Later</h2><p>d e f</p>")
out3, ch3 = pages.enforce_outline(topics, PLAN)
assert out3.count("<h2>") == 2 and not ch3, \
    "with no fixed section to hang them under, the model's shape stands"
# AND WITH NO PLAN AT ALL there is no shape to enforce, only emptiness.
out4, ch4 = pages.enforce_outline(topics, [])
assert out4.count("<h2>") == 2 and not ch4
print("with nothing to hang h3s under, or no plan at all, the article is left "
      "as written OK")


# --------------------------------------- IT RUNS BEFORE ANYTHING IS PAID FOR
import inspect  # noqa: E402

src = inspect.getsource(pages.generate_prose)
i_enforce = src.index("enforce_outline(")
assert i_enforce < src.index("linter.lint("), "enforce before the linter"
assert i_enforce < src.index("verify_sections("), \
    "enforce before the verifier — it priced nine sections and rewrote seven"
# AND THE PROMPT SHOWS NO HEADING A MODEL COULD COPY. Not the one that caused
# this, and not a new one: the instruction asking for NAMED headings was first
# written with a worked example — from his own book, in the answer's own shape
# — which is the identical mistake, one message later.
prompt = pages.PROSE_PROMPT
assert "A Woman Called Hope" not in prompt, \
    "an unmarked example in the answer's own shape is a heading the model copies"
assert "KEEP THE NAME" in prompt, "the instruction must ask for named headings"
_block = prompt[prompt.index("KEEP THE NAME"):]
_block = _block[:_block.index("HISTORY SECTIONS")]
assert "(Ch " not in _block and "<h3>" not in _block, \
    "a quotable heading in the instructions is a heading that gets written"
print("enforcement runs before the linter and the verifier; the prompt asks "
      "for named headings and shows none OK")

# ------------------------------- AND IT HEALS WHAT THE SCALE FIX DAMAGED
# His SECOND Henrek article, 2026-09-03. The model wrote it CORRECTLY —
# `<h2>History</h2>` over four `<h3>` stretches — and
# `normalize_article_headings` promoted the lot, because h3 was "the smallest
# level appearing at least twice". `History` became an `<h1>`, which the
# on-this-page rail does not collect at all: it reads h2, h3 and h4. His
# report: "History isn't appearing on the on this page and isn't rendering
# properly."
DAMAGED = ("<h3>Henrek</h3><p><strong>Overview</strong>: A knight.</p>"
           "<h1>History</h1>"
           "<h2>Ch 3-4</h2><p>He intervenes.</p>"
           "<h2>Ch 5</h2><p>Promoted.</p>"
           "<h2>Relationships</h2><ul><li>Hope</li></ul>")
healed, ch5 = pages.enforce_outline(
    DAMAGED, [{"title": "Protection of Hope"}], name="Henrek")
assert "<h1" not in healed, "a fixed section is an h2, whatever it arrived as"
assert ("h2", "History") in shape(healed)
assert [g[0] for g in shape(healed)] == ["h2", "h3", "h3", "h2"], shape(healed)
# THE REPEATED TITLE GOES. The page shows its name in the breadcrumb and the
# <h1>; a third copy inside the body is a heading over the lead.
assert not [g for g in shape(healed) if g[1] == "Henrek"]
print("an article the scale fix had already pushed to <h1> is healed, and a "
      "heading repeating the entity name is dropped OK")


# ------------------------------ AND THE SCALE FIX NO LONGER DOES THE DAMAGE
# One named section at h2 is proof the draft is not the shallow one the scale
# fix exists for.
right = ("<h2>Overview</h2><p>A knight.</p><h2>History</h2>"
         "<h3>Ch 3-4</h3><p>x</p><h3>Ch 5</h3><p>y</p>")
assert pages.normalize_article_headings(right, "Henrek") == right,     "an article with real h2 sections must not be promoted"
# ...and a genuinely too-deep draft still is.
deep = "<h3>Alpha</h3><p>x</p><h3>Beta</h3><p>y</p>"
assert "<h2>" in pages.normalize_article_headings(deep, "X")
print("the scale fix leaves a correctly sectioned article alone and still "
      "lifts a genuinely shallow one OK")


# --------------------------------- AND IT IS APPLIED AFTER EVERY REWRITE
src2 = inspect.getsource(pages.generate_prose)
assert src2.count("_shape(article)") >= 2, (
    "the linter retry and the verifier both hand back model HTML and can undo "
    "the shape — his second article proves it: the log shows enforcement ran "
    "and the saved page was still wrong")
assert src2.index("_shape(article)") < src2.index("verify_sections("),     "once before, so the verifier prices the real sections"
assert src2.rindex("_shape(article)") > src2.rindex("verify_sections("),     "and once after, so nothing downstream undoes it"
print("the shape is enforced before the verifier and again after it OK")

print("all outline-enforcement tests passed")
