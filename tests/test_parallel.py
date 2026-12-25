"""P3c: parallel calls (plan 5.2), his ruling on question 7: *"I want this
to be decided automatically ... I want the software to detect what it can do
by itself."*

Two halves, both here:

  - THE POOL. `extract._side_by_side` runs a chapter's independent
    same-job calls N at a time, each on its OWN connection, with the caller
    staying the one writer that files what comes back. It engages only for
    the citation reads — the measured 47-56% of a chapter — because the six
    kind calls share a prefix whose KV cache holds only when they run one
    after another (measured, plan 5.1.2). At `parallel: 1`, the shipped
    default, nothing runs concurrently and every path is the loop it was.
  - THE DETECTOR. `health.detect_parallel` measures what a LOCAL backend can
    actually do (a CPU-offloaded model refuses without a single generation;
    a serialising server is named, with the environment variable to set) and
    gives a reasoned answer, not a probe, for backends that cannot honestly
    be measured. The recommendation always carries the numbers it was made
    from, because a number the machine chose is one he has to be able to
    disbelieve.
"""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db  # noqa: E402
import wikimatica.db_next as dn  # noqa: E402

_TMP = Path(tempfile.mkdtemp()) / "next.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()

from wikimatica import anchors, extract, health, matrix  # noqa: E402

SRC = Path(__file__).resolve().parent.parent / "wikimatica"
con = dn.connect()

CHAPTER = (
    "Barney knelt in the wet grass and buried the ghost he had made. "
    "His hands would not stop shaking afterwards. "
    "The Church warns against dangerous mutations in every sermon. "
    "Monsters have no legacy skills but can upgrade as they age. "
    "Marta confessed to leaving the knife on the step.")
con.executescript(
    "INSERT INTO worlds (id, name) VALUES (1, 'W');"
    "INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S');"
    "INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1);")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 1, 'One', ?)", (CHAPTER,))
con.commit()
anchors.build(con, "chapter", 1)
matrix.seed_calls(con)
res = matrix.resolve(con, "extract", profile="max")


