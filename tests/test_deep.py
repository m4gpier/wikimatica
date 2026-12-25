"""Deep Search — his five-step structure (plan §16.20).

    1 candidates (mechanical)  → the cost screen, nothing spent
    2 pick        one call: which facts are worth opening
    3 widen       (mechanical) ten sentences of context around each
    4 judge       one call: which passages actually bear on it
    5 answer      one call, then the headline

  * steps 1 and 3 spend NOTHING, so cancelling at the screen is free
  * the widening budget is spent on whichever side has room
  * a question no fact matches goes to the manuscript instead
  * CITATIONS ARE PROVENANCE HERE, not proof: no support test and no
    verification pass in this tier, and Lite keeps both
  * no test may spend his GPU: every call is stubbed
"""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(errors="replace")

_TMP = Path(tempfile.mkdtemp())
import wikimatica.db as db  # noqa: E402
import _fakecall as fakecall  # noqa: E402
db.DB_PATH = _TMP / "next.db"
import wikimatica.db_next as dn  # noqa: E402
dn.DB_PATH = db.DB_PATH
dn.init()
db.init()
con = dn.connect()

from wikimatica import ai, anchors, deep  # noqa: E402

con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'Book One', 1);
INSERT INTO entities (id, world_id, type, name, summary) VALUES
  (1, 1, 'character', 'Anne Liddell', 'A girl who fell down a hole.'),
  (2, 1, 'character', 'The Queen', 'Rules by beheading.');
