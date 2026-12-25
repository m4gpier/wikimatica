"""The census: who the book is about, counted before any model runs (plan 4.1).

THE MEASURED NEED. A capitalisation census over his 48 chapters found 82
single-word names with three or more uses; 46 were already on the record and
the rest were real names from the twelve chapters no run had reached -
Pinklia (53 uses), Ghaeltifts (31), Aitken, Adamonze, Greylia. The pipeline
had no idea any of them existed until a chapter happened to be read, and a
14B model asked to extract from chapter 39 met "Pinklia" cold.

So: Python reads the whole book once, counts every capitalised name, and
rules on the ones it can rule on. What it cannot rule on it NOMINATES, and
the model rules (rule 4). Nothing here is a verdict about the story - it is a
verdict about the TEXT, which is the only thing a count can be right about.

HIS RULINGS, 2026-09-02 (plan section 15, items 10 to 13):

  - SCOPE: every chapter in the world, at the start of every scan, whatever
    the scan covers. It costs seconds and no tokens, and first-appearance data
    for the whole book is what lets chapter 1's roster say where a name is
    going to turn up.
  - CREATION: the census RULES; it never creates. The door
    (`extract.new_entity`) creates, as chapters are read, so nothing on the
    record has no facts because a COUNT guessed at it. What HE rules on the
    cast list is a different thing and is created at once, through
    `extract.author_entity` - see `routers/cast.py`.
  - THE MODEL'S RULING on what the mechanics would not call: at scan start on
    Everything and Exacting, AND as a button on the cast list, so pending rows
    can be settled on any profile without starting a scan. One code path, two
    triggers.
  - THRESHOLDS: three uses and 80% capitalised, as dials (`census_uses`,
    `census_cap`), tunable per profile. `census_cap` is the gate on being
    SUGGESTED AT ALL, not merely on being ruled mechanically: below the line
    a name is not listed, not counted and not put to the model, on EVERY
    profile. The one exemption is a name the record already holds - "if an
    entity is created and approved then it's been created and approved for a
    reason, this gate is just to quickly and cheaply figure out potential
    entities".

    WHAT "FAILS THE MACHINE TEST" MEANS, and I read it wrong once: a name
    that CLEARS the ratio and the mechanics still decline to call - a title, a
    noise, a function word. Those are nominated, and `census_rule` decides
    whether the model is asked. A name the ratio rejects is not a name.

WHAT THE RATIO IS COUNTED OVER. A word at the start of a sentence is
capitalised because it is at the start of a sentence, so it says nothing
about whether it is a name; the same goes for the first word inside an
opening quotation mark. Both are excluded from the ratio entirely - they are
neither evidence for nor against. `uses` counts every occurrence, because
"53 uses" is what a person means by how often a name appears.
"""
import hashlib
import json
import re
import sqlite3
import time
from collections import defaultdict

from . import db, db_next, matrix, nlp, runlog

# The starting thresholds, his ruling. Dials override; these are what a
# profile that states none of them runs with.
#
# THE RATIO IS A HARD GATE, and his ruling on it is flat: "there needs to be
# at least an 80% capitalisation rate to be suggested in the first place".
# Below CAP a name is not listed, not counted and not asked about, on EVERY
# profile. No profile ships a FLOOR below its CAP.
#
#   at or above CAP     counted. The mechanics rule it an entity, or - for a
#                       title, a noise or a function word - decline to, and
#                       then it is NOMINATED and `census_rule` decides whether
#                       the model is asked.
#   below CAP           not suggested at all.
#
# FAILING THE MACHINE TEST MEANS THE SECOND CASE, and this comment is where I
# got it wrong once: I read "things that fail the machine test should still
# have a chance to be suggested to the LLM on max" as "names below the ratio",
# opened the band down to 0.0 on Everything, and put `The` (2,585 uses, 0%
# capitalised), `To`, `Of` and `And` on his cast list. A name the RATIO
# rejects is not a name. A name the ratio ACCEPTS and the mechanics still will
# not call - `Duke` at 87%, `Hmm` and `Urgh` at 100% - is the thing the model
# exists to rule on, and `census_rule` is the dial that buys it.
#
# FLOOR remains a dial, because he asked for dials everywhere and a single run
# may want to go looking. It is not a profile's normal lever.
USES = 3
CAP = 0.80
FLOOR = 0.80          # never shipped below CAP; see above

# Batch size for the model's ruling. Twenty names with two sentences each is
# roughly 1,200 tokens of prompt - one small question, per rule 2. A dial,
# like `citation_batch` and `sweep_batch` beside it: a backend paying a
# start-up cost per call wants more in each, and a model with a small window
# wants fewer.
BATCH = 20

# A candidate must be at least this long. One letter is an initial or a
# list marker, never a name worth an entry on its own.
MIN_LEN = 2

_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_OPEN_QUOTE = re.compile(r"[\"“‘']")
# Words that may sit inside a multi-word name without breaking it.
JOINERS = ("of", "the")
NL = "\n"

# MEASURED ON HIS BOOK, 2026-09-02, and every one of these was a candidate
# with a straight face before it was handled. Longest first: `n't` must be
# tried before `'t` would be, and `'ve` before `'e`.
CONTRACTIONS = ("n't", "n’t", "'re", "’re", "'ve", "’ve", "'ll", "’ll",
                "'s", "’s", "'m", "’m", "'d", "’d", "'t", "’t", "'", "’")

# Noises a person makes, and the words a line of dialogue starts with. Like
# TITLES these are never RULED by the mechanics - `Hmm` came back at 15 uses
# and a 1.00 ratio on his book, which is a count being confidently wrong -
# but they are still nominated, because a story may have a god called Ha.
NOISE = frozenset("""
hmm hm mm mmm ah aah oh ooh uh uhh um umm huh hey heh ha haha hah eh er erm
wow ugh yeah yep yes nope nah okay ok alright right well sure please thanks
thank sorry wait look listen hello hi bye goodbye damn god gods hell christ
jesus oi ow ouch shh hush hooray aha oops phew tsk urgh argh agh arg grr
gah hmph tch pfft nngh mmph psh meh yikes gosh blimey
""".split())

