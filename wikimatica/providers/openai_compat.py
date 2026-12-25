"""OpenAI-compatible chat-completions provider.

One integration covers most local servers — Ollama (default), LM Studio,
llama.cpp server, KoboldCpp — plus OpenRouter/OpenAI in the cloud. The
api_key is optional (local servers ignore auth); json_mode and the
max-tokens parameter name are configurable because servers disagree."""
import json as _json
import time

from . import base


# Models that refused the `think` field. LEARNED ONCE PER MODEL, not once per
# process (his ruling, 2026-09-04): the refusal is a fact about the model, so
# it is persisted in the app's settings and re-seeded lazily - the one wasted
# 400 is paid once ever instead of once per restart. Both halves are guarded:
# a persistence failure must never cost a call, and a database this provider
# cannot reach (a bare construction in a script) simply leaves the set
# per-process, which is what it always was.
_NO_THINK: set = set()
_NO_THINK_LOADED = False
_NO_THINK_KEY = "no_think_models"


def _no_think_seed() -> None:
    global _NO_THINK_LOADED
    if _NO_THINK_LOADED:
        return
    _NO_THINK_LOADED = True
    try:
        from .. import db
        con = db.connect()
        try:
            row = con.execute("SELECT value FROM settings WHERE key=?",
                              (_NO_THINK_KEY,)).fetchone()
        finally:
            con.close()
        got = _json.loads(row["value"]) if row else []
        if isinstance(got, list):
            _NO_THINK.update(str(m) for m in got)
    except Exception:                                         # noqa: BLE001
        pass


def _no_think_learn(model: str) -> None:
    _NO_THINK.add(model)
    try:
        from .. import db
        con = db.connect()
        try:
            db.set_setting(con, _NO_THINK_KEY, _json.dumps(sorted(_NO_THINK)))
        finally:
            con.close()
    except Exception:                                         # noqa: BLE001
        pass

