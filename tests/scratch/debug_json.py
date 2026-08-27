import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wikimatica.ai import _extract_json

FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
for name in ("20260822-110607-369-sonnet.json", "20260822-110709-766-sonnet.json"):
    d = json.loads((Path(__file__).resolve().parent.parent / "call_logs" / name)
                   .read_text(encoding="utf-8"))
    result = json.loads(d["stdout"])["result"]
    parsed = _extract_json(result)
    print(name, "-> parsed:", type(parsed).__name__ if parsed is not None else None)
    if parsed is None:
        text = result.strip()
        fence = FENCE.search(text)
        if fence:
            print("  (fence matched, inner len", len(fence.group(1)), ")")
            text = fence.group(1).strip()
        start = min((i for i in (text.find("{"), text.find("[")) if i != -1), default=-1)
        try:
            json.loads(text[start:], strict=False)
            print("  strict=False fine?! extractor bug elsewhere")
        except json.JSONDecodeError as e:
            print("  strict=False JSON error:", e)
            pos = e.pos
            print("  context:", repr(text[start:][max(0, pos - 150):pos + 150]))