# A RANK IS NOT A PERSON. The audit's census of his book found `Duke`,
# `Uncle` and `Governer` above the ratio line - capitalised nearly every time,
# used often, and not one of them a thing worth an entry. Anyone can be given
# a title, which is precisely what makes a count unable to rule on one: these
# are always nominated to the model, whatever their numbers say. `Duke of
# Dracons` is a different candidate and is ruled on its own.
TITLES = frozenset("""
mr mrs ms miss sir dame lord lady king queen prince princess duke duchess
earl count countess baron baroness emperor empress captain colonel major
general admiral sergeant corporal doctor dr professor father mother uncle
aunt granny grandma grandad grandpa nan nana papa mama mum mom dad daddy
mummy son daughter brother sister cousin nephew niece master mistress
madam madame monsieur lieutenant sheriff mayor governor governer chief
elder saint pope bishop priest templar reverend abbot warden steward
""".split())

# Narrow, high-precision cues. This is not `guess_entity_type`, which returns
# `character` when nothing matches - a coin flip wearing a lab coat, and the
# census is read by the door. NULL is an honest answer here.
KIND_CUES = (
    ("character", r"\b(?:Lord|Lady|Captain|King|Queen|Prince|Princess|Sir|"
                  r"Dame|Doctor|Dr\.|Master|Mistress|Sister|Brother|General|"
                  r"Templar|Saint|Mr\.?|Mrs\.?|Miss|Uncle|Aunt)\s+{n}\b"),
    ("character", r"\b{n}\s+(?:said|says|asked|replied|answered|whispered|"
                  r"shouted|muttered|thought|laughed|smiled|nodded|shrugged)\b"),
    ("character", r"\b{n}\s+(?:walked|ran|flew|stood|sat|drew|struck|ate|"
                  r"drank|slept|turned|reached|grabbed|took|held|bowed)\b"),
    # `to` and `from` take a PERSON as readily as a place - `bowed to
    # Pinklia` is not a map reference - so those two need `the` in front of
    # the name before they count as a cue at all.
    ("location", r"\b(?:in|at|near|outside|inside|through|across|into)\s+"
                 r"(?:the\s+)?{n}\b|"
                 r"\b(?:to|from|towards|toward)\s+the\s+{n}\b"),
    ("species", r"\b{n}s\s+(?:were|are|have|attacked|gathered|marched|live|"
                r"hunt)\b"),
)


# --------------------------------------------------------------------------
# Reading the book
# --------------------------------------------------------------------------
def _chapters(con: sqlite3.Connection, world_id: int) -> list:
    return con.execute(
        "SELECT c.id, c.ordinal, c.text FROM chapters c "
        "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=? AND c.text IS NOT NULL AND c.text != '' "
        "AND c.role != 'excluded' "
        "ORDER BY c.ordinal, c.id", (world_id,)).fetchall()


def _spans(con: sqlite3.Connection, chapter_id: int, text: str) -> list:
    """Sentence spans, from the index if it is built and from spaCy if not.

    THE INDEX FIRST, because it is already there for every chapter a scan has
    touched and reading it is a query rather than a parse. A world being
    scanned for the first time has none, and then this pays for the parse
    once - which is the whole cost of the census on a fresh world.
    """
    rows = con.execute(
        "SELECT start_char, end_char FROM sentences WHERE source_kind='chapter'"
        " AND source_id=? AND idx > 0 ORDER BY idx", (chapter_id,)).fetchall()
    if rows:
        n = len(text)
        out = [(r["start_char"], r["end_char"]) for r in rows
               if 0 <= r["start_char"] < r["end_char"] <= n]
        if out:
            return out
    return nlp.split(text)


def _walk(text: str, spans: list) -> list:
    """One list of `(word, mid_sentence)` per sentence, in reading order.

    `mid_sentence` is False for the first word of the sentence and for the
    first word after an opening quotation mark, and True everywhere else.
    Possessive endings are stripped, so `Alice's` counts as `Alice` - a
    tokeniser matter, and one the audit found producing phantom candidates.
    """
    out = []
    for s, e in spans:
        chunk = text[s:e]
        words: list[tuple[str, bool]] = []
        fresh = True          # the next word opens a sentence or a quotation
        pos = 0
        for m in _TOKEN.finditer(chunk):
            # Anything between the last word and this one that opens a quote
            # makes the next word a sentence-opener again.
            if _OPEN_QUOTE.search(chunk[pos:m.start()]):
                fresh = True
            pos = m.end()
            word = m.group(0)
            for tail in CONTRACTIONS:
                if word.endswith(tail) and len(word) > len(tail):
                    word = word[:-len(tail)]
                    break
            if word:
                words.append((word, not fresh))
            fresh = False
        out.append(words)
    return out


def _capitalised(word: str) -> bool:
    """Is this word's capital EVIDENCE that it is a name?

    Three ways a capital says nothing, all measured on his book:

    - SHOUTING. `THE` was counted 2,585 times and `TO` 1,523, every one of
      them from a line of dialogue in capitals. A word in full capitals is
      emphasis, and a name that is ever shouted is also written normally
      somewhere, so nothing real is lost by ignoring the shout.
    - `I`. English capitalises exactly one word by orthography rather than
      because it is a name. Counting it gives a perfect ratio and a
      three-hundred-use candidate.
    - A STUTTER. `W-what` came back with 20 uses. A hyphenated word whose
      first part is a single letter is someone stammering.
    """
    if not word or not word[0].isupper():
        return False
    if len(word) > 1 and word.isupper():
        return False
    if word == "I":
        return False
    head = word.split("-")[0]
    return not (len(head) == 1 and "-" in word)


def _phrases(sentences: list) -> set:
    """Multi-word candidates: runs of capitalised words, `of` or `the` allowed
    between two of them. `Duke of Dracons`, `Mountain Keep`, `Body of Water`.

    Discovered only from a run whose FIRST word is capitalised MID-sentence,
    so a sentence that merely begins with `The Queen` does not manufacture a
    name. Counting them honestly is a separate pass - see `take`.
    """
    found = set()
    for words in sentences:
        i = 0
        while i < len(words):
            word, mid = words[i]
            if not (_capitalised(word) and mid
                    and word.lower() not in JOINERS):
                i += 1
                continue
            run = [word]
            j = i + 1
            while j < len(words):
                nxt, _ = words[j]
                if _capitalised(nxt):
                    run.append(nxt)
                    j += 1
                elif (nxt.lower() in JOINERS and j + 1 < len(words)
                      and _capitalised(words[j + 1][0])):
                    run.append(nxt.lower())
                    run.append(words[j + 1][0])
                    j += 2
                else:
                    break
            if len(run) > 1:
                found.add(tuple(w.lower() for w in run))
            i = max(j, i + 1)
    return found


