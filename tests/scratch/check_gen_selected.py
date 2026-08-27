import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
r = c.get("/world/1/wiki")
print("wiki:", r.status_code)
checks = len(re.findall(r'class="gen-check', r.text))
print("entity checkboxes:", checks)
assert checks > 0
assert "Generate articles for selected" in r.text
assert "select all stubs" in r.text
assert r.text.find("</form>") < r.text.find("Plot threads") or "Plot threads" not in r.text
stubs = len(re.findall(r'data-stub="1"', r.text))
print("marked as stubs:", stubs)
print("OK")
