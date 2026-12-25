"""First-run setup wizard: pick a backend, verify it, get a first world.
Auto-offered while the library is empty and setup was never finished;
re-runnable any time from the Library page."""
import json
import threading
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from .. import ai, db, health
from ..web import db_conn, render

router = APIRouter()

# What each backend needs, in wizard-speak. Order = display order, and it is
# `ai.PROVIDERS`' order: the local server, the two API keys, the two command
# lines. A test holds the two lists to each other. The Claude CLI was first
# here and its card said "Best quality per dollar" (2026-12-26): a card says
# what the backend is and what it needs, and recommends nothing.
BACKEND_CARDS = [
    {"id": "openai_compat", "name": "Local server (Ollama, LM Studio…)",
     "tag": "free · private · your hardware",
     "blurb": "Everything stays on your machine. Also covers OpenRouter and "
              "OpenAI in the cloud — anything with an OpenAI-compatible API.",
     "needs": "Install Ollama (ollama.com), then `ollama pull` a model — a "
              "7B+ instruct model handles extraction well. Cloud: paste base "
              "URL + key instead.",
     "quick": ["base_url", "api_key", "model"]},
    {"id": "anthropic_api", "name": "Anthropic API key",
     "tag": "pay per token",
     "blurb": "Claude models without installing anything — calls go straight "
              "to the API.",
     "needs": "Create a key at console.anthropic.com and paste it below.",
     "quick": ["api_key"]},
    {"id": "gemini_api", "name": "Google Gemini API key",
     "tag": "generous free tier",
     "blurb": "Google's models; the free tier covers a lot of scanning.",
     "needs": "Create a key at aistudio.google.com and paste it below.",
     "quick": ["api_key"]},
    {"id": "claude_cli", "name": "Claude Code CLI",
     "tag": "subscription · no API key",
     "blurb": "Uses a Claude subscription through the `claude` command.",
     "needs": "Install Claude Code (claude.com/claude-code), run it once and "
              "log in. Nothing to configure here.",
     "quick": []},
    {"id": "agent_cli", "name": "Other agent CLI",
     "tag": "Codex CLI, Gemini CLI…",
     "blurb": "Any headless CLI that reads a prompt and prints a completion, "
              "on whatever subscription it carries.",
     "needs": "Install the CLI, then pick its preset (or a custom command) in "
              "Settings → LLM backends.",
     "quick": []},
]


@router.get("/setup")
def setup_view(request: Request, step: int = 1, warming: str = "",
               reprobe: int = 0):
    with db_conn() as con:
        active = ai.active_provider_id(con)
        cfg = ai.provider_config(con, active)
        # NOT run_checks(). It probes the configured server with a
        # 15-second timeout, and this step is the FIRST thing a new user sees
        # after choosing a backend - four seconds of blank page is where they
        # decide the app is broken. The panel fetches itself, behind a bar, so
        # the answer arrives on a page that is already there.
        checks = ({"label": ai.provider_label(con, active), "ok": None,
                   "checks": [], "pending": True} if step >= 4 else None)
        n_worlds = con.execute("SELECT COUNT(*) AS n FROM worlds").fetchone()["n"]
    # The profile step's questions come from `profiles`; a wizard that could
    # not show them would be a wizard that skips the first decision.
    # `with` on a sqlite3 connection is a TRANSACTION, not a close, so this
    # opens and shuts it by hand like every other db_next caller.
    from .. import db_next, profiles
    ncon = db_next.connect()
    try:
        prof_ctx = {"intents": profiles.INTENTS, "budgets": profiles.BUDGETS,
                    "active_profile": profiles.active(ncon),
                    "by_key": {p["key"]: p for p in profiles.all_profiles()},
                    "next": "/setup?step=3", "submit_label": "Continue →"}
    finally:
        ncon.close()
    return render(request, "setup.html", step=max(1, min(5, step)), **prof_ctx,
                  cards=BACKEND_CARDS, active=active, active_cfg=cfg,
                  health=checks, n_worlds=n_worlds, warming=warming[:80],
                  labels={c["id"]: c["name"] for c in BACKEND_CARDS})


@router.get("/api/local_servers.json")
def local_servers():
    """Probe for running local AI servers (Ollama, LM Studio, llama.cpp,
    KoboldCpp) on their default ports — plus apps that are installed but not
    running, which the user can start with one click. Localhost-only."""
    running = health.detect_local_servers()
    installed = health.detect_installed({s["kind"] for s in running})
    return {"servers": running, "installed": installed}


_LLM_STATE: dict = {"at": 0.0, "data": None}


@router.get("/api/llm_state")
def llm_state(fresh: int = 0):
    """Liveness for the sidebar LLM chip: is a backend actually able to run?
    Cached for a few seconds so browsing doesn't re-probe on every page, and
    never a generation — a down local server costs one refused connection."""
    import time as time_mod

    now = time_mod.monotonic()
    if not fresh and _LLM_STATE["data"] is not None \
            and now - _LLM_STATE["at"] < 5.0:
        return _LLM_STATE["data"]
    with db_conn() as con:
        data = health.backend_state(con)
    _LLM_STATE.update(at=now, data=data)
    return data


