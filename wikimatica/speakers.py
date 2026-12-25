"""Who is speaking, and who a bare nickname means (plan 4.3).

THE MEASURED PROBLEM. Barney Junior and Rhiney — Rhinoplasty, a baby wyvern —
are both "Junior" to somebody. His book says `Junior` in 91 sentences and puts
both names in one sentence 19 times. Every alias proposal in the call logs
assigns `Junior` to Barney Junior, the model twice proposed `Junior` as a NEW
entity and the door absorbed it silently, and aliases like `Dad`, `Mama`,
`King`, `your mother` and `Uncle` sit on the record attached to nobody.

71% of his sentences contain a quotation mark. A nickname in this book is
almost always something a PERSON SAYS, and who says it is most of the answer.

HIS RULING (plan section 15, question 4): mechanical nomination from BOTH
cues, the model rules on Everything, nearest name on cheaper profiles. So:

    cue A   the nearest full-name mention in the same paragraph
    cue B   the speaker, when the nickname is inside a quotation and
            `alias_uses` already knows this speaker calls somebody that

    both agree            -> the owner is set, no call
    they disagree, or
    only one exists       -> `alias_owner: ask` puts it to the model with the
                             sentence and the candidates; `nearest` takes cue
                             A; `off` records the use with no owner at all
    neither exists        -> the use is recorded with NO owner, which is an
                             honest "somebody said this and we do not know
                             who they meant"

A SITUATIONAL ALIAS IS NEVER A MERGE KEY, and that is enforced elsewhere (see
`extract._absorbs`). Nothing here renames, folds or creates anything: it
writes `alias_uses` rows, which say who said a name and where. That is the
whole blast radius, and it is why this can run at every profile.
"""
import re
import sqlite3

from . import db_next, runlog

# Verbs that attribute a line of dialogue. Deliberately narrow: a wrong
# speaker is worse than no speaker, because the alias resolution below treats
# a speaker as evidence.
# Widened 2026-09-02 after `told` missed a plain attribution on his own
# prose. Still narrow by intent: a WRONG speaker is worse than none,
# because both the nickname resolution and the voice column treat a
# speaker as evidence. Every verb here introduces reported speech on its
# own; "smiled" and "nodded" do not, and are deliberately absent.
SAID = (r"said|says|asked|replied|answered|whispered|shouted|called|muttered|"
        r"murmured|cried|snapped|laughed|added|continued|breathed|growled|"
        r"sighed|barked|hissed|declared|insisted|offered|explained|told|"
        r"warned|admitted|promised|agreed|repeated|remarked|observed|"
        r"yelled|screamed|mumbled|grumbled|protested|countered|urged|"
        # THE SECOND HALF IS HIS, counted rather than imagined. Over twelve
        # chapters 69 of 181 runs of speech ended with nobody named, and
        # these are the verbs the line after them actually used.
        r"scoffed|ordered|sneered|gasped|exclaimed|demanded|interrupted|"
        r"groaned|stammered|chuckled|sputtered|huffed|blurted")

# `"…," Barney said` and `"…," said Barney` — the two orders English uses.
_AFTER = re.compile(
    r"[\"“”'’]\s*[,.!?]?\s*(?:said\s+)?(?P<a>[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)?)"
    r"\s+(?:" + SAID + r")\b")
_AFTER_INV = re.compile(
    r"[\"“”'’]\s*[,.!?]?\s*(?:" + SAID + r")\s+"
    r"(?P<a>[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)?)")
# `Barney said, "…"` — the attribution first.
_BEFORE = re.compile(
    r"(?P<a>[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)?)\s+(?:" + SAID + r")\b[^.!?\"“]*"
    r"[\"“]")

_QUOTED = re.compile(r"[\"“][^\"“”]{2,}[\"”]")


def attributed(line: str) -> str:
    """The name this line attributes its speech to, or "".

    Mechanical and cheap. Returns a NAME as the prose writes it; resolving
    that to an entity is `_who` below, because a name is not an id and this
    function has no business knowing about the record.
    """
    line = " ".join((line or "").split())
    if not line:
        return ""
    for pattern in (_AFTER, _AFTER_INV, _BEFORE):
        m = pattern.search(line)
        if m:
            return m.group("a").strip()
    return ""