# --------------------------------------------------------------------------
# The census itself
# --------------------------------------------------------------------------
def dial(con: sqlite3.Connection, name: str, fallback, **scopes):
    """One census setting, as the profile resolves it, coerced to the shape of
    its own default so a typed-in string cannot change what a number means."""
    value, _ = matrix.layered(con, name, **scopes)
    if value is None or value == "":
        return fallback
    try:
        return type(fallback)(value)
    except (TypeError, ValueError):
        return fallback


def _lines(con: sqlite3.Connection, **scopes) -> tuple:
    """`(uses, cap, floor)` — the three lines, as the profile resolves them.

    The floor is clamped to the cap: a profile that sets it higher is asking
    for a band that runs backwards, and the honest reading of that is "do not
    nominate anything the mechanics would not rule".
    """
    uses = max(1, dial(con, "census_uses", USES, **scopes))
    cap = min(1.0, max(0.0, dial(con, "census_cap", CAP, **scopes)))
    floor = min(cap, max(0.0, dial(con, "census_floor", FLOOR, **scopes)))
    return uses, cap, floor


def _common() -> frozenset:
    from . import candidates
    return candidates.COMMON


# EVERYTHING THE CENSUS READS, so the cache below can be trusted. Each of
# these was found by a test failing when it was missing, which is the right
# way round: a cache is only as honest as its list of inputs, and a forgotten
# input is a wrong answer that never corrects itself.
_INPUTS = (
    # the manuscript itself
    ("SELECT c.id || ':' || COALESCE(c.content_hash,'') || ':' || "
     "COALESCE(LENGTH(c.text),0) || ':' || c.role AS k FROM chapters c "
     "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
     "WHERE s.world_id=? ORDER BY c.id"),
    # what the record already holds — a name with an entry is EXEMPT from the
    # ratio gate, so gaining or renaming one changes what the count rules
    ("SELECT name AS k FROM entities WHERE world_id=? AND status != 'obsolete' "
     "ORDER BY name"),
    ("SELECT a.alias AS k FROM aliases a JOIN entities e ON a.entity_id=e.id "
     "WHERE e.world_id=? ORDER BY a.alias"),
    # a name he deleted outranks the count
    ("SELECT value AS k FROM tombstones WHERE world_id=? AND kind='entity' "
     "ORDER BY value"),
    # and what the last count LEFT BEHIND: a census sweeps rows that no longer
    # qualify, so a `cast_candidates` table changed by anything else would go
    # uncleaned forever. The count is enough — a ruling changes `ruled_by` and
    # not the count, so ruling on a name does not force a recount.
    ("SELECT COUNT(*) AS k FROM cast_candidates WHERE world_id=?"),
)


def fingerprint(con: sqlite3.Connection, world_id: int, lines: tuple) -> str:
    """What the census READ, as one string. Two counts over the same inputs
    must produce the same answer, so if this has not moved there is nothing to
    recount.

    `LENGTH(text)` rides along with `content_hash` because the hash is set by
    the ingest and a chapter typed straight into the app may not have one; a
    hash that is NULL for every row would fingerprint every world alike.

    The LINES are in it because a changed threshold re-rules every mechanical
    row even when not a word of the book has moved.
    """
    parts = []
    for sql in _INPUTS:
        parts.append("|".join(str(r["k"]) for r in
                              con.execute(sql, (world_id,))))
    parts.append(f"{lines[0]}/{lines[1]}/{lines[2]}")
    return hashlib.sha256("#".join(parts).encode()).hexdigest()[:32]


