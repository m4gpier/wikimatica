import sqlite3
from pathlib import Path

con = sqlite3.connect(Path(__file__).resolve().parent.parent / "wikimatica.db")
con.row_factory = sqlite3.Row
print("entities by status:")
for r in con.execute("SELECT status, COUNT(*) n FROM entities GROUP BY status"):
    print("  ", dict(r))
print("pages:", con.execute("SELECT COUNT(*) n FROM pages").fetchone()["n"])
print("mentions rows:", con.execute("SELECT COUNT(*) n FROM mentions").fetchone()["n"])
print("facts:", con.execute("SELECT COUNT(*) n FROM facts").fetchone()["n"])
print("chapters extracted:",
      con.execute("SELECT COUNT(*) n FROM chapters WHERE last_extracted_hash IS NOT NULL").fetchone()["n"])
print("token_log by task:")
for r in con.execute("SELECT task, model, COUNT(*) calls, SUM(input_tokens) i, "
                     "SUM(output_tokens) o FROM token_log GROUP BY task, model"):
    print("  ", dict(r))
print("runs:")
for r in con.execute("SELECT id, kind, model, status, detail FROM runs ORDER BY id DESC LIMIT 3"):
    print("  ", dict(r))
print("sample active entities:")
for r in con.execute("SELECT id, name, status FROM entities WHERE status='active' LIMIT 8"):
    print("  ", dict(r))
