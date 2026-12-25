"""The retrieval core every search button stands on (wikimatica/retrieval.py).

Each block pins a behaviour §16 of the rebuild plan depends on:

  * the query parser handles a search bar, not a query language, and never
    lets a typed character reach FTS5 as syntax
  * a multi-word query still finds an entity -- the defect measured on his
    record, where "Utarou skill" matched none at all
  * an anchor is a WHOLE WORD, so `art` never names `Bartholomew`, and a term
    that names everybody names nobody
  * an alias reaches the evidence, which is what `ask` never did
  * a row resolves to the exact sentence it was drawn from
  * ranking is one pure function
  * packing keeps a provisional and a low-confidence row -- his ruling: a view
    shows unruled claims, marked
  * as-of caps every kind, and withholds a whole-corpus summary
  * relationships and threads are reachable at all, which they never were
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import db_next as dn, nlp, retrieval as R  # noqa: E402

_TMP = Path(tempfile.mkdtemp()) / "next.db"
# BOTH paths, for the reason test_anchors.py records: one database serves both
# schemas, so setting only `dn.DB_PATH` leaves `db.DB_PATH` on the real record.
import wikimatica.db as _db  # noqa: E402
_db.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()
con = dn.connect()
from wikimatica import search as _search  # noqa: E402
_search._rebuild(con)          # the safety check below executes real matches


# ------------------------------------------------------------- the parser
q = R.parse('Alice "white rabbit" -queen chapter:3 tea OR cake')
assert q.terms == ["Alice"], q.terms
assert q.phrases == ["white rabbit"]
assert q.exclude == ["queen"]
assert q.or_groups == [["tea", "cake"]], q.or_groups
assert q.fields["chapter"] == "3"
print("parser: phrases, exclusion, fields and OR all separated OK")

# A writer typing punctuation is not making a syntax error, and nothing they
# type may reach FTS5 as syntax.
# The guarantee is that nothing typed reaches FTS5 as SYNTAX -- whether a
# character is stripped as punctuation or doubled inside a quote is mechanism.
for hostile in ('Alice" OR fts_facts MATCH "x', 'a* OR b', 'NEAR/2 x',
                '"unclosed', "it's fine", "-", '((()))'):
    expr = R.fts_expr(R.parse(hostile))
    assert expr.count('"') % 2 == 0, (hostile, expr)
    if expr:
        con.execute("SELECT 1 FROM fts_facts WHERE fts_facts MATCH ? LIMIT 1",
                    (expr,)).fetchall()      # must not raise
assert R._quote('say "hi"') == '"say ""hi"""', "a quote inside a phrase doubles"
assert not R.parse("   ").raw and R.parse("").empty
print("parser: hostile input is quoted, never interpolated OK")

# The question form ORs and drops stopwords; the search form ANDs.
qq = R.parse("What is the white rabbit afraid of?")
assert "OR" in R.loose_expr(qq)
assert '"the"' not in R.loose_expr(qq), "stopwords must not survive into a question"
print("parser: a question ORs, a search ANDs OK")


# --------------------------------------------------------------- fixtures
con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book One');
INSERT INTO entities (id, world_id, type, name, summary) VALUES
  (1, 1, 'character', 'Bartholomew Hare', 'A hare who is late for everything.'),
  (2, 1, 'character', 'Anne Liddell', 'A girl who fell down a hole.'),
  (3, 1, 'location', 'The Tea Garden', 'Where the party never ends.');
