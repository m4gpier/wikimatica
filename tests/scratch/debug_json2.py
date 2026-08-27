import inspect
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wikimatica.ai as ca

s = '{"a": "line1\nline2"}'
try:
    print("plain strict=False:", json.loads(s, strict=False))
except Exception as e:
    print("plain strict=False FAILED:", e)

print("strict=False in extractor source:", "strict=False" in inspect.getsource(ca._extract_json))
print("extractor result:", ca._extract_json(s))
