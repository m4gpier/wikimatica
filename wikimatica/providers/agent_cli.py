"""Generic headless agent-CLI provider (Codex CLI, Gemini CLI, or any
command that takes a prompt and prints a completion).

The command is an argv LIST with {model}/{prompt} placeholders — never a
shell string (Windows quoting) — and the prompt goes over stdin by default
(command lines cap out around 32K characters). Raw stdout is the response;
the JSON extractor downstream tolerates banners around the payload. These
CLIs rarely report token usage, so usage is estimated and flagged."""
import shutil
import subprocess
import time

from . import base

# UNVERIFIED. Both argv lines come from the CLIs' documented flags and neither
# has ever been executed against the real command — Codex CLI and Gemini CLI are
# not installed on the development machine, so there is no way to prove them
# here. The settings UI says so beside the picker rather than presenting them as
# tested configuration. A preset that turns out to be wrong is a one-line edit in
# the command box; a preset that silently looks official is a support problem.
PRESETS = {
    "codex": {
        "argv": ["codex", "exec", "--sandbox", "read-only",
                 "--skip-git-repo-check", "--model", "{model}", "-"],
        "prompt_via": "stdin",
    },
    "gemini": {
        "argv": ["gemini", "-m", "{model}"],
        "prompt_via": "stdin",
    },
}


class AgentCliProvider(base.Provider):
    id = "agent_cli"
    label = "Other agent CLI (Codex, Gemini CLI…)"

    def context_limit(self, model: str = ""):
        """DECLINED, on purpose. This backend shells out to whatever command
        the author configured, which could front any model on any machine, so
        there is no window to promise. The fit ladder switches off rather than
        guessing — and saying so here means a future provider that simply
        forgot is still caught by the conformance test."""
        return None

    def list_models(self):
        """DECLINED: an arbitrary CLI has no catalogue to ask."""
        return None

    def _argv(self, model: str, prompt: str) -> tuple[list[str], bool]:
        """(resolved argv, prompt_over_stdin)."""
        argv = list(self.config.get("argv") or [])
        if not argv:
            raise base.ProviderUnavailable(
                "agent CLI command is not configured (Settings → LLM backend)")
        via_stdin = self.config.get("prompt_via", "stdin") == "stdin" \
            and not any("{prompt}" in a for a in argv)
        argv = [a.replace("{model}", model).replace("{prompt}", prompt)
                for a in argv]
        exe = shutil.which(argv[0])
        if exe is None:
            raise base.ProviderUnavailable(f"{argv[0]!r} not found on PATH")
        return [exe, *argv[1:]], via_stdin

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None, schema: dict | None = None,
                 sample: dict | None = None,
                 think: bool | None = None) -> dict:
        # `think` is accepted and IGNORED: an agent CLI cannot be told.
        # Declared here rather than left to raise TypeError at the model.
        # `sample` is accepted and IGNORED, as `base.complete` says a
        # backend that cannot express decode settings should: this one
        # takes no temperature or seed, so a retry is simply no worse
        # than the attempt before it. ACCEPTED is the point - `call.ask`
        # passes it to every provider, and a signature that refused it
        # raised TypeError before the model was ever reached.
        # `schema` is accepted and IGNORED: this backend cannot constrain
        # decoding, so callers fall back to parse-and-repair. Declared by
        # `supports_schema = False` rather than left to be discovered.
        argv, via_stdin = self._argv(model, prompt)
        start = time.time()
        proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        handle = base.SubprocessHandle(proc)
        base.register(handle, run_id)
        try:
            stdout, stderr = proc.communicate(prompt if via_stdin else None,
                                              timeout=timeout)
        except subprocess.TimeoutExpired as e:
            proc.kill()
            raise base.CallTimedOut(f"CLI call timed out after {timeout}s") from e
        finally:
            base.unregister(handle)
        duration = time.time() - start

        error = None
        if proc.returncode is not None and proc.returncode < 0:
            error = "CLI process was killed (run stopped)"
        elif proc.returncode != 0:
            detail = stderr.strip()[:300] or stdout.strip()[:300] or "no output"
            error = f"{argv[0]} exited {proc.returncode}: {detail}"
        elif not stdout.strip():
            error = "CLI produced no output"

        from .. import budget
        text = stdout.strip()
        usage = {"input_tokens": budget.estimate_tokens(prompt),
                 "output_tokens": budget.estimate_tokens(text),
                 "estimated": True}
        log_name = base.log_call(self.id, model, prompt, text, usage,
                                 raw=stdout, stderr=stderr, error=error,
                                 endpoint=" ".join(argv[:3]),
                                 duration_s=duration, run_id=run_id)
        if error:
            raise base.failure(error)
        return {"text": text, **usage, "log_name": log_name}

    def health(self, live: bool = False) -> list[dict]:
        checks = []
        argv = list(self.config.get("argv") or [])
        if not argv:
            return [self._check("command_configured", False,
                                "no command configured",
                                "pick a preset or enter an argv list in Settings")]
        exe = shutil.which(argv[0])
        checks.append(self._check(
            "binary_found", exe is not None, exe or f"{argv[0]!r} is not on PATH",
            "" if exe else f"install {argv[0]} or fix the command in Settings"))
        has_model = any("{model}" in a for a in argv)
        checks.append(self._check(
            "template_valid", has_model,
            "command template has a {model} placeholder" if has_model
            else "command template lacks a {model} placeholder",
            "" if has_model else "add {model} where the CLI expects its model flag"))
        checks.append(self._check(
            "usage_estimated", True,
            "this backend reports no token usage; counts are estimated", ""))
        if live:
            checks.append(self._live_test())
        return checks