def in_quotation(line: str, name: str) -> bool:
    """Is this name said INSIDE the quotation marks, rather than by the
    narrator around them? A nickname a character uses and a nickname the
    narration uses are different evidence, and only the first has a speaker."""
    if not name:
        return False
    word = re.compile(rf"\b{re.escape(name)}\b", re.I)
    return any(word.search(m.group(0)) for m in _QUOTED.finditer(line or ""))


# --------------------------------------------------------------------------
# What voice a claim is in
# --------------------------------------------------------------------------
# "X thought", and the italic conventions a manuscript uses for interior
# monologue. Narrow on purpose: a claim wrongly marked `thought` is a claim
# the page will hedge for no reason.
# ONE LIST, THREE READERS. `_THINKS` asks whether a line thinks at all,
# `_THINKER` asks who did it, and `_BARE` reads an attribution line that may
# be either a said-verb or a thinking one. They disagreed once — `scoffed`
# and `ordered` were in the bare-attribution pattern and not in `SAID`, so
# `“…,” Henrek scoffed` matched when it stood on its own line and not when it
# sat beside the speech it attributes.
THINKS = (r"thought|wondered|realised|realized|remembered|reflected|mused|"
          r"considered|pondered")
_THINKS = re.compile(r"\b(?:" + THINKS + r")\b", re.I)
# A manuscript's own italic convention for interior monologue, where it has
# one. Deliberately narrow: a claim wrongly marked `thought` is a claim the
# page will hedge for no reason.
_ITALIC = re.compile(r"(?:^|\s)[*_][^*_\n]{8,}[*_](?:\s|$)")
# WHO did the thinking. A thought with no thinker is prose, not interior
# monologue, and recording it as one would attribute a claim to nobody.
_THINKER = re.compile(
    r"\b([A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)?)\s+(?:" + THINKS + r")\b")

VOICES = ("narrator", "spoken", "thought")


def voice_of(con: sqlite3.Connection, sentence_id, *, world_id: int = 0,
             line: str = "") -> tuple:
    """`(voice, speaker_id)` for the sentence a claim is cited to.

    THE DISTINCTION IS NOT COSMETIC. 71% of his sentences carry a quotation
    mark, so most of what the pipeline reads is somebody TALKING - and a thing
    a character says is a different kind of evidence from a thing the
    narrator states. The record kept neither, so the model was told to write
    "record the truth itself, not that they said it" and the fact that a
    claim was one man's word disappeared entirely.

    Now the statement stays clean and the COLUMN carries who said it: the page
    can say "according to Henrek", the queue can show it, confidence can weigh
    it, and search can filter on it.

    Mechanical and free. `narrator` is the honest default — a claim whose
    sentence cannot be found is not attributed to anybody.

    READ ACROSS THE CHAPTER, not within one sentence, and that is not a
    refinement — it is what his prose requires. Measured on chapter 26 of
    Monster Girls, 61 sentences:

        [ 1] “C’mon Julia C’mon!
        [ 2] Talk to me here!
        [ 3] You’ve got enough XP to level up right?
        [ 4] Right?!”
        [ 5] Utarou hissed as he hid from Templar Adam…

    One speech across FOUR sentence rows, its opening mark on the first and
    its closing on the fourth, and the attribution in a fifth sentence that
    carries no quotation mark at all. A per-sentence test found 13 quoted
    sentences of 61 and **zero** attributions in a chapter that is mostly
    dialogue, and filed "Barney is from Nihola" — cited to `We were happy ’n
    such back in Nihola!”` — as something the narrator asserts.

    So `chapter_voices` walks the chapter tracking whether the quotation is
    open, and this function is a lookup into it. A single `line` is still
    accepted, for a caller with no chapter to walk.
    """
    if line:
        return _from_line(con, line, world_id)
    if not sentence_id:
        return "narrator", None
    row = con.execute(
        "SELECT source_kind, source_id FROM sentences WHERE id=?",
        (sentence_id,)).fetchone()
    if not row:
        return "narrator", None
    voices = chapter_voices(con, row["source_id"], world_id=world_id,
                            source_kind=row["source_kind"])
    return voices.get(sentence_id, ("narrator", None))


def _from_line(con, line: str, world_id: int) -> tuple:
    """One line, judged alone. The fallback, and the weaker reading."""
    if _QUOTED.search(line):
        who = attributed(line)
        return "spoken", (_who(con, world_id, who) if who and world_id
                          else None)
    if _ITALIC.search(line) or _THINKS.search(line):
        m = _THINKER.search(line)
        who = m.group(1) if m else ""
        eid = _who(con, world_id, who) if who and world_id else None
        if eid:
            return "thought", eid
    return "narrator", None