@router.post("/api/launch_local")
def launch_local(kind: str = Form(...)):
    """User-initiated start of an installed local server (the 'open it'
    click). Blocks until it answers or times out (~25s). kind 'custom' runs
    the author's configured local_server_command instead."""
    _LLM_STATE["data"] = None   # the chip must not keep flashing after this
    if kind == "custom":
        with db_conn() as con:
            cmd = db.get_setting(con, "local_server_command")
        return health.launch_custom(cmd)
    return health.launch_local(kind)


@router.post("/setup/use_local")
def use_local(base_url: str = Form(...), model: str = Form(""),
              models_json: str = Form("[]"), warm: str = Form("")):
    """One click on a detected server: configure openai_compat with its URL
    and discovered models, pick defaults, activate it, and go verify. With
    warm set, the chosen model starts loading into memory in the background
    (explicitly user-chosen — it occupies VRAM)."""
    try:
        models = [str(m) for m in json.loads(models_json) if str(m).strip()]
    except ValueError:
        models = []
    with db_conn() as con:
        cfg = health.adopt_local_server(con, base_url, models, model)
    warming = ""
    chosen = model.strip() or (cfg.get("models") or [""])[0]
    if warm and chosen:
        threading.Thread(target=health.warm_model, args=(base_url, chosen),
                         daemon=True).start()
        warming = f"&warming={quote_plus(chosen)}"
    return RedirectResponse(f"/setup?step=4{warming}", status_code=303)


@router.get("/setup/probe.json")
def setup_probe(reprobe: int = 0):
    """Does each task model actually ANSWER? The wizard fetches this right
    after the check step renders — a backend can list a model id it then
    refuses to serve (Google keeps listing gemini-2.5-flash for keys that
    can't call it), and a config that only looks valid fails on the user's
    first real run instead of here.

    It lives behind its own request, not in the page render, because it
    spends tokens: the page stays free to load, and the verdicts are cached
    per credential so the cost is one tiny generation per model per install.
    Re-check passes reprobe=1 to spend it again."""
    with db_conn() as con:
        pid = ai.active_provider_id(con)
        cfg = ai.provider_config(con, pid)
        if pid == "claude_cli":
            cfg["max_thinking_tokens"] = db.get_setting(con, "max_thinking_tokens")
        provider = ai.PROVIDERS[pid](cfg)
        checks = health.probe_task_models(con, pid, cfg, provider,
                                          force=bool(reprobe))
    from fastapi.responses import JSONResponse
    return JSONResponse({"provider": pid, "ok": all(c["ok"] for c in checks),
                         "checks": checks})


@router.post("/setup/backend")
def setup_backend(provider: str = Form(...), base_url: str = Form(""),
                  api_key: str = Form(""), model: str = Form("")):
    """Activate the chosen backend and absorb the quick-config fields; the
    full editor stays in Settings."""
    with db_conn() as con:
        if provider not in ai.PROVIDERS:
            return RedirectResponse("/setup?step=3", status_code=303)
        # `activate`, not a bare setting: picking a backend here is what puts
        # one with no key to look for (the Claude CLI) into the model lists.
        ai.activate(con, provider)
        cfg = ai.provider_config(con, provider)
        if base_url.strip():
            cfg["base_url"] = base_url.strip()
        if api_key.strip():
            cfg["api_key"] = api_key.strip()
        if model.strip():
            models = cfg.get("models") or []
            if model.strip() not in models:
                models.append(model.strip())
            cfg["models"] = models
            for key in ("scan_model", "prose_model", "utility_model"):
                if not cfg.get(key) or cfg[key] not in models:
                    cfg[key] = model.strip()
        # A reachable server with no models configured configures itself:
        # ask it what it serves and default to the first answer.
        if provider == "openai_compat" and not [m for m in cfg.get("models") or []
                                                if m]:
            served = ai.PROVIDERS[provider](cfg).list_models() or []
            if served:
                cfg["models"] = served
                for key in ("scan_model", "prose_model", "utility_model"):
                    if cfg.get(key) not in served:
                        cfg[key] = served[0]
        db.set_setting(con, f"provider_{provider}", json.dumps(cfg))
    return RedirectResponse("/setup?step=4", status_code=303)


@router.post("/setup/finish")
def setup_finish(request: Request, action: str = Form(...)):
    """Mark setup done and dispatch to the chosen ending."""
    with db_conn() as con:
        db.set_setting(con, "setup_done", "1")
    if action == "demo":
        # Creates the demo world and lands on its scan preview. Called as a
        # plain function, not over HTTP, so the request has to be handed down:
        # if the demo folder is missing it renders a notice page and needs the
        # same page context every other route gets.
        from .library import create_demo_world
        return create_demo_world(request)
    msg = quote_plus("Setup finished — create your first world below.")
    return RedirectResponse(f"/?msg={msg}", status_code=303)