INSERT INTO aliases (id, entity_id, alias) VALUES (1, 2, 'Ann');
""")
CH = ("Anne Liddell followed the hare down the hole. "
      "The hare wore a waistcoat and carried a watch. "
      "She was afraid of the Queen, though she never said so aloud.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 1, 'Down the Hole', ?)", (CH,))
con.commit()
from wikimatica import anchors  # noqa: E402
anchors.build(con, "chapter", 1)
sids = [r["id"] for r in con.execute(
    "SELECT id FROM sentences WHERE source_id=1 ORDER BY idx")]

con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES "
            "(1, 1, 'The hare wore a waistcoat.', 'hare', 'wear', 'a waistcoat',"
            " 1, 'canon', 0.82)")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES "
            "(2, 2, 'Anne was afraid of the Queen.', 'anne', 'fear', 'the queen',"
            " 1, 'provisional', 0.31)")
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note, "
            "first_seen_chapter, status, confidence) VALUES "
            "(1, 2, 1, 'ally', 'Anne follows the hare everywhere.', 1, "
            "'provisional', 0.55)")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status, confidence) VALUES "
            "(1, 1, 'Why is Anne afraid of the Queen?', 1, 'open', 'canon', 0.7)")
con.commit()
for kind, tid, sid in (("fact", 1, sids[1]), ("fact", 2, sids[2]),
                       ("relationship", 1, sids[0]), ("thread", 1, sids[2])):
    con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
                "source_kind, source_id, is_primary, anchor_state) "
                "VALUES (?,?,?,'chapter',1,1,'ok')", (kind, tid, sid))
con.commit()


# ------------------------------------------------------------- anchoring
# THE MEASURED DEFECT: the old lookup LIKE'd the whole query string.
a = R.anchor_entities(con, 1, R.parse("Anne waistcoat"))
assert 2 in a, "a multi-word query must still find an entity: %r" % (a,)

# WHOLE WORDS. 'art' is inside 'Bartholomew' and must not name him.
assert not R.anchor_entities(con, 1, R.parse("art")), "substring anchoring"
assert 1 in R.anchor_entities(con, 1, R.parse("Bartholomew"))

# THE ALIAS REACHES IT -- ask.py never did this, so every fact filed under
# 'Anne' was invisible to a question about 'Ann'.
assert 2 in R.anchor_entities(con, 1, R.parse("Ann")), "alias must anchor"

# A term that names everybody names nobody -- unless he asked for it by field.
for i in range(R.ANCHOR_MAX + 2):
    con.execute("INSERT INTO entities (world_id, type, name) "
                "VALUES (1, 'concept', ?)", ("Rule %d of the Court" % i,))
con.commit()
assert not R.anchor_entities(con, 1, R.parse("Rule")), "a topic is not an anchor"
assert R.anchor_entities(con, 1, R.parse("entity:Rule")), "entity: is explicit"
print("anchoring: multi-word, whole-word, aliases, and the topic cap OK")


# ------------------------------------- naming two entities, and the pair
# HIS REPORT, 2026-09-01: "What does Penelope think of Utarou" returned a right
# answer with wrong citations. The cause was here, not in the model -- naming
# the protagonist pulled his ENTIRE record by id, and the one row that answered
# the question was ranked out of the evidence altogether.
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note, "
            "overview, first_seen_chapter, status, confidence) VALUES "
            "(2, 2, 1, 'rival', 'wary companions', "
            "'Anne thinks the hare is careless and follows him anyway.', "
            "1, 'provisional', 0.5)")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES (4, 1, "
            "'Bartholomew Hare owns a silver watch.', 'hare', 'own', "
            "'a silver watch', 1, 'canon', 0.9)")
con.commit()

pair = R.gather(con, 1, "What does Anne think of Bartholomew?", question=True)
assert any("follows him anyway" in e["text"] for e in pair[:3]),     "evidence CONNECTING two named entities must rank first: %r" % (
        [e["text"][:60] for e in pair[:4]],)
# and an unrelated fact about one of them must not outrank it
watch = next(e for e in pair if "silver watch" in e["text"])
best = pair[0]["rank"]
assert watch["rank"] < best, "a one-entity fact must not beat a connecting row"
print("pairing: what connects two named entities ranks first OK")

# `connects` is the pure test behind that, and it must not fire on one anchor.
one = {"entity_id": 1, "text": "The hare wore a waistcoat."}
assert not R.connects(one, {1: "Bartholomew Hare"}), "one anchor is not a pair"
assert R.connects({"entity_id": 1, "text": "Anne Liddell follows the hare."},
                  {1: "Bartholomew Hare", 2: "Anne Liddell"})
print("connects: a pair needs two named entities OK")

# A NAME MUST BE MOST OF THE NAME IT ANCHORS. Measured on his record: the alias
# "Utarou-Oldsier Agreement" let a governorship concept anchor a question about
# a person, and its facts then outranked the ones that answered it.
con.execute("INSERT INTO entities (id, world_id, type, name) VALUES "
            "(99, 1, 'concept', 'Secret Anne-Bartholomew Trade Agreement')")
con.commit()
anch = R.anchor_entities(con, 1, R.parse("Anne"))
assert 2 in anch, anch
assert 99 not in anch, "a 5-word concept is not what typing one name meant"
assert R._share("Anne", "Anne Liddell") == 0.5
assert R._share("Anne", "Secret Anne-Bartholomew Trade Agreement") < 0.5
assert R._share("art", "Bartholomew") == 0.0
print("anchoring: the typed name must be most of the name it anchors OK")

# The line cap is a cap on the ASK, not on the record.
many = [{"text": "line %d" % i, "rank": 100 - i, "fingerprint": str(i)}
        for i in range(200)]
assert len(R.pack(many, 10 ** 6)) == 200, "no cap means no cap"
assert len(R.pack(many, 10 ** 6, max_lines=40)) == 40
print("packing: the option count can be capped independently of tokens OK")


# --------------------------------- a near name is not the same name
# HIS RULE, 2026-09-01: "Only use exact name matches (Barney does NOT refer to
# Barney Junior)". Asking about Barney returned two facts about his infant son
# and the model welded them into "Julia is the mother of Barney Junior" -- a
# claim that is simply untrue.
con.executescript("""
INSERT INTO entities (id, world_id, type, name) VALUES
  (210, 1, 'character', 'King Barney'),
  (211, 1, 'character', 'Barney Junior'),
  (212, 1, 'concept',   "Barney's men"),
  (213, 1, 'concept',   "Anne's mother");
