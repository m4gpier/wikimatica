"""Keeping the machine awake for a run, without keeping the screen on.

HIS ASK, 2026-08-31, before a 48-chapter overnight run: *"ideally it will let
my screen sleep but keep chugging along in the background."* That is one flag
apart from the naive version, and this file exists mostly to hold that flag
still - a future edit that adds ES_DISPLAY_REQUIRED "for safety" would leave
his monitor lit all night and nobody would notice for weeks.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp()
from wikimatica import db as _db, db_next as _dn          # noqa: E402
_db.DB_PATH = Path(_tmp) / "t.db"
_dn.DB_PATH = Path(_tmp) / "t.db"

from wikimatica import awake                               # noqa: E402

ES_DISPLAY_REQUIRED = 0x00000002

# ------------------------------------------------- the flags, which are the point
wanted = awake.ES_CONTINUOUS | awake.ES_SYSTEM_REQUIRED
assert wanted & awake.ES_SYSTEM_REQUIRED, "the machine must stay awake"
assert not wanted & ES_DISPLAY_REQUIRED, \
    "the SCREEN must be free to sleep - his ask, and easy to undo by accident"
assert awake.ES_CONTINUOUS == 0x80000000
assert awake.ES_SYSTEM_REQUIRED == 0x00000001
# The constant is deliberately absent from the module, so it cannot be added
# to the request by autocomplete.
assert not hasattr(awake, "ES_DISPLAY_REQUIRED"), \
    "keeping the display awake is not a thing this module should make easy"
print("it asks the machine to stay awake and lets the screen sleep OK")

# ------------------------------------------------------------ taking and dropping
took = awake.keep_awake()
assert took == awake.SUPPORTED, (took, awake.SUPPORTED)
gave = awake.release()
assert gave == awake.SUPPORTED, (gave, awake.SUPPORTED)
# Releasing twice is not an error: a run that fails after its own cleanup has
# already run must not then fail again on the way out.
assert awake.release() == awake.SUPPORTED
print(f"the hold is taken and dropped cleanly (supported here: "
      f"{awake.SUPPORTED}) OK")

# --------------------------------------------------- the context manager releases
seen = []
try:
    with awake.held("a test", say=seen.append) as got:
        assert got == awake.SUPPORTED
        raise RuntimeError("boom")
except RuntimeError:
    pass
# A CRASHED RUN MUST NOT LEAVE THE MACHINE UNABLE TO SLEEP. That is the whole
# reason this is a context manager and not two calls.
assert any("Released" in m for m in seen), seen
print("a hold is released even when the body raises OK")

if awake.SUPPORTED:
    assert any("awake" in m.lower() for m in seen), seen

# ------------------------------------------------- the scan worker actually holds
# Asserted at the SOURCE: the hold lives on the worker thread, and no unit
# test reaches inside a thread that is talking to a model for six hours.
_runner = (Path(__file__).resolve().parent.parent
           / "wikimatica" / "runner.py").read_text(encoding="utf-8")
_i = _runner.index("def _execute_scan_next(")
# To the next TOP-LEVEL def, not a fixed window: the function is long, and a
# window short enough to be safe would stop before the `finally` it is here
# to check.
_j = _runner.index("\ndef ", _i + 1)
_body = _runner[_i:_j]
assert "awake.keep_awake()" in _body, \
    "the scan worker must hold the machine awake for the length of the run"
assert "awake.release()" in _body, "and let go afterwards"
# The release must sit in the `finally`, not on the happy path.
_fin = _body.rindex("finally:")
assert "awake.release()" in _body[_fin:], \
    "the release belongs in the finally, or a failed run holds the machine"
print("the scan worker takes the hold and releases it in its finally OK")

print("all awake tests passed")
