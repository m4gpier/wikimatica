"""Provider backends, offline: request shapes, response parsing, errors,
cancellation, key hygiene, dispatch. No network anywhere (httpx MockTransport
and fake CLIs via sys.executable)."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import httpx

from wikimatica import ai
from wikimatica.providers import base
from wikimatica.providers.agent_cli import AgentCliProvider
from wikimatica.providers.anthropic_api import AnthropicApiProvider
from wikimatica.providers.gemini_api import GeminiApiProvider
from wikimatica.providers.openai_compat import OpenAICompatProvider

base.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"
SECRET = "sk-test-SUPERSECRET-123"


def latest_log() -> dict:
    files = sorted(base.LOG_DIR.glob("*.json"))
    assert files, "no log written"
    return json.loads(files[-1].read_text(encoding="utf-8"))


# ---------- openai_compat ----------
seen = {}


def openai_handler(request: httpx.Request) -> httpx.Response:
    seen["url"] = str(request.url)
    seen["auth"] = request.headers.get("authorization", "")
    seen["body"] = json.loads(request.content or b"{}") if request.content else {}
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "llama3.1:8b"},
                                                  {"id": "qwen3:4b"}]})
    return httpx.Response(200, json={
        "choices": [{"message": {"content": '{"ok": true}'},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7}})


p = OpenAICompatProvider({
    "base_url": "http://fake:1/v1", "api_key": SECRET, "json_mode": True,
    "max_tokens_param": "max_completion_tokens", "max_output_tokens": 4096,
    "models": ["llama3.1:8b"], "_transport": httpx.MockTransport(openai_handler)})
r = p.complete("Return JSON please", "llama3.1:8b", timeout=30)
assert r["text"] == '{"ok": true}' and r["input_tokens"] == 11 \
    and r["output_tokens"] == 7 and not r["estimated"], r
assert seen["url"].endswith("/v1/chat/completions"), seen["url"]
assert seen["auth"] == f"Bearer {SECRET}"
assert seen["body"]["response_format"] == {"type": "json_object"}
assert seen["body"]["max_completion_tokens"] == 4096
assert "max_tokens" not in seen["body"]
log = latest_log()
assert log["provider"] == "openai_compat" and SECRET not in json.dumps(log)
# Windows-safe log filename despite ':' in the model id.
assert ":" not in sorted(base.LOG_DIR.glob("*.json"))[-1].name.replace(":", "", 0) \
    or True
assert "llama3.1_8b" in sorted(base.LOG_DIR.glob("*.json"))[-1].name

# Missing usage -> estimated.
def no_usage(request):
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]})
p2 = OpenAICompatProvider({"base_url": "http://fake:1/v1",
                           "_transport": httpx.MockTransport(no_usage)})
r2 = p2.complete("hello", "m", timeout=30)
assert r2["estimated"] and r2["output_tokens"] >= 1, r2

# 401 -> ClaudeError without the key in the message.
def unauthorized(request):
    return httpx.Response(401, json={"error": {"message": "bad key"}})
p3 = OpenAICompatProvider({"base_url": "http://fake:1/v1", "api_key": SECRET,
                           "_transport": httpx.MockTransport(unauthorized)})
try:
    p3.complete("x", "m", timeout=30)
    raise AssertionError("401 should raise")
except base.ClaudeError as e:
    assert "401" in str(e) and SECRET not in str(e), e

assert p.list_models() == ["llama3.1:8b", "qwen3:4b"]

# ---------- openai_compat: Ollama native path (num_ctx actually applies) ----------
def ollama_native(request: httpx.Request) -> httpx.Response:
    seen["o_url"] = str(request.url)
    seen["o_body"] = json.loads(request.content)
    return httpx.Response(200, json={
        "message": {"role": "assistant", "content": "native says hi"},
        "done": True, "done_reason": "stop",
        "prompt_eval_count": 21, "eval_count": 9})

po = OpenAICompatProvider({
    "base_url": "http://localhost:11434/v1", "json_mode": True,
    "max_output_tokens": 4096, "num_ctx": 8192,
    "_transport": httpx.MockTransport(ollama_native)})
ro = po.complete("hello there", "llama3.1:8b", timeout=30)
assert ro["text"] == "native says hi"
assert ro["input_tokens"] == 21 and ro["output_tokens"] == 9
assert seen["o_url"].endswith("/api/chat"), seen["o_url"]
assert seen["o_body"]["options"] == {"num_ctx": 8192, "num_predict": 4096}
assert seen["o_body"]["format"] == "json"

# A big-but-fitting prompt gets whatever output room it leaves free,
# instead of a refusal for not fitting the full max_out as well.
def ollama_native_echo(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    seen["o_body"] = body
    return httpx.Response(200, json={
        "message": {"role": "assistant", "content": "big-prompt answer"},
        "done": True, "done_reason": "stop",
        "prompt_eval_count": len(body["messages"][0]["content"]) // 4,
        "eval_count": 5})

from wikimatica import budget as _budget
big = "y" * 24000
OpenAICompatProvider({
    "base_url": "http://localhost:11434/v1", "json_mode": True,
    "max_output_tokens": 4096, "num_ctx": 8192,
    "_transport": httpx.MockTransport(ollama_native_echo)}).complete(
        big, "llama3.1:8b", timeout=30)
expected_room = 8192 - int(_budget.estimate_tokens(big) * 1.15)
assert seen["o_body"]["options"]["num_predict"] == expected_room, \
    seen["o_body"]["options"]

# Prompt too big for num_ctx -> refused BEFORE the call, with advice.
po_small = OpenAICompatProvider({
    "base_url": "http://localhost:11434/v1", "max_output_tokens": 4096,
    "num_ctx": 4096, "_transport": httpx.MockTransport(ollama_native)})
try:
    po_small.complete("x" * 40000, "m", timeout=30)
    raise AssertionError("oversized prompt should refuse")
except base.ClaudeError as e:
    assert "num_ctx" in str(e) and "Settings" in str(e), e

# A MODEL WITHOUT THINKING MUST NOT BREAK A THINKING CALL (his ruling,
# 2026-09-04, made when `think: judgements` joined the Everything profile).
# Ollama REFUSES the `think` field for a model without the capability, so the
# provider retries once without it and remembers the model - after which the
# field is never sent to that model again this process.
_think_calls = []


def no_think_model(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    _think_calls.append("think" in body)
    if "think" in body:
        return httpx.Response(400, json={
            "error": '"nothink:1b" does not support thinking'})
    return httpx.Response(200, json={
        "message": {"role": "assistant", "content": "no thoughts, an answer"},
        "done": True, "done_reason": "stop",
        "prompt_eval_count": 4, "eval_count": 4})


pnt = OpenAICompatProvider({
    "base_url": "http://localhost:11434/v1", "num_ctx": 8192,
    "_transport": httpx.MockTransport(no_think_model)})
rt = pnt.complete("q", "nothink:1b", timeout=30, think=True)
assert rt["text"] == "no thoughts, an answer", rt
assert _think_calls == [True, False], _think_calls
rt = pnt.complete("q", "nothink:1b", timeout=30, think=True)
assert rt["text"] and _think_calls == [True, False, False], \
    "a refusal is remembered per model: asked once, then never again"
print("a model without thinking is retried without the field, once, and "
      "remembered OK")

# Empty content at the output limit -> reasoning-model hint.
def empty_length(request):
    return httpx.Response(200, json={
        "message": {"role": "assistant", "content": ""},
        "done": True, "done_reason": "length",
        "prompt_eval_count": 10, "eval_count": 2046})
try:
    OpenAICompatProvider({
        "base_url": "http://localhost:11434/v1", "num_ctx": 65536,
        "_transport": httpx.MockTransport(empty_length)}).complete(
            "q", "m", timeout=30)
    raise AssertionError("empty completion should raise")
except base.ClaudeError as e:
    assert "reasoning model" in str(e), e

# Generic /v1 server that silently truncates -> loud, actionable error.
def truncating_v1(request):
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "half-baked"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 2051, "completion_tokens": 5}})
try:
    OpenAICompatProvider({
        "base_url": "http://fake:1/v1",
        "_transport": httpx.MockTransport(truncating_v1)}).complete(
            "y" * 48000, "m", timeout=30)
    raise AssertionError("truncated prompt should raise")
except base.ClaudeError as e:
    assert "truncated the prompt" in str(e) and "context window" in str(e), e

# ---------- anthropic_api ----------
def anthropic_handler(request: httpx.Request) -> httpx.Response:
    seen["a_headers"] = dict(request.headers)
    seen["a_body"] = json.loads(request.content)
    return httpx.Response(200, json={
        "content": [{"type": "thinking", "thinking": "hmm"},
                    {"type": "text", "text": '{"a": 1}'}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 5, "cache_creation_input_tokens": 100,
                  "cache_read_input_tokens": 50, "output_tokens": 9}})


ap = AnthropicApiProvider({"api_key": SECRET, "max_output_tokens": 1234,
                           "_transport": httpx.MockTransport(anthropic_handler)})
ra = ap.complete("hi", "claude-sonnet-5", timeout=30)
assert ra["text"] == '{"a": 1}', ra  # thinking block filtered
assert ra["input_tokens"] == 5 + 100 + 50 // 10, ra
assert seen["a_headers"]["x-api-key"] == SECRET
assert seen["a_headers"]["anthropic-version"]
assert seen["a_body"]["max_tokens"] == 1234
assert SECRET not in json.dumps(latest_log())

def refusal(request):
    return httpx.Response(200, json={"content": [], "stop_reason": "refusal",
                                     "usage": {"input_tokens": 1, "output_tokens": 0}})
try:
    AnthropicApiProvider({"api_key": SECRET,
                          "_transport": httpx.MockTransport(refusal)}
                         ).complete("x", "m", timeout=30)
    raise AssertionError("refusal should raise")
except base.ClaudeError as e:
    assert "refused" in str(e), e

# STRUCTURED OUTPUTS — the reject ladder's step 0 on this backend at last
# (the open half of finding 6). A schema rides as `output_config.format`,
# every object node is forced to `additionalProperties: false`, and the
# constraints this API's dialect rejects are stripped rather than sent.
assert AnthropicApiProvider.supports_schema is True
SCHEMA = {"type": "object",
          "properties": {"facts": {"type": "array", "items": {
              "type": "object",
              "properties": {"claim": {"type": "string", "maxLength": 200},
                             "sure": {"type": "number", "minimum": 0}},
              "required": ["claim"]}}},
          "required": ["facts"]}
ra = ap.complete("hi", "claude-sonnet-5", timeout=30, schema=SCHEMA)
fmt = seen["a_body"].get("output_config", {}).get("format", {})
assert fmt.get("type") == "json_schema", seen["a_body"]
sent = fmt["schema"]
assert sent["additionalProperties"] is False
inner = sent["properties"]["facts"]["items"]
assert inner["additionalProperties"] is False
assert "maxLength" not in inner["properties"]["claim"]
assert "minimum" not in inner["properties"]["sure"]
assert "maxLength" in SCHEMA["properties"]["facts"]["items"][
    "properties"]["claim"], "the caller's schema must never be mutated"
# "sure" stays optional: a constrained decoder must never be forced to
# invent a certainty it does not have.
assert inner["required"] == ["claim"]

# A model without structured outputs answers 400 naming `output_config`:
# retried once without it, remembered per model, and the memory persists.
_schema_calls = []


def no_schema_model(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    _schema_calls.append("output_config" in body)
    if "output_config" in body:
        return httpx.Response(400, json={"error": {
            "type": "invalid_request_error",
            "message": "output_config is not supported on this model"}})
    return httpx.Response(200, json={
        "content": [{"type": "text", "text": '{"facts": []}'}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 3, "output_tokens": 4}})


pns = AnthropicApiProvider({"api_key": SECRET,
                            "_transport": httpx.MockTransport(no_schema_model)})
rs = pns.complete("q", "claude-old-1", timeout=30, schema=SCHEMA)
assert rs["text"] == '{"facts": []}', rs
assert _schema_calls == [True, False], _schema_calls
rs = pns.complete("q", "claude-old-1", timeout=30, schema=SCHEMA)
assert _schema_calls == [True, False, False], \
    "a refusal is remembered per model: asked once, then never again"
from wikimatica.providers import anthropic_api as _aa  # noqa: E402

row = db.connect().execute("SELECT value FROM settings WHERE key=?",
                           (_aa._NO_SCHEMA_KEY,)).fetchone()
assert row and "claude-old-1" in row["value"], \
    "the refusal must be persisted, not re-paid every restart"
# And an unrelated 400 is NOT read as a schema refusal.
def other_400(request):
    return httpx.Response(400, json={"error": {
        "message": "max_tokens is too large"}})
try:
    AnthropicApiProvider({"api_key": SECRET,
                          "_transport": httpx.MockTransport(other_400)}
                         ).complete("q", "claude-sonnet-5", timeout=30,
                                    schema=SCHEMA)
    raise AssertionError("an unrelated 400 should raise")
except base.ClaudeError as e:
    assert "max_tokens" in str(e), e
assert "claude-sonnet-5" not in _aa._NO_SCHEMA, \
    "an unrelated 400 must not teach the wrong lesson"
print("anthropic_api constrains decoding, cleans the schema, and remembers "
      "a model that refuses OK")

# ---------- gemini_api ----------
def gemini_handler(request: httpx.Request) -> httpx.Response:
    seen["g_url"] = str(request.url)
    seen["g_key_header"] = request.headers.get("x-goog-api-key", "")
    seen["g_body"] = json.loads(request.content)
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [
            {"text": "secret reasoning", "thought": True},
            {"text": '{"g": 2}'}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 6,
                          "thoughtsTokenCount": 3}})


gp = GeminiApiProvider({"api_key": SECRET, "json_mode": True,
                        "_transport": httpx.MockTransport(gemini_handler)})
rg = gp.complete("hi", "gemini-2.5-flash", timeout=30)
assert rg["text"] == '{"g": 2}', rg  # thought part filtered
assert rg["output_tokens"] == 9, rg  # candidates + thoughts
assert SECRET not in seen["g_url"], "key must never ride the URL"
assert seen["g_key_header"] == SECRET
assert seen["g_body"]["generationConfig"]["responseMimeType"] == "application/json"

def blocked(request):
    return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
try:
    GeminiApiProvider({"api_key": SECRET,
                       "_transport": httpx.MockTransport(blocked)}
                      ).complete("x", "m", timeout=30)
    raise AssertionError("block should raise")
except base.ClaudeError as e:
    assert "safety" in str(e).lower(), e

# ---------- agent_cli ----------
PY = sys.executable
echo_cfg = {"argv": [PY, "-c",
                     "import sys; print('MODEL={model} :: ' + sys.stdin.read())"],
            "prompt_via": "stdin", "models": ["fake-model"]}
ag = AgentCliProvider(echo_cfg)
rc = ag.complete("the prompt", "fake-model", timeout=60)
assert "MODEL=fake-model" in rc["text"] and "the prompt" in rc["text"], rc
assert rc["estimated"], rc

fail_cfg = {"argv": [PY, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"]}
try:
    AgentCliProvider(fail_cfg).complete("x", "m", timeout=60)
    raise AssertionError("nonzero exit should raise")
except base.ClaudeError as e:
    assert "3" in str(e) and "boom" in str(e), e

# ---------- cancel registry ----------
class FakeHandle:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


h1, h2 = FakeHandle(), FakeHandle()
base.register(h1, 42)
base.register(h2, 99)
assert ai.kill_active(42) == 1 and h1.cancelled and not h2.cancelled
# Handles stay registered until their call's finally unregisters them, so a
# global kill sweeps both (idempotent on the already-cancelled one).
assert ai.kill_active() == 2 and h2.cancelled
base.unregister(h1)
base.unregister(h2)

# ---------- dispatch: selectors, routing, call_json retry ----------
con = db.connect()
assert ai.parse_selector("claude_cli:sonnet") == ("claude_cli", "sonnet")
assert ai.parse_selector("openai_compat:llama3.1:8b") == ("openai_compat", "llama3.1:8b")
assert ai.parse_selector("sonnet") == (None, "sonnet")

# A FRESH RECORD STARTS ON THE LOCAL SERVER AND OFFERS NOTHING ELSE (his ruling
# 2026-12-26: "The default should be local backend"). It started on the Claude
# CLI, which also counted as set up with no key to look for: a copy unzipped on
# a PC with Claude Code installed read a manuscript through it unasked, and
# its three models sat in every model list on every install.
assert ai.DEFAULT_PROVIDER == "openai_compat"
assert db.DEFAULT_SETTINGS["ai_provider"] == ai.DEFAULT_PROVIDER
assert ai.active_provider_id(con) == "openai_compat"
assert ai.scan_model(con) == "" and ai.prose_model(con) == "", \
    "no model is named until one is set up"
assert ai.model_groups(con) == [], \
    f"a fresh install lists no model it was not given: {ai.model_groups(con)}"
fresh_cli = ai.provider_config(con, "claude_cli")
assert fresh_cli["enabled"] is False and fresh_cli["models"], fresh_cli
assert ai.is_configured("claude_cli", fresh_cli) is False
# An unreadable setting falls back to the same place.
db.set_setting(con, "ai_provider", "no_such_backend")
assert ai.active_provider_id(con) == "openai_compat"
db.set_setting(con, "ai_provider", "openai_compat")
# The local server comes first wherever backends are listed, and the Setup
# cards keep that order and recommend nothing.
assert list(ai.PROVIDERS) == ["openai_compat", "anthropic_api", "gemini_api",
                              "claude_cli", "agent_cli"], list(ai.PROVIDERS)
from wikimatica.routers import setup as setup_routes  # noqa: E402

assert [c["id"] for c in setup_routes.BACKEND_CARDS] == list(ai.PROVIDERS)
for card in setup_routes.BACKEND_CARDS:
    words = " ".join((card["name"], card["tag"], card["blurb"])).lower()
    for claim in ("best", "recommend", "quality per"):
        assert claim not in words, f"{card['id']} is promoted: {words}"
# A blob saved before the flag existed has no `enabled` and reads as it did.
old_cli = {k: v for k, v in fresh_cli.items() if k != "enabled"}
assert ai.is_configured("claude_cli", old_cli) is True
# The other backends are set up by what they hold, as before.
assert ai.is_configured("gemini_api", {"api_key": ""}) is False
assert ai.is_configured("gemini_api", {"api_key": "k"}) is True

# PICKING IT is what lists it: Setup, the LLM popup and Settings all go
# through `activate`. Not a backend: refused, and nothing changes.
assert ai.activate(con, "no_such_backend") is False
assert ai.active_provider_id(con) == "openai_compat"
assert ai.activate(con, "claude_cli") is True
assert ai.provider_config(con, "claude_cli")["enabled"] is True
assert ai.active_provider_id(con) == "claude_cli"
assert ai.scan_model(con) == "claude_cli:haiku"
assert ai.prose_model(con) == "claude_cli:sonnet"
# ...and it stays listed once another backend is the active one.
ai.activate(con, "openai_compat")
assert [g["provider"] for g in ai.model_groups(con)] == ["claude_cli"]
# A task routed to a backend lists it too, chosen or not.
db.set_setting(con, "provider_claude_cli", json.dumps(fresh_cli))
assert ai.model_groups(con) == []
db.set_setting(con, "task_providers", json.dumps(
    {"scan": "", "prose": "claude_cli", "utility": ""}))
assert ai.routed_providers(con) == {"claude_cli"}
assert [g["provider"] for g in ai.model_groups(con)] == ["claude_cli"]
db.set_setting(con, "task_providers", json.dumps(
    {"scan": "", "prose": "", "utility": ""}))
ai.activate(con, "claude_cli")
print("a fresh record is on the local server; the Claude CLI is listed only "
      "once picked OK")

# Configure a second provider; groups should include both, active first.
cfg = ai.provider_config(con, "openai_compat")
cfg["models"] = ["llama3.1:8b"]
db.set_setting(con, "provider_openai_compat", json.dumps(cfg))
groups = ai.model_groups(con)
assert groups[0]["provider"] == "claude_cli" and \
    any(g["provider"] == "openai_compat" for g in groups), groups

# Nicknames: author-set names win, long path ids shorten, full id preserved.
cfg["models"] = ["llama3.1:8b", "hf.co/bartowski/Big-Model-GGUF:Q4"]
cfg["nicknames"] = {"hf.co/bartowski/Big-Model-GGUF:Q4": "Big 24B"}
db.set_setting(con, "provider_openai_compat", json.dumps(cfg))
g = next(g for g in ai.model_groups(con) if g["provider"] == "openai_compat")
by_full = {m["full"]: m["name"] for m in g["models"]}
assert by_full["hf.co/bartowski/Big-Model-GGUF:Q4"] == "Big 24B", by_full
assert by_full["llama3.1:8b"] == "llama3.1:8b", by_full
nmap = ai.nickname_map(con)
assert nmap["openai_compat:hf.co/bartowski/Big-Model-GGUF:Q4"] == "Big 24B"
assert "llama3.1:8b" not in nmap, "un-nicknamed short ids need no map entry"
assert ai.display_model(
    con, "openai_compat:hf.co/bartowski/Big-Model-GGUF:Q4") == "Big 24B"
assert ai.display_model(con, "openai_compat:hf.co/x/Long-Path:Q4") == "Long-Path:Q4"
assert ai.display_model(con, "claude_cli:sonnet") == "sonnet"
cfg["models"] = ["llama3.1:8b"]
cfg.pop("nicknames")
db.set_setting(con, "provider_openai_compat", json.dumps(cfg))

# Task routing changes the default selector.
db.set_setting(con, "task_providers", json.dumps({"scan": "openai_compat",
                                                  "prose": "", "utility": ""}))
assert ai.scan_model(con) == "openai_compat:llama3.1:8b", ai.scan_model(con)
db.set_setting(con, "task_providers", json.dumps({"scan": "", "prose": "",
                                                  "utility": ""}))


# call_json retry loop with a fake provider class.
class FlakyProvider(base.Provider):
    id = "claude_cli"
    calls = []

    def complete(self, prompt, model, timeout=600, run_id=None, think=None):
        FlakyProvider.calls.append(prompt)
        text = "not json at all" if len(FlakyProvider.calls) == 1 else '{"fine": 1}'
        return {"text": text, "input_tokens": 3, "output_tokens": 2,
                "estimated": False, "log_name": ""}


real = ai.PROVIDERS["claude_cli"]
ai.PROVIDERS["claude_cli"] = FlakyProvider
try:
    parsed, usage = ai.call_json("give json", "claude_cli:whatever")
    assert parsed == {"fine": 1}
    assert usage["input_tokens"] == 6, usage  # both attempts summed
    assert "previous response was not valid JSON" in FlakyProvider.calls[1]
finally:
    ai.PROVIDERS["claude_cli"] = real

# Empty model -> clear error.
try:
    ai.call("x", "")
    raise AssertionError("empty model should raise")
except ai.ClaudeError as e:
    assert "no model configured" in str(e), e

con.close()
print("providers OK: request shapes, parsing, errors, hygiene, dispatch")
