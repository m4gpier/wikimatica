"""Backend preflight: structured checks for the settings panel and the
first-run wizard. The checks themselves live on each provider; this module
adds config injection and a summary verdict."""
import json
from pathlib import Path

from . import ai, db


def run_checks(con, provider_id: str | None = None, live: bool = False,
               probe: bool = False, reprobe: bool = False) -> dict:
    """{provider, label, ok, checks: [{check, ok, detail, fix}]}. live=True
    additionally runs a tiny paid test call — only ever behind an explicit
    button, never on page load. probe=True adds the cached task-model probe
    (see probe_task_models); reprobe=True makes it ignore the cache."""
    pid = provider_id or ai.active_provider_id(con)
    cfg = ai.provider_config(con, pid)
    if pid == "claude_cli":
        cfg["max_thinking_tokens"] = db.get_setting(con, "max_thinking_tokens")
    provider = ai.PROVIDERS[pid](cfg)
    try:
        checks = provider.health(live=live)
    except Exception as e:  # noqa: BLE001 - a crash IS a failed health check
        checks = [{"check": "health_probe", "ok": False,
                   "detail": f"health check crashed: {e}", "fix": ""}]
    if probe:
        checks += probe_task_models(con, pid, cfg, provider, force=reprobe)
    # Informational rows (fix-less, ok=True notes) don't fail the verdict.
    ok = all(c["ok"] for c in checks)
    return {"provider": pid, "label": ai.provider_label(con, pid),
            "ok": ok, "checks": checks}


PROBE_CACHE_SETTING = "model_probe_cache"
PROBE_PROMPT = "Reply with exactly: OK"


def _probe_fingerprint(cfg: dict) -> str:
    """Changing the key or the endpoint invalidates every cached verdict:
    which models answer is a property of the CREDENTIAL, not of the id."""
    import hashlib
    raw = f"{cfg.get('base_url') or ''}|{cfg.get('api_key') or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def task_models(cfg: dict) -> list[str]:
    """The models a run actually reaches for, deduped and in task order."""
    out = []
    for key in ("scan_model", "prose_model", "utility_model"):
        m = (cfg.get(key) or "").strip()
        if m and m not in out:
            out.append(m)
    return out


def probe_task_models(con, provider_id: str, cfg: dict, provider,
                      force: bool = False) -> list[dict]:
    """Call each task model once, tiny, and report whether it answers.

    Listing a backend's models is not enough: Google's ListModels still
    returns ids that a key created today cannot call ("no longer available
    to new users"), so a config can look perfectly valid and 404 on every
    real request. The only proof is a generation, so this makes the smallest
    one there is.

    Verdicts are cached per provider+model+credential and only re-taken when
    `force` is set or something changed, so the wizard pays for this once per
    install rather than on every page load."""
    models = task_models(cfg)
    if not models:
        return [{"check": "models_callable", "ok": False,
                 "detail": "no scan/prose/utility model set",
                 "fix": "pick models in Settings → LLM backends"}]
    fingerprint = _probe_fingerprint(cfg)
    try:
        cache = json.loads(db.get_setting(con, PROBE_CACHE_SETTING) or "{}")
    except (ValueError, TypeError):
        cache = {}
    checks, dirty = [], False
    for model in models:
        key = f"{provider_id}:{model}:{fingerprint}"
        hit = cache.get(key) if not force else None
        if not isinstance(hit, dict):
            hit = _probe_one(provider, model)
            cache[key] = hit
            dirty = True
        checks.append({"check": f"model_callable:{model}", "ok": bool(hit.get("ok")),
                       "detail": hit.get("detail", ""),
                       "fix": "" if hit.get("ok") else hit.get("fix", "")})
    if dirty:
        # Only the current credential's verdicts are worth keeping; a rotated
        # key leaves entries nothing will ever read again.
        cache = {k: v for k, v in cache.items() if k.endswith(f":{fingerprint}")}
        db.set_setting(con, PROBE_CACHE_SETTING, json.dumps(cache))
    return checks


def _probe_one(provider, model: str) -> dict:
    """One minimal generation. Never raises — a failure IS the answer."""
    from .providers import base as pbase
    try:
        r = provider.complete(PROBE_PROMPT, model, timeout=120)
    except pbase.ClaudeError as e:
        detail = str(e)[:300]
        fix = ("this model id isn't usable with this key — replace it in "
               "Settings → LLM backends (Fetch from server lists candidates)"
               if _looks_retired(detail) else
               "fix the failing check above, then Re-check")
        return {"ok": False, "detail": detail, "fix": fix}
    except Exception as e:  # noqa: BLE001 - a crash IS a failed probe
        return {"ok": False, "detail": f"probe crashed: {e}"[:300],
                "fix": "fix the failing check above, then Re-check"}
    text = (r.get("text") or "").strip()
    if not text:
        return {"ok": False, "detail": "answered with no text",
                "fix": "the backend accepted the call but returned nothing — "
                       "check the model's output settings"}
    return {"ok": True, "detail": f"replied: {text[:40]}"}