# Directional marks are unambiguous and his manuscript uses them; a straight
# `"` has to toggle, which is why an apostrophe must never be treated as one.
# `’` was, and it made three sentences in four look quoted.
_OPENS = "“„«"
_CLOSES = "”»"

_VOICE_CACHE: dict = {}


def chapter_voices(con: sqlite3.Connection, source_id: int, *,
                   world_id: int = 0, source_kind: str = "chapter") -> dict:
    """`{sentence_id: (voice, speaker_id)}` for a whole source.

    TWO PASSES, because his prose needs both:

    1. WHERE THE SPEECH IS. Walk the sentences in order tracking whether a
       quotation is open. A sentence any part of which lies inside one is
       `spoken`, however few marks it carries of its own — which is how a
       four-sentence speech stops being one quoted sentence and three
       narrated ones.
    2. WHO IS SPEAKING. The attribution is usually NOT in the quoted sentence:
       it follows the close (`…this.”` / `Henrek ordered as he left`) or
       precedes the open. So each run of spoken sentences is looked at whole,
       and the sentence after it and before it are read for an attribution.

    A thinking verb in that attribution makes the run `thought` rather than
    `spoken` — `“How the hell did this happen?” / Utarou thought` is interior
    monologue, and the record should not call it dialogue.

    Cached per (source, world) for the length of one scan: `take_facts` asks
    once per claim and a chapter has one answer.
    """
    key = (id(con), source_kind, source_id, world_id)
    if key in _VOICE_CACHE:
        return _VOICE_CACHE[key]
    rows = con.execute(
        "SELECT id, idx FROM sentences WHERE source_kind=? AND source_id=? "
        "AND idx > 0 ORDER BY idx", (source_kind, source_id)).fetchall()
    if not rows:
        return {}
    lines = [(r["id"], _line_of(con, r["id"])) for r in rows]
    gaps = _paragraph_gaps(con, source_kind, source_id, rows)

    # --- pass 1: is this sentence inside a quotation ---------------------
    inside = []
    open_ = False
    for n, (_sid, text) in enumerate(lines):
        # A QUOTATION DOES NOT LEAK ACROSS A PARAGRAPH BREAK. His chapter 26
        # carries a section marker — `— 18 Months Earlier —` — whose stray
        # marks left the state open and painted the next nine sentences as
        # speech. An unclosed quote at a blank line is a typo or a marker,
        # never a character still talking.
        if n and gaps[n]:
            open_ = False
        touched = open_
        for ch in text:
            if ch in _OPENS:
                open_, touched = True, True
            elif ch in _CLOSES:
                open_, touched = False, True
            elif ch == '"':
                touched = True
                open_ = not open_
        inside.append(touched)

    # --- pass 2: who said each run ---------------------------------------
    out: dict = {}
    # Lines consumed as an attribution for a run. They are narration ABOUT
    # speech, and the sequential walk below would otherwise reach them a
    # moment later and read them on their own — which is how `Utarou thought
    # as he rushed between the bushes` came back as interior monologue after
    # the run beside it had already, correctly, called it narration.
    attributions: set = set()
    i = 0
    while i < len(lines):
        if not inside[i]:
            out[lines[i][0]] = (("narrator", None) if i in attributions
                                else _from_line(con, lines[i][1], world_id))
            i += 1
            continue
        j = i
        while j < len(lines) and inside[j]:
            j += 1
        # THE RUN'S OWN ATTRIBUTION WINS. `"I was born in Dryholm," Henrek
        # said to the room.` carries the quotation AND the attribution in one
        # sentence, and reaching past it to a neighbour reads the wrong verb
        # from the wrong person — it took `Henrek thought` from the sentence
        # AFTER and filed a plain line of speech as interior monologue.
        # `attributed()` needs a quotation mark and a said-verb in the same
        # line, so a hit here is the strongest signal there is.
        who, from_line = "", ""
        for k in range(i, j):
            who = attributed(lines[k][1])
            if who:
                from_line = lines[k][1]
                break
        # Then the sentence AFTER the run, because English puts the
        # attribution there most often (`…this.” / Henrek ordered as he
        # left`), and then the one before it.
        # THE REACH FORWARD CROSSES A PARAGRAPH BREAK; THE REACH BACK DOES
        # NOT, and the asymmetry is measured rather than reasoned. He writes
        # the attribution as its own paragraph —
        #
        #     “There are monsters? I thought you had cleared the way!”
        #
        #     The merchant exclaimed angrily.
        #
        # so forward must cross the break or that speech has no attribution
        # at all. Backward across a break can only find the PREVIOUS
        # speaker's, and in dialogue that is precisely the person who is not
        # talking now: over twelve chapters the ungated walk named a speaker
        # on 248 sentences against 199, and every one of the 49 extra was
        # WRONG — the line above was Utarou's, the merchant is answering, and
        # it confidently said Utarou. `“Skill activated: Perfect
        # Immortality.”` went to Utarou the same way when the next line says
        # `The soft mechanical voice chimed in`. Fewer speakers, all of them
        # honest: `spoken` with nobody named is a true answer, and a name is
        # a claim the record will repeat on the page.
        #
        # It is also what stopped chapter 26's section marker — a stray
        # opening mark on `— 18 Months Earlier —` — from reaching back for
        # `Utarou thought` and being filed as the protagonist's monologue.
        if not who:
            for k in (j, i - 1):
                if not (0 <= k < len(lines)):
                    continue
                if k < i and gaps[i]:
                    continue
                who = (attributed(lines[k][1])
                       or _bare_attribution(lines[k][1]))
                if who:
                    from_line = lines[k][1]
                    break
        # SPOKEN OR THOUGHT IS THE ATTRIBUTION'S OWN VERB, not a thinking
        # word anywhere nearby. Reading a window let `Utarou thought` in one
        # sentence mark the SHOUTED speech two sentences later as interior
        # monologue — the attribution says which it is, and nothing else does.
        voice = "spoken"
        if from_line:
            m = _THINKER.search(from_line)
            if m and (not who or m.group(1).strip() == who):
                voice = "thought"
        elif len(lines[i][1]) and _ITALIC.search(lines[i][1]):
            voice = "thought"
        eid = _who(con, world_id, who) if who and world_id else None
        for k in range(i, j):
            out[lines[k][0]] = (voice, eid)
        # A LINE THAT ATTRIBUTED A RUN IS NARRATION ABOUT THE SPEECH, not
        # part of it. `Utarou thought as he rushed between the bushes, time
        # slowing to a crawl` is a sentence full of narrated action, and
        # filing it as interior monologue would hedge every claim drawn from
        # it.
        if from_line:
            for k in (j, i - 1):
                if 0 <= k < len(lines) and lines[k][1] == from_line:
                    out[lines[k][0]] = ("narrator", None)
                    attributions.add(k)
        i = j
    _VOICE_CACHE[key] = out
    return out


