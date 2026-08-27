"""One-shot: run the fixed migrations against the live database and verify."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.init()
con = db.connect()
tl = con.execute("SELECT sql FROM sqlite_master WHERE name='token_log'").fetchone()["sql"]
print("token_log references runs_old:", "runs_old" in tl)
con.execute(
    "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
    "output_tokens, overridden_cap, created_at) VALUES (NULL, 'repair-test', 'haiku', 1, 0, 0, 0, ?)",
    (time.time(),))
con.rollback()
print("token_log insert works: True")
for r in con.execute("SELECT id, status, substr(detail, 1, 90) d FROM runs ORDER BY id"):
    print("run", r["id"], r["status"], r["d"])