class Fake:
    """A backend that answers what it is told, and remembers every ask."""

    supports_schema = True

    def __init__(self, reply=None, parallel=1, fail_first=False):
        self.reply = reply or {}
        self.config = {"parallel": parallel}
        self.prompts: list = []            # list.append is atomic under GIL
        self.threads: set = set()
        self._failed = not fail_first

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.prompts.append(prompt)
        self.threads.add(threading.get_ident())
        if not self._failed:
            self._failed = True
            from wikimatica.providers import base as pbase
            # A 400 is a refusal. A 5xx would be asked again (`call._complete`)
            # and this chunk would then answer instead of failing.
            raise pbase.ProviderRefused("HTTP 400: told to fail", status=400)
        return {"text": json.dumps(self.reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


# ------------------------------------------- the dial that describes a machine
assert extract.parallel_of(Fake(parallel=1)) == 1
assert extract.parallel_of(Fake(parallel=3)) == 3
assert extract.parallel_of(Fake(parallel=99)) == 4, "clamped to plan 5.2's 4"
assert extract.parallel_of(Fake(parallel="junk")) == 1
assert extract.parallel_of(object()) == 1, "a provider with no config is serial"
print("`parallel` is read from the provider and clamps to 1-4 OK")


# --------------------------------------------------- the pool, on its own
def _job(i):
    def go(wcon):
        assert wcon is not con, "the caller's connection crossed a thread"
        # The worker's connection is real and points at the same record.
        assert wcon.execute("SELECT COUNT(*) FROM worlds").fetchone()[0] == 1
        return i * 10
    return go


got = extract._side_by_side(3, [_job(i) for i in range(6)])
assert got == [0, 10, 20, 30, 40, 50], "results keep the order they were asked"


def _boom(wcon):
    raise ValueError("one bad job")


got = extract._side_by_side(2, [_job(1), _boom, _job(3)])
assert got[0] == 10 and got[2] == 30
assert isinstance(got[1], ValueError), \
    "a failed job is ITS OWN result, never the pass's death"
print("the pool keeps order, isolates connections and survives a bad job OK")


# ----------------------- single-claim reads: parallel answers = serial answers
REWORDED = "Barney was badly shaken by what he had done"
items = [{"claim": REWORDED, "near": 1}, {"claim": REWORDED, "near": 1},
         {"claim": REWORDED, "near": 1}]

serial = extract.judge_citations(con, 1, items, model="m",
                                 provider=Fake({"sentence": 2, "sure": 0.7}),
                                 res=res)
fan = Fake({"sentence": 2, "sure": 0.7}, parallel=2)
para = extract.judge_citations(con, 1, items, model="m", provider=fan,
                               res=res)
assert serial == para, (serial, para)
assert len(fan.prompts) == 3, "one read per claim, exactly as serial"
print("the fanned single-claim reads answer exactly what serial answers OK")

# At `parallel: 1` the pool is never even entered.
_orig = extract._side_by_side
extract._side_by_side = lambda *a, **k: (_ for _ in ()).throw(
    AssertionError("the pool ran at parallel: 1"))
try:
    out1 = extract.judge_citations(con, 1, items[:2], model="m",
                                   provider=Fake({"sentence": 2}), res=res)
    assert out1[0][0], out1
finally:
    extract._side_by_side = _orig
print("parallel: 1 is byte-for-byte the serial loop OK")


# -------------------------- batched reads: chunks fan out, a failure is absent
# `judge_citations` reads dials with .get, so a plain mapping stands in for a
# Resolution and pins the batch without depending on any profile's value.
rb = dict(res.dials)
rb["citation_batch"] = 2
four = [{"claim": REWORDED, "near": 1} for _ in range(4)]
fan = Fake({"answers": []}, parallel=2)
out = extract.judge_citations(con, 1, four, model="m", provider=fan, res=rb)
assert len(fan.prompts) == 2, \
    f"4 claims at batch 2 are 2 batched calls, got {len(fan.prompts)}"
assert all(o == (0, 0.0) for o in out), "an empty answer set files nothing"

# One chunk's call fails; the other chunk still answers, and the failed
# chunk's claims are reported ABSENT rather than killing the read.
fan = Fake({"answers": []}, parallel=2, fail_first=True)
out = extract.judge_citations(con, 1, four, model="m", provider=fan, res=rb)
assert len(out) == 4 and all(o == (0, 0.0) for o in out)
assert len(fan.prompts) == 2, "the surviving chunk still asked"
print("batched reads fan out by chunk and a failed chunk is an absent check OK")

# 0 MEANS ALL AT ONCE, as the dial's help says and its siblings do. Read as
# "1 or less" it asked one claim per call, so Minimal Calls, the profile that
# exists to make few calls, made one for every claim in the chapter.
few = matrix.resolve(con, "extract", profile="minimal")
assert few["citation_batch"] == 0
one = Fake({"answers": [{"claim": n, "sentence": 2, "sure": 0.7}
                        for n in (1, 2, 3, 4)]})
out = extract.judge_citations(con, 1, four, model="m", provider=one, res=few)
assert len(one.prompts) == 1, f"0 is one call, got {len(one.prompts)}"
assert out == [serial[0]] * 4, out
assert extract.judge_citations(con, 1, [], model="m", provider=Fake(),
                               res=few) == []
print("a citation batch of 0 puts every claim in one call OK")


# ================================================================ THE DETECTOR
# Hosted backends get a reasoned answer, not a probe - probing a metered
# endpoint spends money to learn nothing.
for pid in ("anthropic_api", "gemini_api", "claude_cli"):
    got = health.detect_parallel(con, pid)
    assert got["ok"] and got["recommend"] == 4 and not got["measured"], got
    assert "rate limit" in got["detail"], got
got = health.detect_parallel(con, "agent_cli")
assert got["ok"] and got["recommend"] == 1 and not got["measured"], \
    "an unmeasurable backend is a reasoned 1, not a guess dressed as one"
assert health.detect_parallel(con, "nonesuch")["ok"] is False
print("hosted and unmeasurable backends get reasoned answers OK")

import httpx  # noqa: E402

# A model partly on CPU refuses concurrency without firing one generation.
def _ps_offloaded(request):
    assert request.url.path == "/api/ps", request.url.path
    return httpx.Response(200, json={"models": [
        {"name": "big-24b", "size": 100, "size_vram": 60}]})


cfg = {"base_url": "http://localhost:11434/v1", "utility_model": "big-24b",
       "_transport": httpx.MockTransport(_ps_offloaded)}
got = health._probe_parallel("openai_compat", cfg)
assert got["recommend"] == 1 and got["measured"], got
assert "40%" in got["detail"] and "CPU" in got["detail"], got
print("a CPU-offloaded model is a measured 1, with the split named OK")


# THE TWO TIMED CASES RUN ON A CLOCK OF THEIR OWN (2026-12-25). They used to
# sleep for real - 80 ms a generation - and read the wall clock, so on a busy
# machine a late thread turned "four at once" into "two at once" and the test
# failed. The updater runs this suite on the user's computer, beside whatever
# else it is doing, so a test that needs a quiet machine blocks an update.
#
# `_clock` is the probe's own seam, like `_transport`. The server below keeps
# the time. Requests that arrive together wait for each other at a barrier -
# a real wait, but one with nothing to race - and the clock then moves once:
# by one generation where the server runs them side by side, by one each where
# it answers one at a time.
def _chat_reply():
    return httpx.Response(200, json={
        "message": {"content": "OK"}, "done_reason": "stop",
        "prompt_eval_count": 4, "eval_count": 2})


class _Server:
    COST = 1.0                       # one generation, in its own seconds
    BATCHES = (1, 1, 1, 2, 4)        # warm-up, serial twice, then the steps

    def __init__(self, side_by_side: bool, resident: list):
        self.side_by_side, self.resident = side_by_side, resident
        self.now, self.sizes = 0.0, iter(self.BATCHES)
        self._gate, self._barrier, self._left = threading.Lock(), None, 0

    def clock(self) -> float:
        return self.now

    def _pass(self, n: int) -> None:
        self.now += self.COST if self.side_by_side else self.COST * n

    def __call__(self, request):
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": self.resident})
        assert request.url.path == "/api/chat", request.url.path
        with self._gate:
            if self._left == 0:
                n = next(self.sizes)
                self._barrier = threading.Barrier(
                    n, action=lambda n=n: self._pass(n))
                self._left = n
            self._left -= 1
            barrier = self._barrier
        barrier.wait(timeout=120)
        return _chat_reply()


# A server that truly runs side by side: the largest N above the 1.3x bar wins.
_srv = _Server(True, [{"name": "small", "size": 100, "size_vram": 100}])
cfg = {"base_url": "http://localhost:11434/v1", "utility_model": "small",
       "_transport": httpx.MockTransport(_srv), "_clock": _srv.clock}
got = health._probe_parallel("openai_compat", cfg)
assert got["ok"] and got["measured"] and got["recommend"] == 4, got
assert [(s["n"], s["seconds"], s["gain"]) for s in got["steps"]] == \
    [(1, 1.0, 1.0), (2, 1.0, 2.0), (4, 1.0, 4.0)], got["steps"]
assert not got["warn"], got
assert got["detail"].startswith("4 — "), \
    "the recommendation leads and the timings follow"
print(f"a concurrent server measures to 4 — {got['detail']} OK")

# A serialising server: one at a time, gain exactly 1.0, and the answer NAMES
# the environment variable rather than recommending a number that would only
# queue.
_srv = _Server(False, [])
cfg = {"base_url": "http://localhost:11434/v1", "utility_model": "small",
       "_transport": httpx.MockTransport(_srv), "_clock": _srv.clock}
got = health._probe_parallel("openai_compat", cfg)
assert got["ok"] and got["recommend"] == 1, got
assert [(s["n"], s["seconds"], s["gain"]) for s in got["steps"]] == \
    [(1, 1.0, 1.0), (2, 2.0, 1.0), (4, 4.0, 1.0)], got["steps"]
assert "OLLAMA_NUM_PARALLEL" in got["warn"], got
print("a serialising server is caught and the fix is named OK")

# Without the seam the probe reads the real clock, as it does in the app.
_src = (SRC / "health.py").read_text(encoding="utf-8")
assert 'cfg.get("_clock") or time.time' in _src, \
    "the probe's clock must default to the real one"
print("the probe's clock is the real one unless a test supplies its own OK")

# A remote server is never probed - that would spend money.
row = con.execute("SELECT value FROM settings WHERE key='provider_openai_compat'").fetchone()
_prior = row["value"] if row else None
con.execute("INSERT OR REPLACE INTO settings (key, value) VALUES "
            "('provider_openai_compat', ?)",
            (json.dumps({"base_url": "https://api.example.com/v1"}),))
con.commit()
got = health.detect_parallel(con, "openai_compat")
assert got["ok"] and got["recommend"] == 4 and not got["measured"], got
if _prior is None:
    con.execute("DELETE FROM settings WHERE key='provider_openai_compat'")
else:
    con.execute("UPDATE settings SET value=? WHERE key='provider_openai_compat'",
                (_prior,))
con.commit()
print("a remote OpenAI-compatible server gets the hosted answer, unprobed OK")


# ------------------------------------------------ the surfaces, by their source
_settings = (SRC / "templates" / "settings.html").read_text(encoding="utf-8")
assert 'name="parallel"' in _settings, "the provider card carries the setting"
assert "detectParallel" in _settings and ">Detect<" in _settings
assert "save to apply" in _settings, \
    "the detector fills the field and SAVING stays his press"
_misc = (SRC / "routers" / "misc.py").read_text(encoding="utf-8")
assert '"/settings/detect_parallel"' in _misc
assert '_set_int("parallel", 1, 4)' in _misc, \
    "the save route must accept the setting or the card lies"
assert _misc.index('r.status = \'running\'', _misc.index("detect_parallel")) > 0, \
    "the probe refuses while a run is going - it would measure the traffic jam"
print("the Settings card, the route and the save path all carry `parallel` OK")


# ------------------------- the runs screen says when reads fan out (2026-09-06)
# The pool announced itself only in a per-chapter DETAIL line, so a run going
# three at a time looked exactly like a serial one. Three surfaces say it now:
# the scan's opening HEADLINE, a `parallel` stamp in the run's detail, and a
# pill on both runs templates. Serial says nothing — the signal is the
# exception.
from wikimatica import runner, scan as scanmod  # noqa: E402

_ev = threading.Event()
_ev.set()                     # stop before the first chapter: headline only
_said: list = []
scanmod.run(con, 1, [1], provider=Fake(parallel=3), profile="quick",
            progress=lambda m, lv=None: _said.append(m), stop=_ev)
assert any("3 at a time" in m for m in _said), _said[:4]
_said = []
scanmod.run(con, 1, [1], provider=Fake(parallel=1), profile="quick",
            progress=lambda m, lv=None: _said.append(m), stop=_ev)
assert not any("at a time" in m for m in _said), \
    "serial is the default and must say nothing"
print("the scan's opening headline names the fan-out, and only then OK")

db.init()                     # the legacy runs columns runner._update writes
_bk = db.connect()
for _rid in (88, 89):
    _bk.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
                "created_at) VALUES (?,'scan','m',1,'running','',?)",
                (_rid, time.time()))
_bk.commit()
_bk.close()
_real_backend, _real_run = scanmod.backend, scanmod.run
scanmod.run = lambda *a, **k: {"held": None, "refused": [], "stopped": False,
                               "totals": {}, "sweep": {}}
try:
    scanmod.backend = lambda model: (Fake(parallel=3), "p", "m")
    runner._execute_scan_next(88, 1, [1], "m", False, "", {})
    scanmod.backend = lambda model: (Fake(parallel=1), "p", "m")
    runner._execute_scan_next(89, 1, [1], "m", False, "", {})
finally:
    scanmod.backend, scanmod.run = _real_backend, _real_run
_bk = db.connect()
_pooled = _bk.execute("SELECT status, detail FROM runs WHERE id=88").fetchone()
_serial = _bk.execute("SELECT detail FROM runs WHERE id=89").fetchone()
_bk.close()
assert _pooled["status"] == "done" and \
    json.loads(_pooled["detail"]).get("parallel") == 3, dict(_pooled)
assert "parallel" not in json.loads(_serial["detail"]), \
    "a serial run must carry no stamp - the signal is the exception"
print("a pooled run carries its `parallel` stamp; a serial one does not OK")

for _tpl in ("runs.html", "run_detail.html"):
    _src = (SRC / "templates" / _tpl).read_text(encoding="utf-8")
    assert "detail.parallel" in _src and "at a time" in _src, \
        f"{_tpl} must render the fan-out pill"
print("both runs templates render the fan-out pill OK")

print("all parallel tests passed")
