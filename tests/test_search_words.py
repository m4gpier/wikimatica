"""P7, plan 12.1: search synonyms, query expansion, and mechanical ranking.

`search_terms` was declared in the schema on the day the rebuild started and
NOTHING ever wrote it or read it — the fifth table in this class of defect,
after `citations.role`, the contradiction flag kind, `run_id` and
`uncontradicted`. This pins the whole path: the shipped list reaches the
table, a query expands through it, the expansion is reported rather than
silent, and the ranking can say why a hit is where it is.

WHAT MEASURING CHANGED (on a copy of his own record, 2026-09-03):

  - Exact-string matching was useless. `what skills does Utarou have` expanded
    to NOTHING because the table said `skill`, and `where does Utarou live` to
    nothing because it said `lives`. Ordinary inflections are matched now.
  - Expansion ALONE makes search worse. It took those two questions from 25
    and 23 candidates to 144 and 116 — it finds the answer and buries it. The
    ranking half of 12.1 is not optional, and the weights below exist so a
    word he TYPED outranks a word the table added.
  - `pred` carries no meaning on real prose: 39 `have` and 36 `be` out of 142.
    So "predicate match through the S/P/O structure" is scored on the OBJECT.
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

from wikimatica import retrieval, search, searchterms  # noqa: E402

con = db.connect()


# ------------------------------------------------ THE SHIPPED LIST IS REAL
made = searchterms.seed(con)
assert made == len(searchterms.DEFAULTS) > 20, made
assert searchterms.seed(con) == 0, "seeding twice must add nothing"
table = searchterms.load(con, 1)
assert set(table) == set(searchterms.DEFAULTS)
assert "age" in table and "years old" in table["age"]
print(f"the shipped list seeds {made} concepts, once, and loads back OK")


# --------------------------------------- A WORLD'S OWN WORDS OUTRANK THEM
con.execute("INSERT INTO search_terms (world_id, concept, words) "
            "VALUES (1, 'age', 'age|summers|name-day')")
con.commit()
mine = searchterms.load(con, 1)
# REPLACES, does not extend: "in my book `home` means the estate" has to be
# sayable, and a table that could only add words could not say it.
assert mine["age"] == ["age", "summers", "name-day"], mine["age"]
assert searchterms.load(con, 2)["age"] == list(searchterms.DEFAULTS["age"]), \
    "another world still has the shipped words"
# An emptied row is how a concept is switched OFF for one world.
con.execute("UPDATE search_terms SET words='' WHERE world_id=1 AND concept='age'")
con.commit()
assert "age" not in searchterms.load(con, 1)
con.execute("DELETE FROM search_terms WHERE world_id=1")
con.commit()
print("a world's own row replaces the shipped one, and an empty one switches "
      "the concept off OK")


# -------------------------------------------------- ORDINARY INFLECTIONS
# The defect the first draft shipped with, found by measuring rather than by
# reading: a synonym table that a plural defeats is one nobody can maintain.
assert "skill" in searchterms.forms("skills")
assert "live" in searchterms.forms("lives")
assert "die" in searchterms.forms("died")
assert "carry" in searchterms.forms("carries")
# And it stops well short of a real stemmer: over-stemming links words that
# have nothing to do with each other.
assert searchterms.forms("as") == ["as"], "too short to strip"
assert "s" not in searchterms.forms("is")
# BOTH SIDES ARE REDUCED, which is what makes one form in the table enough:
# the index keys the reduced form and a lookup reduces before asking. The
# table says `skill` and nothing in it says `skills`.
idx = searchterms.index(searchterms.DEFAULTS)
assert "skill" in idx and "magic" in idx["skill"]
assert [g for g in searchterms.expand(["skills"], searchterms.DEFAULTS)], \
    "a plural the table does not contain still reaches its group"
assert "magic" in searchterms.expand(["skills"], searchterms.DEFAULTS)[0]
print("plurals and past tenses reach their own group, and short words are "
      "left alone OK")


# ------------------------------------------------------- NUMBERS BOTH WAYS
assert searchterms.number_forms("17") == ["seventeen"]
assert "17" in searchterms.number_forms("seventeen")
assert searchterms.number_forms("twenty-one") == ["21"]
assert searchterms.number_forms("Timothy") == []
print("a number is searched in both the forms a manuscript writes it OK")


# ------------------------------------------------- EXPANSION IS ADDITIVE
q = retrieval.expand(retrieval.parse("how old is Timothy"),
                     searchterms.DEFAULTS)
assert "old" in q.expansions, q.expansions
group = [g for g in q.or_groups if g[0].lower() == "old"][0]
assert group[0] == "old", "the word he typed leads its own group"
assert len(group) > 3
expr = retrieval.fts_expr(q)
assert '"old"' in expr and '"born"' in expr
# A STOPWORD NEVER REACHES THE INDEX. `from` is an honest word for `home` and
# a hopeless search term — it is in nine sentences in ten.
q2 = retrieval.expand(retrieval.parse("home"), searchterms.DEFAULTS)
assert "from" not in " ".join(q2.expansions.get("home", [])), q2.expansions
# AND NOTHING IS EVER LOST. Whatever he typed is still searched.
plain = retrieval.parse("how old is Timothy")
assert set(plain.terms) <= set(q.terms) | {g[0] for g in q.or_groups}
print("an expansion leads with the word he typed, drops stopwords, and never "
      "removes a term OK")


# ---------------------------------------------- HYPHENS ARE PART OF A WORD
search._rebuild(con)
sql = con.execute("SELECT sql FROM sqlite_master WHERE name='fts_facts'"
                  ).fetchone()["sql"]
assert "tokenchars" in sql, "the tokenizer must keep hyphens"
# AND AN OLD INDEX IS REPLACED, not left to go on splitting them forever.
con.execute("DROP TABLE fts_facts")
con.execute("CREATE VIRTUAL TABLE fts_facts USING fts5(statement, "
            "content='facts', content_rowid='id')")
con.commit()
assert search._retokenize(con) == 1, "an index on the old tokenizer is dropped"
assert search._retokenize(con) == 0, "and only once"
search._rebuild(con)
assert "tokenchars" in con.execute(
    "SELECT sql FROM sqlite_master WHERE name='fts_facts'").fetchone()["sql"]
print("hyphenated names index whole, and an index built the old way is "
      "rebuilt rather than left OK")


# -------------------------------------- RANKING SAYS WHY, AND IT ADDS UP
hit = {"kind": "fact", "text": "Timothy is a peasant from Starton.",
       "pred": "be", "obj": "a peasant from starton", "entity_id": 7,
       "confidence": 0.8, "band": "absolutely real", "status": "canon",
       "chapter_id": 3, "sources": 3}
kw = {"typed": {"timothy", "starton"}, "added": {"village", "hometown"}}
got = dict(retrieval.signals(hit, anchored={7: "Timothy"}, **kw))
assert "typed word" in got, got
assert "in the claim" in got, "the query word is in the OBJECT, not incidental"
assert "3 sources" in got and "ruled on" in got
assert abs(retrieval.rank(hit, anchored={7: "Timothy"}, **kw)
           - sum(got.values())) < 1e-9, "the score IS the reasons"
# A HIT THAT ONLY MATCHED A SYNONYM SCORES LESS THAN ONE HE TYPED, and the
# two are never both paid: a word cannot earn the typed weight and the
# synonym weight at once.
only_added = dict(hit, text="Starton is a small village.",
                  obj="a small village", entity_id=None)
a = dict(retrieval.signals(only_added, **{"typed": {"timothy"},
                                          "added": {"village"}}))
assert "related word" in a and "typed word" not in a
assert a["related word"] < got["typed word"]
assert retrieval.W_CONCEPT < retrieval.W_TYPED
print("a hit carries the arithmetic of its own rank, a typed word outranks a "
      "synonym, and the two are never both paid OK")


# --------------------------------------------- AND THE SCREEN SAYS ALL OF IT
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'W',1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1,1,1,'One','Timothy is a peasant from Starton.')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1,1,'Timothy','character','canon')")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "status, confidence, chapter_id) VALUES "
            "(1,1,'Timothy is a peasant from Starton.','timothy','be',"
            "'a peasant from starton','canon',0.9,1)")
con.commit()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
page = c.get("/world/1/search", params={"q": "where does Timothy live"}).text
assert "Also searched" in page, "an expansion he did not type must be named"
assert "Search words" in page, "and the words must be reachable from it"
assert 'title="Ranked on:' in page, "every hit says why it ranked"

words = c.get("/world/1/search/words")
assert words.status_code == 200
wbody = words.text
assert f"{len(searchterms.DEFAULTS)} concepts" in wbody
assert "age" in wbody and "years old" in wbody
# ONE NAME PER DESTINATION: the link on the search page and this page's own
# title are the same words (his UI rules, 2026-09-03).
assert "<h1>Search words" in wbody

r = c.post("/world/1/search/words",
           data={"concept": "legacy skill", "words": "legacy, skill, inherited"})
assert r.status_code == 303, r.status_code
assert searchterms.load(con, 1)["legacy skill"] == \
    ["legacy", "skill", "inherited"], "a comma-separated box is three words"
after = c.get("/world/1/search/words").text
assert ">User</span>" in after, "and the row says the words are his"
r = c.post("/world/1/search/words/reset", data={"concept": "legacy skill"})
assert r.status_code == 303
assert "legacy skill" not in searchterms.load(con, 1)
print("the search page names what it also searched and links to the words; "
      "the words screen saves, marks and resets one concept OK")

con.close()
print("all search-words tests passed")
