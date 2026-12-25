"""Lite Search (was ask-the-wiki): evidence, degraded mode, cited answers.

PORTED 2026-09-01 when `ask.py` was rebuilt on `retrieval.py` (plan §16.5).
Every behaviour the original pinned still holds and is still asserted here:
OR-keyword gathering, entity summaries as evidence, an honest empty, the
degrade to raw evidence, sanitisation, and citations becoming links.

TWO CONTRACT CHANGES, both deliberate and both filed:
  * evidence pieces carry `kind`, not `source` -- one vocabulary with the rest
    of the rebuild, where `kind` is what a row IS everywhere else
  * the model cites `[E1]`, not `[Ch 3]`. It cites the EVIDENCE LINE, which
    Python numbered, and Python resolves that to the exact sentence. The old
    form asked the model to name a chapter it could only read off a label.
"""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ai, ask  # noqa: E402
import _fakecall as fakecall  # noqa: E402

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1, 1, 3, 'Adam judges the heretic at Dryholm and reports back.')")
con.execute("INSERT INTO entities (id, world_id, type, name, status, summary) "
            "VALUES (1, 1, 'character', 'Adam', 'active', 'Templar enforcer.')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(1, 1, 'Adam answers to Vicar John.')")
con.commit()

# Evidence: OR-keyword match (a natural question never matches every word).
ev = ask.gather(con, 1, "Who does Adam answer to?")
assert any("Vicar John" in e["text"] for e in ev), ev
assert any(e["kind"] == "entity" for e in ev), "summary evidence missing"
print("evidence: keyword match and entity summaries OK")

# Degraded: the LLM call fails -> note plus raw evidence, no fabricated answer.
with fakecall.patched(
           side_effect=ai.ClaudeError("no backend")):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["answer_html"] is None and "failed" in r["note"] and r["evidence"], r
print("degrade: the ranked evidence IS the answer OK")

# Happy path: the answer is sanitized and its [En] citations become links to
# the evidence line's own chapter.
def fake(prompt, model, timeout=600, **kwargs):
    assert "EVIDENCE" in prompt and "Vicar John" in prompt
    assert "[E1]" in prompt, "evidence lines must be numbered for the model"
    return ({"answer_html": "<p>Adam answers to Vicar John. [E1]"
                            "<script>alert(1)</script></p>"},
            {"input_tokens": 5, "output_tokens": 5, "log_name": None})


with fakecall.patched(fake):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["answer_html"], r
assert "/world/1/chapter/" in r["answer_html"], "a citation must link its source"
assert "<script" not in r["answer_html"], "answer must be sanitized"
assert r["invented"] == 0
print("answer: sanitized, and every citation linked OK")


# A CITATION THE MODEL INVENTED IS REMOVED, and the removal is reported. Free,
# exact, and the same existence check `anchors` runs on extraction.
def fabricates(prompt, model, timeout=600, **kwargs):
    return ({"answer_html": "<p>Adam answers to Vicar John. [E1] "
                            "He also rules Dryholm. [E44]</p>"},
            {"input_tokens": 5, "output_tokens": 5, "log_name": None})


with fakecall.patched(fabricates):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert "[E44]" not in r["answer_html"], "an invented citation must not survive"
assert r["invented"] == 1 and "never sent" in r["note"], r
print("verification: a fabricated citation is stripped and reported OK")

# ONE CALL, EVER. That is what the Lite tier promises, so it is asserted
# rather than trusted.
calls = []


def counted(prompt, model, timeout=600, task=None, **kwargs):
    calls.append(task)
    if task == "headline":
        return ({"headline": "He answers to Vicar John."},
                {"input_tokens": 5, "output_tokens": 5, "log_name": None})
    return ({"claims": [{"text": "Adam answers to Vicar John.", "cites": [1]}]},
            {"input_tokens": 5, "output_tokens": 5, "log_name": None})


with fakecall.patched(counted):
    ask.ask(con, 1, "Who does Adam answer to?")
