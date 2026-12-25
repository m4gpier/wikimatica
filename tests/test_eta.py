"""How long a run will take: two numbers per model, not one.

His report, 2026-09-03: *"all the time estimates are wrong now."* Measured
against his own record, they were wrong by two to three times — and the shape
of the error explains itself.

`seconds_for` divided predicted tokens by the speed test's `tps` and added a
flat six seconds per call. But `tps` from a speed test is a BLEND of the
fixed cost of making a call and the rate once generating has started, and the
two do not scale together:

    qwen3:14b-q4_K_M   seconds = 2.4s + out / 63     (speed test said 37.6)
    claude_cli:haiku   seconds = 5.7s + out / 114    (speed test said 35.9)

Fitted over 74 and 51 of his real calls. Used as pure throughput, 37.6 is far
too slow for one big call and far too fast for the dozens of small ones a scan
makes — and Everything, which fans out into the most small checks, was the
worst case.

ON HIS OWN RUN 5: 74 calls, 67,724 in, 9,937 out, **took 350 seconds**. The
old formula said 933. The two-term fit says 333.

INPUT TOKENS EARN NO TERM. Adding one moved the mean squared error from 1.91
to 1.82 on his qwen calls and not at all on haiku: prefill is fast enough to
be absorbed into the per-call overhead, and a term that buys nothing is a term
that will be wrong on somebody else's hardware.
"""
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

from wikimatica import budget  # noqa: E402

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
            "created_at) VALUES (1,'scan','m',1,'done','',1)")

# A MODEL THAT BEHAVES LIKE HIS: 2.5s to get going, then 60 tokens a second.
OVERHEAD, RATE = 2.5, 60.0
for i in range(24):
    out = 20 + i * 70            # a spread of sizes, or the fit has no slope
    con.execute(
        "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
        "output_tokens, seconds, created_at) VALUES (1,'extract','fast',1,?,?,?,1)",
        (out * 3, out, OVERHEAD + out / RATE))
con.commit()


# ------------------------------------------------------- IT LEARNS THE PAIR
pair = budget.measured_pair(con, "fast")
assert pair, "with two dozen timed calls it must have an answer"
assert abs(pair[0] - OVERHEAD) < 0.2, pair
assert abs(pair[1] - RATE) < 2.0, pair
print(f"the fit recovers {pair[0]:.1f}s of overhead and {pair[1]:.0f} tokens "
      "a second from what the model actually did OK")


# ------------------------------------------------- AND REFUSES TO GUESS
assert budget.measured_pair(con, "never-run") is None, \
    "a model with no history has no measured pair"
# TOO FEW CALLS IS NOT A MEASUREMENT.
for i in range(budget.MIN_TIMED_CALLS - 1):
    con.execute(
        "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
        "output_tokens, seconds, created_at) VALUES (1,'extract','thin',1,?,?,?,1)",
        (100, 50 + i * 10, 3.0 + i))
con.commit()
assert budget.measured_pair(con, "thin") is None, \
    f"under {budget.MIN_TIMED_CALLS} calls the fit is noise, not an answer"
# EVERY CALL THE SAME SIZE gives no slope, and a slope of nothing is not a
# rate. A run of identical small checks must not become "infinitely fast".
for _ in range(20):
    con.execute(
        "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
        "output_tokens, seconds, created_at) VALUES (1,'extract','flat',1,?,?,?,1)",
        (100, 40, 3.0))
con.commit()
assert budget.measured_pair(con, "flat") is None
print("a model with no history, too little history, or no spread of sizes "
      "gets no measured pair — the speed test answers instead OK")


# --------------------------------------- THE PAIR BEATS THE SPEED TEST
# HIS RUN 5, to the token: 74 calls, 67,724 in, 9,937 out, 350 seconds.
CALLS, TOK_IN, TOK_OUT, REAL = 74, 67724, 9937, 350
HIS = (2.36, 62.9)
old = budget.seconds_for(TOK_IN, TOK_OUT, 37.6, CALLS)
new = budget.seconds_for(TOK_IN, TOK_OUT, 37.6, CALLS, pair=HIS)
assert old > REAL * 2, f"the old formula was {old:.0f}s against a real {REAL}s"
assert abs(new - REAL) < REAL * 0.15, f"{new:.0f}s against a real {REAL}s"
print(f"on his own run: old {old:.0f}s, new {new:.0f}s, real {REAL}s OK")

# AND THE SHAPE OF THE ERROR IS THE POINT. Many small calls were the case it
# got most wrong, because that is where the fixed cost dominates.
small_old = budget.seconds_for(300 * 56, 22 * 56, 37.6, 56)
small_new = budget.seconds_for(300 * 56, 22 * 56, 37.6, 56, pair=HIS)
assert small_new < small_old, "56 citation checks"
one_old = budget.seconds_for(4168, 1733, 37.6, 1)
one_new = budget.seconds_for(4168, 1733, 37.6, 1, pair=HIS)
assert one_new < one_old, "and one big extract"
print(f"56 small checks: {small_old:.0f}s -> {small_new:.0f}s; one big call: "
      f"{one_old:.0f}s -> {one_new:.0f}s OK")


# -------------------------------------------- AND THE ESTIMATORS USE IT
db.set_setting(con, "model_speeds", '{"fast": {"tps": 10.0}}')
con.commit()
# `eta_seconds` must prefer what the model has done over what a test said. At
# tps 10 the old path would say far longer than the measured 60/s.
eta = budget.eta_seconds(con, "fast", 12000, calls=4)
slow = budget.seconds_for(*budget.split_tokens(12000), 10.0, 4)
assert eta < slow, f"the measured pair must win: {eta}s against {slow:.0f}s"
# A model with NO history still gets an answer from the speed test.
db.set_setting(con, "model_speeds", '{"never-run": {"tps": 20.0}}')
con.commit()
assert budget.eta_seconds(con, "never-run", 12000, calls=2) is not None
# ...and one with neither gets none, rather than a made-up number.
assert budget.eta_seconds(con, "unknown-model", 12000) is None
print("the estimators prefer measured history, fall back to the speed test, "
      "and return nothing when they know nothing OK")

con.close()
print("all eta tests passed")
