"""Deterministic house-style linter for generated wiki prose. Zero tokens.

Em-dashes are forbidden outright — and, unlike every other rule here, they are
also FIXED here (fix_dashes): a dash needs no judgement to remove, so it never
costs a lint-retry call. Banned phrases and the "not A, but B" construction are
regex checks against a configurable list, and those do need a rewrite.
"""
import json
import re
import sqlite3

from . import db

EM_DASH = re.compile(r"[—–]|--|&(?:mdash|ndash|#8212|#8211|#x201[34]);", re.I)
NOT_A_BUT_B = re.compile(
    r"\b(?:it'?s|it\s+is|this\s+is|that'?s|she'?s|he'?s|they'?re|was)?\s*"
    r"not\s+(?:just\s+|merely\s+|only\s+|simply\s+)?\w[\w\s']{0,40}?[,;]?\s*but\s+(?:rather\s+|also\s+)?\w",
    re.I,
)
RHETORICAL_QUESTION = re.compile(r"\?\s*(?:$|[A-Z])", re.M)
LESS_A_THAN_B = re.compile(r"\bless\s+\w[\w\s']{0,30}?\s+than\s+\w", re.I)


def banned_phrases(con: sqlite3.Connection) -> list[str]:
    return json.loads(db.get_setting(con, "banned_phrases"))


# ADVISORY: WORTH SAYING, NOT WORTH A CALL.
#
# The lint retry rewrites the WHOLE article. On his two real generates it
# fired for this one rule every time, cost as much output as the article
# itself (1,543 and 2,604 tokens), and FAILED both times — the flag reads
# "page failed lint after retry" on each. A rule that provokes a full rewrite
# and is not fixed by it is a rule charging for nothing.
#
# It is also the rule he ruled on directly (2026-09-03): headings should be
# named, "they don't need to be mechanically enforced just encouraged". So the
# prompt asks, this notes it, and nobody pays a rewrite for it.
#
# ONE STRING, used by the message and the filter, so they cannot drift.
ADVISORY = ("is only a chapter range",)


def needs_rewrite(violations: list[str]) -> list[str]:
    """The violations a paid rewrite should actually be spent on."""
    return [v for v in violations
            if not any(mark in v for mark in ADVISORY)]


# THE RECORD SHOWING THROUGH. An article written for the author may say what
# the record lacks; one published to readers may not know there is a record.
RECORD_TALK = re.compile(
    r"\b(?:the|this|existing)\s+(?:record|narration|manuscript)\b"
    r"|\brecorded\s+(?:as|facts?|events?|scenes?|relationships?)\b"
    r"|\b(?:is|are|was|were)\s+(?:not\s+)?recorded\b|\bunrecorded\b"
    r"|\b(?:relationship|authorial)\s+notes?\b"
    r"|\bthe\s+(?:facts|notes|scenes?)\s+(?:also\s+)?"
    r"(?:say|state|record|give|show|describe|list)s?\b"
    r"|\(Ch\.?\s*[\d.]+,\s*(?:narration|said by\b)", re.I)


def lint(con: sqlite3.Connection, text: str, readers: bool = False) -> list[str]:
    """Return a list of violations; empty means the text passes.

    Everything found, advisory included — `needs_rewrite` decides what is
    worth a call, and the flag records the rest either way. `readers` is for
    an article on a published website."""
    violations: list[str] = []
    # Same spans fix_dashes rewrites, so nothing can be flagged that the
    # mechanical pass then refuses to touch (a dash inside markup).
    for s, e in _dash_marks(text):
        violations.append(f"em-dash at position {s}: ...{text[max(0, s-30):e+30]!r}...")
    for m in NOT_A_BUT_B.finditer(text):
        violations.append(f"'not A, but B' construction: {m.group(0)[:80]!r}")
    for m in LESS_A_THAN_B.finditer(text):
        violations.append(f"'less A than B' construction: {m.group(0)[:80]!r}")
    if RHETORICAL_QUESTION.search(text):
        violations.append("rhetorical question mark in wiki prose")
    violations.extend(out_of_order_sections(text))
    violations.extend(chapter_subsections(text))
    if readers:
        violations += [f"mentions the working record, which readers never see: "
                       f"{text[max(0, m.start() - 40):m.end() + 40]!r}"
                       for m in RECORD_TALK.finditer(text)]
    lowered = text.lower()
    for phrase in banned_phrases(con):
        idx = lowered.find(phrase.lower())
        if idx != -1:
            violations.append(f"banned phrase {phrase!r} at position {idx}")
    return violations