def _paragraph_gaps(con, source_kind: str, source_id: int, rows) -> list:
    """`[bool]` — is there a blank line before each sentence?

    Read from the OFFSETS rather than the sentences, because the gap between
    two sentences is exactly the text the sentence index does not store.
    """
    from . import anchors
    text = anchors.source_text(con, source_kind, source_id)
    spans = [(r["id"], None) for r in rows]
    marks = con.execute(
        "SELECT id, start_char, end_char FROM sentences WHERE source_kind=? "
        "AND source_id=? AND idx > 0 ORDER BY idx", (source_kind, source_id)
    ).fetchall()
    out, prev_end = [], None
    for r in marks:
        gap = text[prev_end:r["start_char"]] if prev_end is not None else ""
        nl = chr(10)
        out.append(nl + nl in gap or gap.count(nl) >= 1)
        prev_end = r["end_char"]
    del spans
    return out


# `Henrek scoffed, tossing the key` — a name and a speech verb with no
# quotation mark anywhere, because the mark closed in the sentence before.
# `attributed` requires one; this is the same read without it, and it is only
# ever consulted for a sentence ADJACENT to a run of speech.
_BARE = re.compile(
    r"^\s*(?P<a>[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)?)\s+(?:" + SAID + "|" +
    THINKS + r")\b")


def _bare_attribution(line: str) -> str:
    m = _BARE.match(" ".join((line or "").split()))
    return m.group("a").strip() if m else ""


def forget_voices() -> None:
    """Drop the per-chapter cache. A rescan re-reads the prose."""
    _VOICE_CACHE.clear()