class OpenAICompatProvider(base.Provider):
    id = "openai_compat"
    label = "OpenAI-compatible server (Ollama, LM Studio, OpenRouter…)"
    supports_schema = True

    def _base_url(self) -> str:
        return (self.config.get("base_url")
                or "http://localhost:11434/v1").rstrip("/")

    def _headers(self) -> dict:
        h = {"content-type": "application/json"}
        key = (self.config.get("api_key") or "").strip()
        if key:
            h["authorization"] = f"Bearer {key}"
        return h

    def _is_ollama(self) -> bool:
        return ":11434" in self._base_url()

    def context_limit(self, model: str = "") -> int | None:
        """The window complete() will actually enforce below. num_ctx is a
        server-wide setting here rather than a property of the model, so the
        model argument only matters for a per-model override; Ollama gets the
        16,384 default because that is the num_ctx we send when nothing is
        configured. A remote OpenAI-compatible server manages its own window
        and could be fronting anything, so it stays None (the ladder off)
        unless the author has told us a number."""
        override = (self.config.get("context_limits") or {}).get(model)
        if override:
            try:
                return int(override)
            except (TypeError, ValueError):
                pass
        configured = self.config.get("num_ctx")
        if self._is_ollama():
            return int(configured or 16384)
        return int(configured) if configured else None

    def complete(self, prompt: str, model: str, timeout: int = 600,
                 run_id: int | None = None, schema: dict | None = None,
                 sample: dict | None = None,
                 think: bool | None = None) -> dict:
        from .. import budget
        max_out = int(self.config.get("max_output_tokens") or 8192)
        est_in = budget.estimate_tokens(prompt)
        native = self._is_ollama()
        if native:
            # Ollama's OpenAI endpoint ignores context size and SILENTLY
            # truncates any prompt over num_ctx (default 4096) — observed in
            # the field: an ~11.5k-token article prompt reached the model as
            # 2,051 tokens, so it never saw the instructions. The native API
            # accepts num_ctx per request; a stable value avoids reloads.
            num_ctx = self.context_limit(model) or 16384
            # Ollama truncates the PROMPT to num_ctx - num_predict, so ask
            # for the output room the prompt actually leaves free (with a
            # 15% margin on the estimate) instead of demanding the full
            # max_out fit — a big prompt then gets a shorter answer budget
            # rather than a refusal.
            room = num_ctx - int(est_in * 1.15)
            if room < 512:
                raise base.ContextTooLong(
                    f"prompt (~{est_in:,} tokens) fills the context window "
                    f"(num_ctx {num_ctx:,}) with almost no room left to "
                    "answer — raise 'Context window' for this backend in "
                    "Settings (costs VRAM) or reduce the request")
            body = {"model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False, "keep_alive": "15m",
                    "options": {"num_ctx": num_ctx,
                                "num_predict": min(max_out, room),
                                **(sample or {})}}
            # Ollama's native API takes a whole JSON Schema here, not just
            # the string "json" - so the model CANNOT emit a shape that fails
            # to parse. This is the primary backend, so it is the one place
            # this guarantee matters most.
            if schema:
                body["format"] = schema
            elif self.config.get("json_mode"):
                body["format"] = "json"
            # THE THINK DIAL. Ollama takes `think` per request for a model
            # with the capability and REFUSES the field for one without, so
            # a refusal is remembered per model and the call goes again
            # without it (below). Off is what stops qwen3 spending its whole
            # output budget thinking on an extraction call (run 2, ch 16).
            if think is not None:
                _no_think_seed()
            if think is not None and model not in _NO_THINK:
                body["think"] = bool(think)
            url = self._base_url().removesuffix("/v1") + "/api/chat"
        else:
            body = {"model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False}
            mt_param = self.config.get("max_tokens_param", "max_tokens")
            if mt_param != "omit":
                body[mt_param] = max_out
            # The OpenAI shape takes these at the top level, not under
            # `options`; `seed` is accepted and ignored by servers that
            # do not implement it.
            for k in ("temperature", "seed", "top_p"):
                if sample and k in sample:
                    body[k] = sample[k]
            if schema:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "reply", "schema": schema,
                                    "strict": True}}
            elif self.config.get("json_mode"):
                body["response_format"] = {"type": "json_object"}
            url = f"{self._base_url()}/chat/completions"
        start = time.time()
        error = text = ""
        usage = {"input_tokens": 0, "output_tokens": 0, "estimated": False}
        status, data = base.http_request(
            "POST", url, self._headers(), body, timeout, run_id,
            transport=self.config.get("_transport"))
        if (status == 400 and "think" in body
                and "think" in str(data).lower()):
            _no_think_learn(model)
            body.pop("think", None)
            status, data = base.http_request(
                "POST", url, self._headers(), body, timeout, run_id,
                transport=self.config.get("_transport"))
        duration = time.time() - start
        if status != 200:
            error = base.error_message(status, data)
        else:
            try:
                if native:
                    text = (data.get("message") or {}).get("content") or ""
                    finish = data.get("done_reason") or "unknown"
                    reported_in = data.get("prompt_eval_count")
                    usage["output_tokens"] = int(data.get("eval_count") or 0)
                else:
                    choice = (data.get("choices") or [{}])[0]
                    text = (choice.get("message") or {}).get("content") or ""
                    finish = choice.get("finish_reason") or "unknown"
                    u = data.get("usage") or {}
                    reported_in = u.get("prompt_tokens")
                    usage["output_tokens"] = int(u.get("completion_tokens") or 0)
                if reported_in is not None:
                    usage["input_tokens"] = int(reported_in or 0)
                else:
                    usage["input_tokens"] = est_in
                    usage["estimated"] = True
                if not usage["output_tokens"] and text:
                    usage["output_tokens"] = budget.estimate_tokens(text)
                    usage["estimated"] = True
                if not text:
                    error = (
                        "empty completion — the model hit the output limit "
                        "before writing any content (a reasoning model may "
                        "have spent the whole budget thinking; raise 'Max "
                        "output tokens' or use a non-reasoning model)"
                        if finish == "length"
                        else f"empty completion (finish_reason: {finish})")
                # A server that clamps context reports far fewer prompt
                # tokens than were sent. Fail loudly instead of letting a
                # model answer a prompt it mostly never saw.
                elif (reported_in is not None and est_in > 1500
                        and int(reported_in) < est_in * 0.55):
                    error = (
                        f"the server truncated the prompt: ~{est_in:,} "
                        f"tokens sent but only {int(reported_in):,} reached "
                        "the model. Raise the model's context window "
                        "(Ollama: 'Context window' in Settings; LM Studio: "
                        "context length in the model load settings)")
            except (AttributeError, TypeError, IndexError) as e:
                error = f"unexpected response shape: {e}"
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
                "GET", f"{self._base_url()}/models", self._headers(), None, 30,
                transport=self.config.get("_transport"))
        except base.ClaudeError:
            return None
        if status != 200 or not isinstance(data, dict):
            return None
        return sorted(m.get("id", "") for m in data.get("data", [])
                      if m.get("id"))

    def health(self, live: bool = False) -> list[dict]:
        checks = []
        url = self._base_url()
        checks.append(self._check(
            "base_url_wellformed", url.startswith("http"),
            url, "" if url.startswith("http") else "base URL must start with http(s)://"))
        if not url.endswith("/v1"):
            checks.append(self._check(
                "base_url_v1", True,
                f"note: base URL does not end in /v1 ({url}) — most servers need it", ""))
        try:
            status, data = base.http_request("GET", f"{url}/models",
                                             self._headers(), None, 15,
                                             transport=self.config.get("_transport"))
            if status == 401 or status == 403:
                checks.append(self._check(
                    "auth_valid", False, base.error_message(status, data),
                    "set a valid API key in Settings (local servers usually need none)"))
            else:
                checks.append(self._check(
                    "endpoint_reachable", status == 200,
                    f"GET /models → HTTP {status}",
                    "" if status == 200 else "check the base URL and that the server is running"))
                if status == 200:
                    served = self.list_models() or []
                    configured = [m for m in (self.config.get("models") or []) if m]
                    if not configured:
                        checks.append(self._check(
                            "models_configured", False, "no models configured",
                            "add model ids in Settings"
                            + (f" — server offers: {', '.join(served[:5])}" if served else "")))
                    elif served:
                        missing = [m for m in configured if m not in served]
                        checks.append(self._check(
                            "models_available", not missing,
                            "all configured models served" if not missing
                            else f"not served by this endpoint: {', '.join(missing)}",
                            "" if not missing else "pull/serve the model or fix the id"))
        except base.ClaudeError as e:
            checks.append(self._check(
                "endpoint_reachable", False, str(e)[:200],
                "start the server (e.g. `ollama serve`) or fix the base URL"))
        if live:
            checks.append(self._live_test())
        return checks
