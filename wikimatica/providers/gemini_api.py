"""Google Gemini API provider (generateContent). The key travels in the
x-goog-api-key HEADER, never in the URL, so it can't leak into logs or
error strings. Thought parts are filtered from responses; JSON mode maps to
responseMimeType."""
import time

from . import base

# Input context window per model, in tokens. Google publishes an
# inputTokenLimit per model on /v1beta/models, which is the mechanical answer
# and beats this table; harvesting it belongs with the backend-unification work
# rather than here, because list_models() returns bare id strings today and
# every caller expects that. Until then these are declared constants, and the
# config's `context_limits` map overrides any of them without a code change.
CONTEXT_WINDOWS = {
    "gemini-3.5-flash-lite": 1_000_000,
    "gemini-3.7-flash": 1_000_000,
    "gemini-3.1-pro": 1_000_000,
}
# Google's catalogue changes faster than this file does and the older 1.x
# models were 32K, so an unrecognised id gets a floor rather than the flash
# family's million. Guessing low costs tokens; guessing high truncates the
# prompt silently and the model never sees its instructions.
DEFAULT_WINDOW = 128_000


class GeminiApiProvider(base.Provider):
    id = "gemini_api"
    label = "Google Gemini API (key)"
    supports_schema = True

    def _base_url(self) -> str:
        return (self.config.get("base_url")
                or "https://generativelanguage.googleapis.com").rstrip("/")

    def _headers(self) -> dict:
        return {"content-type": "application/json",
                "x-goog-api-key": (self.config.get("api_key") or "").strip()}

    def context_limit(self, model: str = "") -> int | None:
        return base.window_for(model, CONTEXT_WINDOWS, DEFAULT_WINDOW,
                               self.config.get("context_limits"))

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None, schema: dict | None = None,
                 sample: dict | None = None,
                 think: bool | None = None) -> dict:
        gen_cfg: dict = {
            "maxOutputTokens": int(self.config.get("max_output_tokens") or 16000)}
        if self.config.get("json_mode"):
            gen_cfg["responseMimeType"] = "application/json"
        if schema:
            gen_cfg["responseMimeType"] = "application/json"
            gen_cfg["responseSchema"] = schema
        # `generationConfig` names these differently from the OpenAI shape -
        # `topP`, not `top_p` - so they are translated rather than passed
        # through, and anything this API does not take is dropped.
        for ours, theirs in (("temperature", "temperature"),
                             ("top_p", "topP"), ("seed", "seed")):
            if sample and ours in sample:
                gen_cfg[theirs] = sample[ours]
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": gen_cfg}
        url = f"{self._base_url()}/v1beta/models/{model}:generateContent"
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
            candidates = data.get("candidates") or []
            if not candidates:
                block = (data.get("promptFeedback") or {}).get("blockReason")
                error = (f"request blocked by safety filters ({block})"
                         if block else "no candidates in response")
            else:
                cand = candidates[0]
                finish = cand.get("finishReason", "")
                parts = ((cand.get("content") or {}).get("parts")) or []
                text = "".join(p.get("text", "") for p in parts
                               if isinstance(p, dict) and "text" in p
                               and not p.get("thought"))
                if not text:
                    error = (f"response blocked by safety filters"
                             if finish == "SAFETY"
                             else f"empty response (finishReason: {finish or 'unknown'})")
            u = data.get("usageMetadata") or {}
            if u.get("promptTokenCount") is not None:
                usage["input_tokens"] = int(u.get("promptTokenCount") or 0)
                usage["output_tokens"] = (int(u.get("candidatesTokenCount") or 0)
                                          + int(u.get("thoughtsTokenCount") or 0))
            elif text:
                from .. import budget
                usage = {"input_tokens": budget.estimate_tokens(prompt),
                         "output_tokens": budget.estimate_tokens(text),
                         "estimated": True}
        log_name = base.log_call(
            self.id, model, prompt, text, usage,
            raw=str(data)[:base.RAW_CAP], error=error or None,
            endpoint=url, duration_s=duration, run_id=run_id)
        if error:
            raise base.failure(error, status)
        return {"text": text, **usage, "log_name": log_name}

    def list_models(self) -> list[str] | None:
        try:
            status, data = base.http_request(
                "GET", f"{self._base_url()}/v1beta/models", self._headers(),
                None, 30, transport=self.config.get("_transport"))
        except base.ClaudeError:
            return None
        if status != 200 or not isinstance(data, dict):
            return None
        return [m.get("name", "").split("/")[-1]
                for m in data.get("models", []) if m.get("name")]

    def health(self, live: bool = False) -> list[dict]:
        checks = []
        key = (self.config.get("api_key") or "").strip()
        checks.append(self._check(
            "api_key_present", bool(key),
            "set" if key else "no API key configured",
            "" if key else "create a key at aistudio.google.com and paste it in Settings"))
        if key:
            try:
                status, data = base.http_request(
                    "GET", f"{self._base_url()}/v1beta/models", self._headers(),
                    None, 15, transport=self.config.get("_transport"))
                checks.append(self._check(
                    "auth_valid", status == 200,
                    f"GET /v1beta/models → HTTP {status}",
                    "" if status == 200 else "the key was rejected — check it"))
                if status == 200:
                    served = [m.get("name", "").split("/")[-1]
                              for m in data.get("models", [])]
                    configured = [m for m in (self.config.get("models") or []) if m]
                    missing = [m for m in configured if served and m not in served]
                    checks.append(self._check(
                        "models_available", not missing,
                        "all configured models available" if not missing
                        else f"not available: {', '.join(missing)}",
                        "" if not missing else "update the model ids in Settings "
                        "(the health page lists what your key can use)"))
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
                "" if not unpriced else "add pricing in Settings, or leave it and "
                "the meter shows token counts for unpriced models"))
        if live:
            checks.append(self._live_test())
        return checks