RETIRED_HINTS = ("no longer available", "is not found", "not found for api version",
                 "does not exist", "has been deprecated", "was retired",
                 "not supported for generatecontent", "model_not_found",
                 "unknown model", "invalid model")


def _looks_retired(message: str) -> bool:
    """Does this failure mean the MODEL ID is wrong, rather than the key,
    the network, or a quota? Only changes which fix line is shown."""
    low = message.lower()
    return any(h in low for h in RETIRED_HINTS)


def discover_models(con, provider_id: str) -> list[str]:
    """What the backend says it can serve (empty when not discoverable)."""
    if provider_id not in ai.PROVIDERS:
        return []
    provider = ai.PROVIDERS[provider_id](ai.provider_config(con, provider_id))
    return provider.list_models() or []


# Well-known local OpenAI-compatible servers on their default ports. A closed
# localhost port refuses instantly, so probing all of these when nothing is
# running costs milliseconds.
LOCAL_SERVER_PROBES = [
    {"kind": "ollama", "label": "Ollama",
     "base_url": "http://localhost:11434/v1"},
    {"kind": "lmstudio", "label": "LM Studio",
     "base_url": "http://localhost:1234/v1"},
    {"kind": "llamacpp", "label": "llama.cpp server",
     "base_url": "http://localhost:8080/v1"},
    {"kind": "koboldcpp", "label": "KoboldCpp",
     "base_url": "http://localhost:5001/v1"},
]


def detect_local_servers(transport=None) -> list[dict]:
    """Probe the default ports of known local AI servers and list what's
    actually running, models included:
    [{kind, label, base_url, models: [...]}]. `transport` is a test seam."""
    import httpx
    found = []
    for probe in LOCAL_SERVER_PROBES:
        try:
            with httpx.Client(timeout=httpx.Timeout(1.5, connect=0.4),
                              transport=transport) as client:
                resp = client.get(f"{probe['base_url']}/models")
            if resp.status_code != 200:
                continue
            data = resp.json()
            models = sorted(m.get("id", "") for m in data.get("data", [])
                            if isinstance(m, dict) and m.get("id"))
        except Exception:  # noqa: BLE001 - not running / not answering = skip
            continue
        found.append({**probe, "models": models})
    return found


def _ollama_paths() -> list:
    import os
    import shutil
    from pathlib import Path
    out = []
    exe = shutil.which("ollama")
    if exe:
        out.append(Path(exe))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        out.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    return [p for p in out if p and p.is_file()]


def _lmstudio_paths() -> dict:
    """{'cli': lms path or None, 'app': LM Studio exe or None}."""
    import os
    import shutil
    from pathlib import Path
    cli = shutil.which("lms")
    if not cli:
        cand = Path.home() / ".lmstudio" / "bin" / "lms.exe"
        cli = str(cand) if cand.is_file() else None
    app = None
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cand = Path(local) / "Programs" / "LM Studio" / "LM Studio.exe"
        app = str(cand) if cand.is_file() else None
    return {"cli": cli, "app": app}


def detect_installed(running_kinds: set[str] | None = None) -> list[dict]:
    """Local server apps that are INSTALLED on this machine but not currently
    answering: [{kind, label}]. Only kinds we know how to start."""
    running = running_kinds or set()
    out = []
    if "ollama" not in running and _ollama_paths():
        out.append({"kind": "ollama", "label": "Ollama"})
    if "lmstudio" not in running:
        lms = _lmstudio_paths()
        if lms["cli"] or lms["app"]:
            out.append({"kind": "lmstudio", "label": "LM Studio"})
    return out


def server_up(base_url: str, transport=None) -> bool:
    """One quick probe: does the configured OpenAI-compatible server answer?"""
    import httpx
    try:
        with httpx.Client(timeout=httpx.Timeout(2.0, connect=0.8),
                          transport=transport) as client:
            client.get(base_url.rstrip("/") + "/models")
        return True
    except httpx.HTTPError:
        return False


