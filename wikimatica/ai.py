"""One front door to every AI backend.

The public surface survives from the original Claude-only adapter — call,
call_json, kill_active, ClaudeError, _extract_json, LOG_DIR — so call sites
and tests are provider-agnostic. Which backend actually serves a call comes
from the `ai_provider` setting, with optional per-task overrides
(`task_providers`) so e.g. a local model can do bulk extraction while a
premium model writes prose.
"""
import json
import re

from . import db, linter
from .providers import base
from .providers.agent_cli import AgentCliProvider
from .providers.anthropic_api import AnthropicApiProvider
from .providers.base import LOG_DIR, ClaudeError  # noqa: F401 - re-exports
from .providers.claude_cli import ClaudeCliProvider
from .providers.gemini_api import GeminiApiProvider
from .providers.openai_compat import OpenAICompatProvider

PROVIDERS = {p.id: p for p in (
    ClaudeCliProvider, AgentCliProvider, OpenAICompatProvider,
    AnthropicApiProvider, GeminiApiProvider)}

# Task categories for provider routing and budget attribution. Keys are the
# task strings budget.record() has always received.
TASK_CATEGORY = {
    "extract": "scan",
    "page": "prose", "page-lint-retry": "prose", "scene-digest": "prose",
    "group-page": "prose", "group-page-lint-retry": "prose",
    "reader-model": "prose",
    "continuity": "utility", "fact-rank": "utility",
    "dedup-judge": "utility", "consolidate-rels": "utility",
    "outline": "utility",
    "consolidate-spinoff": "utility",
    "summaries": "utility", "date-events": "utility",
}


def active_provider_id(con) -> str:
    pid = db.get_setting(con, "ai_provider")
    return pid if pid in PROVIDERS else "claude_cli"


def provider_for(con, category: str | None) -> str:
    """The provider id serving a task category — the per-task override when
    set, else the active provider."""
    pid = ""
    if category:
        try:
            pid = (json.loads(db.get_setting(con, "task_providers"))
                   .get(category, "")) or ""
        except (ValueError, AttributeError):
            pid = ""
    return pid if pid in PROVIDERS else active_provider_id(con)


def provider_config(con, provider_id: str | None = None) -> dict:
    pid = provider_id or active_provider_id(con)
    try:
        cfg = json.loads(db.get_setting(con, f"provider_{pid}"))
    except (ValueError, KeyError):
        cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def _load(task: str | None = None, con=None):
    """Instantiate the provider serving `task` (a category or None)."""
    own = con is None
    if own:
        con = db.connect()
    try:
        pid = provider_for(con, task)
        cfg = provider_config(con, pid)
        if pid == "claude_cli":
            cfg["max_thinking_tokens"] = db.get_setting(con, "max_thinking_tokens")
    finally:
        if own:
            con.close()
    return PROVIDERS[pid](cfg)


def parse_selector(model: str) -> tuple[str | None, str]:
    """Model strings may carry their provider: 'claude_cli:sonnet',
    'openai_compat:llama3.1:8b'. Returns (provider_id or None, bare model);
    only a known provider prefix is treated as one, so bare ids containing
    colons stay intact."""
    model = (model or "").strip()
    if ":" in model:
        prefix, rest = model.split(":", 1)
        if prefix in PROVIDERS:
            return prefix, rest
    return None, model


def selector(provider_id: str, model: str) -> str:
    return f"{provider_id}:{model}" if model else ""


def call(prompt: str, model: str, timeout: int = 600,
         run_id: int | None = None, task: str | None = None) -> dict:
    """Run one call. The provider comes from the model selector's prefix when
    present, else from per-task routing, else the active provider. Returns
    {'text': str, 'input_tokens': int, 'output_tokens': int,
    'estimated': bool, 'log_name': str}. Raises ClaudeError on failure."""
    pid, bare = parse_selector(model)
    if not bare:
        raise ClaudeError(
            "no model configured for this task — add one under Settings → LLM backend")
    if pid:
        con = db.connect()
        try:
            cfg = provider_config(con, pid)
            if pid == "claude_cli":
                cfg["max_thinking_tokens"] = db.get_setting(con, "max_thinking_tokens")
        finally:
            con.close()
        provider = PROVIDERS[pid](cfg)
    else:
        provider = _load(TASK_CATEGORY.get(task or "", task))
    return provider.complete(prompt, bare, timeout=timeout, run_id=run_id)


