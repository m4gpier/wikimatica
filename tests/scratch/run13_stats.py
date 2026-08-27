import json
import sqlite3
from pathlib import Path

con = sqlite3.connect(Path(__file__).resolve().parent.parent / "wikimatica.db")
con.row_factory = sqlite3.Row
ev = con.execute(
    "SELECT COUNT(*) n, AVG(seconds) s, AVG(input_tokens) i, AVG(output_tokens) o "
    "FROM run_events WHERE run_id=13 AND status='ok'").fetchone()
print(f"ok events: {ev['n']}, avg {ev['s'] or 0:.0f}s, "
      f"avg in {ev['i'] or 0:.0f}, avg out {ev['o'] or 0:.0f}")
tot = {"new_entities": 0, "facts": 0, "dup_facts_skipped": 0, "threads": 0, "aliases": 0}
for r in con.execute("SELECT stats FROM run_events WHERE run_id=13"):
    s = json.loads(r["stats"] or "{}")
    for k in tot:
        tot[k] += s.get(k, 0)
print("totals:", tot)
print("open threads:", con.execute(
    "SELECT COUNT(*) n FROM threads WHERE status='open'").fetchone()["n"])
print("pending queue:", con.execute(
    "SELECT COUNT(*) n FROM entities WHERE status='pending_approval'").fetchone()["n"])
print("active entities:", con.execute(
    "SELECT COUNT(*) n FROM entities WHERE status='active'").fetchone()["n"])
