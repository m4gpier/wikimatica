import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from wikimatica.app import app

con = sqlite3.connect(Path(__file__).resolve().parent.parent / "wikimatica.db")
con.row_factory = sqlite3.Row
julia = con.execute("SELECT id FROM entities WHERE name='Julia' AND status='active'").fetchone()
if not julia:
    print("no active Julia in live DB")
    sys.exit(0)
c = TestClient(app)
r = c.get(f"/world/1/refine?entity_ids={julia['id']}&max_chapters=12")
print("preview:", r.status_code)
rows = len(re.findall(r'name="chapter_ids"', r.text))
print("chapters offered:", rows)
m = re.search(r"(\d+) of (\d+) chapters", r.text)
print("header:", m.group(0) if m else "missing")
assert rows == 12 and m, "density scoping not applied"
print("OK")
