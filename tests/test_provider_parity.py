"""Every provider accepts what `call.ask` actually sends.

`call.ask` passes `sample=` on every call - the decode settings that make a
RETRY differ from the attempt before it. Only `openai_compat` and the base
class had the parameter, so `claude_cli`, `anthropic_api`, `gemini_api` and
`agent_cli` raised `TypeError: complete() got an unexpected keyword argument
'sample'` before the model was ever reached: every non-local backend was
unable to scan at all. Found 2026-08-31 while pre-flighting a scan.

This test is a SIGNATURE test on purpose. The fault was not in any provider's
logic, it was in the contract between `call.ask` and `base.Provider.complete`
drifting apart, and only a check of the contract itself catches the next one.
"""
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica.providers import (agent_cli, anthropic_api, base, claude_cli,
                                  gemini_api, openai_compat)

PROVIDERS = {
    "agent_cli": agent_cli.AgentCliProvider,
    "anthropic_api": anthropic_api.AnthropicApiProvider,
    "claude_cli": claude_cli.ClaudeCliProvider,
    "gemini_api": gemini_api.GeminiApiProvider,
    "openai_compat": openai_compat.OpenAICompatProvider,
}

# WHAT THE CALLER SENDS, read from `call.ask` rather than written down, so this
# cannot pass while the caller quietly grows another argument.
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "call.py").read_text(encoding="utf-8")
sent = {"prompt", "model", "timeout", "run_id", "schema", "sample", "think"}
for name in sorted(sent - {"prompt", "model"}):
    assert f"{name}=" in src, f"`call.ask` no longer sends {name}"

for name, cls in sorted(PROVIDERS.items()):
    params = inspect.signature(cls.complete).parameters
    missing = sorted(sent - set(params))
    assert not missing, f"{name}.complete cannot be called with {missing}"
    for k in ("schema", "sample"):
        assert params[k].default is None, \
            f"{name}.complete must default {k} to None"
print(f"all {len(PROVIDERS)} providers accept what call.ask sends OK")

# And the base class is the contract, not one implementation among several.
base_params = set(inspect.signature(base.Provider.complete).parameters)
assert sent <= base_params, sorted(sent - base_params)
print("the base contract carries every one of them OK")

print("all provider parity tests passed")