def start_option(con, base_url: str) -> dict | None:
    """The "start it for me" affordance for a local server that isn't
    answering: the author's own command if they configured one, else a
    server we recognize as installed. None when we have nothing to offer."""
    custom = (db.get_setting(con, "local_server_command") or "").strip()
    if custom:
        return {"kind": "custom", "label": "your local LLM server"}
    kind = "ollama" if ":11434" in base_url else (
        "lmstudio" if ":1234" in base_url else None)
    if not kind:
        return None
    installed = {i["kind"]: i for i in detect_installed(set())}
    return {"kind": kind, "label": installed[kind]["label"]} if kind in installed else None


def backend_state(con, transport=None) -> dict:
    """Can the wiki actually make LLM calls right now? Settings checks plus,
    for a local server, ONE /models listing probe — never a generation and
    never a model load, so this is safe to call on page load. Returns
    {ok, kind: ready|server_down|unconfigured, reason, start}."""
    import json as json_mod

    pid = ai.active_provider_id(con)
    pids = {pid}
    try:
        routing = json_mod.loads(db.get_setting(con, "task_providers") or "{}")
    except ValueError:
        routing = {}
    pids |= {str(p) for p in routing.values() if p}
    # A server that isn't answering comes first: it's the actionable one, and
    # nothing else about the backend can be checked through a dead endpoint.
    if "openai_compat" in pids:
        base = (ai.provider_config(con, "openai_compat").get("base_url") or "").strip()
        if base and not server_up(base, transport):
            label = ai.provider_label(con, "openai_compat")
            return {"ok": False, "kind": "server_down",
                    "reason": f"{label} isn't answering — start it before running anything.",
                    "start": start_option(con, base)}
    if not (ai.provider_config(con, pid).get("models") or []):
        return {"ok": False, "kind": "unconfigured",
                "reason": f"No models configured for {ai.provider_label(con, pid)} — "
                          "nothing can run yet.",
                "start": None}
    return {"ok": True, "kind": "ready", "reason": "", "start": None}


def launch_custom(command: str) -> dict:
    """Run the author's own start-server command (Settings →
    local_server_command) with a hidden console. Fire-and-forget: the
    command owns its stack, so there is no port to wait on here."""
    import subprocess
    import sys

    command = (command or "").strip()
    if not command:
        return {"ok": False, "detail": "no custom command configured", "models": []}
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL, "shell": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(command, **kwargs)
    except OSError as e:
        return {"ok": False, "detail": f"launch failed: {e}", "models": []}
    return {"ok": True, "detail": "configured command launched — give it a "
            "moment, then refresh", "models": []}


def _spawn_registry_path():
    """Next to the database so tests with a temp DB_PATH never touch it."""
    return db.DB_PATH.parent / "local_servers.pids.json"


def _record_spawn(kind: str, pid: int | None, image: str) -> None:
    """Remember a server WE started, so shutdown can stop it again. Servers
    the user started themselves are never recorded and never touched."""
    import json as _json
    if not pid:
        return
    path = _spawn_registry_path()
    try:
        reg = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        reg = {}
    reg[kind] = {"pid": pid, "image": image}
    path.write_text(_json.dumps(reg), encoding="utf-8")


def shutdown_spawned() -> list[str]:
    """Stop every local server this app spawned (registry file), then clear
    the registry. PID-reuse safe: the kill is filtered by image name too."""
    import json as _json
    import os
    import signal
    import subprocess
    import sys

    path = _spawn_registry_path()
    try:
        reg = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    stopped = []
    for kind, ent in reg.items():
        pid, image = ent.get("pid"), ent.get("image") or ""
        if not pid:
            continue
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/FI", f"PID eq {int(pid)}",
                     "/FI", f"IMAGENAME eq {image}"],
                    capture_output=True, timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                os.kill(int(pid), signal.SIGTERM)
            stopped.append(kind)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    path.unlink(missing_ok=True)
    return stopped