# TWO CALLS NOW, and he ruled it: *"I think a 2 phase call for lite is fine,
# just giving this information to give an LLM Answer"*. The first grounds the
# claims line by line -- which is what makes it trustworthy and also what made
# it read as a chronology -- and the second stands back and says what they
# amount to. Synthesis is a different job from extraction.
assert calls == ["ask", "headline"], calls
print("Lite: two calls — ground the claims, then answer the question OK")

# ---------------------------------------------------------------------------
# STRUCTURED CLAIMS, and the support check. Added 2026-09-01 from his report:
# a right answer whose citations pointed at unrelated facts. The model no
# longer threads markers through prose -- it returns claims and cite ids, and
# Python pairs them, so a mis-pairing is something a machine can see.

con.execute("INSERT INTO entities (id, world_id, type, name, status, summary) "
            "VALUES (2, 1, 'character', 'Bess', 'active', 'A shepherd.')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(2, 1, 'Bess keeps sheep on the northern fells.')")
con.commit()


def structured(claims, unrecorded=""):
    def stub(prompt, model, timeout=600, **kwargs):
        return ({"claims": claims, "unrecorded": unrecorded},
                {"input_tokens": 5, "output_tokens": 5, "log_name": None})
    return stub


# A well-supported claim: its wording is in the line it cites.
ev = ask.gather(con, 1, "Who does Adam answer to?")
vicar = next(i for i, e in enumerate(ev, 1) if "Vicar John" in e["text"])
with fakecall.patched(
           side_effect=structured([{"text": "Adam answers to Vicar John.",
                                    "cites": [vicar]}])):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert "Adam answers to Vicar John." in r["answer_html"], r
assert r["weak"] == 0 and r["invented"] == 0, r
assert "cite-weak" not in r["answer_html"]
assert "<sup>" in r["answer_html"], "a citation renders as a superscript"
print("claims: a supported citation renders clean OK")

# THE MODEL NARRATES ITS OWN IDS, and asking it not to is not enough.
with fakecall.patched(
           side_effect=structured([{"text": "Adam answers to Vicar John "
                                            "(E%d), plainly." % vicar,
                                    "cites": [vicar]}])):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert "(E%d)" % vicar not in r["answer_html"], r["answer_html"]
assert "Vicar John, plainly." in r["answer_html"], r["answer_html"]
assert ask.strip_ids("deflects (E14, E26, E27, E35).") == "deflects."
assert ask.strip_ids("both (E1 and E2) agree") == "both agree"
assert ask.strip_ids("Ella E5 said") == "Ella E5 said",     "only a parenthetical GROUP is noise; a bare id becomes a reference"
print("claims: evidence ids narrated into the prose are removed OK")

# A bare id inside "unrecorded" IS a pointer, so it becomes a real reference
# rather than being deleted.
with fakecall.patched(
           side_effect=structured([{"text": "Adam answers to Vicar John.",
                                    "cites": [vicar]}],
                                  "lines E%d and E999 hint otherwise" % vicar)):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert "#ev-%d" % vicar in r["answer_html"], r["answer_html"]
assert "E999" in r["answer_html"], "an id with no line stays as written"
print("claims: a bare id in the unrecorded note becomes a reference OK")

# THE REPORTED DEFECT: a real line attached to a claim it does not say. It is
# MARKED, not deleted -- lexical overlap is a cue, and only a reading settles
# a paraphrase.
with fakecall.patched(
           side_effect=structured([{"text": "Adam distrusts the shepherd Bess "
                                            "and her northern flock.",
                                    "cites": [vicar]}])):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["weak"] == 1, r
assert "cite-weak" in r["answer_html"], "a weak citation must be marked"
# A reference points at the EVIDENCE LIST below the answer (his ruling,
# 2026-09-01); the sentence itself stays one hover away through the popup.
assert 'href="#ev-' in r["answer_html"], "a reference must reach the list"
assert "data-cite=" in r["answer_html"], "and must still open its popup"
assert "worth opening" in r["note"] and "<span" not in r["note"],     "the note is TEXT -- built as HTML it rendered as markup on the page"
print("claims: a citation that does not support its claim is MARKED, not hidden OK")

