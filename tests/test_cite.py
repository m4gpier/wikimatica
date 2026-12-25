"""The citation system (wikimatica/cite.py) — one mark for any target.

A mark is a REFERENCE, and `db_next.citations` is EVIDENCE; the two share a
word and nothing else. A mark may point at a sentence, a chapter, a note, an
entity, a fact, an event, a relationship or a thread, and every one resolves
through the same contract so a surface that renders one renders all eight.

  * every kind resolves, and carries a label, an href and something to read
  * a sentence mark shows WHAT THE RECORD HANGS OFF IT — the half that makes a
    wrong citation visible without opening a chapter
  * a sentence comes with its neighbours
  * confidence is carried where it exists, ABSENT where nothing scored it
  * a mark whose target is gone says so instead of showing an empty popup
  * `mark()` is the only implementation, and `static=True` degrades to a plain
    link for the export, which has no app behind it
  * nothing user-typed reaches the page as markup
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

_TMP = Path(tempfile.mkdtemp())
import wikimatica.db as db  # noqa: E402
db.DB_PATH = _TMP / "next.db"
import wikimatica.db_next as dn  # noqa: E402
dn.DB_PATH = db.DB_PATH
import wikimatica.web as web  # noqa: E402
web.PORTRAITS_DIR = _TMP / "portraits"
import wikimatica.routers.library as lib_routes  # noqa: E402
lib_routes.MANUSCRIPTS_DIR = _TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)

from starlette.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import anchors, cite  # noqa: E402

dn.init()
con = dn.connect()
con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book One');
INSERT INTO entities (id, world_id, type, name, summary, confidence) VALUES
  (1, 1, 'character', 'Anne Liddell', 'A girl who fell down a hole.', 0.81),
  (2, 1, 'character', 'Bartholomew Hare', 'Always late.', 0.44);
INSERT INTO aliases (id, entity_id, alias) VALUES (1, 1, 'Ann');
""")
CH = ("Anne Liddell followed the hare down the hole. "
      "The hare wore a waistcoat and carried a silver watch. "
      "She was afraid of the Queen, though she never said so aloud.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 4, 'Down the Hole', ?)", (CH,))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
            "VALUES (1, 1, 7)")
con.commit()
anchors.build(con, "chapter", 1)
sids = [r["id"] for r in con.execute(
    "SELECT id FROM sentences WHERE source_id=1 ORDER BY idx")]
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES (1, 2, "
            "'The hare wore a waistcoat.', 'hare', 'wear', 'a waistcoat', 1, "
            "'canon', 0.82)")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES (2, 1, "
            "'Anne was afraid of the Queen.', 'anne', 'fear', 'the queen', 1, "
            "'provisional', 0.31)")
con.execute("INSERT INTO events (id, story_id, chapter_id, description, "
            "story_day, status, confidence) VALUES (1, 1, 1, "
            "'Anne falls down the hole.', 2, 'canon', 0.7)")
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note, "
            "overview, first_seen_chapter, status, confidence) VALUES "
            "(1, 1, 2, 'ally', 'wary companions', "
            "'Anne follows the hare despite thinking him careless.', 1, "
            "'provisional', 0.55)")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status, confidence) VALUES (1, 1, "
            "'Why is Anne afraid of the Queen?', 1, 'open', 'canon', 0.66)")
con.commit()
# Two different rows drawn from ONE sentence -- the case that makes `backs`
# worth having at all.
for kind, tid, sid in (("fact", 1, sids[1]), ("fact", 2, sids[2]),
                       ("thread", 1, sids[2]), ("event", 1, sids[0]),
                       ("relationship", 1, sids[0])):
    con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
                "source_kind, source_id, is_primary, anchor_state) "
                "VALUES (?,?,?,'chapter',1,1,'ok')", (kind, tid, sid))
con.commit()


# ------------------------------------------------- every kind resolves
targets = [("sentence", sids[1]), ("chapter", 1), ("entity", 1), ("fact", 1),
           ("event", 1), ("relationship", 1), ("thread", 1)]
for kind, tid in targets:
    d = cite.resolve(con, 1, kind, tid)
    assert d, "%s did not resolve" % kind
    assert d["glyph"] and d["kind_label"], d
    assert d.get("label"), "%s has no label to render" % kind
    assert d.get("href"), "%s has nowhere to go" % kind
    assert d.get("quote"), "%s has nothing to read" % kind
assert len({cite.glyph(k) for k in cite.KINDS}) == len(cite.KINDS), \
    "two kinds share a glyph, so the mark cannot say which it is"
print("resolve: all seven populated kinds carry label, link and content OK")

# An unknown kind is refused rather than half-rendered.
assert cite.resolve(con, 1, "nonsense", 1) is None
assert cite.resolve(con, 1, "fact", 999) is None
print("resolve: an unknown kind and a missing row both refuse OK")