def take(con: sqlite3.Connection, world_id: int, *, say=None, force=False,
         **scopes) -> dict:
    """Count every name in the world's manuscript and rule what can be ruled.

    Pure Python: no call, no token, no network. Returns what it found.

    HIS RULINGS ARE NEVER OVERWRITTEN, and neither are the model's: a row
    whose `ruled_by` is `author` or `model` has its counts refreshed and its
    ruling left exactly as it stands. Only `none` and `mechanical` rows are
    re-ruled, which is what makes running this at the start of every scan safe.

    CACHED ON WHAT IT READ (his report, 2026-09-03: *"I already did a census,
    so that should absolutely be cached unless something changes"*). The scope
    is still every chapter in the world — that is his own ruling of
    2026-09-02, and it is what gives chapter 1's roster the first-appearance
    data for names that do not turn up until chapter 40. What was wrong was
    paying for it twice: on his book that is 48 chapters of spaCy for an
    answer that had not moved.

    `force` is the Count names button. He pressed it deliberately, so it
    counts.
    """
    t0 = time.time()
    uses_line, cap_line, floor_line = _lines(con, **scopes)
    mark = fingerprint(con, world_id, (uses_line, cap_line, floor_line))
    # READ DIRECTLY: `db.get_setting` raises on a key with no shipped default,
    # and this key is per-world, so there is no default to ship.
    seen = con.execute("SELECT value FROM settings WHERE key=?",
                       (f"census_read_{world_id}",)).fetchone()
    if not force and seen:
        try:
            held = json.loads(seen["value"])
        except (ValueError, TypeError):
            held = {}
        if held.get("mark") == mark:
            # THE LAST REAL ANSWER, echoed. Counting the table instead would
            # give a DIFFERENT number — it holds rows he ruled that the
            # manuscript no longer contains, which a count never sees and
            # never sweeps — so `candidates` would mean one thing cached and
            # another fresh. One key, one meaning.
            out = dict(held.get("out") or {})
            # WHAT EXISTS IS ECHOED; WHAT THIS CALL DID IS ZERO. `candidates`,
            # `ruled` and `pending` describe the record and are still true.
            # `chapters`, `dropped` and `seconds` describe the WORK, and this
            # call did none — echoing them would have a cached census claim to
            # have swept a row it never looked at.
            out.update({"chapters": 0, "dropped": 0, "seconds": 0.0,
                        "cached": True})
            if say:
                say(f"Census: {out.get('candidates', 0)} name(s) already "
                    "counted and nothing has changed — reading nothing.",
                    runlog.HEADLINE)
            return out
    chapters = _chapters(con, world_id)
    if not chapters:
        return {"chapters": 0, "candidates": 0, "ruled": 0, "pending": 0,
                "seconds": 0.0}
    if say:
        say(f"Census: reading {len(chapters)} chapter"
            f"{'' if len(chapters) == 1 else 's'} for names — no calls, no "
            "tokens.", runlog.HEADLINE)

    # surface form -> count, so the stored name is the manuscript's own most
    # frequent spelling (his ruling on casing, plan 4.2 step 5).
    forms: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    total: dict[str, int] = defaultdict(int)       # every occurrence
    mid: dict[str, int] = defaultdict(int)         # occurrences mid-sentence
    caps: dict[str, int] = defaultdict(int)        # of those, capitalised
    first: dict[str, int] = {}
    # ...AND LAST (2026-09-04, his ruling). The census reads every chapter
    # of the book before any scan, and was keeping only where a name enters;
    # the same walk says where it leaves, for nothing, and the far end of a
    # name's life is what window nomination otherwise waits on a mentions
    # index for.
    last: dict[str, int] = {}
    sample: dict[str, list[str]] = defaultdict(list)
    per_chapter: list[tuple] = []

    for ch in chapters:
        text = ch["text"] or ""
        sentences = _walk(text, _spans(con, ch["id"], text))
        per_chapter.append((ch["id"], text, sentences))
        for words in sentences:
            for word, is_mid in words:
                if len(word) < MIN_LEN:
                    continue
                key = word.lower()
                total[key] += 1
                if is_mid:
                    mid[key] += 1
                    if _capitalised(word):
                        caps[key] += 1
                        forms[key][word] += 1
                first.setdefault(key, ch["id"])
                last[key] = ch["id"]

    # MULTI-WORD, COUNTED HONESTLY. The runs above find where a phrase is
    # capitalised; this second walk finds every occurrence of it whatever the
    # casing, so `Body of Water` gets a real ratio rather than 1.0 by
    # construction. Cheap: set lookups over words already in memory.
    phrases: set = set()
    for _cid, _text, sentences in per_chapter:
        phrases |= _phrases(sentences)
    # A word wholly inside a longer name is not a name of its own. `Mountain`
    # and `Keep` are not two candidates beside `Mountain Keep`, and `Duke` is
    # only a candidate at all if the book ever says `Duke` without `of
    # Dracons` after it. Counted, not assumed: a word is dropped only when
    # EVERY capitalised use of it was inside a phrase.
    inside: dict[str, int] = defaultdict(int)
    if phrases:
        widths = sorted({len(p) for p in phrases})
        for cid, _text, sentences in per_chapter:
            for words in sentences:
                low = [w.lower() for w, _m in words]
                for i in range(len(words)):
                    for width in widths:
                        if i + width > len(words):
                            break
                        key = tuple(low[i:i + width])
                        if key not in phrases:
                            continue
                        name = " ".join(key)
                        total[name] += 1
                        mid[name] += 1
                        if all(_capitalised(words[i + k][0])
                               for k in range(width)
                               if low[i + k] not in JOINERS):
                            caps[name] += 1
                            forms[name][" ".join(
                                words[i + k][0] for k in range(width))] += 1
                            for k in range(width):
                                if low[i + k] not in JOINERS:
                                    inside[low[i + k]] += 1
                        first.setdefault(name, cid)
                        last[name] = cid

    # Two sentences of context each, for the kind cue. Intersected against
    # the words the sentence actually holds rather than looped over every
    # candidate: his book has 15,226 sentences and around a thousand
    # candidates, and the loop written the other way round is fifteen million
    # comparisons for two lines of quotation.
    wanted = {k for k in total if total[k] >= uses_line and caps.get(k)}
    heads = defaultdict(set)
    for key in wanted:
        heads[key.split(" ")[0]].add(key)
    for _cid, _text, sentences in per_chapter:
        for words in sentences:
            low = {w.lower() for w, _m in words}
            line = None
            for head in low & heads.keys():
                for key in heads[head]:
                    if len(sample[key]) >= 2:
                        continue
                    if line is None:
                        line = " ".join(w for w, _m in words)
                    if " " not in key or key in line.lower():
                        sample[key].append(line[:220])

    common = _common()
    existing = {(r["name"] or "").lower(): r for r in con.execute(
        "SELECT id, name, type FROM entities WHERE world_id=? AND "
        "status != 'obsolete'", (world_id,))}
    aliased = {(r["alias"] or "").lower(): r["entity_id"] for r in con.execute(
        "SELECT a.alias, a.entity_id FROM aliases a JOIN entities e ON "
        "a.entity_id=e.id WHERE e.world_id=?", (world_id,))}
    tombs = {(r["value"] or "").lower() for r in con.execute(
        "SELECT value FROM tombstones WHERE world_id=? AND kind='entity'",
        (world_id,))}
    held = {(r["name"] or "").lower(): r for r in con.execute(
        "SELECT name, ruling, ruled_by FROM cast_candidates WHERE world_id=?",
        (world_id,))}

    kept = ruled = pending = 0
    listed: list[str] = []
    for key in sorted(total):
        if total[key] < uses_line or not caps.get(key):
            continue
        if " " not in key and inside.get(key, 0) >= caps[key]:
            continue
        ratio = caps[key] / mid[key] if mid.get(key) else 0.0
        name = max(forms[key].items(), key=lambda kv: (kv[1], kv[0]))[0] \
            if forms.get(key) else key
        cue = _kind_cue(name, " ".join(sample.get(key, [])))
        row = held.get(key)
        if row and row["ruled_by"] in ("author", "model"):
            # HIS RULING AND THE MODEL'S BOTH SURVIVE A RECOUNT, whatever the
            # ratio says. Only the numbers move. A ruling is an answer; the
            # gate below is a question, and a question already answered is not
            # asked again.
            con.execute(
                "UPDATE cast_candidates SET uses=?, cap_ratio=?, "
                "first_chapter=?, last_chapter=?, kind_cue=? WHERE world_id=? "
                "AND name=? COLLATE NOCASE",
                (total[key], round(ratio, 4), first.get(key), last.get(key),
                 cue, world_id, key))
            kept += 1
            ruled += 1
            listed.append(key)
            continue
        ruling, kind, owner = _mechanical(
            key, name, ratio, total[key], uses_line, cap_line, cue,
            common, existing, aliased, tombs)

        # THE RATIO IS THE GATE ON BEING SUGGESTED AT ALL (his ruling,
        # 2026-09-02, after seeing the first list): "at least an 80%
        # capitalisation rate to be suggested in the first place". Below the
        # line a name is not listed, not counted and not put to the model.
        #
        # Measured on Monster Girls: 210 candidates down to 90, and the
        # pending list the model is asked about from 112 to about 14. What
        # went was `Right` (155 uses at 4%), `Like` (143 at 1%), `Well`,
        # `Can`, `More`, `Looking`, `Ya` — a page of sentence artefacts
        # standing between him and the names. This replaces the narrower
        # function-word rule that used to sit here, which said the same thing
        # about a shorter list of words.
        #
        # WHAT THE RECORD ALREADY HOLDS IS EXEMPT, in his words: "if an entity
        # is created and approved then it's been created and approved for a
        # reason, this gate is just to quickly and cheaply figure out
        # POTENTIAL entities". A name with an entry is not a suggestion.
        # `owner` is exactly that test — `_mechanical` sets it only where the
        # name IS an entity, IS an alias of one, or is the plural of one — and
        # without the exemption his own `Church` (84 uses at 35%), `Legacy
        # Skill`, `Tier` and nine more would vanish from the screen he asked
        # to have them shown on.
        #
        # THE GATE IS THE RATIO, on every profile. `census_floor` is a dial
        # for a run that deliberately wants to go looking, and no profile
        # ships it below `census_cap` - so in ordinary use this line and the
        # cap are the same line, and a name the ratio rejects never appears.
        #
        # What a profile chooses is `census_rule`: whether the model is asked
        # about the names that CLEAR the ratio and the mechanics still decline
        # to call. That is what "fails the machine test" means.
        if ratio < floor_line and owner is None:
            continue
        kept += 1
        listed.append(key)
        con.execute(
            "INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
            "first_chapter, last_chapter, kind_cue, ruling, ruled_kind, "
            "ruled_owner, ruled_by, ruled_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(world_id, name) DO UPDATE SET uses=excluded.uses, "
            "cap_ratio=excluded.cap_ratio, first_chapter=excluded.first_chapter, "
            "last_chapter=excluded.last_chapter, "
            "kind_cue=excluded.kind_cue, ruling=excluded.ruling, "
            "ruled_kind=excluded.ruled_kind, ruled_owner=excluded.ruled_owner, "
            "ruled_by=excluded.ruled_by, ruled_at=excluded.ruled_at",
            (world_id, name, total[key], round(ratio, 4), first.get(key),
             last.get(key), cue, ruling, kind, owner,
             "mechanical" if ruling != "pending" else "none", db_next.now()))
        if ruling == "pending":
            pending += 1
        else:
            ruled += 1

    # AND WHAT NO LONGER QUALIFIES GOES. Without this, turning the gate on
    # leaves every row it now excludes sitting on the screen with stale
    # numbers — 120 of them on his book — and a name he cuts from the
    # manuscript would linger for ever. A row HE or the MODEL ruled is never
    # swept: that is a decision, and only a count is being redone here.
    swept = 0
    if listed:
        marks = ",".join("?" * len(listed))
        swept = con.execute(
            f"DELETE FROM cast_candidates WHERE world_id=? AND "
            f"ruled_by IN ('none','mechanical') AND "
            f"lower(name) NOT IN ({marks})",
            (world_id, *listed)).rowcount or 0
    con.commit()

    # WHAT IT READ, so the next census can tell whether it needs to read it
    # again. Stored only on a completed count: a run that raised halfway must
    # not leave a mark saying the book has been read.
    out = {"chapters": len(chapters), "candidates": kept, "ruled": ruled,
           "pending": pending, "dropped": swept, "cached": False,
           "seconds": round(time.time() - t0, 1)}
    # RECOMPUTED, not the one from the top. A census SWEEPS candidates that no
    # longer qualify, so the row count it started with is not the one the next
    # call will see — storing the opening mark left every census stale and it
    # took THREE runs to settle. Found on his own record during the pre-flight
    # for a full scan, 2026-09-03; the unit test had missed it because by then
    # enough counts had run for the number to stop moving.
    db.set_setting(
        con, f"census_read_{world_id}",
        json.dumps({"mark": fingerprint(
            con, world_id, (uses_line, cap_line, floor_line)), "out": out}))
    con.commit()
    if say:
        say(f"Census: {kept} name{'' if kept == 1 else 's'} counted — "
            f"{ruled} the mechanics could rule, {pending} waiting "
            f"({out['seconds']:.0f}s).", runlog.HEADLINE)
    return out


