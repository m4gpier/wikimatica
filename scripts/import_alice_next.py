"""Load the Alice demo into the REBUILT database, and number its sentences.

    python scripts/import_alice_next.py [--db PATH]

This exists so phase 3 is inspectable rather than only asserted: it produces
real sentences off real prose, so the splitter's behaviour on a half-dialogue
Victorian text can be looked at instead of assumed.

It touches `wikimatica-next.db` only. The live database is never opened.
"""
import argparse
import re
import sys
from pathlib import Path

# Victorian prose is full of curly quotes and a Windows console is often
# cp1252, which cannot encode them. Same guard tests/run_all.py uses.
sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wikimatica import anchors, db_next, nlp  # noqa: E402

DEMO = (Path(__file__).resolve().parent.parent / "demo"
        / "01 - Alice's Adventures in Wonderland.md")
HEADING = re.compile(r"^#\s+(.*)$", re.M)


def chapters(text: str) -> list[tuple[str, str]]:
    """(title, body) per markdown heading, in order."""
    marks = list(HEADING.finditer(text))
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.append((m.group(1).strip(), text[m.end():end].strip()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=None)
    args = ap.parse_args()

    if not DEMO.is_file():
        print(f"  demo file not found: {DEMO}")
        return 1

    path = args.db or db_next.DB_PATH
    if path.exists():
        path.unlink()
        for tail in ("-wal", "-shm"):
            side = path.with_name(path.name + tail)
            if side.exists():
                side.unlink()
    db_next.init(path)
    con = db_next.connect(path)

    con.execute("INSERT INTO worlds (name, created_at) VALUES (?,?)",
                ("Wonderland (demo)", db_next.now()))
    world = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
    con.execute("INSERT INTO stories (world_id, name) VALUES (?,?)",
                (world, "Alice's Adventures in Wonderland"))
    story = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
    con.execute("INSERT INTO works (story_id, title, source_path) VALUES (?,?,?)",
                (story, "Alice's Adventures in Wonderland", str(DEMO)))
    work = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
    con.commit()

    text = DEMO.read_text(encoding="utf-8")
    total = 0
    print(f"  {DEMO.name}")
    for ordinal, (title, body) in enumerate(chapters(text), start=1):
        con.execute(
            "INSERT INTO chapters (work_id, ordinal, title, text, content_hash)"
            " VALUES (?,?,?,?,?)",
            (work, ordinal, title, body, nlp.sentence_hash(body)))
        chapter = con.execute("SELECT last_insert_rowid() i").fetchone()["i"]
        con.commit()
        n = anchors.build(con, "chapter", chapter)
        total += n
        words = len(body.split())
        print(f"    {ordinal}. {title[:44]:<44} {words:>6} words  "
              f"{n:>4} sentences")

    print(f"\n  {total} sentences numbered, splitter {db_next.SPLITTER_VERSION}")

    # A few real ones, so the splitting can be judged rather than trusted.
    print("\n  Sample - chapter 1, sentences 1-3:")
    for row in con.execute(
            "SELECT id, idx FROM sentences WHERE source_kind='chapter' AND "
            "source_id=1 AND idx<=3 ORDER BY idx"):
        body = anchors.text_of(con, row["id"]).replace("\n", " ")
        print(f"    [{row['idx']}] {body[:100]}"
              f"{'...' if len(body) > 100 else ''}")

    print("\n  Sample - the longest and shortest sentence in chapter 1:")
    rows = con.execute(
        "SELECT id, idx, end_char-start_char AS n FROM sentences "
        "WHERE source_kind='chapter' AND source_id=1 ORDER BY n").fetchall()
    for row in (rows[0], rows[-1]):
        body = anchors.text_of(con, row["id"]).replace("\n", " ")
        print(f"    [{row['idx']}] {row['n']} chars: {body[:120]}"
              f"{'...' if len(body) > 120 else ''}")

    con.close()
    print(f"\n  Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