# --- chronology ------------------------------------------------------------
# An article carved into TOPICS instead of time reads as a set of claims about
# when things happened. Sections each walk the story again, so a chapter 40
# event ends up beside a chapter 12 one and the reader takes them as connected.
# Asking the prompt for chronological order did not hold: told that <h3>s inside
# History mark spans of time, a model simply emitted free-form <h2> topic
# headings and no History section, and the rule never bound. So it is checked
# here instead, on the one signal that cannot be argued with: where a section
# reaches BACK past where the previous one ended, the article was cut by theme.
_SECTION = re.compile(r"<h2\b[^>]*>(.*?)</h2>", re.I | re.S)
_CITE = re.compile(r"\(Ch\.?\s*(\d+)")
# How far a section may reach back before it counts as restarting the story.
# Sections legitimately overlap a little at their seams; a whole arc does not.
RESTART_SLACK = 8


_H3 = re.compile(r"<h3\b[^>]*>(.*?)</h3>", re.I | re.S)
# The range may sit anywhere in the heading, because a heading NAMES its
# stretch as well as bounding it: "A Woman Called Hope (Ch 3-6)".
_CH_HEAD = re.compile(r"ch(?:apter)?s?\.?\s*(\d+)\s*(?:[-–—]|to)\s*(?:ch\.?\s*)?(\d+)"
                      r"|ch(?:apter)?\.?\s*(\d+)", re.I)


def _history_block(html_body: str) -> str | None:
    """The History section's body, found by its heading. None when the article
    has no History section (a short entity is one Overview and a paragraph)."""
    parts = re.split(r"(?=<h2\b)", html_body)
    for p in parts:
        m = _SECTION.search(p)
        if m and "history" in re.sub(r"<[^>]+>", "", m.group(1)).strip().lower():
            return p
    return None


