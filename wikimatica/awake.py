"""Keep the machine awake while a run is working. Let the screen sleep.

HIS ASK, 2026-08-31, before leaving a 48-chapter run going overnight:
*"ideally it will let my screen sleep but keep chugging along in the
background."* That is exactly one flag apart from the naive version, and the
flag is the whole point: `ES_SYSTEM_REQUIRED` says the machine has work to do;
`ES_DISPLAY_REQUIRED` would additionally hold the monitor on all night, which
is not work, it is a lit room and a warm panel.

WHY IT IS NEEDED AT ALL. A background thread hammering a GPU does NOT reset
Windows' idle timer - the timer keys off user input and off explicit requests
like this one, not off load. On his machine standby was set to five hours on
AC, so a long run could simply be put to sleep partway through with no error
and no obvious cause.

PER THREAD, WHICH IS THE SAFETY PROPERTY. `SetThreadExecutionState` tracks the
execution state of the CALLING THREAD, and Windows clears it automatically
when that thread exits. So a run whose worker dies - crash, kill, anything -
releases its hold as a consequence of dying, with no cleanup to get wrong. A
process-wide flag with a reference count would leave a machine unable to sleep
until reboot the first time a counter leaked.

Everywhere that is not Windows this is a no-op that reports it did nothing,
because there is no portable equivalent and pretending otherwise would make
the log lie.
"""
import contextlib
import ctypes
import logging
import sys

log = logging.getLogger("wikimatica")

# winbase.h
ES_CONTINUOUS = 0x80000000        # the state persists until changed again
ES_SYSTEM_REQUIRED = 0x00000001   # the machine has work to do
# ES_DISPLAY_REQUIRED = 0x00000002 is DELIBERATELY unused - see the docstring.

SUPPORTED = sys.platform == "win32"


def _set(flags: int) -> bool:
    """Ask Windows for this execution state on the calling thread."""
    if not SUPPORTED:
        return False
    try:
        # Returns the PREVIOUS state, or 0 for failure.
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(
            ctypes.c_uint(flags)))
    except Exception:                                         # noqa: BLE001
        # A missing or refused API must never take a run down with it: the
        # worst case here is a machine that sleeps, not a scan that dies.
        log.debug("SetThreadExecutionState unavailable", exc_info=True)
        return False


def keep_awake() -> bool:
    """Hold the machine awake from THIS thread. True if the hold was taken."""
    return _set(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def release() -> bool:
    """Drop this thread's hold. The machine may sleep again when nothing
    else is holding it - other threads' holds are unaffected."""
    return _set(ES_CONTINUOUS)


@contextlib.contextmanager
def held(what: str = "a run", say=None):
    """Keep the machine awake for the body of this block.

    `say` is the run's own narrator, so the log records whether the hold was
    actually taken. A run that quietly failed to hold and then died at 3am to
    a sleeping machine is the exact failure this exists to prevent, and it
    should not also be silent about it.
    """
    got = keep_awake()
    if say:
        if got:
            say(f"Keeping this machine awake for {what}. "
                "The screen may still sleep.")
        elif SUPPORTED:
            say("Could NOT ask Windows to stay awake - if this machine is set "
                "to sleep, the run may be cut short.")
    try:
        yield got
    finally:
        # Windows would clear this when the thread exits anyway; releasing
        # explicitly means a long-lived worker does not go on holding it after
        # its work is done.
        if got:
            release()
            if say:
                say("Released the wake hold; this machine may sleep normally.")