def _line_of(con: sqlite3.Connection, sentence_id) -> str:
    """One sentence's prose, read back from its offsets."""
    row = con.execute(
        "SELECT source_kind, source_id, start_char, end_char FROM sentences "
        "WHERE id=?", (sentence_id,)).fetchone()
    if not row:
        return ""
    from . import anchors
    text = anchors.source_text(con, row["source_kind"], row["source_id"])
    return " ".join(text[row["start_char"]:row["end_char"]].split())


# --------------------------------------------------------------------------
# Resolving one bare nickname
# --------------------------------------------------------------------------
def _situational(con: sqlite3.Connection, world_id: int) -> list:
    """Every situational alias in the world, with its owner. A name that
    appears here more than once is one several entities answer to, which is
    the case this module exists for."""
    return con.execute(
        "SELECT a.id, a.alias, a.entity_id, e.name AS owner FROM aliases a "
        "JOIN entities e ON a.entity_id=e.id WHERE e.world_id=? AND "
        "a.scope='situational' AND e.status != 'obsolete' "
        "ORDER BY a.alias COLLATE NOCASE, a.id", (world_id,)).fetchall()


def _lines(con: sqlite3.Connection, chapter_id: int) -> list:
    """`(sentence_id, idx, text)` for a chapter, from the index."""
    from . import anchors
    text = anchors.source_text(con, "chapter", chapter_id)
    return [(r["id"], r["idx"], text[r["start_char"]:r["end_char"]])
            for r in con.execute(
                "SELECT id, idx, start_char, end_char FROM sentences WHERE "
                "source_kind='chapter' AND source_id=? AND idx > 0 "
                "ORDER BY idx", (chapter_id,))]


def _who(con: sqlite3.Connection, world_id: int, name: str):
    """The entity a full name means, or None. Names and ALWAYS aliases only —
    a situational alias resolving a situational alias is how `Junior` would
    come to mean `Junior`."""
    if not name:
        return None
    row = con.execute(
        "SELECT id FROM entities WHERE world_id=? AND name=? COLLATE NOCASE "
        "AND status != 'obsolete'", (world_id, name)).fetchone()
    if row:
        return row["id"]
    row = con.execute(
        "SELECT a.entity_id id FROM aliases a JOIN entities e "
        "ON a.entity_id=e.id WHERE e.world_id=? AND a.alias=? COLLATE NOCASE "
        "AND a.scope='always' AND e.status != 'obsolete'",
        (world_id, name)).fetchone()
    return row["id"] if row else None


def _nearest(con, world_id: int, lines: list, at: int, owners: set):
    """Cue A: the nearest full-name mention of one of the candidate owners.

    Searched OUTWARDS from the sentence the nickname is in, because "the
    nearest" is a distance and prose puts the antecedent on either side. The
    window is a few sentences rather than the chapter: a name twenty lines
    away is not what "Junior" refers to, and pretending otherwise would make
    this cue agree with everything.
    """
    names = {}
    for eid in owners:
        row = con.execute("SELECT name FROM entities WHERE id=?",
                          (eid,)).fetchone()
        if row and row["name"]:
            names[eid] = re.compile(rf"\b{re.escape(row['name'])}\b", re.I)
    for step in range(0, NEAR + 1):
        for j in (at - step, at + step) if step else (at,):
            if not (0 <= j < len(lines)):
                continue
            hits = [eid for eid, pat in names.items() if pat.search(lines[j][2])]
            # TWO CANDIDATES NAMED IN ONE SENTENCE IS NOT A CUE, it is the
            # ambiguity itself. His book puts both Juniors in one sentence 19
            # times, and taking whichever matched first would be a coin toss
            # wearing the word "nearest".
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                return None
    return None


# How far "the nearest mention" reaches, in sentences either side.
NEAR = 4


def _by_speaker(con, world_id: int, alias: str, speaker_id, owners: set):
    """Cue B: this speaker has called somebody this before.

    Reads `alias_uses`, which is what this module writes — so it is empty on
    the first chapter of a first run and fills as the book is read. That is
    the honest shape of the cue rather than a weakness: "who does May mean
    when she says Junior" is a fact about the book that has to be observed
    before it can be used.
    """
    if speaker_id is None or not owners:
        return None
    rows = con.execute(
        "SELECT a.entity_id, COUNT(*) n FROM alias_uses u "
        "JOIN aliases a ON u.alias_id=a.id "
        "WHERE u.speaker_id=? AND a.alias=? COLLATE NOCASE "
        "GROUP BY a.entity_id ORDER BY n DESC", (speaker_id, alias)).fetchall()
    seen = [r["entity_id"] for r in rows if r["entity_id"] in owners]
    return seen[0] if len(seen) == 1 or (
        len(seen) > 1 and rows[0]["n"] > rows[1]["n"]) else None


