"""Post-first-scan review: coverage, quality signals, spend, and oddities."""
import json
import sqlite3
from pathlib import Path

con = sqlite3.connect(Path(__file__).resolve().parent.parent / "wikimatica.db")
con.row_factory = sqlite3.Row
P = print

P("=== COVERAGE ===")
total = con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"]
done = con.execute("SELECT COUNT(*) n FROM chapters WHERE last_extracted_hash IS NOT NULL "
                   "AND last_extracted_hash = content_hash").fetchone()["n"]
P(f"chapters extracted: {done}/{total}")
for r in con.execute("SELECT id, kind, model, status, substr(detail,1,120) d FROM runs ORDER BY id"):
    P(f"  run {r['id']}: {r['kind']} {r['model']} {r['status']} {r['d']}")

P("\n=== RUN EVENTS (timing/failures) ===")
ev = con.execute("SELECT status, COUNT(*) n, AVG(seconds) avg_s, MAX(seconds) max_s, "
                 "SUM(input_tokens) i, SUM(output_tokens) o FROM run_events GROUP BY status").fetchall()
for r in ev:
    P(f"  {r['status']}: {r['n']} events, avg {r['avg_s'] or 0:.0f}s, max {r['max_s'] or 0:.0f}s, "
      f"tokens {r['i'] or 0:,} in / {r['o'] or 0:,} out")
for r in con.execute("SELECT label, error FROM run_events WHERE status='failed' LIMIT 10"):
    P(f"  FAILED {r['label']}: {(r['error'] or '')[:100]}")

P("\n=== ENTITIES ===")
for r in con.execute("SELECT type, status, COUNT(*) n FROM entities GROUP BY type, status ORDER BY type"):
    P(f"  {r['type']:10s} {r['status']:17s} {r['n']}")
P("pending approval:")
for r in con.execute("SELECT name, type, summary FROM entities WHERE status='pending_approval'"):
    P(f"  ? {r['name']} ({r['type']}): {(r['summary'] or '')[:70]}")

P("\n=== TOP ENTITIES BY MENTIONS ===")
for r in con.execute(
    "SELECT e.name, e.type, SUM(m.count) n, COUNT(m.chapter_id) chs FROM mentions m "
    "JOIN entities e ON m.entity_id=e.id GROUP BY e.id ORDER BY n DESC LIMIT 10"):
    P(f"  {r['n']:5d} mentions / {r['chs']:2d} chapters  {r['name']} ({r['type']})")

P("\n=== NEVER-MENTIONED ACTIVE ENTITIES (suspect aliases) ===")
for r in con.execute(
    "SELECT e.name, e.type FROM entities e LEFT JOIN mentions m ON m.entity_id=e.id "
    "WHERE e.status='active' AND m.entity_id IS NULL"):
    P(f"  0 mentions: {r['name']} ({r['type']})")

P("\n=== FACTS ===")
P("total:", con.execute("SELECT COUNT(*) n FROM facts").fetchone()["n"])
P("sample:")
for r in con.execute(
    "SELECT e.name, f.statement FROM facts f JOIN entities e ON f.entity_id=e.id "
    "ORDER BY RANDOM() LIMIT 8"):
    P(f"  [{r['name']}] {r['statement'][:90]}")

P("\n=== THREADS ===")
for r in con.execute("SELECT status, COUNT(*) n FROM threads GROUP BY status"):
    P(f"  {r['status']}: {r['n']}")
for r in con.execute("SELECT description FROM threads WHERE status='open' LIMIT 8"):
    P(f"  open: {r['description'][:90]}")

P("\n=== ALIAS SPOT CHECK (short/suspect aliases) ===")
for r in con.execute(
    "SELECT e.name, a.alias FROM aliases a JOIN entities e ON a.entity_id=e.id "
    "WHERE LENGTH(a.alias) <= 3 OR a.alias LIKE '% % % %'"):
    P(f"  suspect: {r['name']!r} alias {r['alias']!r}")

P("\n=== SPEND ===")
for r in con.execute("SELECT task, model, COUNT(*) c, SUM(input_tokens) i, SUM(output_tokens) o "
                     "FROM token_log GROUP BY task, model"):
    P(f"  {r['task']} ({r['model']}): {r['c']} calls, {r['i']:,} in / {r['o']:,} out")

P("\n=== EVENTS/RELATIONSHIPS ===")
P("events:", con.execute("SELECT COUNT(*) n FROM events").fetchone()["n"],
  "| relationships:", con.execute("SELECT COUNT(*) n FROM relationships").fetchone()["n"],
  "| pages:", con.execute("SELECT kind, COUNT(*) n FROM pages GROUP BY kind").fetchall() and
  {r["kind"]: r["n"] for r in con.execute("SELECT kind, COUNT(*) n FROM pages GROUP BY kind")})