def chapter_subsections(html_body: str) -> list[str]:
    """History is subdivided BY CHAPTER, which is the author's own unit and the
    only one that can be checked exactly. Every <h3> in History must name a
    chapter or a chapter range ("Ch 12", "Ch 12-15"), those ranges must climb,
    and nothing inside a subsection may cite a chapter later than its own: an
    event from Ch 40 sitting under Ch 12 is the error this whole rule exists to
    stop, and no amount of prompt wording prevented it."""
    block = _history_block(html_body)
    if block is None:
        return []
    pieces = re.split(r"(?=<h3\b)", block)
    out: list[str] = []
    prev_end = None
    for piece in pieces:
        m = _H3.search(piece)
        if not m:
            continue
        title = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        head = _CH_HEAD.search(title)
        if not head:
            # NO WORKED EXAMPLE HERE EITHER — same reason as below.
            out.append(f"History subheading {title!r} names no chapters: "
                       f"History is divided by chapter, so a heading names "
                       f"its stretch and then bounds it in brackets")
            continue
        if head.group(3):                       # a single chapter
            lo = hi = int(head.group(3))
        else:
            lo, hi = int(head.group(1)), int(head.group(2))
        if hi < lo:
            lo, hi = hi, lo
        # A bare range names nothing. The author's chapters have titles; a
        # heading of "Ch 11-20" throws them away and tells the reader only
        # what they could already count.
        described = re.sub(r"[\(\)\[\],;:.\-–—]", " ", _CH_HEAD.sub(" ", title))
        if len(re.sub(r"\s+", "", described)) < 3:
            # NO WORKED EXAMPLE. This message is quoted back to the model in
            # the lint retry, and it used to end "like 'A Woman Called Hope
            # (Ch 3-6)'" — a heading from his own book, in the answer's own
            # shape, handed to a 14B model as it rewrites. That is the same
            # trap that put an invented section in his Henrek article from
            # `PROSE_PROMPT`; it lived here too (2026-09-03).
            out.append(f"History subheading {title!r} is only a chapter "
                       f"range: it must also NAME that stretch of the story, "
                       f"in two to five words taken from what happens in it")
        if prev_end is not None and lo <= prev_end:
            out.append(f"History subheading {title!r} goes back to Ch {lo}, but "
                       f"the previous subheading already reached Ch {prev_end}: "
                       f"chapters must run forward and never overlap")
        # Scan the BODY, not the heading: now that a heading carries its own
        # "(Ch 3-6)", counting that as an inline citation would blind both
        # checks below to a section that cites nothing at all.
        body = _H3.sub(" ", piece, count=1)
        cites = [int(x) for x in _CITE.findall(body)]
        # Without inline citations this whole check is toothless: the heading
        # says Ch 1-5 and nothing can prove the paragraph under it is not
        # describing Ch 40. Given chapter headings, a model will happily drop
        # the inline ones as redundant, so they are required outright.
        prose = len(re.sub(r"<[^>]+>", " ", body).strip())
        if not cites and prose > 300:
            out.append(f"subheading {title!r} cites no chapters: each event "
                       f"carries its own '(Ch N)' so its placement can be "
                       f"checked and the reader can find the scene")
        for c in cites:
            if c > hi:
                out.append(f"subheading {title!r} contains an event from Ch {c}, "
                           f"which belongs under a later chapter heading")
                break
        # Order INSIDE the section, not just its bounds. Paragraphs read as a
        # sequence, so a Ch 45 paragraph after a Ch 46 one tells the reader the
        # story went that way. Judged on each paragraph's FIRST citation, which
        # is what it is about; a callback later in the paragraph is fine.
        opens = []
        for para in re.findall(r"<p\b[^>]*>(.*?)</p>", piece, re.I | re.S):
            first = _CITE.search(para)
            if first:
                opens.append(int(first.group(1)))
        for a, b in zip(opens, opens[1:]):
            if b < a:
                out.append(f"under {title!r} a paragraph about Ch {b} follows one "
                           f"about Ch {a}: inside a section the chapters run "
                           f"forward too, or the reader reads them as a sequence")
                break
        prev_end = max(hi, prev_end or hi)
    return out


# The sections an article is allowed that are ABOUT the whole story rather than
# a stretch of it. Relationships cites a character's first chapter and their
# last, and was read as History starting over: a rewrite of the whole article,
# which came back without its Relationships.
SURVEYS = ("overview", "relationships", "narrative function", "author's layer")


def out_of_order_sections(html_body: str) -> list[str]:
    """Sections whose chapter citations restart the story. The lead and the
    other `SURVEYS` are exempt: they are supposed to range over the arc."""
    parts = re.split(r"(?=<h2\b)", html_body)
    spans = []
    for p in parts:
        m = _SECTION.search(p)
        chapters = [int(c) for c in _CITE.findall(p)]
        if len(chapters) >= 2:
            title = re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else ""
            spans.append((title, min(chapters), max(chapters),
                          m is not None and title.lower() not in SURVEYS))
    out = []
    prev_title, prev_end = None, None
    for title, lo, hi, is_section in spans:
        if not is_section:          # the lead, which may survey everything
            continue
        if prev_end is not None and lo < prev_end - RESTART_SLACK:
            out.append(
                f"section {title!r} restarts the story at Ch {lo}, "
                f"{prev_end - lo} chapters before {prev_title!r} ended "
                f"(Ch {prev_end}): the article is cut by topic, not by time")
        prev_title, prev_end = title, hi
    return out