def _kind_cue(name: str, text: str) -> str | None:
    """What the prose DOES with this name, or None. Never a guess.

    A CONTESTED CUE IS NO CUE. `The guard bowed to Pinklia` reads as a place
    to the location pattern and `Pinklia said` reads as a person to the
    speech one; taking whichever is listed first would make the order of a
    tuple in this file into a verdict about his story. Two kinds matching is
    exactly the case the model exists to settle.
    """
    if not text:
        return None
    n = re.escape(name)
    hit = set()
    for kind, pattern in KIND_CUES:
        try:
            if re.search(pattern.format(n=n), text, re.I):
                hit.add(kind)
        except re.error:                                     # pragma: no cover
            continue
    return hit.pop() if len(hit) == 1 else None


def _singulars(name: str) -> list:
    low = name.lower()
    out = []
    if low.endswith("ies") and len(low) > 4:
        out.append(low[:-3] + "y")
    if low.endswith("es") and len(low) > 3:
        out.append(low[:-2])
    if low.endswith("s") and len(low) > 2:
        out.append(low[:-1])
    return out


def _mechanical(key, name, ratio, uses, uses_line, cap_line, cue,
                common, existing, aliased, tombs) -> tuple:
    """`(ruling, ruled_kind, ruled_owner)` with no model involved.

    The order is the order of certainty. A name he deleted outranks a name
    the record holds, which outranks a count.
    """
    if key in tombs:
        return "banished", None, None
    hit = existing.get(key)
    if hit:
        return "entity", hit["type"], hit["id"]
    if key in aliased:
        return "alias", None, aliased[key]
    for singular in _singulars(key):
        owner = existing.get(singular)
        if owner:
            # `Dragons` is the plural of the species `Dragon`, not a second
            # entity. Names, not verdicts about the story: the cast list can
            # overrule it, and a plural that is really a faction is exactly
            # the sort of thing he would.
            return "alias", None, owner["id"]
    if key in common or key in TITLES or key in NOISE:
        # A capitalised function word is a sentence artefact whatever the
        # count says, a rank belongs to whoever holds it this chapter, and
        # `Hmm` is a noise. None is refused - all are nominated, so the model
        # still sees them and `King Oldsman` is not lost with `King`.
        return "pending", cue, None
    if uses >= uses_line and ratio >= cap_line:
        return "entity", cue, None
    return "pending", cue, None


