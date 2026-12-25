"""Shared provider infrastructure: the Provider interface, one cancel
registry covering subprocesses and HTTP calls alike, and normalized call
logging so the /logs viewer reads every backend the same way.

API keys must never appear in log records or error messages — providers pass
them only as request headers.
"""
import json
import re
import threading
import time
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent.parent / "call_logs"
# Newest SUCCESSFUL call logs kept; a failed call is never pruned by count.
#
# WAS A FLAT 300 UNTIL 2026-09-06, and that number quietly destroyed the
# evidence it existed to preserve. A scan makes ~1,600 calls, so a real run
# evicted 1,300 of its OWN logs before it finished; then a 301-call provider
# matrix run evicted whatever was left of it. The author went looking for the
# failures of a 46/48 scan and found a test suite instead.
#
# Three things changed together, because any one alone still loses the file
# that matters: errors are exempt (they are the point, and they are a small
# fraction of the volume), logs live under the run that made them so a test
# cannot evict a scan, and the count is a setting rather than a constant.
# `app` overwrites this from `prune_call_logs_keep` at startup.
LOG_KEEP = 2000
RAW_CAP = 200_000   # native response bodies are truncated to this in logs


class ModelError(RuntimeError):
    """Anything that went wrong reaching or reading a model (plan section 10).

    ONE CLASS COVERED ALL OF IT until 2026-09-02, and the audit's complaint is
    the whole reason for this hierarchy: a user pressing Stop, a context
    window refusing a prompt, a reply that would not parse and an HTTP 500
    were the same exception. So a run he STOPPED was recorded as `failed`, a
    prompt too long for the window read as a backend fault, and the one thing
    a handler could do about any of them was give up.

    Every subclass below answers a different question - can this be retried,
    is it the machine's fault or the prompt's, and is it a failure at all -
    and each one is a decision a caller could not make before.
    """


# THE OLD NAME, KEPT DELIBERATELY. `ai.py` re-exports it, twelve modules
# import it from there and the tests name it; changing all of that in the same
# commit as the split would mean a rename and a behaviour change arriving
# together, with no way to tell which broke something. One release as an
# alias, then it goes.
ClaudeError = ModelError


class ProviderUnavailable(ModelError):
    """Connection refused, model not found, no key. The run stops and NAMES
    THE FIX; Settings shows the same thing. Never retried - nothing about
    trying again changes whether Ollama is running."""