""")
CH = (" ".join("Filler sentence number %d, of no consequence." % i
               for i in range(1, 9))
      + " Anne kept her distance from the Queen and said nothing. "
      + " ".join("Later filler sentence %d." % i for i in range(1, 9)))
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 4, 'The Trial', ?)", (CH,))
con.commit()
anchors.build(con, "chapter", 1)
sids = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1")}
mid = next(r["id"] for r in con.execute(
    "SELECT s.id, s.start_char, s.end_char FROM sentences s WHERE s.source_id=1")
    if "kept her distance" in CH[r["start_char"]:r["end_char"]])
mid_idx = con.execute("SELECT idx FROM sentences WHERE id=?", (mid,)).fetchone()["idx"]
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence, "
            "chapter_id) VALUES (1, 1, 'Anne avoided the Queen.', 'canon', "
            "0.8, 1)")
con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
            "source_kind, source_id) VALUES ('fact', 1, ?, 'chapter', 1)",
            (mid,))
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, "
            "overview, status) VALUES (1, 1, 2, 'rival', "
            "'Anne keeps out of the Queen''s way.', 'canon')")
con.commit()

calls = []
sent = {}


def _stub(replies):
    def fake(prompt, model, timeout=600, run_id=None, task=None):
        calls.append(task)
        sent[task] = prompt
        r = replies.get(task)
        if r is None:
            raise ai.ClaudeError("no stub for %s" % task)
        return r, {"input_tokens": 5, "output_tokens": 5, "log_name": None}
    return fake


# ------------------------------- 1. candidates, and a free cost screen
p = deep.plan(con, 1, "What does Anne think of the Queen?")
assert calls == [], "the cost screen must cost NOTHING: %r" % calls
assert p["candidates"] >= 1 and p["facts"], p
assert p["calls"] == 4, "pick, judge, answer, headline"
assert p["tokens"] > 0
assert not p["needs_find"], "a matching fact exists, so no manuscript hunt"
print("step 1: candidates found mechanically, and the quote costs nothing OK")


# --------------------------------- 3. the widening budget, his rule
pa = deep.passage(con, mid)
assert pa["first"] == mid_idx - 5 and pa["last"] == mid_idx + 5, pa
assert "kept her distance" in pa["text"]
assert "Filler sentence number" in pa["text"], "the context must come with it"
print("step 3: five sentences either side of the citation OK")

# WHERE ONE SIDE IS SHORT, THE REST GOES TO THE OTHER -- his rule, and the
# reason a fact on a chapter's first line still arrives with a whole scene.
first = deep.passage(con, sids[min(sids)])
assert first["last"] - first["first"] == 10, first
last = deep.passage(con, sids[max(sids)])
assert last["last"] - last["first"] == 10, last
print("step 3: the budget is spent on whichever side has room OK")


# ------------------------------------------- 2, 4, 5 and the headline
REPLIES = {
    "pick-facts": {"asking": "How Anne regards the Queen",
                   "looking_for": "how she behaves when the Queen is near",
                   "pick": [1]},
    "judge-passages": {"useful": [{"passage": 1, "strength": "shown",
                                   "shows": "Anne keeps away and stays quiet"}],
                       "missing": "her own words about the Queen"},
    "ask": {"claims": [{"text": "Anne is wary of the Queen.", "cites": [1],
                        "inferred": True}],
            "unrecorded": "any statement in her own voice"},
    "headline": {"headline": "Anne is afraid of the Queen and avoids her."},
}
calls.clear()
with fakecall.patched(side_effect=_stub(REPLIES)):
    out = deep.run(con, 1, p, model="m")
assert calls == ["pick-facts", "judge-passages", "ask", "headline"], calls
print("ladder: pick, judge, answer, headline — his five steps OK")

# THE PICK CALL IS TOLD WHAT DEEP IS FOR: figuring out what evidence would
# answer the question, even indirectly.
assert "never answered outright" in sent["pick-facts"].lower()
assert "SURROUNDING SCENE" in sent["pick-facts"]
print("step 2: it chooses facts whose SCENE may show the answer OK")

# THE JUDGE SEES WHO THESE PEOPLE ARE -- his step 4.
judge = sent["judge-passages"]
assert "WHO THESE PEOPLE ARE" in judge
assert "A girl who fell down a hole" in judge, "entity summaries must be there"
assert "keeps out of the Queen" in judge, "and their relationships"
assert "PASSAGE 1" in judge and "kept her distance" in judge
print("step 4: the passages arrive with the cast and their ties OK")

# THE ANSWER IS WRITTEN FROM THE PASSAGES, guided by what the reader found.
answer = sent["ask"]
assert "WHAT THE READER FOUND" in answer and "keeps away and stays quiet" in answer
assert "kept her distance" in answer, "and from the prose itself"
assert "not a proof" in answer, "citations are provenance in this tier"
print("step 5: the answer is written from the passages OK")

assert out["headline"].startswith("Anne is afraid"), out
assert out["answer_html"] and "Anne is wary of the Queen." in out["answer_html"]
assert "inferred" in out["answer_html"], "a reasoned claim says so"
assert "Ch 4" in out["answer_html"], "a mark points at the passage it came from"
print("answer: headline, claims, and passage marks OK")

# NO VERIFICATION PASS IN THIS TIER (his ruling). It marked three of four good
# claims unconfirmed on his run, because it tested an inference against one
# sentence's wording -- which is the thing Deep exists to do.
assert "answer-verify" not in calls
assert out["unsupported"] == 0 and "unconfirmed" not in (out["answer_html"] or "")
print("verification: dropped from Deep, and Lite still has it OK")

# A pick that names nothing usable falls back to the ranking rather than to
# nothing -- the candidates are already ranked.
calls.clear()
with fakecall.patched(
           side_effect=_stub({**REPLIES, "pick-facts": {"pick": []}})):
    out3 = deep.run(con, 1, p, model="m")
assert out3["passages"], "an empty pick must not end the run"
print("step 2: an empty pick falls back to the best-ranked facts OK")


# ------------------------------- a question the record cannot match
calls.clear()
empty = deep.plan(con, 1, "zzzz qqqq xxyzzy")
assert empty["needs_find"], "no fact matched, so the manuscript must be hunted"
assert empty["calls"] == 5, "one more call: asking which chapters to open"
with fakecall.patched(side_effect=_stub({
        **REPLIES,
        "find-chapters": {"asking": "something", "looking_for": "anything",
                          "chapters": [4]}})):
    out2 = deep.run(con, 1, empty, model="m")
assert "find-chapters" in calls, calls
assert "pick-facts" not in calls, "there was nothing to pick from"
assert out2["passages"], "it must open the manuscript anyway"
print("no match: it goes to the book instead of giving up OK")

con.close()
print("\ntest_deep OK")
