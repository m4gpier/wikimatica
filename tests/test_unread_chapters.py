"""An article may only know what the record has READ.

His report, 2026-09-03: *"Major Major issue, articles are including the
headers for ALL chapters even ones that haven't scanned yet."*

MEASURED ON HIS OWN RECORD THE SAME HOUR. Eight of his ninety-five chapters
had ever been read. `Henrek` "appears in" thirty-six, so his article was
outlined across THIRTY chapters nothing had opened, with the author's own
titles — "Ghaeltifts, Pope of The Avoisan Church", "Nihola's Secret" — going
into the outline prompt and out the other side as headings.

TWO FAILURES IN ONE:

  SPOILER     the article names what happens in chapters he has not scanned.
  INVENTION   a heading for a chapter with no extracted facts is a section the
              model must fill from nothing.

AND A THIRD, from the same root: the article's word target was computed from
mentions across the WHOLE book, so Henrek was asked for 1,669 words from
twenty facts in six read chapters. A model given a target it cannot reach
honestly pads to reach it. Read-scoped, the target is 584.

`mentions` is indexed over every chapter in the world whether anything has
read it — correct for a mention COUNT, wrong for anything that writes prose.
A chapter is read when something cites it: the same test `scan.deltas` uses
to decide what still needs scanning.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import matrix, pages  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',1)")
# FOUR CHAPTERS, and the last two carry titles that would be spoilers.
CHAPTERS = ((1, "A Woman Called Hope"), (2, "Welcome to Nugenesis"),
            (3, "Nihola's Secret"), (4, "The Cult Of Logos"))
for cid, title in CHAPTERS:
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "story_day) VALUES (?,1,?,?,?,?)",
                (cid, cid, title, f"Henrek is in chapter {cid}.", cid * 10))
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1,1,'Henrek','character','canon')")
# MENTIONED IN ALL FOUR, which is what the index records whether or not
# anything has read them.
for cid, _t in CHAPTERS:
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (1,?,?)", (cid, 10))
# READ IN TWO: a citation is what makes a chapter read.
for cid in (1, 2):
    con.execute("INSERT INTO sentences (id, source_kind, source_id, idx, "
                "start_char, end_char, hash) VALUES (?, 'chapter', ?, 1, 0, "
                "10, 'h')", (cid, cid))
    con.execute("INSERT INTO facts (id, entity_id, statement, status, "
                "confidence, chapter_id) VALUES (?,1,?, 'canon',0.9,?)",
                (cid, f"Henrek did something in chapter {cid}.", cid))
    con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
                "source_kind, source_id, is_primary) "
                "VALUES ('fact',?,?, 'chapter',?,1)", (cid, cid, cid))
con.commit()


# ----------------------------------------- THE OUTLINE SEES ONLY WHAT WAS READ
rows = pages.appears_in(con, 1)
seen = [r["ordinal"] for r in rows]
assert seen == [1, 2], f"an unread chapter reached the outline: {seen}"

timeline = pages.chapter_timeline(con, 1)
assert "A Woman Called Hope" in timeline and "Welcome to Nugenesis" in timeline
# THE SPOILERS. These are the author's own chapter titles for chapters nothing
# has scanned, and they were going into the prompt.
assert "Nihola's Secret" not in timeline, "a spoiler reached the outline"
assert "The Cult Of Logos" not in timeline, "a spoiler reached the outline"
print("the outline is built from the two chapters the record has read, and "
      "neither unread title reaches it OK")


# ---------------------------------------- AND SO DOES THE SECTION PLANNER
# `plan_sections` had its OWN copy of the same query, identically unscoped.
# `use_model=False` takes the arithmetic path, which is enough: the question
# is which chapters it was handed, not how it split them.
planned = pages.plan_sections(con, None, dict(con.execute(
    "SELECT * FROM entities WHERE id=1").fetchone()), [], "m",
    use_model=False)
covered = {n for s in planned for n in range(s["from"], s["to"] + 1)}
assert covered <= {1, 2}, f"the planner reached an unread chapter: {covered}"
print(f"the section planner covers only {sorted(covered)} — the read "
      "chapters OK")


# ------------------------------------- AND THE LENGTH FOLLOWS THE MATERIAL
# The third failure from the same root: a target computed over the whole book
# asks for words the read facts cannot fill, and a model reaching for them
# pads. Henrek on his record: 1,669 words from twenty facts in six chapters.
whole = con.execute(
    "SELECT COALESCE(SUM(count),0) n, COUNT(*) c FROM mentions "
    "WHERE entity_id=1").fetchone()
read = con.execute(
    "SELECT COALESCE(SUM(m.count),0) n, COUNT(*) c FROM mentions m "
    "JOIN chapters ch ON ch.id = m.chapter_id WHERE m.entity_id = 1 AND "
    "EXISTS (SELECT 1 FROM citations ct JOIN sentences sn ON sn.id=ct.sentence_id "
    "WHERE sn.source_kind='chapter' AND sn.source_id = ch.id)").fetchone()
assert (whole["c"], read["c"]) == (4, 2), (dict(whole), dict(read))
big = pages.word_target(2, whole["c"], whole["n"])
right = pages.word_target(2, read["c"], read["n"])
assert right < big, f"read-scoped {right} must be under whole-book {big}"
import inspect  # noqa: E402

src = inspect.getsource(pages.generate_prose)
assert "SELECT COALESCE(SUM(count),0) n FROM mentions WHERE entity_id=?" \
    not in src, "the word target must not count unread chapters"
assert "sized[" in src, "it reads the read-scoped counts"
print(f"the word target follows what was read: {right} words, not {big} OK")


# ------------------------------------------------- ONE QUERY, NOT THREE
# `chapter_timeline` and `plan_sections` each had their own copy, identical
# and identically unscoped. A third copy is how this comes back.
page_src = (Path(__file__).resolve().parent.parent / "wikimatica"
            / "pages.py").read_text(encoding="utf-8")
assert page_src.count("JOIN mentions m ON m.chapter_id = c.id") == 1, \
    "the read-scoped chapter query must have exactly one implementation"
print("there is one implementation of 'which chapters has this entity been "
      "read in' OK")

con.close()
print("all unread-chapter tests passed")
