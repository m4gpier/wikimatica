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

# THE ORDER IS THE ORDER EVERY SCREEN LISTS THEM IN: the local server, the two
# API keys, then the two command lines. The Claude CLI was first here, and so
# first in Settings, in the LLM popup and in every model list (2026-12-26).
PROVIDERS = {p.id: p for p in (
    OpenAICompatProvider, AnthropicApiProvider, GeminiApiProvider,
    ClaudeCliProvider, AgentCliProvider)}

# WHAT A FRESH INSTALL STARTS ON, and what an unreadable setting falls back to
# (his ruling 2026-12-26: "The default should be local backend"). It was the
# Claude CLI in both places, so a copy unzipped on a PC with Claude Code
# installed and signed in read a manuscript through it without being asked.
DEFAULT_PROVIDER = "openai_compat"

# Backends with no key, address or command to look for. One of these is set
# up when somebody PICKS it, and `mark_chosen` writes that down.
CHOSEN_NOT_KEYED = ("claude_cli",)

# Task categories for provider routing and budget attribution. Keys are the
# task strings budget.record() has always received.
# EVERY TASK IN `matrix.CALLS` HAS A CATEGORY, since 2026-09-05, and a test
# in `test_matrix` fails on a new one that does not. Twelve were missing -
# every check the rebuild added (`entity-check`, `citation-check`,
# `durability-check`, `census`, `thread-check`, `type-sweep`,
# `section-verify`, `fact-digest`, `ownership`, `clarify-fact`, `ask`,
# `speed-test`) - so `provider_for` fell through to the ACTIVE backend for
# all of them and `budget.record` filed their spend under it. On his own
# record that is 1,049 citation reads attributed to whichever provider
# happened to be selected rather than to the one that served them.
#
# THE CHECKS ARE `utility`, deliberately: one small question, answered a
# word or a number wide, is the definition of the utility category and it is
# the routing he already has a control for.
TASK_CATEGORY = {
    "extract": "scan", "census": "scan",
    "page": "prose", "page-lint-retry": "prose", "scene-digest": "prose",
    "group-page": "prose", "group-page-lint-retry": "prose",
    "reader-model": "prose",
    "continuity": "utility", "fact-rank": "utility",
    "dedup-judge": "utility", "consolidate-rels": "utility",
    "outline": "utility",
    "consolidate-spinoff": "utility",
    "summaries": "utility", "date-events": "utility",
    "entity-check": "utility", "citation-check": "utility",
    "durability-check": "utility", "thread-check": "utility",
    "type-sweep": "utility", "section-verify": "utility",
    "fact-digest": "utility", "ownership": "utility",
    "clarify-fact": "utility", "ask": "utility", "speed-test": "utility",
    # The Search tiers. `headline` names an answer already written, so it is
    # prose; the other three choose what to read, which is utility work.
    "pick-facts": "utility", "find-chapters": "utility",
    "judge-passages": "utility", "headline": "prose",
}


def active_provider_id(con) -> str:
    pid = db.get_setting(con, "ai_provider")
    return pid if pid in PROVIDERS else DEFAULT_PROVIDER


def routed_providers(con) -> set:
    """The backends a task category is pinned to under Settings."""
    try:
        routing = json.loads(db.get_setting(con, "task_providers") or "{}")
    except ValueError:
        return set()
    if not isinstance(routing, dict):
        return set()
    return {p for p in routing.values()
            if isinstance(p, str) and p in PROVIDERS}


def mark_chosen(con, pid: str) -> None:
    """Write down that somebody picked this backend. Only the ones in
    CHOSEN_NOT_KEYED need it: the rest are set up by the key, address or
    command they hold. Call it wherever a backend is made active or a task is
    routed to it."""
    if pid not in CHOSEN_NOT_KEYED:
        return
    cfg = provider_config(con, pid)
    if cfg.get("enabled") is True:
        return
    cfg["enabled"] = True
    db.set_setting(con, f"provider_{pid}", json.dumps(cfg))