# EVIDENCE IS CUMULATIVE. A compound claim built from several lines must not
# collect a warning per line. His screenshot of 2026-09-01 had six, on a
# well-cited sentence, because each line alone carried only its own third --
# measured on his record, one contributing line scored 0.25 against the whole
# claim while the three together scored 1.00. A mark that fires on good work
# teaches you to ignore it.
#
# `compose` is called directly here so the two lines are exactly the two the
# claim is built from; going through retrieval would make the fixture depend
# on what a question happens to match.
two = [{"text": "Adam answers to Vicar John.", "kind": "fact", "id": 1,
        "cite": {}},
       {"text": "Bess keeps sheep on the northern fells.", "kind": "fact",
        "id": 2, "cite": {}}]
compound = "Adam answers to Vicar John and Bess keeps sheep on the northern fells."
ask._asked = set()
assert ask.support(compound, two[0]) < ask.SUPPORT_FLOOR + 0.3,     "one half alone must not carry the whole compound claim"
assert ask.support_all(compound, two) > 0.9, "together they carry it"
built = ask.compose({"claims": [{"text": compound, "cites": [1, 2]}]},
                    two, 1, "who and what?")
assert built["weak"] == 0, "lines that together carry a claim must not be flagged"
print("support: judged on the cited lines TOGETHER, not one at a time OK")

# But when the set does not carry the claim either, a line adding nothing at
# all is still questioned.
bad = ask.compose({"claims": [{"text": "Adam sails to Byzantium alone.",
                               "cites": [1, 2]}]}, two, 1, "where?")
assert bad["weak"] >= 1, "an unsupported claim must still be questioned"
print("support: an unsupported claim is still marked OK")

# A claim with no evidence at all must not read like the rest of the answer.
with fakecall.patched(
           side_effect=structured([{"text": "Adam secretly rules Dryholm.",
                                    "cites": []}])):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert "[uncited]" in r["answer_html"], r
print("claims: an uncited claim says so on its face OK")

# What the evidence does NOT settle is stated, rather than silently absent.
with fakecall.patched(
           side_effect=structured([{"text": "Adam answers to Vicar John.",
                                    "cites": [vicar]}],
                                  "why he answers to him")):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert "Not recorded: why he answers to him" in r["answer_html"], r
print("claims: what is unrecorded is stated OK")

# The prompt must ask for the lines that SAY the claim, not lines about the
# same people -- that distinction is the whole fix.
seen = {}


def capture(prompt, model, timeout=600, **kwargs):
    seen["p"] = prompt
    return ({"claims": []}, {"input_tokens": 1, "output_tokens": 1,
                             "log_name": None})


with fakecall.patched(capture):
    ask.ask(con, 1, "Who does Adam answer to?")
assert "actually SAY it" in seen["p"], "the prompt must draw the distinction"
assert '"cites"' in seen["p"]
print("claims: the prompt asks for the lines that say it OK")

# Question words are excluded from the support measure, or every line scores
# well merely for being on topic.
line = {"text": "Adam answers to Vicar John.", "cite": {}}
ask._asked = set()
strong = ask.support("Adam answers to Vicar John.", line)
assert strong > 0.9, strong
ask._asked = ask.nlp.content_words("Who does Adam answer to?")
assert ask.support("Adam guards the northern fells.", line) < ask.SUPPORT_FLOOR
print("support: the question's own words do not count as support OK")

# ------------------------------------------------------------ inference
# HIS RULING, 2026-09-01: Lite may reason, but an inferred claim is LABELLED
# and cites what it reasoned FROM. The reason the label is not optional is his
# own correction that day -- an earlier answer said "Julia is the mother of
# Barney Junior", which is simply untrue; she has a crush on Barney. A
# conclusion presented as a record is the failure this guards.
two = [{"text": "Adam answers to Vicar John.", "kind": "fact", "id": 1,
        "cite": {}},
       {"text": "Vicar John rules the Dryholm chapter house.", "kind": "fact",
        "id": 2, "cite": {}}]