def context_limit(con, model: str, task: str | None = None) -> int | None:
    """The window a call(model, task) would have to fit inside, resolved the
    same way call() picks its provider — and for the same MODEL, because on
    every backend but Ollama the window is a property of the model rather than
    of the server. None means 'do not restructure the prompt': the backend
    manages its own window, or it could be proxying to anything.

    The bare id is what goes down, not the selector: a task model may be
    written "anthropic_api:claude-haiku-4-5" to pin a provider, and the
    provider's own table is keyed on the model alone."""
    pid, bare = parse_selector(model)
    if not bare:
        return None
    if pid:
        provider = PROVIDERS[pid](provider_config(con, pid))
    else:
        provider = _load(TASK_CATEGORY.get(task or "", task), con=con)
    return provider.context_limit(bare)


def call_json(prompt: str, model: str, timeout: int = 600,
              run_id: int | None = None,
              task: str | None = None) -> tuple[dict | list, dict]:
    """Call expecting a JSON body in the response. Returns (parsed, usage_result).
    One retry with the parse error quoted back; then raises. Every string in
    the reply goes through the linter's mechanical dash fix on the way out:
    the article linter only ever sees article HTML, so this is the one place
    that reaches the summaries, clarifiers, fact statements and relationship
    notes riding along in the same reply."""
    result = call(prompt, model, timeout, run_id=run_id, task=task)
    parsed = _extract_json(result["text"])
    if parsed is not None:
        return linter.scrub(parsed), result
    retry_prompt = (
        prompt
        + "\n\nYour previous response was not valid JSON. Respond with ONLY the JSON object, "
          "no prose, no code fences. Previous response began: "
        + result["text"][:200]
    )
    result2 = call(retry_prompt, model, timeout, run_id=run_id, task=task)
    result2["input_tokens"] += result["input_tokens"]
    result2["output_tokens"] += result["output_tokens"]
    parsed = _extract_json(result2["text"])
    if parsed is None:
        raise ClaudeError("response was not valid JSON after one retry")
    return linter.scrub(parsed), result2


def kill_active(run_id: int | None = None) -> int:
    """Cancel in-flight calls (subprocesses and HTTP alike). With a run_id,
    only that run's; without one, everything. Returns how many died."""
    return base.cancel_run(run_id)


def _extract_json(text: str):
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i != -1), default=-1)
    if start == -1:
        return None
    # strict=False: long article_html strings arrive with literal newlines
    # inside them; the content is fine, only strict parsing rejects it.
    # On top of that, models writing long prose inside JSON sometimes leave a
    # quotation's double quotes unescaped, terminating the string early. Repair
    # iteratively: escape the quote that ended the string and re-parse.
    t = text[start:]
    for _ in range(300):
        try:
            return json.loads(t, strict=False)
        except json.JSONDecodeError as e:
            i = t.rfind('"', 0, e.pos)
            if i <= 0:
                return None
            t = t[:i] + '\\"' + t[i + 1:]
    return None


# ---------- configuration lookups for routes and templates ----------

def _models_of(cfg: dict) -> list[str]:
    return [m for m in (cfg.get("models") or []) if isinstance(m, str) and m]


def _default(cfg: dict, key: str) -> str:
    models = _models_of(cfg)
    v = cfg.get(key) or ""
    return v if v in models or (v and not models) else (models[0] if models else "")


def is_configured(pid: str, cfg: dict) -> bool:
    """Has this backend actually been set up? Seeded model lists don't
    count: an API backend needs its key, a server its URL, an agent CLI its
    argv. Keeps never-configured providers out of the switcher and out of
    every model dropdown. (The subscription CLI has no credential to check —
    whether the binary is installed is the health check's business, not the
    dropdown's, and probing PATH per render would make menus depend on the
    machine.)"""
    if pid in ("anthropic_api", "gemini_api"):
        return bool((cfg.get("api_key") or "").strip())
    if pid == "openai_compat":
        return bool((cfg.get("base_url") or "").strip())
    if pid == "agent_cli":
        return bool(cfg.get("argv"))
    return True


