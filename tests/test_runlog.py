"""The run log's levels, and that a scan actually tags what it says.

The point of this file is the SECOND half. Testing `runlog` alone would pass
happily while every line in a real run came out as `detail` - which is exactly
the failure the level system exists to prevent, and exactly what filtering on
the prose would have given us.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# TEMP DATABASE BEFORE THE APP IS IMPORTED. A test that writes into his own
# record has happened once already; never again.
_tmp = tempfile.mkdtemp()
from wikimatica import db as _db, db_next as _dn          # noqa: E402
_db.DB_PATH = Path(_tmp) / "t.db"
_dn.DB_PATH = Path(_tmp) / "t.db"

from wikimatica import runlog                              # noqa: E402

# ------------------------------------------------------------ the vocabulary
assert runlog.VIEWS["simple"] == {runlog.HEADLINE, runlog.PROBLEM}
assert runlog.VIEWS["verbose"] == set(runlog.LEVELS)

lines = [
    {"t": 0.1, "msg": "Profile medium · 2 chapters to read.", "lv": "headline"},
    {"t": 0.2, "msg": "  Ch 1: asking for facts (~2,286 tokens)", "lv": "detail"},
    {"t": 9.9, "msg": "  Ch 1: refused (no such sentence)", "lv": "problem"},
    {"t": 10.0, "msg": "Ch 1 — done in 9s: 7 facts", "lv": "headline"},
    # Written before levels existed: the old log WAS the verbose one.
    {"t": 11.0, "msg": "an untagged line"},
    {"t": 12.0, "msg": "OperationalError: locked", "err": True},
]

assert runlog.level_of(lines[4]) == "detail", "untagged reads as detail"
assert runlog.level_of(lines[5]) == "problem", "`err` predates `lv` and still counts"
assert runlog.level_of("not a dict") == "detail"
assert runlog.level_of({"lv": "nonsense"}) == "detail", "an unknown level is not trusted"

simple = runlog.visible(lines, "simple")
assert [ln["t"] for ln in simple] == [0.1, 9.9, 10.0, 12.0], simple
assert len(runlog.visible(lines, "verbose")) == len(lines)
assert runlog.visible(lines, "nonsense") == simple, "an unknown view is the safe one"
assert runlog.visible(None, "simple") == []

# A FAILURE SURVIVES "SHOW ME LESS". This is the assertion the whole design
# turns on: simple is not "the top of a verbosity rank", it is headlines AND
# problems, so hiding detail can never hide an error.
assert all(ln in simple for ln in lines if runlog.level_of(ln) == "problem")

assert runlog.counts(lines) == {"headline": 2, "problem": 2, "detail": 2}
print("levels, views and the untagged fallback OK")


# ------------------------------------------- and a real scan tags its lines
from wikimatica import anchors, matrix, nlp, scan          # noqa: E402

_dn.init()
con = _dn.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (name, created_at) VALUES ('W', 0)")
con.execute("INSERT INTO stories (world_id, name) VALUES (1, 'S')")
con.execute("INSERT INTO works (story_id, title) VALUES (1, 'K')")
body = ("Utarou carried a plain iron sword. He had bought it in Richerson. "
        "The city gates were shut against the monsters outside.")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'One', ?, ?)", (body, nlp.sentence_hash(body)))
con.commit()
anchors.build(con, "chapter", 1)


class Silent:
    """A provider that answers nothing, so the scan runs end to end without a
    model. What is being tested is the NARRATION, not the extraction."""
    supports_schema = True

    def complete(self, prompt, model, **kw):
        import json
        kinds = ["entities", "facts", "events", "relationships", "threads",
                 "aliases"]
        want = {k: [] for k in kinds if f"Report {k}:" in prompt} or {"facts": []}
        return {"text": json.dumps(want), "input_tokens": 10,
                "output_tokens": 5, "estimated": True, "log_name": "t"}


said: list = []
scan.run(con, 1, [1], model="m", provider=Silent(),
         progress=lambda m, lv=runlog.DETAIL: said.append({"msg": m, "lv": lv}))

levels = {ln["lv"] for ln in said}
assert runlog.HEADLINE in levels, f"a run must narrate its own shape: {said}"
assert runlog.DETAIL in levels, f"and its working: {said}"

# THE HEADLINES ARE THE SHAPE OF THE RUN, and a person watching on simple has
# to be able to tell it started, what it did, and that it ended.
heads = " | ".join(ln["msg"] for ln in said if ln["lv"] == runlog.HEADLINE)
for want in ("to read", "starting", "done in", "FINISHED"):
    assert want in heads, f"missing {want!r} from the simple view: {heads}"
assert "Oversight" in heads, \
    "what the sweep decided is the answer to 'I cannot tell what it decided'"

# ...and the per-call working must NOT be, or simple is just verbose again.
detail = " | ".join(ln["msg"] for ln in said if ln["lv"] == runlog.DETAIL)
assert "asking for" in detail, detail
assert "asking for" not in heads, "the call-by-call working belongs to verbose"

simple_n = len(runlog.visible(said, "simple"))
assert simple_n < len(said), (simple_n, len(said))
print(f"a real scan tagged {len(said)} lines; simple shows {simple_n} OK")

# ------------------------------ BOTH WRITERS OF `detail.log` MUST TAG LINES
# Two different things write to the same `log` key that the modal filters:
# `scan.say` (chapter narration, chatty, DETAIL by default) and
# `runner.add_log` (one line per item plus sweep outcomes, already a summary,
# HEADLINE by default). Levelling only the first blanked the article
# generation modal on the simple view - same key, same filter, no levels.
#
# Asserted at the SOURCE, the way `test_db_next_schema` pins `intake`: the
# defaults are the whole design, and a default is invisible to a unit test
# that never runs that code path.
_runner = (Path(__file__).resolve().parent.parent
           / "wikimatica" / "runner.py").read_text(encoding="utf-8")
_i = _runner.index("def add_log(")
_body = _runner[_i:_i + 1400]
assert "runlog.HEADLINE" in _body,     "add_log must default to HEADLINE - its lines are already a summary"
assert "runlog.PROBLEM" in _body, "and a failure must survive the simple view"

# `runner.progress` is the THIRD writer and the easiest to miss, because the
# test above drives `scan.run` directly with its own callback and never goes
# near it. It was in fact missed once - the edit was written and never saved,
# and every assertion here still passed.
_k = _runner.index("def progress(msg")
assert "runlog.DETAIL" in _runner[_k:_k + 600],     "runner.progress must stamp a level onto every line it stores"
assert '"lv": level' in _runner[_k:_k + 600],     "and the stored line must actually carry it"

_scan = (Path(__file__).resolve().parent.parent
         / "wikimatica" / "scan.py").read_text(encoding="utf-8")
_j = _scan.index("def say(")
assert "runlog.DETAIL" in _scan[_j:_j + 500],     "scan.say must default to DETAIL - a line has to ASK to be a headline"
print("both writers of the run log tag their lines, with opposite defaults OK")

# ------------------------------- a long run keeps the shape of the WHOLE run
# `Everything` over 48 chapters writes roughly 1,400 lines. A flat tail of 500
# means waking up to a log that starts at chapter 31 - and the chapter worth
# reading is always one that went wrong early. Every headline and every
# problem is kept for the whole run; detail keeps a rolling tail, because the
# live view is only ever looking at what is happening now.
from wikimatica import runner                                  # noqa: E402

_long = []
for _ch in range(48):
    for _i in range(5):
        _long.append({"t": _ch, "msg": f"ch{_ch} head", "lv": runlog.HEADLINE})
    for _i in range(25):
        _long.append({"t": _ch, "msg": f"ch{_ch} detail", "lv": runlog.DETAIL})
_long.append({"t": 99, "msg": "it broke", "lv": runlog.PROBLEM})

_kept = runner._keep(_long)
_c = runlog.counts(_kept)
assert _c["headline"] == 240, f"every chapter's shape must survive: {_c}"
assert _c["problem"] == 1, "and every failure, however early"
assert _c["detail"] == runner.KEEP_DETAIL, _c
assert _kept[0]["msg"] == "ch0 head", "the log still starts at the start"
# Order is the order it was written, or the log stops reading as a run.
assert _kept == [ln for ln in _long if ln in _kept]
assert len(_kept) < len(_long), "and it is still bounded"
print(f"a 48-chapter run keeps all {_c['headline']} headlines and "
      f"{_c['detail']} detail lines OK")

con.close()
print("all runlog tests passed")
