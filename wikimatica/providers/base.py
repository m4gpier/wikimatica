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
LOG_KEEP = 300      # newest call logs kept; older ones are pruned
RAW_CAP = 200_000   # native response bodies are truncated to this in logs


class ClaudeError(RuntimeError):
    """Any AI-call failure, whatever the backend. (The name survives from the
    original Claude-only adapter so call sites and tests stay stable.)"""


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


def register(handle, run_id: int | None) -> None:
    with _HANDLES_LOCK:
        _HANDLES[handle] = run_id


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

def http_request(method: str, url: str, headers: dict, body: dict | None,
                 timeout: int, run_id: int | None = None,
                 transport=None) -> tuple[int, dict | list | str]:
    """One HTTP round trip on a per-call client (so cancel can close it).
    Returns (status, parsed JSON or raw text). Network problems raise
    ClaudeError; non-2xx statuses are returned for the caller to interpret.
    `transport` is a test seam (httpx.MockTransport)."""
    import httpx
    client = httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0),
                          transport=transport)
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
    except ClaudeError:
        raise
    except Exception as e:  # noqa: BLE001 - map transport errors to one type
        if handle.cancelled:
            raise ClaudeError("call cancelled (run stopped)") from e
        if type(e).__name__ in ("TimeoutException", "ReadTimeout",
                                "ConnectTimeout", "WriteTimeout", "PoolTimeout"):
            raise ClaudeError(f"call timed out after {timeout}s") from e
        host = url.split("//")[-1].split("/")[0]
        raise ClaudeError(f"could not reach {host}: {e}") from e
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

def _prune_logs() -> None:
    logs = sorted(LOG_DIR.glob("*.json"))
    for p in logs[:-LOG_KEEP]:
        try:
            p.unlink()
        except OSError:
            pass


def log_call(provider: str, model: str, prompt: str, response_text: str,
             usage: dict, raw: str = "", stderr: str = "",
             error: str | None = None, endpoint: str = "",
             duration_s: float = 0.0) -> str:
    """Write one normalized call record; returns the file name."""
    LOG_DIR.mkdir(exist_ok=True)
    _prune_logs()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ms = int(time.time() * 1000) % 1000
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", model)[:40] or "model"
    path = LOG_DIR / f"{stamp}-{ms:03d}-{provider}-{slug}.json"
    path.write_text(json.dumps({
        "provider": provider, "model": model, "prompt": prompt,
        "response": response_text,
        "usage": {"input_tokens": int(usage.get("input_tokens", 0)),
                  "output_tokens": int(usage.get("output_tokens", 0)),
                  "estimated": bool(usage.get("estimated", False))},
        "raw": raw[:RAW_CAP], "stderr": stderr[:20_000],
        "error": error, "endpoint": endpoint,
        "duration_s": round(duration_s, 2), "created_at": time.time(),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return path.name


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

    def __init__(self, config: dict):
        self.config = config or {}

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None) -> dict:
        """One prompt in, one response out. Returns {'text', 'input_tokens',
        'output_tokens', 'estimated', 'log_name'}. Raises ClaudeError."""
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