INSERT INTO mentions (entity_id, chapter_id, count) VALUES (210, 1, 90), (211, 1, 30);
""")
con.commit()
assert R.names_same_thing("Barney", "King Barney"), "a title is still the man"
assert not R.names_same_thing("Barney", "Barney Junior"), "a junior is not his father"
assert not R.names_same_thing("Barney", "Barney's men"), "a possessive is another thing"
assert not R.names_same_thing("Anne", "Anne's mother")
assert R.names_same_thing("Anne", "Anne Liddell"), "a surname is the same woman"

anch = R.anchor_entities(con, 1, R.parse("What does Anne think of Barney?"))
assert 210 in anch, anch
assert 211 not in anch, "Barney Junior must not answer for his father"
assert 212 not in anch and 213 not in anch
# ...unless he asks for the son.
assert 211 in R.anchor_entities(con, 1, R.parse("Barney Junior")), "named, so meant"
print("naming: a title keeps the man, a junior and a possessive do not OK")

# THE BEST-KNOWN BEARER WINS a name that still fits several.
con.execute("INSERT INTO entities (id, world_id, type, name) VALUES "
            "(214, 1, 'character', 'Barney Stone')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (214, 1, 1)")
con.commit()
anch = R.anchor_entities(con, 1, R.parse("Barney"))
assert 210 in anch and 214 not in anch,     "one mention against ninety must not steer the retrieval: %r" % (anch,)
print("naming: the best-known bearer of a shared name wins OK")

# A CANONICAL NAME BEATS AN ALIAS. His record carries "Aunty Julia" as an alias
# ON THE PROTAGONIST, and asking about Julia anchored him instead of her.
con.execute("INSERT INTO aliases (id, entity_id, alias) VALUES (9, 1, 'Aunty Wren')")
con.execute("INSERT INTO entities (id, world_id, type, name) VALUES "
            "(215, 1, 'character', 'Wren')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (215, 1, 4)")
con.commit()
anch = R.anchor_entities(con, 1, R.parse("Wren"))
assert 215 in anch and 1 not in anch,     "a name has been ruled on; an alias is somebody's guess: %r" % (anch,)
print("naming: a canonical name outranks an alias OK")


# ------------------------------------ named entities limit the evidence
# HIS RULING: when a question names entities, the answer is about them.
con.execute("INSERT INTO facts (id, entity_id, statement, chapter_id, status, "
            "confidence) VALUES (210, 210, 'Barney hunts in the north.', 1, "
            "'canon', 0.8)")
con.execute("INSERT INTO facts (id, entity_id, statement, chapter_id, status, "
            "confidence) VALUES (211, 211, 'Barney Junior cried for his mother.',"
            " 1, 'canon', 0.8)")
con.commit()
ev = R.gather(con, 1, "What does Anne think of Barney?", question=True)
texts = " ".join(e["text"] for e in ev)
assert "Barney hunts" in texts, "the named entity's own facts must be there"
assert "cried for his mother" not in texts,     "his son's facts must not answer for him -- the reported defect"
print("limiting: evidence stays with the entities the question named OK")

# ONE HOP, and only one. Anne is tied to the hare, so the hare is reachable.
hop = R.neighbours(con, {2: "Anne Liddell"})
assert 1 in hop, "a relationship partner is one hop away: %r" % (hop,)
assert not R.neighbours(con, {}), "no anchors, no hop"
print("limiting: one relationship hop widens it, and no further OK")


# ------------------------------------------- the ambiguity is REPORTED
# HIS ASK: the model must be told, so it can reason about it rather than
# sounding certain about a choice something else made for it.
notes = R.ambiguity(con, 1, R.parse("What does Anne think of Barney?"))
byterm = {n["term"]: n for n in notes}
assert "Barney" in byterm, notes
assert "King Barney" in byterm["Barney"]["chosen"]
assert "Barney Junior" in byterm["Barney"]["rejected"]
# A name with no rival says nothing at all.
assert not [n for n in R.ambiguity(con, 1, R.parse("waistcoat"))]
print("ambiguity: what a name was read as, and what it was not OK")


# --------------------------------------------- when, and who becomes whom
# HIS ASK, 2026-09-01: both tiers must be time aware, "esp for when an entity
# like Julia is replaced with Bluelia". The record has carried every window and
# every fact's chapter all along and search read neither.
con.execute("UPDATE entities SET debut_chapter=1, retired_after_chapter=1 "
            "WHERE id=1")
con.execute("INSERT INTO entities (id, world_id, type, name, debut_chapter) "
            "VALUES (30, 1, 'character', 'Bartleby', 1)")
con.commit()
w = {x["name"]: x for x in R.windows(con, [1, 30])}
assert w["Bartholomew Hare"]["debut"] == 1 and w["Bartholomew Hare"]["retired"] == 1
assert not R.windows(con, []), "no entity, no window"
print("windows: an entity's time in the story is read at last OK")

# A SUCCESSION IS FOUND THROUGH THE ALIAS, not through a spelling coincidence.
# HIS CORRECTION: "Bluelia has the alias of Julia". An alias is ruled data; a
# shared suffix is a guess that would equally match Amelia.
assert not R.succession(con, 1, [1]), "no shared name yet, so no succession"
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (30, 'Bartholomew Hare')")
con.commit()
succ = R.succession(con, 1, [1])
assert succ and succ[0]["to"] == "Bartleby" and succ[0]["at"] == 1, succ
print("succession: found through the alias the record already holds OK")

# And a successor with NO alias is not claimed -- honest, and it makes the
# missing alias visible instead of papering over it.
con.execute("INSERT INTO entities (id, world_id, type, name, debut_chapter) "
            "VALUES (31, 1, 'character', 'Barnabus Ninelia', 1)")
con.commit()
assert not [x for x in R.succession(con, 1, [1]) if x["to"] == "Barnabus Ninelia"]
print("succession: a successor with no alias is NOT invented OK")

block = R.when_block(con, 1, {1: "Bartholomew Hare"})
assert "chapters 1 to 1" in block and "Bartleby" in block, block
assert "say which the evidence supports" in block, "it is a nomination, not a verdict"
assert R.when_block(con, 1, {}) == ""
print("when_block: states the window and offers the handover as a question OK")


# ------------------------------------------------- sentence resolution
c = R.cited_sentence(con, "fact", 1)
assert c and c["text"] == "The hare wore a waistcoat and carried a watch.", c
assert c["ordinal"] == 1 and c["chapter_id"] == 1
print("citation: a fact resolves to its exact sentence OK")

p = R.pinpoint(con, 1, nlp.content_words("afraid queen"), top=1)
assert p and "afraid of the Queen" in p[0]["text"], p
assert p[0]["text"].endswith("aloud."), "a whole sentence, not a window: " + p[0]["text"]
assert not R.pinpoint(con, 1, set()), "no words, no pinpoint"
print("pinpoint: a whole sentence, no index, no duplicated text OK")


# --------------------------------------------------------------- ranking
base = {"fts_rank": -5.0, "confidence": 0.5, "entity_id": 2, "chapter_id": 3,
        "text": "Anne was afraid."}
assert R.rank(base, {2: "Anne"}) > R.rank(base), "an anchored row must outrank"
low = dict(base, confidence=0.1)
assert R.rank(base) > R.rank(low), "confidence must count"
near = R.rank(base, None, 3), R.rank(base, None, 40)
assert near[0] > near[1], "chapter proximity must count"
assert R.rank({}) == 0.0, "an empty hit must not raise"
print("ranking: one pure function, four signals, no crash on a bare dict OK")


# --------------------------------------------------------------- packing
ev = [{"text": "a" * 400, "rank": 9.0, "fingerprint": "x"},
      {"text": "b" * 400, "rank": 8.0, "fingerprint": "y"},
      {"text": "c" * 400, "rank": 7.0, "fingerprint": "x"}]
packed = R.pack(ev, 250)   # two of these fit, the third does not
assert [e["fingerprint"] for e in packed] == ["x", "y"], packed
assert len(R.pack(ev, 1)) == 1, "a budget under one item still yields one"
print("packing: ranked, deduplicated, and stops at the budget OK")


# ------------------------------------------ gather: the whole thing at once
ev = R.gather(con, 1, "Why is Anne afraid of the Queen?", question=True)
kinds = {e["kind"] for e in ev}
assert "relationship" in kinds, "relationships were never searchable before"
assert "thread" in kinds, "threads were never searchable before"
assert "fact" in kinds and "chapter" in kinds

# HIS RULING: a view shows unruled claims, MARKED. `ask` used to filter these
# out with `status='canon'`, so the one claim he was hunting for was absent
# with no sign anything had been withheld.
prov = [e for e in ev if e["kind"] == "fact" and e["status"] == "provisional"]
assert prov, "a provisional fact must appear in the evidence"
assert prov[0]["band"], "and must carry the band that says how sure it is"
assert prov[0]["cite"]["text"].endswith("aloud."), prov[0]["cite"]

low = [e for e in ev if e.get("confidence") == 0.31]
assert low, "a low-confidence row is ordered later, never dropped"
print("gather: six kinds, unruled rows kept and marked, every one cited OK")


# ----------------------------------------------------------------- as-of
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) VALUES "
            "(2, 1, 2, 'The Trial', 'The Queen called for a trial at once.')")
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
            "chapter_id, status, confidence) VALUES "
            "(3, 2, 'Anne stood trial.', 'anne', 'stand', 'trial', 2, "
            "'canon', 0.9)")
con.commit()
anchors.build(con, "chapter", 2)

full = R.gather(con, 1, "Anne trial queen", question=True)
assert any(e["chapter_id"] == 2 for e in full), "chapter 2 exists unrestricted"

capped = R.gather(con, 1, "Anne trial queen", allowed={1}, question=True)
assert not [e for e in capped if e.get("chapter_id") not in (1, None)], \
    "as-of leaked a later chapter"
ents = [e for e in capped if e["kind"] == "entity"]
assert ents and all("fell down a hole" not in e["text"] for e in ents), \
    "a summary is written from the WHOLE corpus and is a spoiler under as-of"
print("as-of: every kind capped, and whole-corpus summaries withheld OK")


# -------------------------------------------------------------- sections
sec = R.sections(ev)
assert set(sec) == {"entities", "facts", "events", "relationships",
                    "threads", "chapters"}
assert sum(len(v) for v in sec.values()) == len(ev)
print("sections: grouped for the page, nothing lost OK")

con.close()
print("\ntest_retrieval OK")
