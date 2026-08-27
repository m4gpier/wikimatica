"""Multi-format ingestion: .txt/.md parsing, dispatch, notes files, discovery."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ingest

tmp = Path(tempfile.mkdtemp())

# --- .md: ATX headings split chapters; wrapped lines join into paragraphs.
md = tmp / "book.md"
md.write_text(
    "# Chapter I. Down the Rabbit-Hole\n\n"
    "Alice was beginning to get very tired\nof sitting by her sister.\n\n"
    "So she was considering in her own mind.\n\n"
    "## Chapter II. The Pool of Tears\n\n"
    "Curiouser and curiouser!\n\n"
    "#### Not a chapter split\n\n"
    "Deep headings stay in the body.\n",
    encoding="utf-8")
chs = ingest.parse_manuscript(md)
assert [c.title for c in chs] == ["Down the Rabbit-Hole", "The Pool of Tears"], \
    [c.title for c in chs]
assert chs[0].paragraphs[0] == \
    "Alice was beginning to get very tired of sitting by her sister.", chs[0].paragraphs
assert len(chs[0].paragraphs) == 2, chs[0].paragraphs
assert "#### Not a chapter split" in chs[1].text, chs[1].text

# A plain md heading (no 'Chapter N') still titles the chapter.
md2 = tmp / "plain.md"
md2.write_text("# The Beginning\n\nText one.\n\n# The End\n\nText two.\n",
               encoding="utf-8")
chs = ingest.parse_manuscript(md2)
assert [c.title for c in chs] == ["The Beginning", "The End"], [c.title for c in chs]

# --- .txt: 'Chapter N' lines split; prose starting with 'Chapter 3 had...' does not.
txt = tmp / "book.txt"
txt.write_text(
    "Chapter 1 - Awakening\n\nFirst paragraph here.\n\n"
    "Chapter 3 had been kind to her, she thought,\nlooking back on it.\n\n"
    "Chapter 2: Return\n\nSecond chapter text.\n",
    encoding="utf-8")
chs = ingest.parse_manuscript(txt)
assert [c.title for c in chs] == ["Awakening", "Return"], [(c.title, c.text) for c in chs]
assert "Chapter 3 had been kind" in chs[0].text, chs[0].text

# --- Single-spaced .txt: no blank lines -> each line becomes a paragraph.
single = tmp / "single.txt"
single.write_text("\n".join(f"Line number {i} of the story." for i in range(10)) + "\n",
                  encoding="utf-8")
chs = ingest.parse_manuscript(single)
assert len(chs) == 1 and len(chs[0].paragraphs) == 10, \
    (len(chs), len(chs[0].paragraphs))

# --- cp1252 fallback: a Windows-encoded file with curly quotes parses.
cp = tmp / "legacy.txt"
cp.write_bytes("Chapter 1\n\n“Hello,” she said.\n".encode("cp1252"))
chs = ingest.parse_manuscript(cp)
assert "“Hello,” she said." in chs[0].text, chs[0].text

# --- Notes files: one chapter regardless of headings.
notes_dir = tmp / "_notes"
notes_dir.mkdir()
nf = notes_dir / "Factions.md"
nf.write_text("# The Iron Pact\n\nA mercenary alliance.\n\n# The Veil\n\nSpies.\n",
              encoding="utf-8")
chs = ingest.parse_manuscript(nf)
assert len(chs) == 1, [c.title for c in chs]
assert "# The Iron Pact" in chs[0].text and "# The Veil" in chs[0].text

# --- Dispatch errors: unsupported extension, corrupt docx -> IngestError.
bad = tmp / "book.rtf"
bad.write_text("{\\rtf1 nope}", encoding="utf-8")
try:
    ingest.parse_manuscript(bad)
    raise AssertionError("rtf should have raised")
except ingest.IngestError as e:
    assert "unsupported" in str(e), e
fake = tmp / "fake.docx"
fake.write_text("not a zip", encoding="utf-8")
try:
    ingest.parse_manuscript(fake)
    raise AssertionError("corrupt docx should have raised")
except ingest.IngestError as e:
    assert "fake.docx" in str(e), e

# --- append_note: creates, appends, sanitizes the category name.
world = tmp / "World"
world.mkdir()
p = ingest.append_note(world, "Magic: the <System>?", "Mana is finite.")
assert p.name == "Magic the System.md", p.name
p2 = ingest.append_note(world, "Magic: the <System>?", "Spells cost mana.")
assert p2 == p
body = p.read_text(encoding="utf-8")
assert body == "Mana is finite.\n\nSpells cost mana.\n", repr(body)
assert ingest.append_note(world, "///", "x").name == "General.md"

# --- Discovery: txt/md works register; _notes categories become supplemental
# 'Notes' works; underscore-prefixed and placeholder files are skipped.
root = tmp / "Discworld"
(root / "01 - Main").mkdir(parents=True)
(root / "01 - Main" / "01 - Book One.md").write_text("# Chapter 1\n\nText.\n",
                                                     encoding="utf-8")
(root / "01 - Main" / "_DROP FILES HERE.txt").write_text("placeholder",
                                                         encoding="utf-8")
(root / "02 - Extras").mkdir()
(root / "02 - Extras" / "01 - Extra.txt").write_text("Chapter 1\n\nMore text.\n",
                                                     encoding="utf-8")
ingest.append_note(root, "Lore", "The moon is a lie.")

con = db.connect()
con.execute("INSERT INTO worlds (name, source_folder) VALUES ('Discworld', ?)",
            (str(root),))
con.commit()
wid = con.execute("SELECT id FROM worlds WHERE name='Discworld'").fetchone()["id"]
added = ingest.discover_world(con, wid, root)
print("discovered:", added)
rows = [tuple(r) for r in con.execute(
    "SELECT s.name, s.timeline, w.title FROM works w JOIN stories s ON w.story_id=s.id "
    "WHERE s.world_id=?", (wid,)).fetchall()]
assert ("Main", "main", "Book One") in rows, rows
assert ("Extras", "main", "Extra") in rows, rows
assert ("Notes", "supplemental", "Lore") in rows, rows
assert not any("DROP" in r[2] for r in rows), rows

# Sync each and confirm chapters land; the notes work is exactly one chapter.
for w in con.execute(
        "SELECT w.id, w.source_path FROM works w JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=?", (wid,)).fetchall():
    ingest.sync_work(con, w["id"], Path(w["source_path"]))
n_notes = con.execute(
    "SELECT COUNT(*) AS n FROM chapters c JOIN works w ON c.work_id=w.id "
    "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? AND s.name='Notes'",
    (wid,)).fetchone()["n"]
assert n_notes == 1, n_notes

added2 = ingest.discover_world(con, wid, root)
assert added2 == [], added2

# --- The bundled demo manuscript parses into its five chapters.
demo = Path(__file__).resolve().parent.parent / "demo" \
    / "01 - Alice's Adventures in Wonderland.md"
if demo.is_file():
    chs = ingest.parse_manuscript(demo)
    assert len(chs) == 5, [c.title for c in chs]
    assert chs[0].title == "Down the Rabbit-Hole", chs[0].title
    assert all(len(c.paragraphs) > 5 for c in chs), [len(c.paragraphs) for c in chs]

print("multi-format ingestion OK")
