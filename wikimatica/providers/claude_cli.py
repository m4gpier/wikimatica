"""Claude Code CLI provider: headless `claude -p` on the user's subscription.
The original backend: no API key, usage billed to the plan. It was also the
default until 1.0.0. Now it runs only where somebody has picked it, and the
default is the local server (`ai.DEFAULT_PROVIDER`)."""
import json
import os
import shutil
import subprocess
import tempfile
import time

from . import base

SYSTEM_PROMPT = ("You are an extraction engine for a fiction wiki. Follow the "
                 "instructions in the message exactly and reply with only what "
                 "they ask for; when they ask for JSON, reply with the JSON "
                 "alone.")


def _bare_cwd() -> str:
    """An empty directory to run the CLI in, so it discovers nothing."""
    path = os.path.join(tempfile.gettempdir(), "wikimatica-claude-cli")
    os.makedirs(path, exist_ok=True)
    return path


MODEL_IDS = {"haiku": "haiku", "sonnet": "sonnet", "opus": "opus"}

# The CLI takes aliases as well as full ids, so both are keyed here. Windows
# match the API's for the same underlying models; see anthropic_api for why an
# input window is used as the whole allowance.
CONTEXT_WINDOWS = {
    "haiku": 200_000, "claude-haiku-4-5": 200_000,
    "sonnet": 1_000_000, "claude-sonnet-5": 1_000_000,
    "claude-sonnet-4-6": 1_000_000,
    "opus": 1_000_000, "claude-opus-5": 1_000_000,
    "claude-opus-4-6": 1_000_000,
}
DEFAULT_WINDOW = 128_000