# --- mechanical dash enforcement -------------------------------------------
# Asking the model to take its own dashes out cost a second full-article call
# and still failed often enough to leave standing 'style' flags. Nothing about
# a dash needs judgement, so the punctuation is chosen here instead:
#
#   between digits          a range         1914–1918  ->  1914-1918
#   a pair in one sentence  an aside        XP—worth—flooded  ->  XP, worth, flooded
#   before a full clause    a joint         them—she gained  ->  them; she gained
#   anything else           a break         slime—becoming  ->  slime, becoming
#   at a block edge         noise           <p>— Julia  ->  <p>Julia
#
# The clause test is deliberately timid: a semicolon is only chosen when a
# subject pronoun or an auxiliary verb makes the next clause obviously able to
# stand alone, because a semicolon after an aside reads worse than the comma
# splice it was avoiding.

_TAG = re.compile(r"<[^>]*>")
_BLOCK = re.compile(r"</?(?:p|h[1-6]|li|ul|ol|br|div|blockquote|tr|td|th)\b[^>]*>",
                    re.I)
_WORD = re.compile(r"[A-Za-z']+")

_SUBJECT = {"he", "she", "it", "they", "we", "i", "you", "there", "everyone",
            "everything", "nobody", "nothing", "someone", "something"}
_AUX = {"is", "was", "were", "are", "am", "be", "been", "has", "have", "had",
        "will", "would", "can", "could", "shall", "should", "may", "might",
        "must", "does", "do", "did"}
# Openers that can only continue the sentence they follow, never restart it.
_DEPENDENT = {"and", "but", "or", "nor", "so", "yet", "for", "because",
              "although", "though", "while", "since", "if", "when", "unless",
              "whereas", "as", "after", "before", "until", "once", "which",
              "who", "whose", "whom", "that", "than", "like", "with",
              "without", "to", "not", "just", "only", "even", "perhaps",
              "maybe", "mostly", "especially", "despite", "from", "in", "on",
              "at", "by", "of", "each", "every", "all", "one", "two", "three"}


def _prose_before(text: str, i: int) -> str:
    """The visible words since the last block boundary before `i`."""
    start = 0
    for m in _BLOCK.finditer(text, 0, i):
        start = m.end()
    return _TAG.sub(" ", text[start:i]).strip()


def _prose_after(text: str, i: int) -> str:
    """The visible words from `i` up to the next block boundary."""
    m = _BLOCK.search(text, i)
    end = min(m.start() if m else len(text), i + 240)
    return _TAG.sub(" ", text[i:end]).strip()


def _independent(clause: str) -> bool:
    """Would the material after a lone dash stand as its own sentence?"""
    words = _WORD.findall(re.split(r"[.!?;]", clause, maxsplit=1)[0])[:3]
    if len(words) < 2:
        return False
    first = words[0].lower()
    if first in _DEPENDENT or first.endswith("ing"):
        return False
    if first in _SUBJECT:
        return True
    return any(w.lower() in _AUX for w in words[1:])


def _dash_marks(text: str) -> list[tuple[int, int]]:
    """Dash spans in the prose only — markup keeps its own dashes, so an
    attribute's `--custom-prop` and an HTML comment are left alone."""
    tags = [(m.start(), m.end()) for m in _TAG.finditer(text)]
    return [(m.start(), m.end()) for m in EM_DASH.finditer(text)
            if not any(a <= m.start() < b for a, b in tags)]