# --------------------------------------- a sentence shows what hangs off it
d = cite.resolve(con, 1, "sentence", sids[2])
assert d["quote"].startswith("She was afraid of the Queen"), d["quote"]
assert d["before"], "a sentence must arrive with its neighbours"
assert d["label"] == "Ch 4 · s3", d["label"]
assert "#s3" in d["href"]
backs = {b["kind"] for b in d["backs"]}
assert backs == {"fact", "thread"}, backs
assert any("afraid of the Queen" in b["text"] for b in d["backs"])
assert any(b["glyph"] == cite.glyph("thread") for b in d["backs"])
print("sentence: neighbours, and everything the record draws from it OK")

# A sentence nothing cites still resolves -- it just backs nothing.
lone = cite.resolve(con, 1, "sentence", sids[0])
assert lone and lone["backs"], "sentence 1 backs an event and a relationship"
assert {b["kind"] for b in lone["backs"]} == {"event", "relationship"}
print("sentence: an event and a relationship are shown as backers too OK")


# ------------------------------------------------------------ confidence
assert cite.resolve(con, 1, "fact", 1)["band"] == "absolutely real"
assert cite.resolve(con, 1, "fact", 2)["status"] == "provisional"
# ABSENT, not empty: an unscored row and a distrusted one are different things.
con.execute("INSERT INTO facts (id, entity_id, statement, confidence) "
            "VALUES (3, 1, 'Unscored claim.', NULL)")
con.commit()
assert "band" not in cite.resolve(con, 1, "fact", 3), \
    "an unscored row must not be given a band"
print("confidence: carried where scored, absent where not OK")


# ------------------------------------------- a fact carries its own prose
f = cite.resolve(con, 1, "fact", 1)
assert f["source"] and "waistcoat" in f["source"]["quote"], f["source"]
assert "backs" not in f, "a fact's popup must not show the fact quoting itself"
print("fact: shows the sentence it was drawn from, and does not self-quote OK")

r = cite.resolve(con, 1, "relationship", 1)
assert r["label"] == "Anne Liddell–Bartholomew Hare", r["label"]
assert len(r["ends"]) == 2
t = cite.resolve(con, 1, "thread", 1)
assert "open" in t["meta"] and any("planted Ch 4" in m for m in t["meta"])
e = cite.resolve(con, 1, "entity", 1)
assert any("7 mentions" in m for m in e["meta"]), e["meta"]
assert any("also Ann" in m for m in e["meta"]), "aliases belong on the popup"
print("relationship, thread, entity: each says what it is OK")


# ------------------------------------------------------------- the mark
m = cite.mark(1, "sentence", 42, "Ch 4 · s3", "/world/1/chapter/1#s3")
assert 'data-cite="sentence:42"' in m and 'data-cite-world="1"' in m
assert cite.glyph("sentence") in m
assert 'href="/world/1/chapter/1#s3"' in m

weak = cite.mark(1, "sentence", 42, "Ch 4 · s3", "/x", "shares little wording")
assert "cite-weak" in weak and "shares little wording" in weak
assert "?" in weak, "a doubted mark must say so on its face"

# THE EXPORT HAS NO APP BEHIND IT (his ruling): a plain link, no behaviour.
static = cite.mark(1, "sentence", 42, "Ch 4 · s3", "/x", static=True)
assert "data-cite" not in static, "an exported mark must not try to fetch"
assert "<a " in static and 'href="/x"' in static
print("mark: one implementation, weak marks explain themselves, export degrades OK")

# Nothing user-typed reaches the page as markup.
eviltag = cite.mark(1, "entity", 1, '<script>alert(1)</script>', '"onerror="x')
assert "<script>" not in eviltag and 'onerror="x' not in eviltag
print("mark: a name is escaped, never rendered OK")
con.close()


# -------------------------------------------------------------- the route
c = TestClient(app)
got = c.get("/world/1/cite/sentence/%d.json" % sids[2]).json()
assert got["label"] == "Ch 4 · s3" and got["backs"], got
assert c.get("/world/1/cite/entity/1.json").json()["band"]
assert c.get("/world/1/cite/relationship/1.json").json()["ends"]

# A mark pointing at something that is gone SAYS so. An empty popup would read
# as "nothing to see", which is the opposite of what a dead citation means.
gone = c.get("/world/1/cite/fact/9999.json").json()
assert gone.get("gone") is True and gone["kind_label"] == "fact", gone
assert c.get("/world/1/cite/nonsense/1.json").json().get("gone") is True
assert c.get("/world/999/cite/fact/1.json").status_code == 404, \
    "an unknown world must 404 rather than answer for the first one"
print("route: one endpoint for every kind, and a dead mark says it is dead OK")

# The page renders marks, and the shell carries the behaviour that opens them.
page = c.get("/world/1/search", params={"q": "waistcoat", "do": "simple"}).text
assert 'data-cite="sentence:' in page, "results must carry citation marks"
assert "wmCiteReady" in page, "the shell must carry the popup behaviour"
assert "citepop" in page, "the shell must carry the popup styles"
print("page: marks render and the shell carries their behaviour OK")

print("\ntest_cite OK")
