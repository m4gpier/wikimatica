"""Research dump: Pinklia's current wiki state + where she appears in the text."""
import sqlite3
from pathlib import Path

con = sqlite3.connect(Path(__file__).resolve().parent.parent / "wikimatica.db")
con.row_factory = sqlite3.Row

e = con.execute("SELECT * FROM entities WHERE name='Pinklia'").fetchone()
print("=== ENTITY ===")
print(dict(e) if e else "NOT FOUND")
if e:
    eid = e["id"]
    print("aliases:", [r["alias"] for r in con.execute(
        "SELECT alias FROM aliases WHERE entity_id=?", (eid,))])
    print("notes:", [dict(r) for r in con.execute(
        "SELECT type, body FROM notes WHERE target_kind='entity' AND target_id=?", (eid,))])
    print("\n=== FACTS ===")
    for f in con.execute(
        "SELECT f.statement, c.ordinal FROM facts f LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE f.entity_id=? AND f.status='canon' ORDER BY c.ordinal", (eid,)):
        print(f"  (Ch {f['ordinal']}) {f['statement']}")
    print("\n=== RELATIONSHIPS ===")
    for r in con.execute(
        "SELECT ea.name a, eb.name b, r.type, r.note FROM relationships r "
        "JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
        "WHERE r.entity_a=? OR r.entity_b=?", (eid, eid)):
        print(f"  {r['a']} - {r['b']}: {r['type']} {r['note'] or ''}")
    print("\n=== PAGE (kind) ===")
    p = con.execute("SELECT kind, model, length(html) n FROM pages WHERE entity_id=?",
                    (eid,)).fetchone()
    print(dict(p) if p else "no page")

print("\n=== CHAPTERS MENTIONING 'Pinklia' (text scan) ===")
for ch in con.execute("SELECT ordinal, title, text FROM chapters ORDER BY ordinal"):
    n = ch["text"].count("Pinklia")
    if n:
        print(f"  Ch {ch['ordinal']} '{ch['title']}': {n}x")

print("\n=== JULIA facts Ch 33+ (possible Pinklia contamination) ===")
j = con.execute("SELECT id FROM entities WHERE name='Julia'").fetchone()
if j:
    for f in con.execute(
        "SELECT f.statement, c.ordinal FROM facts f LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE f.entity_id=? AND f.status='canon' AND c.ordinal >= 33 ORDER BY c.ordinal",
        (j["id"],)):
        print(f"  (Ch {f['ordinal']}) {f['statement']}")
    print("julia aliases:", [r["alias"] for r in con.execute(
        "SELECT alias FROM aliases WHERE entity_id=?", (j["id"],))])