# --------------------------------------------------------------------------
# The model's ruling on what the mechanics would not call
# --------------------------------------------------------------------------
HEAD = (
    "Below are names the manuscript uses that a count could not settle. For "
    "EACH one, say which of these it is:" + NL
    + "  entity - a person, place, thing, group or idea worth its own wiki "
      "entry" + NL
    + "  alias  - another name for something already on the record; give its "
      "name in `of`" + NL
    + "  title  - a rank or form of address anyone can be given (King, Uncle, "
      "Captain), not one specific thing" + NL
    + "  word   - an ordinary word that happens to be capitalised here" + NL
    + "Answer for every name given and for no other. Where you say `entity`, "
    "give its `kind` from: {types}.{own}" + NL
    + "Judge from the sentences, not from how the word looks." + NL)


def pending(con: sqlite3.Connection, world_id: int, limit: int = 0) -> list:
    rows = con.execute(
        "SELECT * FROM cast_candidates WHERE world_id=? AND ruling='pending' "
        # THE MOST NAME-LIKE FIRST. A ratio of 0.42 (`God`) is a better bet
        # than 155 uses at 0.04 (`Right`), and where a cap cuts the list
        # short it should cut off the artefacts, not the names.
        "ORDER BY cap_ratio DESC, uses DESC, name COLLATE NOCASE",
        (world_id,)).fetchall()
    return rows[:limit] if limit else rows


def _evidence_for(con: sqlite3.Connection, world_id: int, names: list,
                  limit: int = 2) -> dict:
    """`{name: [sentence, ...]}` — up to `limit` lines each, in one pass.

    From the CHAPTER TEXT, not the sentence index: `sentences` stores offsets
    rather than prose, and the whole batch is served by one walk of the book
    instead of a LIKE scan per name. Reading stops as soon as every name in
    the batch has its quota, which on a book this size is usually chapter one.
    """
    out = {n: [] for n in names}
    if not names:
        return out
    patterns = {n: re.compile(rf"[^.!?]*\b{re.escape(n)}\b[^.!?]*[.!?]")
                for n in names}
    for row in con.execute(
            "SELECT c.text FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories st ON w.story_id=st.id WHERE st.world_id=? "
            "AND c.role != 'excluded' "
            "ORDER BY c.ordinal, c.id", (world_id,)):
        text = row["text"] or ""
        short = [n for n in names if len(out[n]) < limit]
        if not short:
            break
        for name in short:
            for m in patterns[name].finditer(text):
                line = " ".join(m.group(0).split())
                if 20 <= len(line) <= 240:
                    out[name].append(line)
                if len(out[name]) >= limit:
                    break
    return out