def model_groups(con) -> list[dict]:
    """Every provider that has models configured, active provider first —
    the source for grouped (optgroup-per-provider) model dropdowns. Each
    entry: {provider, label, active, models: [{value: 'pid:model', name}]}."""
    from . import budget as budget_mod   # budget imports ai: keep it local

    active = active_provider_id(con)
    ordered = [active] + [p for p in PROVIDERS if p != active]
    try:
        speeds = json.loads(db.get_setting(con, "model_speeds") or "{}")
    except ValueError:
        speeds = {}
    groups = []
    for pid in ordered:
        cfg = provider_config(con, pid)
        models = _models_of(cfg)
        # The active backend always shows (you must be able to see and leave
        # a broken one); the rest have to be configured to take up space.
        if not models or (pid != active and not is_configured(pid, cfg)):
            continue
        # Hidden models stay configured (and callable) but leave the
        # dropdowns — except a model that IS a task default, which must
        # keep rendering so selects can show it selected.
        defaults = {cfg.get("scan_model"), cfg.get("prose_model"),
                    cfg.get("utility_model")}
        hidden = set(cfg.get("hidden_models") or [])
        visible = [m for m in models if m not in hidden or m in defaults]
        if not visible:
            continue
        # Measured models to the top of every list: a model you bothered to
        # time is a model you use, and it is the one whose row carries a real
        # ETA instead of a dash. Stable, so the rest keep configured order.
        visible.sort(key=lambda m: 0 if selector(pid, m) in speeds else 1)
        nicks = cfg.get("nicknames") or {}
        prose = cfg.get("prose_model") or visible[0]
        tps = (speeds.get(selector(pid, prose)) or {}).get("tps")
        groups.append({
            "provider": pid, "label": provider_label(con, pid),
            "active": pid == active,
            "prose_model": cfg.get("prose_model") or "",
            # A backend-to-backend yardstick: one typical article's worth of
            # writing at this backend's measured speed.
            "est_seconds": (int(budget_mod.article_seconds(tps)) if tps else None),
            "est_display": (budget_mod.fmt_secs(budget_mod.article_seconds(tps))
                            if tps else ""),
            # measured_tps: what the speed test recorded for the model the
            # picker starts on; each model carries its own so switching the
            # picker can show that model's figure without a round trip.
            "measured_tps": tps,
            "models": [{"value": selector(pid, m),
                        "name": nicks.get(m) or _short(m), "full": m,
                        "tps": (speeds.get(selector(pid, m)) or {}).get("tps")}
                       for m in visible],
        })
    return groups


# base_url markers -> what the OpenAI-compatible server actually IS. The
# provider holds one base_url at a time, so the label always names the
# server most recently configured; unknown hosts keep the generic name.
_SERVER_LABELS = ((":11434", "Ollama"), (":1234", "LM Studio"),
                  (":8080", "llama.cpp"), (":5001", "KoboldCpp"),
                  ("openrouter.ai", "OpenRouter"),
                  ("api.openai.com", "OpenAI"),
                  ("api.groq.com", "Groq"), ("api.mistral.ai", "Mistral"))


def provider_label(con, pid: str) -> str:
    """Display name for a provider. openai_compat is smart: it names the
    actual server its base_url points at (Ollama, LM Studio, OpenRouter…)."""
    if pid != "openai_compat":
        return PROVIDERS[pid].label
    base = (provider_config(con, pid).get("base_url") or "").lower()
    for marker, name in _SERVER_LABELS:
        if marker in base:
            return name
    return "OpenAI-compatible server"


def _short(model: str) -> str:
    """Long path-style local ids ('hf.co/bartowski/TheDrummer_…') collapse
    to their last path segment for display; everything else is short enough."""
    return model.rsplit("/", 1)[-1]


def nickname_map(con) -> dict:
    """Display names for models, keyed by bare id AND 'provider:id' selector.
    Author nicknames (per-provider blobs) win; long path ids fall back to
    their last segment; everything else maps to itself when looked up with
    .get(m, m)."""
    out: dict[str, str] = {}
    for pid in PROVIDERS:
        cfg = provider_config(con, pid)
        nicks = cfg.get("nicknames") or {}
        for m in _models_of(cfg):
            name = nicks.get(m) or (_short(m) if "/" in m else None)
            if name:
                out[m] = name
                out[selector(pid, m)] = name
    return out


def display_model(con, model: str) -> str:
    """One model string for humans: the author's nickname if set, a
    shortened path id otherwise."""
    pid, bare = parse_selector(model)
    for provider_id in ([pid] if pid else list(PROVIDERS)):
        nicks = provider_config(con, provider_id).get("nicknames") or {}
        if bare in nicks:
            return nicks[bare]
    return _short(bare)


def model_options(con) -> dict:
    """Grouped dropdown data plus per-task default selectors, injected into
    every page render."""
    return {"groups": model_groups(con),
            "scan_default": scan_model(con),
            "prose_default": prose_model(con),
            "utility_default": utility_model(con)}


def scan_model(con) -> str:
    pid = provider_for(con, "scan")
    return selector(pid, _default(provider_config(con, pid), "scan_model"))


def prose_model(con) -> str:
    pid = provider_for(con, "prose")
    return selector(pid, _default(provider_config(con, pid), "prose_model"))


def utility_model(con) -> str:
    pid = provider_for(con, "utility")
    return selector(pid, _default(provider_config(con, pid), "utility_model"))
