"""Thread-mark checking (wikimatica/threadcheck.py).

The 20th call, added by this rebuild at his ask. It rereads what the extractor
opened and returns PROPOSALS ONLY - which is what gives a call touching the most
damaged table in the database no blast radius at all.

What these tests pin:

  * nothing it decides changes a row; every finding is a card
  * duplicate CANDIDATES are found mechanically first, so the model is asked a
    small question rather than "are any of these 104 the same"
  * a merge proposal folds the LATER thread into the earlier one, whichever the
    model happened to name first
  * a judgement about a thread nobody asked about is ignored
  * a "sharper" wording that is not actually different proposes nothing
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import httpx

from wikimatica import anchors, db_next as dn, matrix, threadcheck
from wikimatica.providers.openai_compat import OpenAICompatProvider

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# ONE DATABASE SERVES BOTH SCHEMAS NOW, so pointing only `dn.DB_PATH`
# at a temp file leaves `db.DB_PATH` on the REAL record - and anything
# reaching for `db.connect()` then writes to the author's own worlds.
# It did exactly that once, and put a test world on his shelf.
import wikimatica.db as _db_iso  # noqa: E402
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
# CALL LOGS GO TO A TEMP DIR TOO (2026-09-06): a real provider class logs
# every complete(), and without this the suite wrote hundreds of test
# records into the developer's live call_logs/ - crowding out the evidence
# of his own runs at LOG_KEEP. Same discipline as DB_PATH, same reason.
from wikimatica.providers import base as _pbase_iso  # noqa: E402

_pbase_iso.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"
dn.init()
con = dn.connect()
matrix.seed_calls(con)

CH = ("Utarou wondered whether monster girls existed at all. "
      "He resolved to search the northern roads for one. "
      "The innkeeper had never seen such a creature. "
      "Utarou owned a plain iron sword.")

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH,))
con.commit()
anchors.build(con, "chapter", 1)
ids = {r["idx"]: r["id"] for r in con.execute("SELECT id, idx FROM sentences")}

THREADS = [
    (1, "Are there any monster girls in this world?", 1, 1),
    (2, "Does anyone in this world know of monster girls?", 1, 3),
    (3, "Utarou owns a plain iron sword.", 1, 4),   # a statement, not a thread
]
for tid, desc, ch, sent in THREADS:
    con.execute("INSERT INTO threads (id, story_id, description, "
                "planted_chapter, origin) VALUES (?,1,?,?,'ai')",
                (tid, desc, ch))
    con.commit()
    anchors.cite(con, "thread", tid, ids[sent], primary=True)


# ------------------------------------------------ mechanical candidates first
pairs = threadcheck.candidates(con, 1)
assert any({a, b} == {1, 2} for a, b, _ in pairs), \
    "the two monster-girl questions are the ambiguous pair Python cannot settle"
assert not any(3 in (a, b) for a, b, _ in pairs), \
    "the sword statement is nowhere near either, so the model is never asked"
print(f"Python narrows to the genuinely ambiguous pairs: {pairs} OK")


# -------------------------------------------------------------- the prompt
prompt = threadcheck.build_prompt(con, [1, 2, 3])
assert "[1] Are there any monster girls" in prompt
assert "source: Utarou wondered whether monster girls" in prompt, \
    "each thread is shown the sentences it was drawn from, not the whole chapter"
assert "still open" in prompt
print("the prompt carries each thread with its own sources OK")


# --------------------------------------------------------------- the check
replies = [json.dumps({"threads": [
    {"id": 2, "real": True, "duplicate_of": 1,
     "why": "the same question about monster girls"},
    {"id": 3, "real": False, "why": "a statement of fact, not a question"},
    {"id": 1, "real": True, "sharper": "Do monster girls exist in this world?",
     "why": "more specific"},
    {"id": 99, "real": False, "why": "about a thread nobody asked for"},
]})]


def fake(request):
    return httpx.Response(200, json={
        "message": {"content": replies.pop(0) if replies else "{}"},
        "done": True})


provider = OpenAICompatProvider({"base_url": "http://localhost:11434/v1",
                                 "models": ["m"],
                                 "_transport": httpx.MockTransport(fake)})

before = con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"]
got = threadcheck.check(con, [1, 2, 3], world_id=1, model="m",
                        provider=provider)
assert got["checked"] == 3
assert got["proposed"] == {"merge": 1, "invalid": 1, "sharpen": 1}, got
print(f"the check proposed {got['proposed']} OK")

assert con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"] == before, \
    "PROPOSALS ONLY - not one row may change, which is why this call has no " \
    "blast radius despite touching the worst-damaged table"
unchanged = con.execute("SELECT description FROM threads WHERE id=1").fetchone()
assert unchanged["description"] == THREADS[0][1], \
    "even the sharpened wording waits for a ruling"
print("nothing changed: every finding is a card OK")

props = {r["action"]: r for r in con.execute(
    "SELECT * FROM proposals WHERE target_kind='thread'")}
assert props["merge"]["target_id"] == 2 and props["merge"]["proposed"] == "1", \
    "EARLIEST WINS - thread 2 folds into thread 1, whichever the model named " \
    "first"
assert props["invalid"]["target_id"] == 3
assert "Do monster girls exist" in props["sharpen"]["proposed"]
assert all(r["status"] == "pending" for r in props.values())
print("merge folds later into earlier; every card is pending OK")

assert not con.execute(
    "SELECT 1 FROM proposals WHERE target_id=99").fetchone(), \
    "a judgement about a thread nobody asked about is ignored"
print("an answer about an unasked thread is discarded OK")


# ------------------------------------- a sharper wording that is not sharper
replies[:] = [json.dumps({"threads": [
    {"id": 1, "real": True,
     "sharper": "  Are there any monster girls in this world?  "}]})]
n_before = con.execute("SELECT COUNT(*) c FROM proposals").fetchone()["c"]
got = threadcheck.check(con, [1], world_id=1, model="m", provider=provider)
assert got["proposed"] == {}, got
assert con.execute("SELECT COUNT(*) c FROM proposals").fetchone()["c"] == n_before, \
    "a rewording that normalises to the same thing is not a change worth a card"
print("an identical 'sharper' wording proposes nothing OK")


# --- THE `say` CONTRACT, CHECKED WITHOUT A MODEL ---------------------------
# `check_payoff` and `check_story` narrate at a LEVEL: `say(msg, runlog.LEVEL)`
# for a headline, `say(msg)` for the rest. `scan.run` handed the payoff pass a
# ONE-argument lambda, so the very first line it tried to say raised TypeError
# â€” caught by the guard around it and filed as "Payoff check did not run",
# once, in a 256-line log. The pass never ran at all, and 63 threads stayed
# open across three scans while the dial said `both` and the mechanics found
# candidates for 45 of them.
#
# Read the lambdas out of `scan.py` and call them both ways. This is a
# signature contract between two modules and nothing else was checking it.
import ast as _ast
import inspect as _inspect
from wikimatica import scan as _scan

_src = _inspect.getsource(_scan.run)
_tree = _ast.parse(_ast.unparse(_ast.parse(_src)))
_lams = [n for n in _ast.walk(_tree) if isinstance(n, _ast.Lambda)]
_says = [n for n in _lams
         if any(isinstance(b, _ast.Name) and b.id == "say"
                for b in _ast.walk(n))]
assert _says, "scan.run must pass a say callback to its passes"
for _lam in _says:
    _n_pos = len(_lam.args.args)
    assert _n_pos >= 2, (
        "a say callback must take (msg, level): the callees narrate at a "
        f"level, and a {_n_pos}-argument lambda raises TypeError on the first "
        f"headline â€” got {_ast.unparse(_lam)}")
    _n_def = len(_lam.args.defaults)
    assert _n_def >= _n_pos - 1, (
        "every argument after `msg` needs a default, or a plain say(msg) "
        f"call raises â€” got {_ast.unparse(_lam)}")
print(f"every say callback in scan.run takes (msg, level=...) â€” "
      f"{len(_says)} checked OK")

# And the callee really does call it both ways, or the check above is vacuous.
from wikimatica import threadcheck as _tc
_pay = _inspect.getsource(_tc.check_payoff)
assert "runlog.HEADLINE)" in _pay and _pay.count("say(") >= 2, \
    "check_payoff must narrate at a level, or this contract is pointless"
print("and check_payoff narrates at a level, so the contract is real OK")

# ==========================================================================
# WHAT THE CYDONIA-24B RUN OF 2026-09-06 FOUND. One pass over 89 threads
# retired 33 of them, unread, on `thread_apply: auto`; 25 of the 33 were
# wrong. Four separate faults, one per block below.
# ==========================================================================

# ---- 1. A CLOSED THREAD IS NOT A VALIDITY QUESTION -----------------------
# Sixteen of the 33 came back reading "Already marked as resolved, so not an
# open thread" - every one a thread that had PAID OFF, several with the payoff
# sentence recorded against it. `build_prompt` renders `resolved: chapter N`
# onto the line and the criterion said a question the text already answers is
# not a thread, so the prompt supplied both the charge and the evidence.
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, resolved_chapter, origin) "
            "VALUES (10,1,?,1,'paid_off',1,'ai')",
            ("Did Utarou search the northern roads?",))
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "status, origin) VALUES (11,1,?,1,'obsolete','ai')",
            ("Where did the innkeeper go?",))
con.commit()

sent = []


def _watch(request):
    sent.append(request.content.decode("utf-8", "replace"))
    return httpx.Response(200, json={
        "message": {"content": replies.pop(0) if replies else "{}"},
        "done": True})


watcher = OpenAICompatProvider({"base_url": "http://localhost:11434/v1",
                                "models": ["m"],
                                "_transport": httpx.MockTransport(_watch)})
replies[:] = [json.dumps({"threads": []})]
got = threadcheck.check(con, [1, 10, 11], world_id=1, model="m",
                        provider=watcher)
assert got["checked"] == 1, got
assert got["skipped"] == {"closed": 1, "retired": 1}, got
assert len(sent) == 1
assert "monster girls in this world" in sent[0]
assert "northern roads" not in sent[0], \
    "a thread the book ANSWERED must never be sent to a call that can only " \
    "rule it was never a question"
assert "innkeeper" not in sent[0], "a retired thread is not reread either"
print(f"the reread skips {got['skipped']} and asks about the open one OK")

# AND IT SAYS SO. A count computed and not rendered is a bug.
_said = []
replies[:] = [json.dumps({"threads": []})]
threadcheck.check(con, [1, 10, 11], world_id=1, model="m", provider=watcher,
                  say=lambda m, lv=None: _said.append(m))
assert any("1 closed thread left alone" in m and "1 retired" in m
           for m in _said), _said
print("and the skipped threads are counted in the log, not swallowed OK")


# ---- 2. A DUPLICATE IS A FOLD, AND ONLY ONE SIDE DIES --------------------
# Threads 85 and 91 each named the other as a duplicate. Both were retired,
# and so were 99 and 106: `real: false` was handled first and returned, so the
# fold that exists to prevent exactly this could never fire.
con.execute("DELETE FROM proposals")
con.commit()
replies[:] = [json.dumps({"threads": [
    {"id": 1, "real": False, "duplicate_of": 2,
     "why": "Already resolved. Duplicate of thread 2."},
    {"id": 2, "real": False, "duplicate_of": 1,
     "why": "Identical to thread 1."},
]})]
got = threadcheck.check(con, [1, 2], world_id=1, model="m", provider=provider)
assert got["proposed"] == {"merge": 1}, \
    f"a mutual duplicate is ONE fold and no retirement at all, got {got}"
rows = con.execute("SELECT action, target_id, proposed FROM proposals "
                   "WHERE target_kind='thread'").fetchall()
assert [dict(r) for r in rows] == [
    {"action": "merge", "target_id": 2, "proposed": "1"}], [dict(r) for r in rows]
print("a mutual duplicate folds later into earlier, and neither is retired OK")


# ---- 3. THE CUE DECIDES WHETHER A RETIREMENT LANDS -----------------------
# His ruling, 2026-09-06. Across all eight reread calls of that run Python
# marked ONE line of 89, and the model retired 33. A `real: false` with
# nothing behind it now waits on a card even where the profile applies.
con.execute("DELETE FROM proposals")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "origin) VALUES (12,1,?,1,'ai')",
            ("What is the nature of the innkeeper's silence?",))
con.commit()
anchors.cite(con, "thread", 12, ids[3], primary=True)
assert threadcheck.retire_cue(con, 12), "the door's own shape rule is a cue"
assert not threadcheck.retire_cue(con, 1), \
    "a plain answerable question gives Python nothing to go on"

replies[:] = [json.dumps({"threads": [
    {"id": 1, "real": False, "why": "asks what he will DO"},
    {"id": 12, "real": False, "why": "asks what it means"},
]})]
got = threadcheck.check(con, [1, 12], world_id=1, model="m", provider=provider,
                        run={"thread_apply": "auto"})
assert got["proposed"] == {"invalid": 2} and got["applied"] == 1 \
    and got["queued"] == 1, got
states = {r["id"]: r["status"] for r in con.execute(
    "SELECT id, status FROM threads WHERE id IN (1,12)")}
assert states[12] == "obsolete", \
    "where Python agrees, a retirement is two judgements and still lands"
assert states[1] != "obsolete", \
    "where Python has nothing, one wrong answer must cost a card, not a thread"
cards = {r["target_id"]: r["status"] for r in con.execute(
    "SELECT target_id, status FROM proposals WHERE action='invalid'")}
assert cards == {1: "pending", 12: "accepted"}, cards
print("a cued retirement lands on auto; an uncued one waits on a card OK")


# ---- 4. THE SHARPEN DOOR IS THE WHOLE DOOR -------------------------------
# The run sharpened "Will Hope become comfortable around Utarou or remain
# fearful of his intense interest?" - a fate - into "How will Hope's
# relationship with Utarou DEVELOP", and it landed. `resolve` checked
# `_compound` and `_thread_too_long` and neither shape rule.
from wikimatica import authority as _auth  # noqa: E402

con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "origin) VALUES (13,1,?,1,'ai')",
            ("Will Utarou reach the northern roads?",))
con.commit()


def _sharpen(tid, wording):
    con.execute(
        "INSERT INTO proposals (world_id, target_kind, target_id, action, "
        "proposed, reason, status, created_at) "
        "VALUES (1,'thread',?,'sharpen',?,'r','pending',0)", (tid, wording))
    con.commit()
    return con.execute("SELECT last_insert_rowid() i").fetchone()["i"]


msg = _auth.resolve(con, _sharpen(13, "What is the meaning of the roads?"))
assert "not an improvement" in msg, msg
assert con.execute("SELECT description FROM threads WHERE id=13").fetchone()[
    "description"] == "Will Utarou reach the northern roads?", \
    "a rewrite that ADDS an interpretive shape may not walk through the door"

# ...but a rewrite of a thread that ALREADY has that shape is still an
# improvement, and pinning a bad question to its first draft helps nobody.
_auth.resolve(con, _sharpen(12, "What is the nature of the innkeeper's quiet?"))
assert con.execute("SELECT description FROM threads WHERE id=12").fetchone()[
    "description"] == "What is the nature of the innkeeper's quiet?", \
    "only a rewrite that adds a fault is refused"
print("a sharpen may not smuggle in a shape the door refuses OK")


# ---- 5. THE CRITERION LEADS WITH WHAT TO KEEP ----------------------------
# The 24B returned this, eight times: "This asks what Utarou will DO - an
# action/choice that future chapters can answer. Not a thread about meaning or
# significance." That is this prompt's own vocabulary with the halves swapped,
# and it read the ask's last strong association rather than its structure.
_p = threadcheck.PROMPT
assert _p.index("KEEP") < _p.index("REFUSE"), \
    "the keep case leads, or a smaller model latches onto the refusal"
assert "is going to DO" in _p and "keep it" in _p, \
    "the ask must say outright that a question about what someone will do is " \
    "the keepable kind - that is the judgement that inverted"
assert "already answers is not a thread" not in _p, \
    "that clause took 16 threads the book had ANSWERED; `check` no longer " \
    "sends a closed thread at all"
for _ex in ('"', "e.g.", "for example"):
    assert _ex not in _p.split("Reply with ONLY")[0], \
        f"no examples in an ask ({_ex!r}): four came back as answers, and " \
        "one of them is a thread of chapter 1 on his record"
print("the ask states the keep case first, in his no-examples shape OK")


con.close()
print("all thread-check tests passed")