def _covers(con: sqlite3.Connection, world_id: int, alias: str) -> list:
    """Longer names on the record that CONTAIN this nickname as a word.

    `Junior` sits inside `Barney Junior`, so a plain word-boundary search for
    the nickname matches his son's full name too and counts that as somebody
    saying "Junior" — which it is not. Measured on the fixture below: four
    bare uses read as five, and the extra one was the sentence naming him in
    full. Same shape as the generational rule at the door — the longer name is
    the specific one, and it is not an instance of the shorter.
    """
    word = re.compile(rf"\b{re.escape(alias)}\b", re.I)
    out = []
    for r in con.execute(
            "SELECT name AS n FROM entities WHERE world_id=? AND "
            "status != 'obsolete' UNION SELECT a.alias AS n FROM aliases a "
            "JOIN entities e ON a.entity_id=e.id WHERE e.world_id=? AND "
            "a.scope='always'", (world_id, world_id)):
        name = " ".join((r["n"] or "").split())
        if len(name) > len(alias) and word.search(name):
            out.append(re.compile(rf"\b{re.escape(name)}\b", re.I))
    return out


def _bare(line: str, word, covers: list) -> bool:
    """Does this line use the nickname ON ITS OWN, rather than only as part of
    a longer name that owns it?"""
    blocked = [m.span() for pat in covers for m in pat.finditer(line)]
    for m in word.finditer(line):
        if not any(a <= m.start() and m.end() <= b for a, b in blocked):
            return True
    return False


def _mode(con: sqlite3.Connection, **scopes) -> str:
    """`ask` | `nearest` | `off`, as the profile resolves it."""
    from . import matrix
    value, _ = matrix.layered(con, "alias_owner", **scopes)
    mode = str(value or "nearest").lower()
    return mode if mode in ("ask", "nearest", "off") else "nearest"


ASK_HEAD = (
    "In this story, one nickname can belong to more than one person. Below "
    "are lines where a nickname is used and the record cannot tell which of "
    "them is meant. For each, say which of the listed people the speaker "
    "means, using `of`. If the line does not settle it, say `unsure` — that "
    "is a real answer and a wrong guess is worse than none.\n")


def resolve(con: sqlite3.Connection, world_id: int, chapter_id: int, *,
            model="", provider=None, res=None, run_id=None, say=None,
            **scopes) -> dict:
    """Record who used each situational alias in this chapter, and who they
    meant. Returns what it found.

    WRITES `alias_uses` AND NOTHING ELSE. No entity is created, renamed,
    merged or retyped here; a wrong answer costs one row saying somebody said
    a name, which is why this needs no queue and no approval.
    """
    mode = _mode(con, **scopes)
    if mode == "off":
        return {"uses": 0, "resolved": 0, "asked": 0, "unsure": 0}
    aliases = _situational(con, world_id)
    if not aliases:
        return {"uses": 0, "resolved": 0, "asked": 0, "unsure": 0}
    lines = _lines(con, chapter_id)
    if not lines:
        return {"uses": 0, "resolved": 0, "asked": 0, "unsure": 0}

    # Group by the NAME, so the several owners of one nickname are one
    # question rather than several answers that can contradict each other.
    by_name: dict = {}
    for row in aliases:
        by_name.setdefault(row["alias"].lower(), []).append(row)

    # The speaker of each line, resolved once.
    spoken = {}
    for sid, idx, text in lines:
        who = attributed(text)
        spoken[idx] = _who(con, world_id, who) if who else None

    uses = resolved = unsure = 0
    doubts: list = []
    for low, rows in by_name.items():
        alias = rows[0]["alias"]
        owners = {r["entity_id"] for r in rows}
        by_owner = {r["entity_id"]: r["id"] for r in rows}
        word = re.compile(rf"\b{re.escape(alias)}\b", re.I)
        covers = _covers(con, world_id, alias)
        for pos, (sid, idx, text) in enumerate(lines):
            if not _bare(text, word, covers):
                continue
            uses += 1
            near = _nearest(con, world_id, lines, pos, owners)
            speaker = spoken.get(idx) if in_quotation(text, alias) else None
            cue_b = _by_speaker(con, world_id, alias, speaker, owners)
            if len(owners) == 1:
                # ONE OWNER IS NOT AN AMBIGUITY. The use is still worth
                # recording - it is who said it and where - but nothing needs
                # settling.
                pick = next(iter(owners))
            elif near is not None and cue_b is not None:
                pick = near if near == cue_b else None
            else:
                pick = near if near is not None else cue_b
            if pick is None:
                if mode == "ask":
                    doubts.append({"alias": alias, "sid": sid, "idx": idx,
                                   "line": " ".join(text.split())[:240],
                                   "owners": by_owner, "speaker": speaker})
                unsure += 1
                continue
            _record(con, by_owner[pick], speaker, sid)
            resolved += 1
    con.commit()

    asked = 0
    if doubts and mode == "ask" and provider is not None:
        asked = _ask(con, world_id, doubts, model=model, provider=provider,
                     res=res, run_id=run_id, say=say, **scopes)
        resolved += asked
        unsure -= asked
    if say and uses:
        say(f"    nicknames: {uses} use(s) of a situational name, "
            f"{resolved} placed"
            + (f", {unsure} nobody could place" if unsure > 0 else ""))
    return {"uses": uses, "resolved": resolved, "asked": asked,
            "unsure": max(0, unsure)}


