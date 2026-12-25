"""The guarded calling layer (wikimatica/call.py).

Phase 7 of the LLM rebuild. What these tests pin:

  * where a backend can constrain decoding, the SCHEMA reaches the wire - so a
    malformed reply is impossible rather than repaired
  * where it cannot, the same call still works by parse-and-repair: same
    behaviour, different guarantee, which is the standing backend rule
  * the reject ladder is repair -> narrow -> queue, and NEVER a blind retry:
    exactly one re-ask, then it stops
  * an unregistered task refuses before any call is made
  * every call records what it resolved to and which guards fired

No test here touches a real model. A MockTransport answers, so this runs in the
offline suite like everything else.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import httpx

from wikimatica import call, db_next as dn, matrix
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

SCHEMA = {"type": "object",
          "properties": {"facts": {"type": "array"}},
          "required": ["facts"]}

sent: list[dict] = []
replies: list[str] = []


def fake(request):
    sent.append(json.loads(request.content))
    body = replies.pop(0) if replies else '{"facts": []}'
    return httpx.Response(200, json={"message": {"content": body},
                                     "done": True})


def provider(supports=True):
    p = OpenAICompatProvider({"base_url": "http://localhost:11434/v1",
                              "models": ["m"],
                              "_transport": httpx.MockTransport(fake)})
    p.supports_schema = supports
    return p


def reset(*bodies):
    sent.clear()
    replies.clear()
    replies.extend(bodies)


# ------------------------------------------------- constrained decoding
reset('{"facts": [{"statement": "x"}]}')
parsed, res, usage = call.ask(con, "extract", "find facts", schema=SCHEMA,
                              model="m", provider=provider(True))
assert parsed["facts"][0]["statement"] == "x"
assert sent[0].get("format") == SCHEMA, \
    "on a backend that supports it, the whole schema must reach the wire - " \
    "that is what makes a malformed reply impossible rather than repaired"
assert len(sent) == 1, "a constrained call needs no second attempt"
print("the schema reaches the decoder, and one call suffices OK")

row = con.execute("SELECT * FROM call_resolutions ORDER BY id DESC").fetchone()
assert "schema" in row["guards_fired"], row["guards_fired"]
assert row["tier"] == res.tier
print(f"the call recorded its guards: {row['guards_fired']} OK")


# ------------------------------- the same call on a backend that cannot
reset('{"facts": []}')
parsed, _, _ = call.ask(con, "extract", "find facts", schema=SCHEMA,
                        model="m", provider=provider(False))
assert parsed == {"facts": []}
assert "format" not in sent[0], \
    "a backend that cannot constrain must not be sent a schema it will choke on"
print("an unconstrained backend gets the same answer by repair OK")


# ---------------------------------------------------------- 1. REPAIR
# Fenced, with prose around it, and an unescaped quote inside a string. All
# mechanically fixable, so no re-ask should happen.
reset('Here you go!\n```json\n{"facts": [{"statement": "He said "hi" loudly"}]}\n```')
parsed, _, _ = call.ask(con, "extract", "find facts", schema=SCHEMA,
                        model="m", provider=provider(False))
assert parsed and "facts" in parsed
assert len(sent) == 1, \
    f"a mechanically repairable reply must NOT cost a re-ask, made {len(sent)}"
print("fences, prose and a stray quote are repaired without asking again OK")


# ---------------------------------------------------------- 2. NARROW
# Right shape of JSON, WRONG keys - not repairable, so exactly one re-ask.
reset('{"things": []}', '{"facts": [{"statement": "second try"}]}')
parsed, _, _ = call.ask(con, "extract", "find facts", schema=SCHEMA,
                        model="m", provider=provider(False))
assert parsed["facts"][0]["statement"] == "second try"
assert len(sent) == 2, f"exactly one narrowed re-ask, made {len(sent)-1}"
second = sent[1]["messages"][0]["content"]
assert "could not be used" in second and "missing required key" in second, \
    "the re-ask must quote the problem back, not simply ask again"
print("a wrong-keys reply costs exactly one narrowed re-ask OK")

kinds = {r["kind"] for r in con.execute(
    "SELECT kind FROM instrument_events WHERE task='extract'")}
assert {"repaired", "retry"} <= kinds, kinds
print(f"the instrument saw the ladder run: {sorted(kinds)} OK")


# ----------------------------------------------------------- 3. QUEUE
reset('{"things": []}', '{"still": "wrong"}')
try:
    call.ask(con, "extract", "find facts", schema=SCHEMA, model="m",
             provider=provider(False))
    raise AssertionError("the ladder must stop rather than keep retrying")
except call.CallRefused as e:
    assert e.attempts == 2, f"never a third attempt, made {e.attempts}"
    assert e.task == "extract"
assert len(sent) == 2, "no blind retry after the narrowed one"
row = con.execute("SELECT * FROM call_resolutions ORDER BY id DESC").fetchone()
assert "refused" in row["guards_fired"]
print(f"the ladder stops at two attempts and records the refusal OK")


# ------------------------------------------------------ unregistered task
try:
    call.ask(con, "brand-new-call", "hello", model="m", provider=provider())
    raise AssertionError("an unregistered task must refuse")
except matrix.UnassignedTask as e:
    assert "brand-new-call" in str(e)
assert not sent or len(sent) == 2, "it refused BEFORE calling anything"
print("an unregistered task refuses before a model is asked OK")


# ------------------------------------------------------------- preflight
text = call.preflight(con, ["extract", "dedup-judge", "nope"],
                      run={"tier": "freeform"})
assert "extract" in text and "REFUSED" in text
assert "tier strict" in text, \
    "preflight must show the FLOOR winning, since that is the surprise"
print()
print(call.preflight(con, ["extract", "dedup-judge", "summaries", "nope"],
                     run={"tier": "freeform"}))
print()

con.close()
print("all call tests passed")