def fix_dashes(text: str) -> str:
    """Rewrite every em-dash, en-dash and double hyphen as house-style
    punctuation. Idempotent: the output lints clean of em-dashes."""
    if not text or not EM_DASH.search(text):
        return text
    marks = _dash_marks(text)
    if not marks:
        return text

    chosen: dict[int, str] = {}
    for s, e in marks:                                  # ranges first
        if text[:s].rstrip()[-1:].isdigit() and text[e:].lstrip()[:1].isdigit():
            chosen[s] = "-"
    loose = [m for m in marks if m[0] not in chosen]
    i = 0
    while i < len(loose) - 1:                           # then asides, in pairs
        (_, e1), (s2, _) = loose[i], loose[i + 1]
        gap = text[e1:s2]
        if gap.strip() and len(gap) <= 80 and "." not in gap and "!" not in gap \
                and "?" not in gap and not _BLOCK.search(gap):
            chosen[loose[i][0]] = chosen[s2] = ","
            i += 2
        else:
            i += 1

    out, cursor = [], 0
    for s, e in marks:
        left, right = s, e
        while left > cursor and text[left - 1] in " \t":
            left -= 1
        while right < len(text) and text[right] in " \t":
            right += 1
        out.append(text[cursor:left])
        cursor = right
        if chosen.get(s) == "-":
            out.append("-")
            continue
        following = _prose_after(text, right)
        if not _prose_before(text, left) or not following \
                or following[0] in ".,;:!?)":
            continue                                    # a dash at an edge is noise
        mark = chosen.get(s) or (";" if _independent(following) else ",")
        out.append(mark + ("" if text[right:right + 1] == "\n" else " "))
    out.append(text[cursor:])
    return "".join(out)


def scrub(value):
    """Every string a model hands back, dash-fixed. The linter only ever sees
    article HTML, so without this the summaries, clarifiers, fact statements
    and relationship notes from the same reply keep the dashes the house style
    bans. Structure and non-strings pass through untouched."""
    if isinstance(value, str):
        return fix_dashes(value)
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


def sweep(con: sqlite3.Connection, world_id: int) -> int:
    """Take the dashes out of everything the app itself wrote for one world,
    for the pages that predate the fix above. Author-owned text is never
    touched: manual pages, curated facts and anything the author took
    authority over keep exactly the punctuation they were given. Returns the
    number of rows changed."""
    changed = 0
    reads = (
        ("pages", "html", "entity_id",
         "SELECT p.entity_id AS id, p.html AS v FROM pages p "
         "JOIN entities e ON p.entity_id=e.id "
         "WHERE e.world_id=? AND p.kind='prose'"),
        ("groups", "description_html", "id",
         "SELECT id, description_html AS v FROM groups "
         "WHERE world_id=? AND page_kind='prose'"),
        ("groups", "summary", "id",
         "SELECT id, summary AS v FROM groups WHERE world_id=?"),
        ("entities", "summary", "id",
         "SELECT id, summary AS v FROM entities "
         "WHERE world_id=? AND authority='ai'"),
        ("entities", "clarifier", "id",
         "SELECT id, clarifier AS v FROM entities "
         "WHERE world_id=? AND clarifier_curated=0"),
        ("facts", "statement", "id",
         "SELECT f.id, f.statement AS v FROM facts f "
         "JOIN entities e ON f.entity_id=e.id "
         "WHERE e.world_id=? AND f.authority='ai' AND f.curated=0"),
        ("relationships", "note", "id",
         "SELECT r.id, r.note AS v FROM relationships r "
         "JOIN entities e ON r.entity_a=e.id "
         "WHERE e.world_id=? AND r.authority='ai'"),
        ("relationships", "overview", "id",
         "SELECT r.id, r.overview AS v FROM relationships r "
         "JOIN entities e ON r.entity_a=e.id "
         "WHERE e.world_id=? AND r.authority='ai'"),
    )
    for table, col, key, sql in reads:
        for row in con.execute(sql, (world_id,)).fetchall():
            fixed = fix_dashes(row["v"] or "")
            if fixed != (row["v"] or ""):
                con.execute(f"UPDATE {table} SET {col}=? WHERE {key}=?",
                            (fixed, row["id"]))
                changed += 1
    con.commit()
    return changed