def _record(con, alias_id: int, speaker_id, sentence_id: int) -> None:
    con.execute(
        "INSERT OR IGNORE INTO alias_uses (alias_id, speaker_id, sentence_id) "
        "VALUES (?,?,?)", (alias_id, speaker_id, sentence_id))


def _ask(con, world_id: int, doubts: list, *, model, provider, res, run_id,
         say, **scopes) -> int:
    """One small question over the lines the cues could not settle.

    Everything and Exacting buy this; the answer is CHECKED - an entity that
    was not offered as a candidate for that line is dropped, and `unsure` is
    accepted as the answer it is.
    """
    from . import call
    blocks, index = [], {}
    for n, d in enumerate(doubts[:ASK_CAP], 1):
        index[n] = d
        who = ", ".join(
            f"{con.execute('SELECT name FROM entities WHERE id=?', (eid,)).fetchone()['name']}"
            for eid in d["owners"])
        blocks.append(f"  {n}. “{d['alias']}” in: {d['line']}\n"
                      f"     could mean: {who}")
    if not blocks:
        return 0
    schema = {"type": "object", "properties": {"picks": {
        "type": "array", "items": {"type": "object", "properties": {
            "n": {"type": "integer"}, "of": {"type": "string"}},
            "required": ["n", "of"]}}}, "required": ["picks"]}
    if say:
        say(f"    nicknames: asking about {len(blocks)} line(s) the cues "
            "could not settle", runlog.HEADLINE)
    try:
        parsed, _r, _u = call.ask(con, "entity-check",
                                  ASK_HEAD + "\n" + "\n".join(blocks) + "\n",
                                  schema=schema, model=model,
                                  provider=provider, res=res, run_id=run_id,
                                  call_kind="nickname", **scopes)
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    nickname check unavailable ({type(e).__name__}); those "
                "uses stay unplaced", runlog.PROBLEM)
        return 0
    got = parsed.get("picks")
    if not isinstance(got, list):
        return 0
    done = 0
    for item in got:
        if not isinstance(item, dict):
            continue
        d = index.get(item.get("n"))
        want = str(item.get("of") or "").strip()
        if not d or not want or want.lower() == "unsure":
            continue
        # ONLY A CANDIDATE THIS LINE WAS OFFERED. A name it was not shown is
        # not an answer to the question that was asked.
        pick = None
        for eid in d["owners"]:
            row = con.execute("SELECT name FROM entities WHERE id=?",
                              (eid,)).fetchone()
            if row and (row["name"] or "").lower() == want.lower():
                pick = eid
                break
        if pick is None:
            continue
        _record(con, d["owners"][pick], d["speaker"], d["sid"])
        done += 1
    con.commit()
    return done


# How many doubtful lines one chapter may buy a question for. The whole point
# is one small call, and a chapter that is nothing but nicknames is a chapter
# the cues should be improved for rather than paid for.
ASK_CAP = 12