def launch_local(kind: str, wait_s: float = 25.0, transport=None) -> dict:
    """Start an installed local server (user-initiated only — this is the
    'open it' click) and wait until it answers. Returns
    {ok, detail, models: [...]}."""
    import subprocess
    import sys
    import time as _time

    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL}
    gui_kwargs = dict(kwargs)
    if sys.platform == "win32":
        # CREATE_NO_WINDOW alone, never DETACHED_PROCESS: the server gets an
        # INVISIBLE console that its own children then inherit. Detached
        # leaves it with no console at all — and every console child it
        # spawns (Ollama's model runners) allocates a fresh VISIBLE one,
        # so console windows flash on screen through every model load.
        kwargs["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
        # GUI apps have no console to hide; plain detach is right for them.
        gui_kwargs["creationflags"] = (subprocess.DETACHED_PROCESS
                                       | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
        gui_kwargs["start_new_session"] = True

    probe = next((p for p in LOCAL_SERVER_PROBES if p["kind"] == kind), None)
    if probe is None:
        return {"ok": False, "detail": f"don't know how to start {kind!r}",
                "models": []}
    try:
        if kind == "ollama":
            paths = _ollama_paths()
            if not paths:
                return {"ok": False, "detail": "Ollama is not installed",
                        "models": []}
            proc = subprocess.Popen([str(paths[0]), "serve"], **kwargs)
            _record_spawn(kind, getattr(proc, "pid", None), Path(paths[0]).name)
        elif kind == "lmstudio":
            lms = _lmstudio_paths()
            if lms["cli"]:
                # `lms server start` is a short-lived bootstrapper; recording
                # its pid is harmless (a dead pid no-ops at shutdown).
                proc = subprocess.Popen([lms["cli"], "server", "start"], **kwargs)
                _record_spawn(kind, getattr(proc, "pid", None), Path(lms["cli"]).name)
            elif lms["app"]:
                proc = subprocess.Popen([lms["app"]], **gui_kwargs)
                _record_spawn(kind, getattr(proc, "pid", None), Path(lms["app"]).name)
            else:
                return {"ok": False, "detail": "LM Studio is not installed",
                        "models": []}
        else:
            return {"ok": False, "detail": f"can't auto-start {kind}",
                    "models": []}
    except OSError as e:
        return {"ok": False, "detail": f"launch failed: {e}", "models": []}

    import httpx
    deadline = _time.monotonic() + wait_s
    while _time.monotonic() < deadline:
        try:
            with httpx.Client(timeout=httpx.Timeout(2.0, connect=0.5),
                              transport=transport) as client:
                resp = client.get(f"{probe['base_url']}/models")
            if resp.status_code == 200:
                models = sorted(m.get("id", "")
                                for m in resp.json().get("data", [])
                                if isinstance(m, dict) and m.get("id"))
                return {"ok": True, "detail": "running", "models": models}
        except Exception:  # noqa: BLE001 - still starting up
            pass
        _time.sleep(0.7)
    return {"ok": False,
            "detail": f"started, but no answer on {probe['base_url']} after "
                      f"{int(wait_s)}s — open the app and check its server",
            "models": []}


def warm_model(base_url: str, model: str, transport=None) -> dict:
    """Pre-load ('spin up') one model into memory so the first real call is
    instant. Ollama gets its native empty-generate load; everything else gets
    a one-token completion. User-initiated only — this occupies VRAM."""
    import time as _time

    import httpx
    base = base_url.rstrip("/")
    start = _time.monotonic()
    try:
        with httpx.Client(timeout=httpx.Timeout(300.0, connect=2.0),
                          transport=transport) as client:
            if ":11434" in base:
                # Native load: empty prompt returns as soon as the model is up.
                resp = client.post(base.removesuffix("/v1") + "/api/generate",
                                   json={"model": model, "prompt": "",
                                         "keep_alive": "15m"})
            else:
                resp = client.post(f"{base}/chat/completions",
                                   json={"model": model, "max_tokens": 1,
                                         "messages": [{"role": "user",
                                                       "content": "Hi"}]})
        ok = resp.status_code == 200
        return {"ok": ok, "seconds": round(_time.monotonic() - start, 1),
                "detail": "loaded" if ok else f"HTTP {resp.status_code}"}
    except Exception as e:  # noqa: BLE001 - report, never crash a warmup
        return {"ok": False, "seconds": round(_time.monotonic() - start, 1),
                "detail": str(e)[:200]}


def adopt_local_server(con, base_url: str, models: list[str],
                       model: str = "") -> dict:
    """Point the openai_compat provider at a detected server, fill in its
    models, pick sane defaults, and make it the active backend. Returns the
    saved config."""
    import json as _json
    cfg = ai.provider_config(con, "openai_compat")
    cfg["base_url"] = base_url.strip()
    cfg["api_key"] = ""
    cfg["budget_mode"] = "none"
    merged = list(dict.fromkeys([m for m in (models or []) if m]))
    if merged:
        cfg["models"] = merged
    default = model.strip() if model.strip() in (cfg.get("models") or []) \
        else ((cfg.get("models") or [""])[0])
    for key in ("scan_model", "prose_model", "utility_model"):
        if default and cfg.get(key) not in (cfg.get("models") or []):
            cfg[key] = default
    db.set_setting(con, "provider_openai_compat", _json.dumps(cfg))
    db.set_setting(con, "ai_provider", "openai_compat")
    return cfg