def rule(con: sqlite3.Connection, world_id: int, *, model="", provider=None,
         res=None, run_id=None, say=None, limit: int = 0, **scopes) -> dict:
    """Put the pending candidates to the model, twenty at a time.

    ONE JOB PER CALL (rule 2): every name in the batch gets the same single
    question - what is this - and the answer is four labels wide. The reply is
    CHECKED in Python (rule 3): a name that was not asked about is dropped, a
    kind outside the world's own list is ignored, and an `of` that names
    nothing becomes an entity ruling rather than an alias pointing at air.

    A batch that fails leaves its rows pending. An unavailable check is an
    absent check (rule 4), never a pass.
    """
    from . import call, extract
    rows = pending(con, world_id, limit)
    if not rows:
        return {"asked": 0, "ruled": 0, "batches": 0, "failed": 0}
    allowed = extract.allowed_types(con, world_id)
    mine = extract.custom_types(con, world_id)
    own = ("" if not mine else
           " This story keeps its own kinds as well: "
           + "; ".join(f"`{k}` (he calls these: {lab})" for k, lab in mine)
           + ".")
    known = {(r["name"] or "").lower(): r["id"] for r in con.execute(
        "SELECT id, name FROM entities WHERE world_id=? AND "
        "status != 'obsolete'", (world_id,))}
    for r in con.execute(
            "SELECT a.alias, a.entity_id FROM aliases a JOIN entities e ON "
            "a.entity_id=e.id WHERE e.world_id=?", (world_id,)):
        known.setdefault((r["alias"] or "").lower(), r["entity_id"])

    schema = {"type": "object", "properties": {"rulings": {
        "type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"},
            "is": {"type": "string",
                   "enum": ["entity", "alias", "title", "word"]},
            "kind": {"type": "string"},
            "of": {"type": "string"}},
            "required": ["name", "is"]}}}, "required": ["rulings"]}

    size = max(1, dial(con, "census_batch", BATCH, **scopes))
    batches = [rows[i:i + size] for i in range(0, len(rows), size)]
    if say:
        say(f"Census: asking about {len(rows)} name"
            f"{'' if len(rows) == 1 else 's'} the count could not settle, "
            f"{len(batches)} call{'' if len(batches) == 1 else 's'}.",
            runlog.HEADLINE)
    done = failed = 0
    for n, batch in enumerate(batches, 1):
        blocks = []
        seen_for = _evidence_for(con, world_id, [r["name"] for r in batch])
        for row in batch:
            block = [f"  - {row['name']}  ({row['uses']} uses in the book)"]
            for line in seen_for.get(row["name"], []):
                block.append(f"      seen: {line}")
            if row["kind_cue"]:
                block.append(f"      Python noticed it behaving like a "
                             f"{row['kind_cue']}")
            blocks.append(NL.join(block))
        prompt = (HEAD.format(types=", ".join(sorted(allowed)), own=own)
                  + NL + NL.join(blocks) + NL)
        try:
            parsed, _res, _usage = call.ask(
                con, "census", prompt, schema=schema, model=model,
                provider=provider, run_id=run_id, res=res,
                call_kind="census", **scopes)
        except Exception as e:                                # noqa: BLE001
            failed += 1
            # COMMIT EVEN THOUGH NOTHING WAS RULED. `call.ask` writes the
            # ledger and the resolution on the way past, and an attempt that
            # ended in an exception has already written some of it - leaving
            # that uncommitted holds the WRITE LOCK on the whole database for
            # the rest of the process, and the next thing to write anywhere in
            # the app fails with "database is locked". A scan survives it
            # because it commits again shortly after; a `rule` called on its
            # own does not.
            con.commit()
            if say:
                say(f"Census batch {n} of {len(batches)} did not run "
                    f"({type(e).__name__}: {str(e)[:100]}); its names stay "
                    "pending", runlog.PROBLEM)
            continue
        asked = {(r["name"] or "").lower(): r["name"] for r in batch}
        got = parsed.get("rulings")
        if not isinstance(got, list):
            failed += 1
            con.commit()
            continue
        for item in got:
            if not isinstance(item, dict):
                continue
            name = asked.get(str(item.get("name") or "").strip().lower())
            verdict = str(item.get("is") or "").strip().lower()
            if not name or verdict not in ("entity", "alias", "title", "word"):
                continue
            kind = str(item.get("kind") or "").strip().lower() or None
            owner = None
            if verdict == "entity":
                kind = kind if kind in allowed else None
            else:
                kind = None
            if verdict == "alias":
                owner = known.get(str(item.get("of") or "").strip().lower())
                if owner is None:
                    # AN ALIAS OF NOTHING IS NOT AN ALIAS. Rather than write a
                    # pointer at air, this stays pending - the mechanics
                    # nominated it and the model did not settle it.
                    continue
            con.execute(
                "UPDATE cast_candidates SET ruling=?, ruled_kind=?, "
                "ruled_owner=?, ruled_by='model', ruled_at=?, run_id=? "
                "WHERE world_id=? AND name=? COLLATE NOCASE",
                (verdict, kind, owner, db_next.now(), run_id, world_id, name))
            done += 1
        con.commit()
        if say:
            say(f"  census batch {n} of {len(batches)}: {done} ruled so far")
    if say and done:
        say(f"Census: the model ruled on {done} name"
            f"{'' if done == 1 else 's'}.", runlog.HEADLINE)
    return {"asked": len(rows), "ruled": done, "batches": len(batches),
            "failed": failed}


# --------------------------------------------------------------------------
# What the door and the roster read
# --------------------------------------------------------------------------
def ruling_of(con: sqlite3.Connection, world_id: int, name: str):
    """The census row for this name, or None. Matched on the name, case
    insensitively, exactly as the tombstone check is."""
    return con.execute(
        "SELECT * FROM cast_candidates WHERE world_id=? AND name=? "
        "COLLATE NOCASE", (world_id, (name or "").strip())).fetchone()


def for_text(con: sqlite3.Connection, world_id: int, text: str,
             limit: int = 40) -> list:
    """Census rulings for the names that appear in this chapter, minus the
    ones the record already holds - those are the roster's own job.

    This is what lets a weak model meet `Pinklia (character, first seen
    Ch 39)` before it is asked to extract anything from chapter 39.
    """
    rows = con.execute(
        "SELECT cc.*, ch.ordinal AS first_ordinal FROM cast_candidates cc "
        "LEFT JOIN chapters ch ON cc.first_chapter=ch.id "
        "WHERE cc.world_id=? AND cc.ruling IN ('entity','pending') "
        "AND cc.ruled_owner IS NULL ORDER BY cc.uses DESC", (world_id,))
    out = []
    for r in rows:
        name = (r["name"] or "").strip()
        if len(name) < MIN_LEN:
            continue
        if not re.search(rf"\b{re.escape(name)}\b", text):
            continue
        # Already an entity or an alias by another route since the count:
        # the roster says everything there is to say about those.
        if con.execute("SELECT 1 FROM entities WHERE world_id=? AND name=? "
                       "COLLATE NOCASE AND status != 'obsolete'",
                       (world_id, name)).fetchone():
            continue
        out.append({"name": name, "uses": r["uses"], "ruling": r["ruling"],
                    "kind": r["ruled_kind"] or r["kind_cue"] or "",
                    "first": r["first_ordinal"]})
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------
# HIS RULING ON ONE NAME (P6b)
# --------------------------------------------------------------------------
# The vocabulary the cast list and the queues both rule in. Declared HERE,
# beside the table it writes, so a screen cannot offer a ruling the record
# does not have.
# ONE NAME EACH, two or three words, and the same word wherever the ruling
# appears — pill, picker, filter and flash (his UI rules, 2026-09-03). `help`
# is the one line that says what the ruling DOES, because none of these six
# names can carry that on its own.
RULINGS = (
    {"id": "entity", "label": "Worth an entry",
     "help": "Creates the entry now."},
    {"id": "alias", "label": "Another name",
     "help": "Files against the entry it belongs to."},
    {"id": "title", "label": "Title",
     "help": "Anyone can hold it: Captain, the Duke."},
    {"id": "word", "label": "Just a word",
     "help": "Never suggested again."},
    {"id": "banished", "label": "Blocked",
     "help": "No scan may ever create it."},
    {"id": "pending", "label": "Undecided",
     "help": "Waiting on you or the LLM."},
)
RULING_LABELS = {r["id"]: r["label"] for r in RULINGS}
RULING_HELP = {r["id"]: r["help"] for r in RULINGS}


