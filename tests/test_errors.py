"""P3: one exception class became a hierarchy (plan section 10, 5.4).

THE AUDIT'S COMPLAINT, and it is not tidiness: `ClaudeError` covered a user's
stop, a context-window refusal, a JSON validation failure and an HTTP 500
alike. So run 4 — which HE stopped — was recorded as `failed` with a stack
trace, a prompt too long for the window read as a backend fault, and the only
thing any handler could do with any of them was give up.

Each subclass answers a question a caller could not ask before: is this
retryable, is it the machine's fault or the prompt's, and is it a failure at
all.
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

from wikimatica import call, matrix, runner  # noqa: E402
from wikimatica.providers import base  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.commit()


# ------------------------------------------------------------ THE HIERARCHY
for name in ("ModelError", "ProviderUnavailable", "ProviderRefused",
             "CallTimedOut", "CallCancelled", "ContextTooLong", "BadReply",
             "BudgetStopped"):
    assert hasattr(base, name), name
    assert issubclass(getattr(base, name), base.ModelError), name

# THE OLD NAME STILL WORKS, for one release. Twelve modules import it through
# `ai.py` and the tests name it; renaming everything in the same commit as a
# behaviour change would leave no way to tell which broke something.
assert base.ClaudeError is base.ModelError
from wikimatica import ai  # noqa: E402
assert ai.ClaudeError is base.ModelError
# So every existing `except ClaudeError` still catches every new class.
for cls in (base.ProviderUnavailable, base.CallCancelled, base.ContextTooLong,
            base.BadReply, base.BudgetStopped):
    try:
        raise cls("x")
    except base.ClaudeError:
        pass
    else:                                                     # pragma: no cover
        raise AssertionError(f"{cls.__name__} escaped the old handler")
print("eight named failures, all still caught by the old name OK")

# THE ONES THAT CARRY NUMBERS carry them, because "too long" and "it said no"
# are not actionable without them.
assert base.ProviderRefused("x", 503).status == 503
assert base.ContextTooLong("x", window=8192, needed=9000).window == 8192
assert base.ContextTooLong("x", window=8192, needed=9000).needed == 9000
assert base.BadReply("x", cause="empty_thinking").cause == "empty_thinking"
print("a refusal carries its status and a context failure carries both "
      "numbers OK")


# ------------------------------------------------------------- THE CLASSIFIER
# One place decides what kind a provider failure is, so a sixth backend gets
# the classification free and a rule added here reaches all of them.
CASES = [
    ("could not reach 127.0.0.1:11434: refused", 0, base.ProviderUnavailable),
    ("model 'qwen3:14b' not found", 404, base.ProviderUnavailable),
    ("unauthorized", 401, base.ProviderUnavailable),
    ("internal server error", 500, base.ProviderRefused),
    ("bad gateway", 502, base.ProviderRefused),
    ("call timed out after 600s", 0, base.CallTimedOut),
    ("call cancelled (run stopped)", 0, base.CallCancelled),
    ("the server truncated the prompt: ~9,000 tokens sent", 0,
     base.ContextTooLong),
    ("prompt fills the context window (num_ctx 8,192)", 0, base.ContextTooLong),
    ("unexpected response shape: KeyError", 0, base.BadReply),
]
for message, status, want in CASES:
    got = base.failure(message, status)
    assert isinstance(got, want), (message, type(got).__name__, want.__name__)
assert base.failure("boom", 500).status == 500
print("the classifier keys on the status first and the wording second OK")

# THE REASONING-MODEL FAILURE IS NAMED. Run 2 died at chapter 16 on "empty
# completion, the reasoning model spent the budget thinking" — which is
# neither a broken backend nor a bad prompt but a SETTING, and nothing could
# act on it while every failure was one class.
spent = base.failure(
    "empty completion — the model hit the output limit before writing any "
    "content (a reasoning model may have spent the whole budget thinking)")
assert isinstance(spent, base.BadReply) and spent.cause == "empty_thinking"
plain = base.failure("empty completion (finish_reason: stop)")
assert isinstance(plain, base.BadReply) and plain.cause == "empty"
print("an empty completion says WHICH kind of empty it was OK")


# --------------------------------------- 5.4: THE LADDER ACTS ON THE NAME
class _Thinker:
    """Answers nothing while thinking is on, and properly once it is off."""
    supports_schema = True
    calls: list = []

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        _Thinker.calls.append(think)
        if think:
            raise base.BadReply(
                "empty completion — the model spent the whole budget thinking",
                cause="empty_thinking")
        return {"text": '{"facts": []}', "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


matrix.set_dial(con, "profile", "medium", "think", "all")
res = matrix.resolve(con, "extract", model="m", profile="medium")
assert res.get("think") == "all", "the fixture must actually think"
parsed, _r, _u = call.ask(con, "extract", "go", schema={
    "type": "object", "properties": {"facts": {"type": "array"}},
    "required": ["facts"]}, model="m", provider=_Thinker(), res=res)
assert parsed == {"facts": []}, parsed
assert _Thinker.calls == [True, False], _Thinker.calls
print("a model that thought away its whole budget is asked again with "
      "thinking OFF, once OK")


class _AlwaysEmpty:
    """Empty whatever the setting, so the retry must not become a loop."""
    supports_schema = True
    calls: list = []

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        _AlwaysEmpty.calls.append(think)
        raise base.BadReply("empty completion — spent the budget thinking",
                            cause="empty_thinking")


try:
    call.ask(con, "extract", "go", model="m", provider=_AlwaysEmpty(), res=res)
except base.BadReply:
    pass
else:                                                         # pragma: no cover
    raise AssertionError("it should give up rather than loop")
assert _AlwaysEmpty.calls == [True, False], _AlwaysEmpty.calls
print("and it gives up rather than retrying blindly, which is the one thing "
      "the ladder refuses to do OK")
matrix.set_dial(con, "profile", "medium", "think", "")


# ------------------------------------------- HIS STOP IS NOT A FAILURE
# Run 4 was stopped by hand and recorded as `failed` with a ClaudeError and a
# stack trace — the software reporting a fault for having obeyed him. The
# distinction was unrepresentable while one class covered everything.
assert runner._ended_as(base.CallCancelled("stopped")) == "stopped"
assert runner._ended_as(KeyboardInterrupt()) == "stopped", \
    "the console is the other way a person stops a run"
for other in (base.ProviderRefused("x", 500), base.ContextTooLong("x"),
              base.BadReply("x"), TypeError("a real bug"),
              base.ProviderUnavailable("x")):
    assert runner._ended_as(other) == "failed", type(other).__name__
print("a cancelled run is recorded as stopped; everything else is a failure "
      "OK")

# ------------- a refused connection NAMES the server (2026-09-09, his
# report: he forgot to start Ollama and the run log answered with fifteen
# lines of stack trace; the whole truth was "Ollama is not running")
import httpx  # noqa: E402


def _refuse(request):
    raise httpx.ConnectError(
        "[WinError 10061] No connection could be made because the target "
        "machine actively refused it")


try:
    base.http_request("POST", "http://localhost:11434/api/chat", {}, {},
                      timeout=5, transport=httpx.MockTransport(_refuse))
    raise AssertionError("a refused connection must raise")
except base.ProviderUnavailable as e:
    msg = str(e)
    assert msg.startswith("Ollama is not running at localhost:11434"), msg
    assert "Start it" in msg, msg
assert base.server_label("http://localhost:1234/v1") == "LM Studio"
assert base.server_label("http://example.com/api") is None
print("a refused local connection says which server is not running OK")

# And the run log ENDS on that sentence rather than a stack trace — the
# named conditions get (stage == last line); a real bug keeps its traceback.
stage, detail = runner._fail_detail(
    base.ProviderUnavailable("Ollama is not running at localhost:11434 — x"))
assert stage == detail and stage.startswith("Ollama is not running"), stage
try:
    raise ValueError("a real bug")
except ValueError as e:
    stage, detail = runner._fail_detail(e)
assert stage == "ValueError: a real bug" and "Traceback" in detail, \
    "a programming error must keep its whole traceback"
print("a named condition ends the run log as a sentence, not a trace OK")

# ------------- FORCE STOP (2026-09-09, his ask): the row is sealed NOW, the
# abandoned worker cannot speak over it, and it cannot start a fresh call.
con.execute("INSERT INTO runs (world_id, status, kind, model, created_at) "
            "VALUES (1, 'running', 'scan', 'm', 1)")
con.commit()
rid = con.execute("SELECT MAX(id) i FROM runs").fetchone()["i"]
runner.force_stop(rid)
row = con.execute("SELECT status, detail FROM runs WHERE id=?", (rid,)).fetchone()
assert row["status"] == "stopped", row["status"]
assert "force-stopped" in row["detail"], "the stage must say what happened"
runner._update(con, rid, "done", stage="the zombie speaks")
row = con.execute("SELECT status, detail FROM runs WHERE id=?", (rid,)).fetchone()
assert row["status"] == "stopped" and "zombie" not in row["detail"], \
    "the abandoned worker must not overwrite the final word"
print("force stop seals the row against the abandoned worker OK")


class _Handle:
    cancelled = False

    def cancel(self):
        self.cancelled = True


h = _Handle()
try:
    base.register(h, rid)
    raise AssertionError("a forced run must not start a new call")
except base.CallCancelled:
    pass
assert h.cancelled, "the refused handle is cancelled, not leaked"
base.unregister(h)
h2 = _Handle()
base.register(h2, rid + 1000)   # an unforced run registers as ever
assert not h2.cancelled
base.unregister(h2)
base.FORCED_RUNS.discard(rid)
runner._FORCED.discard(rid)
print("a force-stopped run cannot start a fresh call OK")

con.close()
print("all error tests passed")

# --- a signed-out backend is UNAVAILABLE, not a malformed reply (live, 2026-12-20) ---
from wikimatica.providers import base as _b  # noqa: E402
_e = _b.failure("claude reported an error: Failed to authenticate: OAuth "
                "session expired and could not be refreshed")
assert isinstance(_e, _b.ProviderUnavailable) and "Sign in" in str(_e), _e
assert isinstance(_b.failure("the reply was not JSON"), _b.BadReply)
print("a signed-out backend is named as unavailable OK")

# --- TLS: the system's trust store, and checking never off (live, 2026-12-20) ---
import ssl as _ssl  # noqa: E402
_ctx = _b.tls_context()
assert _ctx.verify_mode == _ssl.CERT_REQUIRED and _ctx.check_hostname
assert _b.tls_context() is _ctx
_src = open(_b.__file__, encoding="utf-8").read()
assert "verify=False" not in _src and "CERT_NONE" not in _src
print("HTTPS trusts the system store and always checks OK")

# --- a busy server is asked again; a refusal is not (live, 2026-12-20) ---
from wikimatica import call as _call  # noqa: E402
_waits = []
_call._sleep = _waits.append


class _Busy:
    def __init__(self, fails, status):
        self.fails, self.status, self.calls = fails, status, 0

    def complete(self, prompt, model, **kw):
        self.calls += 1
        if self.calls <= self.fails:
            raise _b.ProviderRefused("HTTP %d" % self.status, status=self.status)
        return {"text": "ok"}


_p = _Busy(2, 503)
assert _call._complete(_p, "x", "m")["text"] == "ok" and _p.calls == 3
assert _waits == list(_call.BUSY_WAITS)
_p = _Busy(1, 429)
assert _call._complete(_p, "x", "m")["text"] == "ok" and _p.calls == 2
for _status, _fails in ((400, 1), (503, 9)):
    _p = _Busy(_fails, _status)
    try:
        _call._complete(_p, "x", "m")
        raise AssertionError("must raise")
    except _b.ProviderRefused:
        pass
    assert _p.calls == (1 if _status == 400 else 1 + len(_call.BUSY_WAITS))
print("a busy server is asked again, a refusal is not OK")

# STOP ENDS THE WAIT, AND THE RUN IS NOT ASKED AGAIN (2026-12-25). The wait
# was a plain sleep, so Stop pressed during it was followed by one more call.
import threading as _th  # noqa: E402

from wikimatica import runner as _runner  # noqa: E402

_ev = _runner._STOP_EVENTS.setdefault(7001, _th.Event())
_ev.set()
_p, _n = _Busy(1, 503), len(_waits)
try:
    _call._complete(_p, "x", "m", run_id=7001)
    raise AssertionError("a stopped run must not be asked again")
except _b.ProviderRefused:
    pass
assert _p.calls == 1 and len(_waits) == _n, "no second call, and no sleep"
# A run that has not been stopped waits out its turn and is asked again.
_ev.clear()
_real_waits, _call.BUSY_WAITS = _call.BUSY_WAITS, (0.01, 0.01)
_p = _Busy(1, 503)
assert _call._complete(_p, "x", "m", run_id=7001)["text"] == "ok"
assert _p.calls == 2
_call.BUSY_WAITS = _real_waits
_runner._STOP_EVENTS.pop(7001, None)
print("Stop ends the wait on a busy server and nothing more is asked OK")