class ClaudeCliProvider(base.Provider):
    id = "claude_cli"
    label = "Claude Code CLI (subscription)"

    def list_models(self):
        """DECLINED, on purpose: the CLI has no catalogue endpoint. The
        configured list is the list. Returning None rather than inheriting
        says a person considered it — see base.UNKNOWN."""
        return None

    def context_limit(self, model: str = "") -> int | None:
        return base.window_for(MODEL_IDS.get(model, model), CONTEXT_WINDOWS,
                               DEFAULT_WINDOW,
                               self.config.get("context_limits"))

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None, schema: dict | None = None,
                 sample: dict | None = None,
                 think: bool | None = None) -> dict:
        # `sample` is accepted and IGNORED, as `base.complete` says a
        # backend that cannot express decode settings should: this one
        # takes no temperature or seed, so a retry is simply no worse
        # than the attempt before it. ACCEPTED is the point - `call.ask`
        # passes it to every provider, and a signature that refused it
        # raised TypeError before the model was ever reached.
        # `schema` is accepted and IGNORED: this backend cannot constrain
        # decoding, so callers fall back to parse-and-repair. Declared by
        # `supports_schema = False` rather than left to be discovered.
        model_id = MODEL_IDS.get(model, model)
        # shutil.which resolves Windows .cmd/.exe shims that bare subprocess cannot.
        exe = shutil.which("claude")
        if exe is None:
            raise base.ProviderUnavailable("claude CLI not found on PATH")
        # A BARE SESSION. Without these flags every call starts a whole
        # Claude Code session: its own system prompt, every tool definition
        # and the CLAUDE.md files it discovers - measured 2026-09-02 at
        # about 47,000 tokens of cache creation per call and a ten-second
        # floor, so chapter 1 of his book took 35 calls and 577s on Haiku,
        # and the facts call ran tool iterations for 103s. `--tools ""`
        # leaves the model nothing to wander into; `--setting-sources ""`
        # loads no settings file, so no hooks; the system prompt is ours,
        # which replaces the default one and everything it pulls in; and the
        # working directory is an empty one so no CLAUDE.md is discovered.
        # NOT `--bare`: it also skips the keychain read, and the CLI then
        # answers "Not logged in" on a subscription (tried 2026-09-02).
        cmd = [exe, "-p", "--output-format", "json", "--model", model_id,
               "--tools", "", "--setting-sources", "",
               "--system-prompt", SYSTEM_PROMPT]
        env = dict(os.environ)
        # THE THINK DIAL. Off means MAX_THINKING_TOKENS=0 for this call -
        # verified 2026-09-02: 0 thinking tokens where the default budget had
        # spent 300 to 1,200 on every call, citation reads included. On (or
        # unsaid) means the configured budget from Settings, default 2048.
        thinking = str(self.config.get("max_thinking_tokens") or "").strip()
        if think is False:
            env["MAX_THINKING_TOKENS"] = "0"
        elif thinking:
            env["MAX_THINKING_TOKENS"] = thinking
        start = time.time()
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                shell=False, env=env, cwd=_bare_cwd(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError as e:
            raise base.ProviderUnavailable("claude CLI not found on PATH") from e
        handle = base.SubprocessHandle(proc)
        base.register(handle, run_id)
        try:
            stdout, stderr = proc.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            proc.kill()
            raise base.CallTimedOut(f"claude call timed out after {timeout}s") from e
        finally:
            base.unregister(handle)
        duration = time.time() - start

        payload = None
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            pass
        error = None
        # Error details often arrive in the JSON 'result', not stderr (e.g.
        # expired auth); a killed process exits negative/nonzero with a
        # complete payload already on stdout.
        if proc.returncode is not None and proc.returncode < 0:
            error = "claude process was killed (run stopped)"
        elif isinstance(payload, dict) and payload.get("is_error"):
            error = ("claude reported an error: "
                     f"{str(payload.get('result', 'unknown'))[:500]}")
        elif proc.returncode != 0:
            if isinstance(payload, dict) and "result" in payload:
                error = "claude process ended abnormally (killed by Stop?)"
            else:
                detail = stderr.strip()[:300] or stdout.strip()[:300] or "no output"
                error = f"claude exited {proc.returncode}: {detail}"
        elif payload is None:
            error = f"unparseable claude output: {stdout[:300]}"

        usage_raw = payload.get("usage", {}) if isinstance(payload, dict) else {}
        # The CLI reports the prompt under cache_creation_input_tokens, not
        # input_tokens. Cache reads are cheap; count them at 10%.
        usage = {
            "input_tokens": (
                int(usage_raw.get("input_tokens", 0) or 0)
                + int(usage_raw.get("cache_creation_input_tokens", 0) or 0)
                + int(usage_raw.get("cache_read_input_tokens", 0) or 0) // 10),
            "output_tokens": int(usage_raw.get("output_tokens", 0) or 0),
            "estimated": False,
        }
        text = payload.get("result", "") if isinstance(payload, dict) else ""
        log_name = base.log_call(self.id, model_id, prompt, text, usage,
                                 raw=stdout, stderr=stderr, error=error,
                                 duration_s=duration, run_id=run_id)
        if error:
            raise base.failure(error)
        return {"text": text, **usage, "log_name": log_name}

    def health(self, live: bool = False) -> list[dict]:
        checks = []
        exe = shutil.which("claude")
        checks.append(self._check(
            "binary_found", exe is not None,
            exe or "`claude` is not on PATH",
            "" if exe else "install Claude Code (https://claude.com/claude-code) "
                           "and restart Wikimatica"))
        if exe:
            try:
                out = subprocess.run(
                    [exe, "--version"], capture_output=True, text=True,
                    timeout=20,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                ok = out.returncode == 0
                checks.append(self._check(
                    "binary_runs", ok,
                    (out.stdout or out.stderr).strip()[:120] or "no output",
                    "" if ok else "reinstall the Claude Code CLI"))
            except Exception as e:  # noqa: BLE001 - report, don't crash health
                checks.append(self._check("binary_runs", False, str(e)[:200],
                                          "reinstall the Claude Code CLI"))
        if live:
            checks.append(self._live_test())
        return checks