def overrule(con, world_id: int, cid: int, ruling: str, kind: str = "",
             owner=None) -> tuple:
    """`(ok, message)` — his ruling on one candidate. Pure Python, and it
    outranks everything.

    `ruled_by='author'` is what a later census and a later model batch both
    read and leave alone, so this survives every rescan — the same promise
    the tombstone makes, kept the same way.

    LIFTED OUT OF THE CAST ROUTE FOR P6b, because his note of 2026-09-02 is
    that a pending candidate must be rulable from the List Queue and the Card
    Queue like everything else — and the whole argument of findings 16 and
    18 is that there is ONE decision model. A second implementation of what
    "worth an entry" means is exactly the shape of finding 14, where
    approving an entity did four things on one screen and one on another.

    It returns a message rather than a redirect: the route flashes it, the
    queue puts it in its own reply, and neither has to know what the other
    does with it.
    """
    from . import extract
    if ruling not in RULING_LABELS:
        return False, f"“{ruling}” is not a ruling."
    row = con.execute(
        "SELECT * FROM cast_candidates WHERE id=? AND world_id=?",
        (cid, world_id)).fetchone()
    if not row:
        return False, "That name is no longer on the list."
    name = row["name"]
    ruled_kind = None
    ruled_owner = None
    made = ""
    if ruling == "entity":
        allowed = extract.allowed_types(con, world_id)
        if kind and kind not in allowed:
            return False, f"“{kind}” is not a category this world knows."
        ruled_kind = kind or None
    if ruling == "alias":
        try:
            ruled_owner = int(owner or 0)
        except (TypeError, ValueError):
            ruled_owner = 0
        if not ruled_owner:
            # A ZERO IS "NOBODY CHOSE ONE", not "an entity that is missing".
            # The route coerces a blank field to 0 on the way in, so without
            # this the message reads "that entity is not in this world" for a
            # picker he simply has not touched — a true sentence about the
            # wrong problem, which is worse than no message.
            return False, "Choose which entity this is another name for."
        holder = con.execute(
            "SELECT name FROM entities WHERE id=? AND world_id=?",
            (ruled_owner, world_id)).fetchone()
        if not holder:
            return False, "That entity is not in this world."
        if name.lower() == (holder["name"] or "").lower():
            return False, "That is the entity's own name."
        # AND IT WRITES THE ALIAS. Found on a live run: ruling a name
        # "another name for X" set `ruled_owner` and changed NOTHING on the
        # record — so the scan went on treating it as a name of its own,
        # which is the whole failure this ruling exists to correct. The
        # entity ruling creates; this one must too.
        #
        # SITUATIONAL, not `always`: a name he is redirecting is one the book
        # uses loosely, and `situational` is the scope that may have several
        # owners (plan 4.3). An `always` alias is unique per world and saying
        # so wrongly is a merge nobody asked for.
        con.execute(
            "INSERT OR IGNORE INTO aliases (entity_id, alias, scope, "
            "status, origin, created_at) VALUES (?,?,'situational',"
            "'canon','author',?)", (ruled_owner, name, time.time()))
        made = (f" “{name}” is now another name for "
                f"“{holder['name']}”.")
        # AND THE ROW IT WAS MINTED AS, if a scan already made one. Not
        # deleted from under him — that is the entity page's own button,
        # with its facts and its never-recreate tick — but SAID, because a
        # ruling that leaves a duplicate standing silently is half a ruling.
        twin = con.execute(
            "SELECT id FROM entities WHERE world_id=? AND name=? "
            "COLLATE NOCASE AND status != 'obsolete' AND id != ?",
            (world_id, name, ruled_owner)).fetchone()
        if twin:
            made += (f" A scan had already made “{name}” an entity of "
                     "its own — open it to move its facts across and delete "
                     "it.")
    if ruling == "entity":
        # APPLY CREATES IT, HERE AND NOW (his ruling, 2026-09-02, second
        # pass). His ruling on question 11 — the census rules and the door
        # creates as chapters are read — is about what a COUNT may mint on
        # its own. A name he has just ruled worth an entry is not a count.
        #
        # The tombstone is lifted first, below — but this runs before that
        # DELETE, so the lift has to happen here too or `author_entity`
        # refuses the name he is in the middle of reinstating.
        con.execute("DELETE FROM tombstones WHERE world_id=? AND "
                    "kind='entity' AND value=? COLLATE NOCASE",
                    (world_id, name))
        before = con.execute(
            "SELECT 1 FROM entities WHERE world_id=? AND name=? "
            "COLLATE NOCASE AND status != 'obsolete'",
            (world_id, name)).fetchone()
        eid, err = extract.author_entity(
            con, world_id, name, ruled_kind or row["kind_cue"] or "character")
        if err:
            return False, err
        ruled_owner = eid
        made = "" if before else " It is in your wiki now, as a stub."
    con.execute(
        "UPDATE cast_candidates SET ruling=?, ruled_kind=?, ruled_owner=?, "
        "ruled_by='author', ruled_at=? WHERE id=?",
        (ruling, ruled_kind, ruled_owner, time.time(), cid))
    if ruling == "banished":
        # THE EXISTING TOMBSTONE, not a second list (P2a's correction).
        # `extract.new_entity` reads it first, before it reads the census, so
        # a banished name is refused whatever anything else says.
        con.execute(
            "INSERT OR IGNORE INTO tombstones (world_id, kind, value, "
            "created_at) VALUES (?, 'entity', ?, ?)",
            (world_id, name, time.time()))
    else:
        # An overrule AWAY from banished lifts the tombstone with it, or the
        # door would go on refusing a name he has just said to keep.
        con.execute("DELETE FROM tombstones WHERE world_id=? AND "
                    "kind='entity' AND value=? COLLATE NOCASE",
                    (world_id, name))
    con.commit()
    return True, f"“{name}”: {RULING_LABELS[ruling].lower()}.{made}"
