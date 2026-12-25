"""Retrieval: what all three search buttons stand on.

`search.py` owns the FTS indexes and the section queries. This module owns
everything that happens either side of them -- parsing what was typed, deciding
which entities it names, ranking what came back, resolving a row to the exact
sentence that supports it, and packing the result into a model's window.

The split matters: Deep's planner and Simple's page share one ranking function
because it lives here rather than inside a page handler.

THE PRINCIPLE, unchanged from the rest of the rebuild: the mechanics NOMINATE
the evidence, the model only ever RULES on it. Nothing in this module asks a
model anything.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace

from . import confidence, nlp

# ----------------------------------------------------------------- the query

FIELDS = ("entity", "chapter", "type", "since", "before")

# Stripped off a bare search word. Not from a quoted phrase, and not the
# leading `-` of an exclusion, which the tokeniser has already taken.
PUNCT = ' \t\r\n.,;:!?()[]{}<>"\'`‘’“”…'

_TOKEN = re.compile(
    r'(?P<neg>-)?(?:(?P<field>' + "|".join(FIELDS) + r'):)?'
    r'(?:"(?P<phrase>[^"]*)"|(?P<word>\S+))')

STOPWORDS = frozenset(
    "the a an and or of in on at by is are was were be been being do does "
    "did has have had who what when where why how which their his her its "
    "they them to from with about into over after before between not no "
    "this that these those there it he she we you your our".split())


@dataclass
class Query:
    """A parsed search bar. `raw` is kept so an answer can quote the question
    back exactly as it was typed."""
    raw: str = ""
    terms: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    or_groups: list[list[str]] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)
    # WHAT THE SYNONYMS ADDED, so the page can say so. `{typed: [words used]}`,
    # empty when nothing expanded. A search that quietly matched a word he did
    # not type has to be able to show him which word (plan 12.1).
    expansions: dict[str, list[str]] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.terms or self.phrases or self.or_groups)

    def content_words(self) -> set[str]:
        """Every meaning-carrying word the user typed, in the one normalised
        form the whole rebuild agrees on."""
        out: set[str] = set()
        for t in self.terms + self.phrases + [w for g in self.or_groups for w in g]:
            out |= nlp.content_words(t)
        return out


def parse(q: str) -> Query:
    """A search bar, not a query language: `"quoted phrases"`, `-exclusion`,
    bare `OR` between two terms, and `field:value` for the five fields. Anything
    that does not parse is simply a word, because a writer typing a question
    mark is not making a syntax error."""
    out = Query(raw=q.strip())
    pending_or = False
    for m in _TOKEN.finditer(q or ""):
        word = m.group("word")
        if word and word.upper() == "OR" and out.terms:
            pending_or = True
            continue
        text = m.group("phrase")
        if text is None:
            # A BARE WORD LOSES ITS PUNCTUATION. "Barnaby?" reached the entity
            # lookup as LIKE '%Barnaby?%' and matched nobody, so any question
            # ending in the name it is about anchored nothing at all. Quoted
            # phrases keep theirs -- inside quotes he means the characters.
            text = (word or "").strip(PUNCT)
        text = text.strip()
        if not text:
            continue
        fld = m.group("field")
        if fld:
            out.fields[fld] = text
            continue
        if m.group("neg"):
            out.exclude.append(text)
            continue
        if m.group("phrase") is not None:
            out.phrases.append(text)
        elif pending_or:
            # "alice OR bob" -- the previous term joins the new group.
            out.or_groups.append([out.terms.pop(), text])
        else:
            out.terms.append(text)
        pending_or = False
    return out


def expand(query: Query, table: dict[str, list[str]] | None) -> Query:
    """The same query with its synonym groups folded in (plan 12.1).

    A NEW Query, never a mutation: `parse` is called in several places and one
    of them is an estimate the user has not agreed to spend on yet, so the
    parsed question and the expanded question must be separable.

    Every expansion is ADDITIVE — the word he typed leads its own group — so
    this can only widen what is found, never narrow it.

    STOPWORDS ARE DROPPED FROM AN EXPANSION, not from the table. `from` is an
    honest word for `home` (`Utarou is from another world`) and a hopeless
    search term: it is in nine sentences in ten and would spend the candidate
    budget on nothing. The table keeps it because the table is also what the
    ranking reads; the QUERY does not get it. What survives is what the page
    reports, so the note he sees is the words actually used.
    """
    if not table:
        return query
    from . import searchterms
    groups = searchterms.expand(query.terms, table)
    if not groups:
        return query
    kept_groups: list[list[str]] = []
    notes: dict[str, list[str]] = {}
    for group in groups:
        typed, rest = group[0], group[1:]
        usable = [w for w in rest
                  if w.lower() not in STOPWORDS and len(w) > 2]
        if not usable:
            continue
        kept_groups.append([typed] + usable)
        notes[typed] = usable
    if not kept_groups:
        return query
    used = {g[0].lower() for g in kept_groups}
    return replace(
        query,
        terms=[t for t in query.terms if t.lower() not in used],
        or_groups=query.or_groups + kept_groups,
        expansions=notes)


def expansion_note(con: sqlite3.Connection, world_id: int, q: str) -> dict:
    """`{typed: [words added]}` for this query — what the page reports.

    The ONE door to the answer, so the note under the search bar and the words
    the index was actually asked for cannot drift apart. Costs a parse and one
    small SELECT; it does no searching.
    """
    from . import searchterms
    if not (q or "").strip():
        return {}
    return expand(parse(q), searchterms.load(con, world_id)).expansions


def _quote(t: str) -> str:
    return '"' + t.replace('"', '""') + '"'


def fts_expr(query: Query, prefix_last: bool = True) -> str:
    """The parsed query as a safe FTS5 MATCH expression. Every term is quoted,
    so no user input is ever interpolated as syntax; `prefix_last` keeps the
    live-typing feel that the old `_fts_query` had."""
    parts: list[str] = []
    for p in query.phrases:
        parts.append(_quote(p))
    for g in query.or_groups:
        parts.append("(" + " OR ".join(_quote(t) for t in g) + ")")
    for i, t in enumerate(query.terms):
        last = (i == len(query.terms) - 1 and not query.exclude)
        parts.append(_quote(t) + "*" if (last and prefix_last) else _quote(t))
    # EXPLICIT `AND`. FTS5 accepts an implicit AND between bare phrases but
    # rejects one after a parenthesised group, so `("alice" OR "bob") "sword"`
    # -- which is what `alice OR bob sword` produces -- was a syntax error that
    # would have reached the page as a 500.
    expr = " AND ".join(parts)
    if expr and query.exclude:
        expr += " NOT (" + " OR ".join(_quote(t) for t in query.exclude) + ")"
    return expr


def loose_expr(query: Query) -> str:
    """The same terms OR'd rather than AND'd, minus stopwords -- for a
    natural-language QUESTION, which rarely contains every word of the facts
    that answer it. Exclusions still bind."""
    words = [t for t in query.terms + [w for g in query.or_groups for w in g]
             if t.lower() not in STOPWORDS and len(t) > 2]
    parts = [_quote(p) for p in query.phrases] + [_quote(w) for w in words]
    if not parts:
        return ""
    expr = "(" + " OR ".join(parts) + ")"
    if query.exclude:
        expr += " NOT (" + " OR ".join(_quote(t) for t in query.exclude) + ")"
    return expr


# ------------------------------------------------------- entity anchoring

def anchor_entities(con: sqlite3.Connection, world_id: int,
                    query: Query) -> dict[int, str]:
    """`{entity_id: matched_name}` for every entity the query NAMES, through
    names AND aliases.

    This is the fix for the vague question. Keyword search asks the index to
    contain the words; this asks the record who the question is ABOUT, and the
    caller then pulls that entity's facts, relationships and threads BY ID --
    which no amount of word overlap would have found.

    Aliases are in on purpose. Deciding that 'Ann' means this entity is the
    call the rebuild guards hardest, and then search used to ignore the answer.
    """
    out: dict[int, str] = {}
    named = [t for t in query.terms + query.phrases
             + [w for g in query.or_groups for w in g]
             if t.lower() not in STOPWORDS and len(t) > 2]
    forced = query.fields.get("entity")
    if forced:
        named.append(forced)
    for term in named:
        like = f"%{term}%"
        # ONE TERM AT A TIME. The old entity lookup LIKE'd the WHOLE query
        # string, so "Utarou skill" matched no entity at all -- measured on his
        # record 2026-09-01, and every multi-word search had an empty Entities
        # section because of it.
        rows = con.execute(
            "SELECT DISTINCT e.id, e.name, a.alias FROM entities e "
            "LEFT JOIN aliases a ON a.entity_id=e.id AND a.status != 'obsolete' "
            "WHERE e.world_id=? AND e.status != 'obsolete' "
            "AND (e.name LIKE ? OR a.alias LIKE ?)",
            (world_id, like, like)).fetchall()
        hits: dict[int, str] = {}
        by_canonical: set = set()
        for r in rows:
            # WHOLE WORDS, AND MOST OF THE NAME. A substring match makes `art`
            # name `Bartholomew`; a subset match makes `Utarou` name `Secret
            # Utarou-Ghaeltifts Agreement` and -- through an alias -- the
            # `Governorship of Dracons`. Both were measured on his record on
            # 2026-09-01, and the second is what put a fact about a mince-meat
            # transaction at the top of "what does Penelope think of Utarou".
            #
            # A name somebody TYPES is most of the name they MEANT, so the
            # matched string has to be mostly the term. Dropping it as an
            # anchor does not hide it: the keyword index still finds it, it
            # just stops steering the whole retrieval.
            # `entity:` is an explicit instruction, so it takes any whole-word
            # match; a bare term has to be MOST of the name.
            floor = 0.01 if term is forced else NAME_SHARE
            close = (_share(term, r["name"]) >= floor
                     or _share(term, r["alias"]) >= floor)
            if not close:
                continue
            by_name = names_same_thing(term, r["name"])
            by_alias = names_same_thing(term, r["alias"] or "")
            # ...and it must be the SAME THING, not merely a near name.
            if term is not forced and not (by_name or by_alias):
                continue
            hits[r["id"]] = r["name"]
            if by_name:
                by_canonical.add(r["id"])
        # A TERM THAT NAMES EVERYONE NAMES NOBODY. `skill` matched fourteen
        # entities on his record: that is a topic, not an anchor, and the
        # keyword search already covers it. `entity:` is exempt -- he asked
        # for that one explicitly.
        # A CANONICAL NAME BEATS AN ALIAS. His record carries the alias
        # "Aunty Julia" on Utarou Nishimura -- one of the bad aliases §4.10b
        # exists to interrogate -- and asking about Julia anchored the
        # PROTAGONIST, whose mention count then beat the real Julia out of the
        # results. An alias is somebody's guess; a name has been ruled on.
        if by_canonical and len(by_canonical) < len(hits):
            hits = {k: v for k, v in hits.items() if k in by_canonical}
        if term is not forced:
            hits = prefer_prominent(con, hits)
        if term is forced or len(hits) <= ANCHOR_MAX:
            for eid, name in hits.items():
                out.setdefault(eid, name)
    return out


ANCHOR_MAX = 8
NAME_SHARE = 0.5     # how much of a name the typed term has to account for


def _share(term: str, candidate: str | None) -> float:
    """How much of `candidate` the term accounts for, 0.0-1.0, on whole words.

    1.0 for an exact name. 0.5 for 'Utarou' against 'Utarou Nishimura' -- half
    the name, and clearly the man. 0.33 for 'Utarou' against 'Utarou-Oldsier
    Agreement', which is a document that happens to bear his name. 0.0 for
    'art' against 'Bartholomew', which shares no word at all.

    Either direction counts as whole: typing the full name when the record
    holds the short one is the same act as the reverse."""
    if not candidate:
        return 0.0
    a, b = nlp.content_words(term), nlp.content_words(candidate)
    if not a or not b:
        return 0.0
    if a <= b:
        return len(a) / len(b)
    if b <= a:
        return 1.0
    return 0.0


# Words that qualify a name WITHOUT changing who it is. A king is still
# himself without his crown, and a surname makes a name more specific rather
# than different.
TITLES = {"king", "queen", "prince", "princess", "lord", "lady", "sir", "dame",
          "father", "mother", "brother", "sister", "saint", "st", "captain",
          "sergeant", "general", "doctor", "dr", "professor", "master",
          "mistress", "duke", "duchess", "earl", "count", "countess", "baron",
          "pope", "bishop", "vicar", "abbot", "elder", "chief", "commander"}


def names_same_thing(term: str, name: str) -> bool:
    """Does `term` name the thing called `name`, or something merely NEAR it?

    HIS RULE, 2026-09-01: *"Only use exact name matches (Barney does NOT refer
    to Barney Junior)"*. Exact matching alone cannot deliver it -- his record
    holds `King Barney`, not `Barney`, so requiring the whole name finds nobody
    and the question goes unanswered.

    So the test is on what is LEFT OVER once the typed name is stripped:

        Barney -> King Barney      leftover `king`      a TITLE, same man
        Julia  -> Julia Porak      leftover `porak`     a surname, same woman
        Barney -> Barney Junior    leftover `junior`    ANOTHER PERSON
        Barney -> Barney's men     possessive           another THING
        Julia  -> Julia's mother   possessive           another person

    The two refusals are what he reported: asking about Barney returned two
    facts about his infant son, and the model welded them into a claim that
    Julia is the boy's mother -- which is not true. She has a crush on Barney.
    Nothing downstream could have caught that; the material simply should not
    have been in front of it.
    """
    a, b = nlp.content_words(term), nlp.content_words(name)
    if not a or not b or a == b:
        return bool(a and b)
    if not (a <= b):
        return False
    leftover = b - a
    from .extract import _GENERATIONAL                      # lazy: 65 ms
    if leftover & _GENERATIONAL:
        return False       # a junior is not his father
    # A POSSESSIVE MAKES A DIFFERENT THING. `Barney's men` is not Barney and
    # `Julia's mother` is not Julia -- and both were being anchored, dragging
    # a stranger's record into a question about the person named.
    stripped = re.sub(r"" + re.escape(term.strip()) + r"", "", name,
                      flags=re.I)
    if "'" in stripped or "’" in stripped:
        return False
    # Anything else left over -- a title, a surname, an epithet -- makes the
    # name MORE SPECIFIC rather than different. `Julia (the slime)` is Julia.
    return True


def prefer_prominent(con: sqlite3.Connection, hits: dict) -> dict:
    """When one name still fits several entities, the best-known bearer wins.

    `Barney` fits `King Barney` (269 mentions) and, before the rule above,
    `Barney Junior` (91). An unqualified name in English means the one everyone
    would assume, and the mention index is the only measure of that the record
    has. A NOMINATION, not a verdict: the keyword index still finds the others,
    they simply stop steering the whole retrieval.
    """
    if len(hits) < 2:
        return hits
    counts = {}
    for eid in hits:
        r = con.execute("SELECT COALESCE(SUM(count),0) n FROM mentions "
                        "WHERE entity_id=?", (eid,)).fetchone()
        counts[eid] = r["n"] if r else 0
    best = max(counts.values())
    if not best:
        return hits
    keep = {e: n for e, n in hits.items()
            if counts[e] >= best * PROMINENCE_SHARE}
    return keep or hits


PROMINENCE_SHARE = 0.34
"""How well-known a same-named entity must be, against the best-known one, to
keep steering retrieval. A PLACEHOLDER, like the rest; phase 11 sets it. At
0.34 an entity mentioned a third as often as its namesake still counts, and one
mentioned twice against three hundred does not."""


def neighbours(con: sqlite3.Connection, anchored: dict) -> dict:
    """Entities one relationship hop from the ones the question named.

    HIS RULING, 2026-09-01: when the named entities' own facts do not answer
    the question, widen ONE step through relationships and then stop. One hop
    keeps the evidence about them -- their allies, their rivals, the child they
    share -- where a second hop is most of the book again.
    """
    if not anchored:
        return {}
    marks = ",".join("?" * len(anchored))
    ids = list(anchored)
    out = {}
    for r in con.execute(
        "SELECT r.entity_a, r.entity_b, a.name na, b.name nb FROM relationships r "
        "JOIN entities a ON a.id=r.entity_a JOIN entities b ON b.id=r.entity_b "
        "WHERE r.status != 'obsolete' AND (r.entity_a IN (%s) OR r.entity_b IN (%s))"
            % (marks, marks), ids + ids):
        for eid, name in ((r["entity_a"], r["na"]), (r["entity_b"], r["nb"])):
            if eid not in anchored:
                out[eid] = name
    return out


def ambiguity(con: sqlite3.Connection, world_id: int, query: "Query") -> list:
    """What a name could ALSO have meant, and what was chosen instead.

    HIS ASK, 2026-09-01: *"Make sure the LLM has a clear distinction when we
    get something ambiguous like this so it can reason a little bit about it."*

    Anchoring resolves `Barney` to `King Barney` and refuses `Barney Junior`,
    which is right -- but resolving it SILENTLY hands the model one reading as
    though it were the only one. Saying so lets the answer reason about it, and
    say which Barney it is talking about.

    Only genuine rivals are reported: another entity the same words could have
    named. A name that fitted nothing else produces nothing.
    """
    notes = []
    terms = [t for t in query.terms + query.phrases
             + [w for g in query.or_groups for w in g]
             if t.lower() not in STOPWORDS and len(t) > 2]
    for term in terms:
        like = "%%%s%%" % term
        rivals = []
        for r in con.execute(
            "SELECT DISTINCT e.id, e.name FROM entities e "
            "LEFT JOIN aliases a ON a.entity_id=e.id AND a.status != 'obsolete' "
            "WHERE e.world_id=? AND e.status != 'obsolete' "
            "AND (e.name LIKE ? OR a.alias LIKE ?)",
                (world_id, like, like)).fetchall():
            if _share(term, r["name"]) >= NAME_SHARE:
                rivals.append(dict(r))
        if len(rivals) < 2:
            continue
        chosen = [x for x in rivals if names_same_thing(term, x["name"])]
        rejected = [x for x in rivals if x not in chosen]
        if chosen and rejected:
            notes.append({
                "term": term,
                "chosen": [x["name"] for x in chosen],
                "rejected": [x["name"] for x in rejected],
                "rejected_ids": [x["id"] for x in rejected]})
    return notes


def near_name_rejects(con: sqlite3.Connection, world_id: int,
                      query: "Query") -> set:
    """Entities a name in this query could have meant, and does NOT.

    THE REFUSAL HAS TO BIND ON EVERY ROUTE IN. Anchoring keeps Barney Junior
    out, and then his facts walked back in through the text test -- they say
    "Barnaby", which is a word in the anchored entity's name. His rule is about
    the PERSON, not about the wording, so a row owned by a rejected near-name
    is refused however it was reached.
    """
    return {i for n in ambiguity(con, world_id, query)
            for i in n.get("rejected_ids", [])}

# --------------------------------------------------------- when, and who

def windows(con: sqlite3.Connection, entity_ids) -> list:
    """When each of these entities is IN the story: `{id, name, debut,
    retired}` as chapter ordinals.

    The record has carried `debut_chapter` and `retired_after_chapter` since
    `secondlook.job_windows` filled them, and until now NOTHING in search read
    them -- so an answer about a character who leaves the story at chapter 25
    was written as though she were present throughout.
    """
    if not entity_ids:
        return []
    marks = ",".join("?" * len(entity_ids))
    return [dict(r) for r in con.execute(
        "SELECT e.id, e.name, d.ordinal AS debut, r.ordinal AS retired "
        "FROM entities e "
        "LEFT JOIN chapters d ON d.id = e.debut_chapter "
        "LEFT JOIN chapters r ON r.id = e.retired_after_chapter "
        "WHERE e.id IN (%s) AND (e.debut_chapter IS NOT NULL "
        "                        OR e.retired_after_chapter IS NOT NULL)"
        % marks, list(entity_ids))]


def succession(con: sqlite3.Connection, world_id: int, entity_ids) -> list:
    """Who takes over from whom: `{from, to, at}` where one entity's window
    ENDS as another's BEGINS, and the two share a name.

    HIS CASE, and the record already knew it: **Julia ends after chapter 25 and
    Bluelia begins at 25.** Twolia at 36, Pinklia and Greylia at 39. An answer
    about Julia that never mentions Bluelia is answering about half a life.

    A NOMINATION, NOT A MERGE (his ruling, 2026-09-01). The pair is handed to
    the model with its chapter, and the model says what it makes of it. Folding
    the two together here would have the app assert they are the same person --
    a judgement the record has not actually made, and one `_generational_pair`
    exists to be careful about.
    """
    if not entity_ids:
        return []
    from .extract import _generational_pair                   # lazy: 65 ms
    out = []
    mine = windows(con, entity_ids)
    others = [dict(r) for r in con.execute(
        "SELECT e.id, e.name, d.ordinal AS debut, r.ordinal AS retired "
        "FROM entities e "
        "LEFT JOIN chapters d ON d.id = e.debut_chapter "
        "LEFT JOIN chapters r ON r.id = e.retired_after_chapter "
        "WHERE e.world_id=? AND e.status != 'obsolete' "
        "AND e.debut_chapter IS NOT NULL", (world_id,))]
    for a in mine:
        if a["retired"] is None:
            continue
        for b in others:
            if b["id"] == a["id"] or b["debut"] is None:
                continue
            # Ends as the other begins, give or take a chapter -- a handover is
            # written across a scene, not stamped at a boundary.
            if abs(b["debut"] - a["retired"]) > 1:
                continue
            if not _linked_by_alias(con, a["id"], b["id"],
                                    a["name"], b["name"]) and \
                    not _generational_pair(a["name"], b["name"]):
                continue
            out.append({"from": a["name"], "to": b["name"], "at": a["retired"],
                        "from_id": a["id"], "to_id": b["id"]})
    return out


def _linked_by_alias(con: sqlite3.Connection, a_id: int, b_id: int,
                    a_name: str, b_name: str) -> bool:
    """Do these two entities answer to the same name?

    HIS CORRECTION, 2026-09-01: *"Bluelia has the alias of Julia, as does
    Pinklia, Twolia, Greylia."* So the link is in the record already, and it is
    RULED data -- an alias is a decision someone made, and `aliases` carries
    the shared block precisely because deciding that "Ann" means this entity is
    the call a weak model gets wrong.

    THIS REPLACED A STEM TEST, and the stem test deserved to go. It matched
    `Julia` to `Bluelia` on the three letters "lia", which is a guess dressed
    as a rule: it would equally have matched `Amelia`, and it would have missed
    a successor named anything else. Reading the alias asks the record what it
    already knows instead.

    The cost, and it is the right cost: **a successor with no alias is not
    found.** On his record today Bluelia carries `Julia` and Twolia, Pinklia
    and Greylia carry nothing, so only the first succession is offered. That is
    honest -- and it makes the missing aliases visible as a gap in the record
    rather than papering over them with a coincidence of spelling.
    """
    names = {(a_name or "").strip().lower()}, {(b_name or "").strip().lower()}
    a_names, b_names = names
    for eid, bucket in ((a_id, a_names), (b_id, b_names)):
        for r in con.execute(
            "SELECT alias FROM aliases WHERE entity_id=? AND "
            "status != 'obsolete'", (eid,)):
            bucket.add((r["alias"] or "").strip().lower())
    a_names.discard("")
    b_names.discard("")
    return bool(a_names & b_names)


def when_block(con: sqlite3.Connection, world_id: int,
               anchored: dict) -> str:
    """The lines a prompt carries about WHO IS WHO, AND WHEN.

    Both tiers take this (his ask, 2026-09-01: *"they need to be time/chapter
    aware, esp for when an entity like Julia is replaced with Bluelia"*). It is
    facts about the record, not an instruction: the model reads them and rules.
    """
    if not anchored:
        return ""
    lines_ = []
    for w in windows(con, list(anchored)):
        span = ("chapters %s to %s" % (w["debut"], w["retired"])
                if w["debut"] is not None and w["retired"] is not None
                else "from chapter %s" % w["debut"] if w["debut"] is not None
                else "until chapter %s" % w["retired"])
        lines_.append("- %s is in the story %s." % (w["name"], span))
    for s_ in succession(con, world_id, list(anchored)):
        lines_.append("- %s leaves the story at chapter %s, and %s appears "
                      "there. They may be the same person under a new name, or "
                      "a successor -- say which the evidence supports."
                      % (s_["from"], s_["at"], s_["to"]))
    if not lines_:
        return ""
    return ("WHEN THESE ARE IN THE STORY. A fact from a chapter outside a "
            "character's window is about someone else, or about them being "
            "remembered:" + chr(10) + chr(10).join(lines_) + chr(10))


# ------------------------------------------------- sentence resolution

def cited_sentence(con: sqlite3.Connection, kind: str,
                   target_id: int) -> dict | None:
    """The exact sentence a fact/event/relationship/thread was drawn from.

    One join. This is the whole citation contract (plan §5.2) finally reaching
    the search page: Python numbered the sentence, the model cited the id, and
    until now the search path threw that away and showed a chapter number.
    """
    r = con.execute(
        "SELECT s.id sentence_id, s.idx, s.start_char, s.end_char, "
        "       c.anchor_state, c.is_primary, "
        "       ch.id chapter_id, ch.ordinal, ch.label, ch.title chapter_title "
        "FROM citations c JOIN sentences s ON s.id=c.sentence_id "
        "JOIN chapters ch ON ch.id=s.source_id "
        "WHERE c.target_kind=? AND c.target_id=? AND s.source_kind='chapter' "
        "ORDER BY c.is_primary DESC, c.id LIMIT 1",
        (kind, target_id)).fetchone()
    if not r:
        return None
    out = dict(r)
    out["text"] = sentence_text(con, out["chapter_id"],
                                out["start_char"], out["end_char"])
    return out


def sentence_text(con: sqlite3.Connection, chapter_id: int,
                  start: int, end: int) -> str:
    row = con.execute("SELECT text FROM chapters WHERE id=?",
                      (chapter_id,)).fetchone()
    if not row or not row["text"]:
        return ""
    return (row["text"][start:end] or "").strip()


def pinpoint(con: sqlite3.Connection, chapter_id: int,
             words: set[str], top: int = 1) -> list[dict]:
    """The best-matching whole SENTENCES inside one chapter.

    NO SENTENCE INDEX EXISTS, DELIBERATELY (plan §16.3c). `sentences` stores
    offsets and a hash, not text, so indexing it would mean a second copy of
    the manuscript that can drift from the first. Chapter FTS has already
    narrowed the field to a handful of chapters; scoring their sentences here
    is cheap, needs no new table, and can never go stale.

    The payoff: a search result shows a whole real sentence instead of a
    forty-word window with an ellipsis at each end.
    """
    if not words:
        return []
    row = con.execute("SELECT text FROM chapters WHERE id=?",
                      (chapter_id,)).fetchone()
    if not row or not row["text"]:
        return []
    text = row["text"]
    scored: list[tuple[float, dict]] = []
    for s in con.execute(
        "SELECT id, idx, start_char, end_char FROM sentences "
        "WHERE source_kind='chapter' AND source_id=? ORDER BY idx",
            (chapter_id,)):
        body = text[s["start_char"]:s["end_char"]]
        if not body.strip():
            continue
        hit = words & nlp.content_words(body)
        if not hit:
            continue
        # Coverage of the QUERY, not of the sentence: a long sentence that
        # happens to contain every term still beats a short one that has two.
        scored.append((len(hit) / len(words), {
            "sentence_id": s["id"], "idx": s["idx"],
            "start_char": s["start_char"], "end_char": s["end_char"],
            "chapter_id": chapter_id, "text": body.strip(),
            "matched": sorted(hit)}))
    scored.sort(key=lambda x: (-x[0], x[1]["idx"]))
    return [d for _sc, d in scored[:top]]


# --------------------------------------------------------------- ranking

# Weights, not a formula anyone has to reverse-engineer. Deliberately small and
# in one place so a change to ranking is a diff rather than an excavation.
W_FTS = 1.0          # the index's own rank, normalised
W_CONFIDENCE = 0.6   # how far the record trusts the row (plan §6)
W_ANCHOR = 1.2       # the query NAMED this entity
W_SHARED = 0.45      # ...but it named SEVERAL, so naming one says less
W_PAIR = 2.5         # the row CONNECTS two entities the query named
W_PHRASE = 0.5       # an exact quoted phrase appears in the text
W_PROXIMITY = 0.3    # near a chapter the query pointed at
# --- plan 12.1: "most likely answers to the top, mechanically" ---
W_TYPED = 0.8        # a word he ACTUALLY TYPED is in the text
W_CONCEPT = 0.25     # ...or only a synonym the expansion added
W_CLAIM = 0.7        # and it is in the CLAIM (pred/obj), not incidental
W_SOURCES = 0.5      # more than one sentence says so
W_CANON = 0.4        # ruled on, and kept
W_RECENT = 0.35      # the latest chapter wins a question about NOW

# WHY EXPANSION NEEDED THESE, measured on his record 2026-09-03. Turning the
# synonyms on took `what skills does Utarou have` from 25 candidates to 144
# and `where does Utarou live` to 116, because an OR over a dozen words
# reaches most of a book. Expansion without ranking is a worse search, not a
# better one: it finds the answer AND buries it. So a hit that matched a word
# he typed outranks one that matched only a synonym, and a match inside the
# claim outranks one that merely appears in the sentence.
#
# W_CLAIM IS ABOUT `obj`, NOT `pred`. His 142 predicates are 39 `have` and 36
# `be` — the predicate carries almost no meaning on real prose and the object
# carries it all (`be` + `from another world`). Plan 12.1 says "predicate
# match through the S/P/O structure"; on his book that has to mean the OBJECT
# or it means nothing.
#
# RECENCY IS READ OFF THE QUESTION, not off a list of time-bound predicates.
# 12.1 asks for the second; with `have` and `be` covering half the record
# there is no predicate to classify. What CAN be read is whether he asked
# about now — `still`, `currently`, `latest`, `these days` — and when he did,
# the later chapter is the better answer.
NOW_WORDS = frozenset(
    "now still currently current latest recent recently today lately "
    "these days nowadays present".split())

# WHY W_PAIR IS THE BIGGEST WEIGHT HERE, measured on his record 2026-09-01.
# "What does Penelope think of Utarou" anchored both, and the anchored pull
# then fetched the PROTAGONIST'S ENTIRE RECORD by id -- ten of the thirty-one
# lines the model was given were about immortality, XP gain and being locked in
# a cage, none of which mention Penelope. The one row that answered the
# question outright (relationship 272, "romantic interest developing", whose
# overview describes exactly what she thinks of him) was ranked out of the
# evidence entirely. The model then mis-attached a real citation to a claim it
# had assembled from elsewhere, which is what he reported.
#
# A question naming two entities is nearly always ABOUT the space between them.
# So: connecting evidence outranks everything, and merely naming ONE of several
# anchored entities is worth much less than naming the only one.


def connects(hit: dict, anchored: dict[int, str] | None) -> bool:
    """Does this row tie together two entities the query named?

    Two ways to be true, because two shapes of row can carry the same fact: a
    RELATIONSHIP whose both ends were anchored, or any row filed under one
    anchored entity whose text names another. The second is what catches
    "Utarou considers Penelope his only confidant" -- a fact on Utarou that is
    really about the pair."""
    if not anchored or len(anchored) < 2:
        return False
    ends = {hit.get("entity_id"), hit.get("entity_b")} - {None}
    if len(ends & set(anchored)) >= 2:
        return True
    own = hit.get("entity_id")
    words = nlp.content_words(hit.get("text") or "")
    if not words:
        return False
    named = {eid for eid, name in anchored.items()
             if nlp.content_words(name) and nlp.content_words(name) <= words}
    return len(named - {own}) >= 1 and (own in anchored or len(named) >= 2)


def signals(hit: dict, anchored: dict[int, str] | None = None,
            near_chapter: int | None = None, phrases: list[str] | None = None,
            typed: set[str] | None = None, added: set[str] | None = None,
            now: bool = False, last_chapter: int | None = None) -> list[tuple]:
    """`[(reason, points)]` — every reason this hit scored what it scored.

    `rank` is the sum of these. Kept as a list rather than a number so the
    page can SAY why a hit is where it is (plan 12.1: "the reason in a
    tooltip"), and so a ranking complaint is answerable with the row's own
    arithmetic instead of a re-reading of this file.
    """
    out: list[tuple] = []

    def note(reason, points):
        if points:
            out.append((reason, round(float(points), 3)))

    fr = hit.get("fts_rank")
    if fr is not None:
        note("word match",
             W_FTS * (1.0 / (1.0 + max(0.0, float(fr) + 20.0) / 10.0))
             if fr > -20 else W_FTS)
    conf = hit.get("confidence")
    if conf is not None:
        note(f"{hit.get('band') or 'confidence'}", W_CONFIDENCE * float(conf))
    if anchored and hit.get("entity_id") in anchored:
        note("names " + str(anchored[hit["entity_id"]]),
             W_ANCHOR if len(anchored) < 2 else W_SHARED)
    if connects(hit, anchored):
        note("connects both", W_PAIR)
    if phrases:
        body = (hit.get("text") or "").lower()
        for p in phrases:
            if p.lower() in body:
                note("exact phrase", W_PHRASE)
                break

    # WHAT MATCHED, AND WHERE. `typed` is what he wrote; `added` is what the
    # synonyms brought. A hit earns the typed weight OR the synonym one, never
    # both, so a word that is in the query twice cannot pay twice.
    words = nlp.content_words(hit.get("text") or "")
    claim = nlp.content_words(
        " ".join(str(hit.get(k) or "") for k in ("pred", "obj")))
    if typed and (typed & words):
        note("typed word", W_TYPED)
        if claim and (typed & claim):
            note("in the claim", W_CLAIM)
    elif added and (added & words):
        note("related word", W_CONCEPT)
        if claim and (added & claim):
            note("in the claim", W_CLAIM)

    n_src = int(hit.get("sources") or 0)
    if n_src > 1:
        # Damped: the second sentence saying so is worth much more than the
        # ninth, and a fact cited nine times must not outrank the one that
        # answers the question.
        note(f"{n_src} sources", W_SOURCES * (1.0 - 1.0 / n_src))
    if hit.get("status") == "canon":
        note("ruled on", W_CANON)

    if near_chapter and hit.get("chapter_id"):
        gap = abs(int(hit["chapter_id"]) - int(near_chapter))
        note("near that chapter", W_PROXIMITY / (1.0 + gap))
    if now and last_chapter and hit.get("chapter_id"):
        # A question about NOW wants the latest the record has.
        span = max(1, int(last_chapter))
        note("latest", W_RECENT * min(1.0, int(hit["chapter_id"]) / span))
    return out


def why(hit: dict, **kw) -> str:
    """The one-line reason, best first — what a hit's tooltip says."""
    got = sorted(signals(hit, **kw), key=lambda s: -s[1])
    return " · ".join(r for r, _p in got[:4])


def rank(hit: dict, anchored: dict[int, str] | None = None,
         near_chapter: int | None = None, phrases: list[str] | None = None,
         **kw) -> float:
    """One pure function, one test. Higher is better.

    `hit` carries {fts_rank, confidence, entity_id, chapter_id, text}; any of
    them may be absent, because entities have no chapter and chapters have no
    confidence."""
    return sum(p for _r, p in signals(hit, anchored, near_chapter, phrases,
                                      **kw))


def band(value: float | None) -> str:
    """The five words a writer sees, from the one place that defines them."""
    return confidence.band(value)


# --------------------------------------------------------------- packing

CHARS_PER_TOKEN = 4     # the same rough measure `budget.estimate_tokens` uses


def estimate(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def pack(evidence: list[dict], budget_tokens: int,
         anchored: dict[int, str] | None = None,
         max_lines: int = 0) -> list[dict]:
    """Order by rank, drop duplicates, fill the window and stop.

    THE WINDOW IS THE ANSWER on a local model, so this replaces the old fixed
    'ten per source' -- which was neither a token budget nor a ranking, and
    happily spent the whole window on ten near-identical facts.

    Deduplication is by `nlp.fingerprint` where the row has structure, and by
    normalised text where it does not, so the same claim recorded twice does
    not buy the window twice.

    `max_lines` caps how many OPTIONS a model is asked to keep straight, which
    the token budget alone does not: on his record a Lite question filled the
    window with 227 numbered lines, and every extra line is another wrong
    number a weak model can attach to a right claim. It is a cap on the ask,
    not on the record -- Simple Search still shows everything that matched.

    NOTHING IS DROPPED FOR BEING UNSURE OR UNRULED. Low confidence sorts later;
    it never disappears. Hiding a provisional claim means the one claim he is
    hunting for is missing with no sign anything was withheld -- his ruling for
    the search view, 2026-08-31, and it governs the evidence list too.
    """
    ordered = sorted(evidence, key=lambda e: -e.get("rank", 0.0))
    seen: set[str] = set()
    out: list[dict] = []
    spent = 0
    for e in ordered:
        key = e.get("fingerprint") or nlp.normalise(e.get("text", ""))
        if not key or key in seen:
            continue
        cost = estimate(e.get("text", "")) + 12   # + the label and citation
        if spent + cost > budget_tokens and out:
            break
        if max_lines and len(out) >= max_lines:
            break
        seen.add(key)
        spent += cost
        out.append(e)
    return out


# ---------------------------------------------------------------- gathering

# Which column stamps a row onto a chapter, per kind. As-of filters on this,
# and it is the same idea `confidence.HOME_COLUMN` uses for placement.
HOME = {"fact": "chapter_id", "event": "chapter_id",
        "thread": "planted_chapter", "relationship": "first_seen_chapter"}


_SRC_CACHE: dict[int, dict[str, dict[int, int]]] = {}


def source_count(con: sqlite3.Connection, kind: str, target_id: int) -> int:
    """How many sentences say so (plan 12.1's `source count`).

    ONE QUERY PER KIND PER REQUEST, not one per hit. A hundred-hit search
    would otherwise be a hundred round trips for a number used to break ties,
    and the page-speed rule says a page renders first. Keyed on the
    connection's own id and rebuilt whenever a new connection asks, so it can
    never serve a count from a request that has already finished.
    """
    if not target_id:
        return 0
    per_con = _SRC_CACHE.get(id(con))
    if per_con is None:
        per_con = _SRC_CACHE.clear() or {}
        _SRC_CACHE[id(con)] = per_con
    counts = per_con.get(kind)
    if counts is None:
        try:
            counts = {r["target_id"]: r["n"] for r in con.execute(
                "SELECT target_id, COUNT(*) n FROM citations "
                "WHERE target_kind=? GROUP BY target_id", (kind,))}
        except sqlite3.Error:
            counts = {}
        per_con[kind] = counts
    return counts.get(int(target_id), 0)


def _keep(row: dict, allowed: set[int] | None) -> bool:
    """As-of, in ONE place rather than at each call site.

    A row with no chapter at all is kept: it was never stamped, so it cannot be
    a spoiler for a chapter it does not claim to come from."""
    if allowed is None:
        return True
    ch = row.get("chapter_id")
    return ch is None or ch in allowed


def gather(con: sqlite3.Connection, world_id: int, q: str,
           allowed: set[int] | None = None, question: bool = False,
           per_kind: int = 40) -> list[dict]:
    """Every kind of evidence the query reaches, ranked, as one flat list.

    `question=True` switches the index match from AND to OR (`loose_expr`): a
    natural-language question rarely contains every word of the facts that
    answer it, and a plain AND search comes up empty. Simple keeps AND, because
    a writer typing two words means both of them.

    Each piece carries `kind`, `text`, `rank`, its confidence band and its
    cited sentence where one exists. The caller decides what to do with them:
    Simple renders them, Lite sends them to one call, Deep slices them into
    clusters.
    """
    query = parse(q)
    if query.empty:
        return []
    from . import search as search_mod
    from . import searchterms
    search_mod._rebuild(con)
    # SYNONYMS, BEFORE THE INDEX IS ASKED ANYTHING (plan 12.1). "how old is
    # Timothy" and `Timothy is fourteen summers` share no word at all; a
    # word-matcher cannot bridge that and a model is a call this must not
    # spend. The expansion is additive and the page reports it.
    table = searchterms.load(con, world_id)
    query = expand(query, table)
    expr = loose_expr(query) if question else fts_expr(query)
    if not expr:
        return []
    anchored = anchor_entities(con, world_id, query)
    # HIS RULING: when a question NAMES entities, the record's answer is about
    # them. Everything else the keywords happen to match is noise competing for
    # a window -- and worse, material a model will weld into a claim nobody
    # made. `hop` is the one step outward that keeps a question answerable when
    # the pair's own rows fall short.
    hop = neighbours(con, anchored) if anchored else {}
    allow = set(anchored) | set(hop)
    blocked = near_name_rejects(con, world_id, query) - set(anchored)
    # A row NAMES an entity if it uses any distinctive word of that entity's
    # name -- not the whole of it. Requiring the full name dropped the thread
    # "Why is Anne afraid of the Queen?" from a question about Anne Liddell,
    # because the manuscript, like every manuscript, calls her Anne.
    anchor_words = {eid: {w for w in nlp.content_words(n)
                          if len(w) > 2 and w not in TITLES}
                    for eid, n in anchored.items()}
    words = query.content_words()
    # EXCLUSION BINDS ON EVERY ROUTE IN, not just through the index. The
    # anchored pull fetches an entity's rows BY ID, so `hare -waistcoat` was
    # handing back the waistcoat fact the query had just excluded -- the index
    # never saw that row. A rule the user can see one way round is a bug.
    banned: set[str] = set()
    for t in query.exclude:
        banned |= nlp.content_words(t)
    near = None
    if query.fields.get("chapter", "").isdigit():
        near = int(query.fields["chapter"])
    # WHAT HE TYPED versus WHAT THE SYNONYMS ADDED, so ranking can tell them
    # apart. Both are needed: a hit matching only an added word still belongs
    # in the results, just not above one matching his own words.
    typed_words: set[str] = set()
    for t in query.terms + query.phrases:
        typed_words |= nlp.content_words(t)
    for g in query.or_groups:
        # An OR group he wrote himself (`alice OR bob`) is typed; one the
        # expansion built leads with the word he typed and adds the rest.
        typed_words |= nlp.content_words(g[0])
    added_words: set[str] = set()
    for synonyms in query.expansions.values():
        for w in synonyms:
            added_words |= nlp.content_words(w)
    added_words -= typed_words
    asked_now = bool(typed_words & NOW_WORDS)
    last_chapter = con.execute(
        "SELECT MAX(c.id) m FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (world_id,)).fetchone()["m"] if asked_now else None
    ranking = {"typed": typed_words, "added": added_words,
               "now": asked_now, "last_chapter": last_chapter}
    out: list[dict] = []

    def about_them(text, entity_id, extra=None) -> bool:
        """Is this row about an entity the question named, or one hop from it?

        A row filed under someone else still counts when it NAMES one of them:
        "Rufus interprets Penelope's questioning of Utarou" is filed under
        Rufus and is entirely about the pair."""
        if not anchored:
            return True
        if entity_id in blocked or (extra or {}).get("entity_b") in blocked:
            return False       # a junior does not answer for his father
        if entity_id in allow:
            return True
        if extra and extra.get("entity_b") in allow:
            return True
        w = nlp.content_words(text)
        return any(nw and (nw & w) for nw in anchor_words.values())

    def add(kind, row, text, entity_id=None, chapter_id=None, fp=None, extra=None):
        if banned and (banned & nlp.content_words(text)):
            return
        if kind in ("fact", "relationship", "thread", "event") and                 not about_them(text, entity_id, extra):
            return
        hit = {"kind": kind, "id": row["id"], "text": text,
               "entity_id": entity_id, "chapter_id": chapter_id,
               "fts_rank": row.get("fts_rank"),
               "confidence": row.get("confidence"),
               "band": band(row.get("confidence")),
               "band_key": confidence.band_key(row.get("confidence")),
               "status": row.get("status"), "fingerprint": fp,
               # THE CLAIM, for W_CLAIM: a query word inside `obj` is the row
               # answering the question, not merely containing the word.
               "pred": row.get("pred"), "obj": row.get("obj"),
               "sources": source_count(con, kind, row["id"])}
        if not _keep(hit, allowed):
            return
        cite = cited_sentence(con, kind, row["id"]) if kind in HOME else None
        hit["cite"] = cite
        if cite and cite.get("ordinal") is not None:
            hit["ordinal"] = cite["ordinal"]
        if extra:
            hit.update(extra)
        hit["rank"] = rank(hit, anchored, near, query.phrases, **ranking)
        # THE REASON, CARRIED WITH THE ROW (plan 12.1). Computed here rather
        # than on the page: the page has no access to the query, and a
        # ranking a reader cannot interrogate is one he has to take on faith.
        hit["why"] = why(hit, anchored=anchored, near_chapter=near,
                         phrases=query.phrases, **ranking)
        out.append(hit)

    # -- facts: by index, and then BY ID for every entity the query named.
    seen_facts: set[int] = set()
    sql_fact = (
        # WHO SAID IT rides along with the claim (plan 6.1, shown in 12.2).
        # Thirteen of his facts are a character speaking and four of those are
        # one king describing a province he wants rid of; a results page that
        # prints those in the narrator's ink is a page that cannot be trusted.
        "SELECT f.id, f.statement, f.entity_id, f.chapter_id, f.status, "
        "f.confidence, f.pred, f.obj, f.voice, f.speaker_id, "
        "sp.name speaker_name, e.name entity_name {rank} "
        "FROM {src} JOIN entities e ON f.entity_id=e.id "
        "LEFT JOIN entities sp ON f.speaker_id=sp.id "
        "WHERE {where} AND e.world_id=? AND f.status != 'obsolete' {order} LIMIT ?")

    def add_fact(d):
        add("fact", d, "%s: %s" % (d["entity_name"], d["statement"]),
            d["entity_id"], d["chapter_id"],
            fp=nlp.fingerprint(d["entity_id"], d["pred"] or "", d["obj"] or ""),
            extra={"voice": d.get("voice"), "speaker_id": d.get("speaker_id"),
                   "speaker_name": d.get("speaker_name")})

    for r in con.execute(sql_fact.format(
            rank=", rank AS fts_rank",
            src="fts_facts JOIN facts f ON f.id=fts_facts.rowid",
            where="fts_facts MATCH ?", order="ORDER BY rank"),
            (expr, world_id, per_kind)):
        d = dict(r)
        seen_facts.add(d["id"])
        add_fact(d)
    if anchored:
        marks = ",".join("?" * len(anchored))
        for r in con.execute(sql_fact.format(
                rank="", src="facts f", where="f.entity_id IN (%s)" % marks,
                order="ORDER BY f.confidence DESC"),
                list(anchored) + [world_id, per_kind]):
            d = dict(r)
            if d["id"] not in seen_facts:
                add_fact(d)

    # -- events
    for r in con.execute(
        "SELECT ev.id, ev.description, ev.chapter_id, ev.status, ev.confidence, "
        "ev.story_day, ev.in_world_date, rank AS fts_rank FROM fts_events "
        "JOIN events ev ON ev.id=fts_events.rowid "
        "JOIN stories s ON ev.story_id=s.id "
        "WHERE fts_events MATCH ? AND s.world_id=? AND ev.status != 'obsolete' "
        "ORDER BY rank LIMIT ?", (expr, world_id, per_kind)):
        d = dict(r)
        add("event", d, d["description"], None, d["chapter_id"],
            extra={"story_day": d["story_day"]})

    # -- relationships: NEW to search entirely. "Who is X to Y" was
    #    unanswerable before this, on 106 rows that were already cited.
    rel_sql = (
        "SELECT r.id, r.note, r.overview, r.type, r.entity_a, r.entity_b, "
        "r.first_seen_chapter, r.status, r.confidence, "
        "a.name name_a, b.name name_b {rank} FROM {src} "
        "JOIN entities a ON a.id=r.entity_a JOIN entities b ON b.id=r.entity_b "
        "WHERE {where} AND a.world_id=? AND r.status != 'obsolete' {order} LIMIT ?")

    def add_rel(d):
        body = d["overview"] or d["note"] or d["type"] or ""
        text = "%s and %s (%s): %s" % (d["name_a"], d["name_b"],
                                       d["type"] or "related", body)
        add("relationship", d, text.rstrip(": "), d["entity_a"],
            d["first_seen_chapter"], extra={"entity_b": d["entity_b"],
                                            "name_a": d["name_a"],
                                            "name_b": d["name_b"]})

    seen_rel: set[int] = set()
    for r in con.execute(rel_sql.format(
            rank=", rank AS fts_rank",
            src="fts_relationships JOIN relationships r ON r.id=fts_relationships.rowid",
            where="fts_relationships MATCH ?", order="ORDER BY rank"),
            (expr, world_id, per_kind)):
        d = dict(r)
        seen_rel.add(d["id"])
        add_rel(d)
    if anchored:
        marks = ",".join("?" * len(anchored))
        for r in con.execute(rel_sql.format(
                rank="", src="relationships r",
                where="(r.entity_a IN (%s) OR r.entity_b IN (%s))" % (marks, marks),
                order="ORDER BY r.confidence DESC"),
                list(anchored) + list(anchored) + [world_id, per_kind]):
            d = dict(r)
            if d["id"] not in seen_rel:
                add_rel(d)

    # -- threads: the open questions. "What is still unresolved" was likewise
    #    unanswerable, on 112 rows.
    for r in con.execute(
        "SELECT t.id, t.description, t.planted_chapter, t.resolved_chapter, "
        "t.thread_state, t.status, t.confidence, rank AS fts_rank "
        "FROM fts_threads JOIN threads t ON t.id=fts_threads.rowid "
        "JOIN stories s ON t.story_id=s.id "
        "WHERE fts_threads MATCH ? AND s.world_id=? AND t.status != 'obsolete' "
        "ORDER BY rank LIMIT ?", (expr, world_id, per_kind)):
        d = dict(r)
        state = d["thread_state"] or "open"
        add("thread", d, "[%s] %s" % (state, d["description"]), None,
            d["planted_chapter"],
            extra={"thread_state": state,
                   "resolved_chapter": d["resolved_chapter"]})

    # -- entities the query named. Summaries are written from the WHOLE corpus,
    #    so under as-of they are spoilers: the summary is withheld while the
    #    entity itself still shows.
    for eid in anchored:
        r = con.execute(
            "SELECT id, name, type, summary, confidence, status, debut_chapter "
            "FROM entities WHERE id=?", (eid,)).fetchone()
        if not r:
            continue
        d = dict(r)
        summary = "" if allowed is not None else (d["summary"] or "")
        add("entity", d, ("%s (%s): %s" % (d["name"], d["type"], summary)
                          ).rstrip(": "), d["id"], None)

    # -- chapter prose, pinpointed to whole sentences rather than a window.
    for r in con.execute(
        "SELECT ch.id, ch.ordinal, ch.label, ch.title, rank AS fts_rank "
        "FROM fts_chapters JOIN chapters ch ON ch.id=fts_chapters.rowid "
        "JOIN works w ON ch.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE fts_chapters MATCH ? AND s.world_id=? ORDER BY rank LIMIT ?",
            (expr, world_id, min(per_kind, 25))):
        d = dict(r)
        if allowed is not None and d["id"] not in allowed:
            continue
        for s in pinpoint(con, d["id"], words, top=2):
            if banned and (banned & nlp.content_words(s["text"])):
                continue
            hit = {"kind": "chapter", "id": d["id"], "text": s["text"],
                   "entity_id": None, "chapter_id": d["id"],
                   "fts_rank": d["fts_rank"], "confidence": None,
                   "band": "", "band_key": "", "status": None,
                   "ordinal": d["ordinal"], "label": d["label"],
                   "chapter_title": d["title"], "fingerprint": None,
                   "cite": {"sentence_id": s["sentence_id"], "idx": s["idx"],
                            "chapter_id": d["id"], "ordinal": d["ordinal"],
                            "chapter_title": d["title"], "text": s["text"],
                            "anchor_state": "ok",
                            "start_char": s["start_char"],
                            "end_char": s["end_char"]}}
            hit["rank"] = rank(hit, anchored, near, query.phrases)
            out.append(hit)

    out.sort(key=lambda e: -e["rank"])
    return out


PLURAL = {"entity": "entities", "fact": "facts", "event": "events",
          "relationship": "relationships", "thread": "threads",
          "chapter": "chapters"}


def sections(evidence: list[dict]) -> dict:
    """The same evidence, grouped for the page. Simple renders this; Lite and
    Deep render it UNDERNEATH their answer, so the raw hits an answer was built
    from are never hidden behind the prose (his ruling, 2026-09-01)."""
    out: dict = {k: [] for k in PLURAL.values()}
    for e in evidence:
        out[PLURAL[e["kind"]]].append(e)
    return out
