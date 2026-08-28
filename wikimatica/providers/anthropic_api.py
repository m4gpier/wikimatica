"""Anthropic API provider (/v1/messages, x-api-key) — for users without the
Claude Code CLI. Cache tokens are normalized exactly like the CLI path so
weights and pricing apply uniformly; only text-type content blocks are read
(thinking blocks are filtered)."""
import time

from . import base

API_VERSION = "2023-06-01"

# Input context window per model, in tokens, from Anthropic's published model
# table. Only Haiku 4.5 is small enough for a real article prompt to threaten,
# which is exactly why the number has to be here: the fit ladder was dead code
# on this provider while it answered None.
#
# These are INPUT windows; the output cap is a separate budget on this API. The
# fit ladder reserves answer room out of the same number, so treating the input
# window as the whole allowance under-counts the room available and never
# over-counts it. Wrong in the safe direction, deliberately.
CONTEXT_WINDOWS = {
    "claude-haiku-4-5": 200_000,
    "claude-sonnet-5": 1_000_000,
    "claude-sonnet-4-6": 1_000_000,
    "claude-opus-5": 1_000_000,
    "claude-opus-4-6": 1_000_000,
}
# An id we have never seen. Guessing low costs tokens; guessing high truncates
# the prompt silently. Anthropic's own floor is Haiku's 200K, and no first-party
# model has shipped under 200K in this generation, so 128K leaves headroom
# without ever exceeding a real window.
DEFAULT_WINDOW = 128_000


class AnthropicApiProvider(base.Provider):
    id = "anthropic_api"
    label = "Anthropic API (key)"

    def _base_url(self) -> str:
        return (self.config.get("base_url")
                or "https://api.anthropic.com").rstrip("/")

    def _headers(self) -> dict:
        return {"content-type": "application/json",
                "anthropic-version": API_VERSION,
                "x-api-key": (self.config.get("api_key") or "").strip()}

    def context_limit(self, model: str = "") -> int | None:
        return base.window_for(model, CONTEXT_WINDOWS, DEFAULT_WINDOW,
                               self.config.get("context_limits"))

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None) -> dict:
        body = {"model": model,
                "max_tokens": int(self.config.get("max_output_tokens") or 16000),
                "messages": [{"role": "user", "content": prompt}]}
        url = f"{self._base_url()}/v1/messages"
        start = time.time()
        error = text = ""
        usage = {"input_tokens": 0, "output_tokens": 0, "estimated": False}
        status, data = base.http_request(
            "POST", url, self._headers(), body, timeout, run_id,
            transport=self.config.get("_transport"))
        duration = time.time() - start
        if status != 200:
            error = base.error_message(status, data)
        elif not isinstance(data, dict):
            error = f"unexpected response: {str(data)[:200]}"
        else:
            text = "".join(b.get("text", "") for b in data.get("content", [])
                           if isinstance(b, dict) and b.get("type") == "text")
            if not text:
                reason = data.get("stop_reason", "unknown")
                error = ("the model refused the request"
                         if reason == "refusal"
                         else f"empty response (stop_reason: {reason})")
            u = data.get("usage") or {}
            usage["input_tokens"] = (
                int(u.get("input_tokens", 0) or 0)
                + int(u.get("cache_creation_input_tokens", 0) or 0)
                + int(u.get("cache_read_input_tokens", 0) or 0) // 10)
            usage["output_tokens"] = int(u.get("output_tokens", 0) or 0)
        log_name = base.log_call(
            self.id, model, prompt, text, usage,
            raw=str(data)[:base.RAW_CAP], error=error or None,
            endpoint=url, duration_s=duration)
        if error:
            raise base.ClaudeError(error)
        return {"text": text, **usage, "log_name": log_name}

    def list_models(self) -> list[str] | None:
        try:
            status, data = base.http_request(
                "GET", f"{self._base_url()}/v1/models", self._headers(), None, 30,
                transport=self.config.get("_transport"))
        except base.ClaudeError:
            return None
        if status != 200 or not isinstance(data, dict):
            return None
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]

    def health(self, live: bool = False) -> list[dict]:
        checks = []
        key = (self.config.get("api_key") or "").strip()
        checks.append(self._check(
            "api_key_present", bool(key),
            ("set" + (" (unusual format — expected sk-ant-…)"
                      if key and not key.startswith("sk-ant-") else ""))
            if key else "no API key configured",
            "" if key else "create a key at console.anthropic.com and paste it in Settings"))
        if key:
            try:
                status, data = base.http_request(
                    "GET", f"{self._base_url()}/v1/models", self._headers(),
                    None, 15, transport=self.config.get("_transport"))
                checks.append(self._check(
                    "auth_valid", status == 200,
                    f"GET /v1/models → HTTP {status}",
                    "" if status == 200 else "the key was rejected — check it and your plan"))
                if status == 200:
                    served = [m.get("id") for m in data.get("data", [])]
                    configured = [m for m in (self.config.get("models") or []) if m]
                    missing = [m for m in configured if served and m not in served]
                    checks.append(self._check(
                        "models_available", not missing,
                        "all configured models available" if not missing
                        else f"not available: {', '.join(missing)}",
                        "" if not missing else "update the model ids in Settings"))
            except base.ClaudeError as e:
                checks.append(self._check("auth_valid", False, str(e)[:200],
                                          "check your network connection"))
        if self.config.get("budget_mode") == "dollars":
            priced = set((self.config.get("pricing") or {}).keys())
            unpriced = [m for m in (self.config.get("models") or [])
                        if m and m not in priced]
            checks.append(self._check(
                "pricing_configured", not unpriced,
                "all models priced" if not unpriced
                else f"no $/Mtok pricing for: {', '.join(unpriced)}",
                "" if not unpriced else "add pricing in Settings so the cost meter is accurate"))
        if live:
            checks.append(self._live_test())
        return checks