class ProviderRefused(ModelError):
    """The backend answered, with a status saying no. `status` carries it, so
    a handler can retry once on a 5xx and stop on a 4xx rather than treating
    "server had a moment" and "your key is wrong" alike."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = int(status or 0)


class CallTimedOut(ModelError):
    """The call ran out of time. Retryable once with a longer timeout, which
    is a real answer on a cold local model: the FIRST call after a load pays
    for the load."""


class CallCancelled(ModelError):
    """HE PRESSED STOP. Never a failure, never logged as one, and the run's
    status is `stopped`. This is the distinction that cost him a whole run's
    reputation: run 4 was stopped by hand and recorded as `failed` with a
    stack trace, so the log said the software broke when it had obeyed."""


class ContextTooLong(ModelError):
    """The prompt does not fit the window. Carries both numbers, because "too
    long" without them is not actionable - and the guard runs on EVERY
    backend rather than only native Ollama."""

    def __init__(self, message: str, window: int = 0, needed: int = 0):
        super().__init__(message)
        self.window = int(window or 0)
        self.needed = int(needed or 0)


class BadReply(ModelError):
    """The model answered and the answer was unusable - malformed JSON, the
    wrong shape, or an empty completion. `cause` names which, so the repair
    ladder can act rather than guess.

    `empty_thinking` is the reasoning-model failure that killed run 2 at
    chapter 16: the model spent its whole output budget thinking and returned
    nothing. That is not a broken backend and not a bad prompt - it is a
    setting - so the retry runs with thinking OFF instead of dying.
    """

    def __init__(self, message: str, cause: str = "malformed"):
        super().__init__(message)
        self.cause = cause


class BudgetStopped(ModelError):
    """The spend cap. Its own class so the existing stop-and-ask is not
    mistaken for a backend failure."""


# ---------- classifying one failure ----------
# A provider builds its message and then has to say WHAT KIND of failure it
# is. Doing that here rather than in five backends is the same argument as
# every other "one door" in this codebase: a sixth backend gets the
# classification for free, and a rule added here reaches all of them.
#
# STRUCTURE FIRST, WORDS SECOND. Where the caller knows the status it is
# passed and decides; the phrase matching below is a fallback for the messages
# providers already write, not the primary test - and every phrase in it is
# one this repository produces on purpose, never a guess at what a backend
# might say.
_EMPTY = ("empty completion",)
_THINKING = ("spent the whole budget thinking", "budget thinking")
_WINDOW = ("context window", "truncated the prompt", "context length",
           "fills the context")
_MISSING = ("not found on PATH", "model not found", "could not reach",
            "no api key", "connection refused")


_SIGNED_OUT = ("failed to authenticate", "session expired", "not logged in",
               "please run /login", "invalid api key", "unauthenticated")


def failure(message: str, status: int = 0, *, window: int = 0,
            needed: int = 0) -> ModelError:
    """The right exception for one provider failure. RETURNS it - the caller
    raises, so the traceback starts where the failure did."""
    text = (message or "").lower()
    if status and status >= 400:
        # A STATUS IS THE STRONGEST EVIDENCE THERE IS. 404 on a model name and
        # 401 on a key are both "this will never work as configured", which is
        # a different answer from "the server had a moment".
        if status in (401, 403, 404):
            return ProviderUnavailable(message)
        return ProviderRefused(message, status=status)
    if any(w in text for w in _WINDOW):
        return ContextTooLong(message, window=window, needed=needed)
    if any(w in text for w in _EMPTY):
        # THE RUN-2 FAILURE, named. A reasoning model that spends its whole
        # output budget thinking returned nothing, and the ladder can answer
        # that by asking again with thinking off - which it cannot do for an
        # ordinary empty reply.
        return BadReply(message, cause="empty_thinking"
                        if any(w in text for w in _THINKING) else "empty")
    if any(w in text for w in _MISSING):
        return ProviderUnavailable(message)
    if any(w in text for w in _SIGNED_OUT):
        # Found live, 2026-12-20: the Claude CLI's sign-in had lapsed and the
        # run ended in a stack trace filed as a malformed reply. A backend
        # that is signed out will not work until he signs in, which is the
        # unavailable case and gets its plain sentence.
        return ProviderUnavailable(
            message.rstrip(". ") + ". Sign in to that backend again, then run again.")
    if "timed out" in text:
        return CallTimedOut(message)
    if "cancelled" in text:
        return CallCancelled(message)
    return BadReply(message)


# ---------- cancel registry ----------
# Live work mapped to its run id, so Stop can abort the right run's calls
# mid-flight without touching other runs.

_HANDLES: dict = {}  # handle -> run_id (None for calls outside any run)
_HANDLES_LOCK = threading.Lock()


class SubprocessHandle:
    def __init__(self, proc):
        self.proc = proc

    def cancel(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass


class HttpHandle:
    """Closing the client from another thread makes the blocked recv raise
    promptly in practice; the request timeout is the backstop."""

    def __init__(self, client):
        self.client = client
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        try:
            self.client.close()
        except Exception:  # noqa: BLE001 - already tearing down
            pass


# Runs the user FORCE-STOPPED (2026-09-09). `runner.force_stop` adds here;
# the check sits in `register` because that is the one door every provider's
# call — HTTP and subprocess alike — passes through, so an abandoned worker
# cannot start a fresh call after its in-flight ones were killed.
FORCED_RUNS: set[int] = set()


def register(handle, run_id: int | None) -> None:
    with _HANDLES_LOCK:
        _HANDLES[handle] = run_id
    if run_id is not None and run_id in FORCED_RUNS:
        handle.cancel()
        raise CallCancelled("run force-stopped")


def unregister(handle) -> None:
    with _HANDLES_LOCK:
        _HANDLES.pop(handle, None)


def cancel_run(run_id: int | None = None) -> int:
    """Cancel in-flight calls. With a run_id, only that run's; without one,
    everything. Returns how many were cancelled."""
    with _HANDLES_LOCK:
        targets = [h for h, rid in _HANDLES.items()
                   if run_id is None or rid == run_id]
    for h in targets:
        h.cancel()
    return len(targets)


# ---------- HTTP plumbing ----------

# URL markers -> what the server actually IS. Moved here from `ai` on
# 2026-09-09 so a refused connection can NAME the server it could not reach;
# `ai.provider_label` reads the same table, one copy for both.
SERVER_LABELS = ((":11434", "Ollama"), (":1234", "LM Studio"),
                 (":8080", "llama.cpp"), (":5001", "KoboldCpp"),
                 ("openrouter.ai", "OpenRouter"),
                 ("api.openai.com", "OpenAI"),
                 ("api.groq.com", "Groq"), ("api.mistral.ai", "Mistral"))


def server_label(url: str) -> str | None:
    """What the server at `url` is called, or None for an unknown host."""
    low = (url or "").lower()
    for marker, name in SERVER_LABELS:
        if marker in low:
            return name
    return None


_TLS = None


def tls_context():
    """Certificate checking against what THIS COMPUTER trusts, plus the
    bundled list. Found live, 2026-12-20: an antivirus that inspects HTTPS
    signs with its own root, which Windows trusts and the bundled list does
    not, so every hosted backend answered "certificate verify failed" on a
    machine whose browser worked. Checking stays ON; it is never skipped."""
    global _TLS
    if _TLS is None:
        import ssl
        ctx = ssl.create_default_context()      # the operating system's store
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except Exception:  # noqa: BLE001 - the system store alone still checks
            pass
        _TLS = ctx
    return _TLS


def http_request(method: str, url: str, headers: dict, body: dict | None,
                 timeout: int, run_id: int | None = None,
                 transport=None) -> tuple[int, dict | list | str]:
    """One HTTP round trip on a per-call client (so cancel can close it).
    SERVER_LABELS lives beside this because a refusal names the server;
    `ai.provider_label` reads the same table, so the popup's card and the
    error cannot call one server two things.
    Returns (status, parsed JSON or raw text). Network problems raise the
    NAMED failure - `CallCancelled`, `CallTimedOut` or `ProviderUnavailable` -
    rather than one class for all three; non-2xx statuses are returned for the
    caller to interpret. `transport` is a test seam (httpx.MockTransport)."""
    import httpx
    client = (httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0),
                           transport=transport) if transport is not None
              else httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0),
                                verify=tls_context()))
    handle = HttpHandle(client)
    register(handle, run_id)
    try:
        resp = client.request(method, url, headers=headers,
                              json=body if body is not None else None)
        status = resp.status_code
        try:
            data = resp.json()
        except ValueError:
            data = resp.text
        return status, data
    except ModelError:
        raise
    except Exception as e:  # noqa: BLE001 - map transport errors to their kind
        # THE THREE ARE DIFFERENT ANSWERS, and telling them apart is the whole
        # point of the split: a cancel is not a failure, a timeout is worth
        # one longer try, and an unreachable host is worth naming so he can
        # start Ollama rather than read a stack trace.
        if handle.cancelled:
            raise CallCancelled("call cancelled (run stopped)") from e
        if type(e).__name__ in ("TimeoutException", "ReadTimeout",
                                "ConnectTimeout", "WriteTimeout", "PoolTimeout"):
            raise CallTimedOut(f"call timed out after {timeout}s") from e
        host = url.split("//")[-1].split("/")[0]
        # A REFUSED CONNECTION IS "THE SERVER IS NOT RUNNING", said in those
        # words with the server NAMED (his report 2026-09-09: forgot to start
        # Ollama and got a WinError). "refused" covers both spellings —
        # POSIX "Connection refused" and WinError 10061's "actively refused".
        if "refused" in str(e).lower():
            what = server_label(url) or "The model server"
            raise ProviderUnavailable(
                f"{what} is not running at {host} — the connection was "
                f"refused. Start it, then run again.") from e
        raise ProviderUnavailable(f"could not reach {host}: {e}") from e
    finally:
        unregister(handle)
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def error_message(status: int, data) -> str:
    """A human-readable message from a non-2xx API response body."""
    detail = ""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            detail = err.get("message") or err.get("type") or ""
        elif isinstance(err, str):
            detail = err
        detail = detail or data.get("message", "")
    elif isinstance(data, str):
        detail = data
    return f"HTTP {status}: {str(detail)[:300] or 'no detail'}"


# ---------- normalized call logging ----------

def is_error_log(name: str) -> bool:
    """A failed call's log, by its file name alone.

    The marker is in the name so pruning never has to open 2,000 files to
    decide what it may delete. A model id could in principle end in `-err`
    and be mistaken for one — the slug allows a hyphen — and the consequence
    of that collision is that one successful call's log is kept forever.
    Benign in the direction that matters: the mistake preserves evidence
    rather than destroying it.
    """
    return name.endswith("-err.json")


# Calls between sweeps. PRUNING RAN ON EVERY CALL until 2026-09-06, which was
# affordable only because the cap was 300; at 2,000 across run folders the
# directory walk became measurable — enough that `health._probe_parallel`
# read its own logging overhead as concurrency and stopped recognising a
# serialising server. A sweep every hundred calls lets the directory overrun
# by at most that much, which costs nothing and no longer taxes the timing.
PRUNE_EVERY = 100
_since_prune = PRUNE_EVERY      # sweep on the first call of a process


def _prune_logs() -> None:
    """Trim SUCCESSES to LOG_KEEP. Failures are never pruned here.

    Errors are what a run is read back for, and they are the minority of the
    volume — 77 of 301 in the matrix run that prompted this. Keeping every
    one of them indefinitely costs a few megabytes; losing one costs the
    reason the log directory exists. The age-based prune in `housekeeping`
    exempts them for the same reason.
    """
    if not LOG_DIR.is_dir():
        return
    # PER DIRECTORY, not across the whole tree. A global cap would still let
    # a 300-call provider matrix run evict a 1,600-call scan's successes —
    # which is the exact failure the run folders exist to prevent, so a cap
    # that reached across them would hand it straight back.
    for d in (LOG_DIR, *(p for p in LOG_DIR.iterdir() if p.is_dir())):
        ok = sorted((p for p in d.glob("*.json")
                     if not is_error_log(p.name)), key=lambda p: p.name)
        for p in ok[:-LOG_KEEP] if LOG_KEEP > 0 else ok:
            try:
                p.unlink()
            except OSError:
                pass
    # A run's directory outlives its logs otherwise, and an empty one tells
    # the author a run left nothing behind when in fact it was pruned.
    for d in LOG_DIR.iterdir() if LOG_DIR.is_dir() else ():
        if d.is_dir():
            try:
                d.rmdir()          # refuses unless genuinely empty
            except OSError:
                pass


def log_call(provider: str, model: str, prompt: str, response_text: str,
             usage: dict, raw: str = "", stderr: str = "",
             error: str | None = None, endpoint: str = "",
             duration_s: float = 0.0, run_id: int | None = None) -> str:
    """Write one normalized call record; returns its name relative to LOG_DIR.

    Calls made inside a run land in `run-<id>/`, so a provider matrix test
    cannot evict the scan the author is trying to read. Calls outside any run
    stay loose at the top level, as they always were — and the returned name
    is a relative path, which the `/logs` viewer resolves either way.
    """
    # PRUNE FIRST, then make the directory. The other order removes the run
    # folder it just created — the empty-directory sweep cannot tell "left
    # over from a prune" from "made a microsecond ago and still empty".
    global _since_prune
    _since_prune += 1
    if _since_prune >= PRUNE_EVERY:
        _since_prune = 0
        _prune_logs()
    out = LOG_DIR / f"run-{run_id}" if run_id else LOG_DIR
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ms = int(time.time() * 1000) % 1000
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", model)[:40] or "model"
    tail = "-err" if error else ""
    path = out / f"{stamp}-{ms:03d}-{provider}-{slug}{tail}.json"
    path.write_text(json.dumps({
        "provider": provider, "model": model, "prompt": prompt,
        "response": response_text,
        "usage": {"input_tokens": int(usage.get("input_tokens", 0)),
                  "output_tokens": int(usage.get("output_tokens", 0)),
                  "estimated": bool(usage.get("estimated", False))},
        "raw": raw[:RAW_CAP], "stderr": stderr[:20_000],
        "error": error, "endpoint": endpoint,
        "duration_s": round(duration_s, 2), "created_at": time.time(),
        "run_id": run_id,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return path.relative_to(LOG_DIR).as_posix()


# ---------- "nobody said" is not the same as "no limit" ----------
#
# THE MECHANISM THAT PRODUCED ITEM 2a, named so it cannot recur (item 6b).
# `context_limit()` returned None on the base class, and None legitimately
# means "unbounded, do not restructure the prompt". So "nobody implemented
# this" and "this backend has no limit" were THE SAME VALUE, and the fit
# ladder read the first as the second and switched itself off — on three of
# four provider families, with no error anywhere and no test to notice.
#
# UNKNOWN is what an unconsidered capability returns. It is never a valid
# answer: a provider must either give a real one or decline ON PURPOSE by
# returning None, and the conformance test fails on anything still holding
# this. A sixth provider therefore cannot inherit a silent default — it
# inherits a loud one.
class _Unknown:
    __slots__ = ()

    def __repr__(self):
        return "UNKNOWN (this provider has not answered)"

    def __bool__(self):
        # Falsey, so `if not limit:` in existing callers keeps treating an
        # unanswered capability as "do nothing" rather than crashing. The
        # test is what makes it loud; the runtime stays forgiving.
        return False


UNKNOWN = _Unknown()


# ---------- context windows ----------

def window_for(model: str, table: dict, default: int, overrides=None) -> int:
    """Resolve a model id to a context window, in three steps: an override the
    author configured, then the provider's own table, then a floor.

    Every number in a table is a hardcoded fact about someone else's product on
    someone else's release schedule, so `overrides` comes first and is the
    escape hatch when a vendor ships a model we have never heard of: the
    provider config's `context_limits` map, {model id: tokens}. The table
    itself matches on PREFIX, because vendors version by suffix and a
    gemini-3.7-flash-preview-something has the window of its family.

    The floor matters more than it looks. An unrecognised id resolving to a
    number that is too SMALL costs tokens (the ladder digests material it did
    not have to) and still produces a real page; one resolving too LARGE
    overflows the window, and an overflowing prompt is truncated silently, so
    the model never sees its instructions at all. Guess low."""
    mid = (model or "").strip().lower()
    for key, value in (overrides or {}).items():
        if mid == str(key).strip().lower():
            try:
                return int(value)
            except (TypeError, ValueError):
                break
    for prefix in sorted(table, key=len, reverse=True):
        if mid.startswith(prefix):
            return table[prefix]
    return default


# ---------- the provider interface ----------

class Provider:
    id = "base"
    label = "Base"
    # Can this backend constrain decoding to a JSON Schema? Declared rather
    # than probed, so a caller can say which guarantee it is operating under.
    supports_schema = False

    def __init__(self, config: dict):
        self.config = config or {}

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None, schema: dict | None = None,
                 sample: dict | None = None,
                 think: bool | None = None) -> dict:
        """One prompt in, one response out. Returns {'text', 'input_tokens',
        'output_tokens', 'estimated', 'log_name'}. Raises ClaudeError.

        `sample` carries decode settings - temperature, seed - for a RETRY
        that has to differ from the attempt before it. Backends that cannot
        express them ignore it, which costs nothing: the retry is then simply
        no worse than the first try.

        `schema` is an optional JSON Schema for CONSTRAINED DECODING. Where a
        backend supports it, malformed output becomes IMPOSSIBLE rather than
        detected - enforcement moves out of the guard and into the decoder,
        which is the strongest available form of "enforce in Python what a
        prompt can only ask for".

        A backend that cannot do it IGNORES the argument and the caller falls
        back to parse-and-repair. Same behaviour everywhere, different
        guarantee strength, and `supports_schema` says which you are getting.
        """
        raise NotImplementedError

    def context_limit(self, model: str = ""):
        """Tokens one call must fit inside, PROMPT AND ANSWER TOGETHER.

        Three possible answers, and the whole point of item 6b is that they
        are three rather than two:
          a number  the window to fit inside
          None      DECLINED ON PURPOSE — this backend could be proxying to
                    anything, so the fit ladder switches off
          UNKNOWN   nobody has considered this provider. Never valid; the
                    conformance test fails on it.

        A provider that knows its own catalogue should answer with a number
        even for an id it does not recognise: see window_for()."""
        return UNKNOWN

    def health(self, live: bool = False) -> list[dict]:
        """Structured preflight checks: [{check, ok, detail, fix}].
        live=True may spend tokens (a tiny test call)."""
        return []

    def list_models(self):
        """Model ids the backend reports.

        A list, or None to DECLINE ON PURPOSE (a subprocess CLI has no
        catalogue to ask), or UNKNOWN if nobody has considered it."""
        return UNKNOWN

    # shared helpers for health checks
    def _check(self, check: str, ok: bool, detail: str, fix: str = "") -> dict:
        return {"check": check, "ok": ok, "detail": detail, "fix": fix}

    def _live_test(self) -> dict:
        model = (self.config.get("utility_model")
                 or (self.config.get("models") or [""])[0])
        if not model:
            return self._check("test_call", False, "no model configured",
                              "add at least one model in Settings")
        try:
            r = self.complete("Reply with exactly: OK", model, timeout=120)
            text = (r.get("text") or "").strip()
            return self._check(
                "test_call", bool(text),
                f"{model} replied: {text[:60] or '(empty)'}",
                "" if text else "the backend answered but returned no text")
        except ClaudeError as e:
            return self._check("test_call", False, str(e)[:300],
                              "fix the failing check above and retry")
