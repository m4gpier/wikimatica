"""One occurrence is counted once, and a scan counts as a reindex does.

`mentions.count_text` is the one rule. `extract.index_mentions` (what a scan
runs per chapter) and `mentions.reindex_world` had separate rules, so the
same passage could put an entity either side of an article cutoff.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db
from wikimatica import db_next as dn

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
dn.DB_PATH = db.DB_PATH
db.init()
dn.init()

from wikimatica import extract, mentions  # noqa: E402

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
TEXT = ("Barney Junior ran. Barney shouted at Barney Junior. Junior hid. "
        "The Church rang. the church fell silent. Mother wept. She left. "
        "Hope had hope.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'C', ?, 'h')", (TEXT,))
now = time.time()
for eid, name, status in ((1, "Barney", "canon"), (2, "Barney Junior", "canon"),
                          (3, "The Church", "canon"), (4, "Ana", "canon"),
                          (5, "Bea", "canon"), (6, "Hope", "canon"),
                          (7, "Gone", "obsolete")):
    con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
                "VALUES (?, 1, ?, 'character', ?, ?)", (eid, name, status, now))
for eid, alias, scope in ((2, "Junior", "always"), (2, "Barney", "always"),
                          (4, "Mother", "always"), (5, "Mother", "always"),
                          (4, "She", "situational"), (7, "Hope", "always")):
    con.execute("INSERT INTO aliases (entity_id, alias, scope, approved) "
                "VALUES (?, ?, ?, 1)", (eid, alias, scope))
con.commit()


def table():
    return {r["entity_id"]: r["count"] for r in con.execute(
        "SELECT entity_id, count FROM mentions WHERE chapter_id=1")}


mentions.reindex_world(con, 1)
whole = table()
extract.index_mentions(con, 1, 1)
assert table() == whole, (table(), whole)
print("a scan's count and a reindex's count are the same OK")

# 'Barney Junior' twice is Barney Junior's; the bare 'Barney' is the entity
# NAMED Barney, though Barney Junior holds it as an alias too.
assert whole[1] == 1, whole
assert whole[2] == 3, whole            # two full names and one 'Junior'
print("a name inside a longer name counts once, for the longer one OK")

assert whole[3] == 2, whole            # multi-word names ignore case
assert whole[6] == 1, whole            # 'Hope', never 'hope'; never the obsolete row
assert 7 not in whole
print("case rules hold and an obsolete entity is not counted OK")

# 'Mother' is claimed equally by two entities: nobody is credited.
assert 4 not in whole and 5 not in whole, whole
un = mentions.unresolved(con, 1)
assert un and un[0]["surface"] == "mother" and un[0]["count"] == 1, un
assert un[0]["entities"] == [4, 5], un
print("a name two entities claim equally is credited to neither, and listed OK")

# ONE APOSTROPHE. The record says "Hero's Guild" and the manuscript "Hero’s
# Guild": the name was counted nowhere, so it could never reach an article.
from wikimatica import pages, presence  # noqa: E402

con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (2, 1, 2, 'D', 'The Hero’s Guild met. Z’ker left the hero''s guild.', 'k')")
con.executemany("INSERT INTO entities (id, world_id, name, type, status, created_at) "
                "VALUES (?, 1, ?, ?, 'canon', ?)",
                ((8, "Hero's Guild", "faction", now), (9, "Z'ker", "character", now)))
con.commit()
mentions.reindex_world(con, 1)
two = {r["entity_id"]: r["count"] for r in con.execute(
    "SELECT entity_id, count FROM mentions WHERE chapter_id=2")}
assert two == {8: 2, 9: 1}, two
assert presence.in_chapter("Z’ker said no.", ["Z'ker"]) == "present"
links = pages.link_map(con, 1)
for body in ("the Hero's Guild", "the Hero’s Guild", "the Hero&#x27;s Guild"):
    out = pages.linkify_text(links, body)
    assert '/entity/8">' + body[4:] + "</a>" in out, out
assert pages.match_entities(links, "Z’ker and the hero’s guild") == {8, 9}
# "The Hero" is what one man is sometimes called, so it is not a link: it
# took the front off every "the Hero's Guild".
con.execute("INSERT INTO aliases (entity_id, alias, scope, approved) "
            "VALUES (1, 'the Hero', 'situational', 1)")
assert "/entity/1" not in pages.linkify_text(pages.link_map(con, 1), "the Hero's Guild")
# THE LONGER NAME IS THE LINK, as it is the count.
both = pages.linkify_text(links, "Barney Junior met Barney")
assert both == ('<a href="/world/1/entity/2">Barney Junior</a> met '
                '<a href="/world/1/entity/1">Barney</a>'), both
own = pages.linkify_text(links, "Barney Junior ran", exclude_id=2)
assert own == "Barney Junior ran", own
mentions.rule_name(con, 1, "Hero’s Guild", 8)
assert mentions.name_rulings(con, 1)[0] == {"hero's guild": 8}
print("a straight and a curly apostrophe are the same in a name OK")

con.close()
print("all reference-count tests passed")