drawn = ask.compose({"claims": [
    {"text": "Adam therefore answers, indirectly, to Dryholm.",
     "cites": [1, 2], "inferred": True}]}, two, 1, "who?")
assert drawn["inferred"] == 1, drawn
assert "inferred" in drawn["html"], "a conclusion must say it is one"
# AN INFERENCE IS NOT A RESTATEMENT, so the wording check must not fire on it
# -- it would flag every single one, since the claim is what the lines do not
# say.
assert drawn["weak"] == 0, "the support check must not question an inference"

plain = ask.compose({"claims": [
    {"text": "Adam therefore answers, indirectly, to Dryholm.",
     "cites": [1, 2], "inferred": False}]}, two, 1, "who?")
assert plain["inferred"] == 0 and "inferred" not in plain["html"]
print("inference: labelled, and exempt from the wording check OK")

# The prompt has to ALLOW it, or the model will keep refusing to reason.
with fakecall.patched(capture):
    ask.ask(con, 1, "Who does Adam answer to?")
assert "inferred" in seen["p"], "the prompt must permit a marked inference"
assert "do not reach for what you think the story is like" in seen["p"],     "and must bound it to the evidence in front of it"
print("inference: the prompt permits it, and bounds it OK")


# ---------------------------------------------------------- ambiguity
# HIS ASK: "Make sure the LLM has a clear distinction when we get something
# ambiguous like this so it can reason a little bit about it."
block = ask.ambiguity_block([{"term": "Barney", "chosen": ["King Barney"],
                              "rejected": ["Barney Junior", "Barney's men"]}])
assert "King Barney" in block and "Barney Junior" in block
assert "NOT" in block, "the rejected reading must be stated as rejected"
assert ask.ambiguity_block([]) == "", "no rival, nothing said"
print("ambiguity: the model is told what a name was NOT read as OK")

# THE HEADLINE IS THE POINT OF THE SECOND CALL. His report: an answer that
# lists what was found, with no line saying what it means.
def _two(prompt, model, timeout=600, task=None, **kwargs):
    if task == "headline":
        assert "WHAT WAS ESTABLISHED" in prompt
        assert "[E1]" not in prompt, \
            "the headline call is given the CLAIMS, not the raw evidence"
        return ({"headline": "Adam answers to Vicar John, and always has."},
                {"input_tokens": 5, "output_tokens": 5, "log_name": None})
    return ({"claims": [{"text": "Adam answers to Vicar John.", "cites": [1]}]},
            {"input_tokens": 5, "output_tokens": 5, "log_name": None})


with fakecall.patched(_two):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["headline"] == "Adam answers to Vicar John, and always has.", r
assert r["answer_html"], "the grounded claims stay underneath the headline"
print("headline: written from the claims, and the claims remain OK")

# A failed headline must not lose the answer that was already grounded.
def _fails_headline(prompt, model, timeout=600, task=None, **kwargs):
    if task == "headline":
        raise ai.ClaudeError("down")
    return ({"claims": [{"text": "Adam answers to Vicar John.", "cites": [1]}]},
            {"input_tokens": 5, "output_tokens": 5, "log_name": None})


with fakecall.patched(_fails_headline):
    r = ask.ask(con, 1, "Who does Adam answer to?")
assert r["headline"] == "" and r["answer_html"], \
    "losing the headline must not lose the grounded answer"
print("headline: a failure costs the headline, not the answer OK")


# No matching terms at all -> honest empty, no LLM call.
r = ask.ask(con, 1, "zzz qqq xxyzzy")
assert r["answer_html"] is None and not r["evidence"], r
print("empty: honest, and nothing spent OK")

print("Lite Search OK")