def activate(con, pid: str) -> bool:
    """Make `pid` the active backend. False, and nothing changes, for an id
    that is not a backend."""
    if pid not in PROVIDERS:
        return False
    db.set_setting(con, "ai_provider", pid)
    mark_chosen(con, pid)
    return True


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
    if not isinstance(cfg, dict):
        return {}
    # A duplicated model id is never meaningful and the old one-per-line
    # editor let them in (a fetched line with a nickname or "-" prefix dodged
    # its dedupe). Deduped HERE, first occurrence wins, so every reader —
    # dropdowns, the settings rows, the use-model guard — sees one of each,
    # and the next save persists the clean list. (2026-09-09)
    for key in ("models", "hidden_models"):
        vals = cfg.get(key)
        if isinstance(vals, list):
            cfg[key] = list(dict.fromkeys(vals))
    return cfg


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


def resolve(model: str, task: str | None = None, con=None):
    """`(provider, bare model)` for a selector — the ROUTING half of `call()`.

    Split out because the rebuilt pipeline has to route the same way this one
    does, and did not: it took whichever provider was ACTIVE and handed it the
    whole selector. A model picked from an OpenAI-compatible server was
    therefore posted to Ollama, which tried to open
    `openai_compat:hf.co/…/IQ4_XS` as a manifest path and failed on the colon —
    a Windows filename error for what was really a routing mistake.

    The PREFIX decides the provider. The BARE id is what goes down the wire,
    because a provider's own model table is keyed on the model alone.
    """
    pid, bare = parse_selector(model)
    if not bare:
        raise ClaudeError(
            "no model configured for this task — add one under Settings → LLM backend")
    if not pid:
        return _load(TASK_CATEGORY.get(task or "", task), con=con), bare
    own = con is None
    if own:
        con = db.connect()
    try:
        cfg = provider_config(con, pid)
        if pid == "claude_cli":
            cfg["max_thinking_tokens"] = db.get_setting(con, "max_thinking_tokens")
    finally:
        if own:
            con.close()
    return PROVIDERS[pid](cfg), bare


def call(prompt: str, model: str, timeout: int = 600,
         run_id: int | None = None, task: str | None = None) -> dict:
    """Run one call. The provider comes from the model selector's prefix when
    present, else from per-task routing, else the active provider. Returns
    {'text': str, 'input_tokens': int, 'output_tokens': int,
    'estimated': bool, 'log_name': str}. Raises ClaudeError on failure."""
    provider, bare = resolve(model, task)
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
    every model dropdown.

    THE SUBSCRIPTION CLI IS CHOSEN, NOT ASSUMED (2026-12-26). It has no
    credential to look for, so it used to count as set up on every install:
    its three seeded models sat in every model list, and the LLM popup offered
    a one-press Switch to it on a PC that had never heard of Claude Code.
    `enabled` is written by `mark_chosen` when somebody picks it. A blob saved
    before the flag existed has no such key and keeps what it was saved under.
    (Whether the binary is installed is still the health check's business:
    probing PATH per render would make menus depend on the machine.)"""
    if pid in ("anthropic_api", "gemini_api"):
        return bool((cfg.get("api_key") or "").strip())
    if pid == "openai_compat":
        return bool((cfg.get("base_url") or "").strip())
    if pid == "agent_cli":
        return bool(cfg.get("argv"))
    if pid in CHOSEN_NOT_KEYED:
        return bool(cfg.get("enabled", True))
    return True


def model_groups(con) -> list[dict]:
    """Every provider that has models configured, active provider first —
    the source for grouped (optgroup-per-provider) model dropdowns. Each
    entry: {provider, label, active, models: [{value: 'pid:model', name}]}."""
    from . import budget as budget_mod   # budget imports ai: keep it local

    active = active_provider_id(con)
    routed = routed_providers(con)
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
        # a broken one), and so does one a task is routed to; the rest have
        # to be configured to take up space.
        if not models or (pid != active and pid not in routed
                          and not is_configured(pid, cfg)):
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


def provider_label(con, pid: str) -> str:
    """Display name for a provider. openai_compat is smart: it names the
    actual server its base_url points at (Ollama, LM Studio, OpenRouter…).
    The marker table moved to `providers.base` (2026-09-09) so a refused
    connection can name the server in the same words this card does."""
    if pid != "openai_compat":
        return PROVIDERS[pid].label
    base_url = provider_config(con, pid).get("base_url") or ""
    return base.server_label(base_url) or "OpenAI-compatible server"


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
