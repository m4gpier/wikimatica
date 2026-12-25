"""Every backend answers every capability, or the suite goes red (item 6c).

THE FAILURE THIS PREVENTS, which already happened once: `context_limit()` was
built against whichever provider was in front of us that day, and the other
four inherited a base `None` that legitimately means "unbounded". So the fit
ladder, the scene digests and the whole small-window mandate were dead code on
three of four provider families, with no error anywhere and nothing to notice
it. That is item 2a, and it was found by reading, not by failing.

Nothing in the codebase made a capability land on every backend. This does.
Adding a sixth provider, or adding a capability to the base class, goes RED
until every backend has been CONSIDERED — declining on purpose counts, and
inheriting silently does not.

Every transport here is fake. This test must never touch the developer's real
Ollama or reach the network.
"""
import inspect
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: `complete` and `health` are
# called on every backend, the two command-line ones included.
import _offline  # noqa: E402,F401

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import httpx

from wikimatica import ai
from wikimatica.providers import base

# EVERY `complete` HERE WRITES A CALL LOG, and without this redirect they
# landed in the developer's REAL call_logs/ — fake-model records found among
# the evidence of his own runs on 2026-09-06, and enough of them would prune
# that evidence at LOG_KEEP. The same discipline as db.DB_PATH, same reason.
base.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"

# --- the capability surface, read from the base class rather than listed --
# A capability added to base.Provider is automatically covered here: that is
# the point. Listing them by hand would drift exactly like the code did.
SURFACE = [n for n, _ in inspect.getmembers(base.Provider, inspect.isfunction)
           if not n.startswith("_")]
assert set(SURFACE) >= {"complete", "context_limit", "health", "list_models"}, \
    f"the capability surface shrank unexpectedly: {SURFACE}"
print(f"capability surface: {SURFACE}")


def fake(request):
    """Answers anything plausibly, so no provider reaches the network."""
    return httpx.Response(200, json={
        "data": [{"id": "fake-model"}],
        "models": [{"name": "models/fake-model"}],
        "content": [{"type": "text", "text": "ok"}],
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    })


def config_for(pid):
    cfg = json.loads(db.DEFAULT_SETTINGS.get(f"provider_{pid}", "{}"))
    cfg["_transport"] = httpx.MockTransport(fake)
    cfg.setdefault("api_key", "k-test")
    cfg["api_key"] = cfg.get("api_key") or "k-test"
    cfg["models"] = cfg.get("models") or ["fake-model"]
    cfg.setdefault("argv", ["definitely-not-a-real-binary", "{model}"])
    return cfg


assert ai.PROVIDERS, "there must be a registry to walk"
print(f"providers under test: {list(ai.PROVIDERS)}")

# --- THE GENERIC WALK, which is the part that catches drift --------------
# Every capability on the base class, called on every provider. Named
# assertions below check the SHAPE of particular answers; this checks that an
# answer exists at all — which is the failure mode that actually happened.
#
# A capability added to base.Provider with no entry here fails immediately,
# and that is deliberate: "how do I call this" is a question somebody has to
# answer before the capability can be said to exist on five backends.
CALL_ARGS = {
    "complete": ("ping", "fake-model"),
    "context_limit": ("fake-model",),
    "health": (),
    "list_models": (),
}
missing_args = [c for c in SURFACE if c not in CALL_ARGS]
assert not missing_args, (
    f"new capability on base.Provider with no way to call it: {missing_args}. "
    f"Add it to CALL_ARGS, then make every provider answer it.")

for cap in SURFACE:
    for pid, cls in ai.PROVIDERS.items():
        try:
            got = getattr(cls(config_for(pid)), cap)(*CALL_ARGS[cap])
        except Exception:
            # Raising IS an answer: the provider tried and failed, which is a
            # considered outcome. Only silence counts as drift.
            continue
        assert got is not base.UNKNOWN, (
            f"{pid}.{cap}() returns UNKNOWN — this backend has never been "
            f"considered for that capability. Implement it, or decline on "
            f"purpose by returning None. Inheriting the base silently is "
            f"exactly how the fit ladder came to be dead code on four "
            f"backends (item 2a).")
print(f"every provider answers every capability on the base class OK")

for pid, cls in ai.PROVIDERS.items():
    p = cls(config_for(pid))

    # --- context_limit: a number, or an explicit decline -----------------
    got = p.context_limit("fake-model")
    assert got is not base.UNKNOWN, (
        f"{pid}.context_limit() has never been considered. Give it a window, "
        f"or return None to decline on purpose — inheriting the base is how "
        f"the fit ladder came to be dead code on four backends.")
    assert got is None or (isinstance(got, int) and got > 0), \
        f"{pid}.context_limit() returned {got!r}"

    # --- list_models: a list, or an explicit decline ---------------------
    got = p.list_models()
    assert got is not base.UNKNOWN, (
        f"{pid}.list_models() has never been considered. Return a list, or "
        f"None to decline (a subprocess CLI has no catalogue to ask).")
    assert got is None or isinstance(got, list), \
        f"{pid}.list_models() returned {type(got).__name__}"

    # --- health: a well-formed verdict, and it must not raise ------------
    checks = p.health(live=False)
    assert isinstance(checks, list) and checks, \
        f"{pid}.health() must say something; a silent backend cannot be fixed"
    for c in checks:
        assert set(c) >= {"check", "ok", "detail"}, f"{pid}: malformed {c}"
        assert isinstance(c["ok"], bool), f"{pid}: {c['check']} ok is not a bool"
        # A failing check with no remedy is item 4's whole complaint.
        if not c["ok"]:
            assert "fix" in c, f"{pid}: failing check {c['check']} names no fix"

    print(f"  {pid:16} answers all {len(SURFACE)} capabilities "
          f"({len(checks)} health checks)")

# --- the sentinel is what makes a new provider loud rather than silent ---
class Newcomer(base.Provider):
    id = "newcomer"
    label = "A backend somebody added in a hurry"


fresh = Newcomer({})
assert fresh.context_limit() is base.UNKNOWN, \
    "a provider that implements nothing must report UNKNOWN, not None"
assert fresh.list_models() is base.UNKNOWN
# ...and it must fail the same battery the real ones pass.
try:
    assert fresh.context_limit() is not base.UNKNOWN
    raise SystemExit("a do-nothing provider PASSED the conformance battery")
except AssertionError:
    pass
print("a provider that implements nothing fails this test, by construction OK")

# --- UNKNOWN stays falsey, so runtime callers are unchanged --------------
# The test is what makes an unanswered capability loud. The app itself keeps
# treating it as "do nothing" rather than crashing on a user's machine.
assert not base.UNKNOWN
limit = Newcomer({}).context_limit()
assert not limit, "existing `if not limit:` callers must still short-circuit"
print("UNKNOWN is loud in tests and quiet at runtime OK")

print("test_provider_conformance OK")
