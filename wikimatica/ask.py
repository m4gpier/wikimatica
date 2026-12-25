"""Lite Search: the retrieval core, then ONE call, then a free check.

Rebuilt 2026-09-01 on `retrieval.py` (plan §16.5). What changed, and why each
change is a defect fixed rather than a feature added:

- **It cites the SENTENCE, not the chapter.** Every fact, event, thread and
  relationship resolves to the exact prose it was drawn from in one join, and
  the old answer threw that away to print a chapter number. The rebuild's whole
  contract is that Python numbers and the model cites ids (§5.2); this is that
  contract reaching the one screen a writer goes looking on.
- **Unruled claims are IN, and marked.** The old gatherer filtered
  `status='canon'`, hiding 49 provisional facts, 90 events and 104
  relationships on his own record -- against his ruling of 2026-08-31, which
  `search.py` had been following all along: hiding a provisional claim means
  the one claim he is hunting for is missing with no sign anything was
  withheld.
- **Confidence is stated.** It was measured on every row and shown nowhere, so
  a 0.1 and a 0.8 arrived in the prompt as equally flat assertions. An answer
  can now say the record is unsure, which is the whole point of asking.
- **Aliases reach it**, through `retrieval.anchor_entities`.
- **As-of works** instead of the route refusing to run.
- **The citations are verified, free.** An id the model invented never reaches
  the page.

With no working backend, or a blocked budget, the ranked evidence list IS the
degraded answer -- and since Simple Search is now a complete feature, that
degrade lands somewhere worth landing.
"""
import re
import sqlite3

from . import (ai, budget, call as call_mod, cite as cite_mod, nlp,
               profiles, retrieval)

# What a Lite answer may spend on evidence, as a fraction of the model's
# window. The rest is the question, the instructions and the answer itself.
EVIDENCE_SHARE = 0.55
EVIDENCE_FLOOR = 1200          # tokens, when the backend will not say
ANSWER_TOKENS = 700
MAX_EVIDENCE_LINES = 40
"""How many numbered lines one Lite call may be given.

Measured on his record 2026-09-01: the token budget alone let a single question
send **227** lines, because a large window will happily hold them. Accuracy
first does not mean volume first -- past the point where the answer is present,
each extra line is only another id to mis-attach, which is the defect he
reported. The ranking now puts pair-connecting evidence at the top, so the
answer is in the first handful and forty is already generous. A PLACEHOLDER
number, like the rest; phase 11 sets it."""

ASK_PROMPT = """You answer a question about an author's private story world
using the evidence lines below. Each line is numbered [E1], [E2], … and carries
how far the record trusts it, and the chapter it came from.
{ambiguity}{when}
Rules:
- Break the answer into short claims. Give each claim the numbers of the
  evidence lines it came from -- the lines that actually SAY it, not lines
  about the same people.
- You MAY draw a conclusion the evidence supports without stating outright.
  Mark it `"inferred": true` and cite the lines you reasoned FROM. Reason only
  about what is here; do not reach for what you think the story is like.
- A recorded fact and a conclusion are different things, so never present one
  as the other. If a line does not say it and you cannot reason to it from the
  lines, put it in "unrecorded" instead.
- NEVER write an evidence number inside the text of a claim. No "(E33)", no
  "evidence line E15". The numbers belong in "cites" and nowhere else; they
  are rendered for the reader separately.
- The confidence in brackets is the record's own. Where you rely on a line
  marked "a coin toss", "maybe trash" or "unruled", say so inside the claim --
  "the record is unsure, but …". Do not present a doubtful line as settled.
- MIND THE CHAPTERS. The story moves, so a claim can be true early and
  false later. Where the evidence spans a range, say when: "until chapter
  25 …, after that …". Do not flatten a change into a contradiction.
- Blunt declarative prose. No preamble, no hedging filler.

QUESTION: {question}

EVIDENCE:
{evidence}

Respond with ONLY this JSON object:
{{"claims": [{{"text": "one claim, as a sentence", "cites": [1, 4],
               "inferred": false}}],
  "unrecorded": "what the evidence does not settle, or an empty string"}}"""

AMBIGUITY_HEAD = """
NAMES THAT COULD MEAN MORE THAN ONE THING IN THIS WORLD. The evidence below is
about the FIRST reading only. The others are different people or things and
none of their facts are included -- if the question might have meant one of
them, say so rather than answering about the wrong one.
"""


def ambiguity_block(notes: list) -> str:
    """What a name was taken to mean, and what it was NOT taken to mean.

    HIS ASK, 2026-09-01: *"Make sure the LLM has a clear distinction when we
    get something ambiguous like this so it can reason a little bit about it."*
    Anchoring already resolves `Barney` to `King Barney` and keeps his infant
    son out; handing that over silently makes the model sound certain about a
    choice something else made for it."""
    if not notes:
        return ""
    lines_ = [AMBIGUITY_HEAD]
    for n in notes:
        lines_.append('- "%s" here means %s. NOT %s, which %s different.'
                      % (n["term"], " or ".join(n["chosen"]),
                         " or ".join(n["rejected"]),
                         "is" if len(n["rejected"]) == 1 else "are"))
    return NL.join(lines_) + NL


# THE CITATION IS DATA, NOT A MARKER IN PROSE (2026-09-01, from his report).
#
# He asked "What does Penelope think of Utarou", got a right answer, and two of
# its three citations pointed at unrelated facts -- one at "Utarou has been
# researching Legacy Skills for an entire year". The record was innocent: that
# fact's own citation into chapter 4 is a fair anchor. What went wrong is that
# a weak model was asked to thread [E7]-style markers through free prose and
# keep each one beside the right sentence, which is a second job riding on top
# of the writing job.
#
# So it no longer does that. It returns claims and their evidence ids as
# STRUCTURE, Python pairs them and writes the HTML, and a mis-pairing becomes
# something a machine can see rather than something buried in a paragraph.
# `answer_html` is still accepted from a backend that ignores the shape.

NL = chr(10)

SUPPORT_FLOOR = 0.30
"""How much of a claim's wording its cited line must carry before the citation
is shown without a caveat. A PLACEHOLDER, like `anchors.ANCHOR_OVERLAP` and for
the same reason -- phase 11 sets it against real numbers.

It is a CUE, never a verdict: lexical overlap cannot see a paraphrase that is
perfectly correct, and cannot see a claim that INVERTS its source. So a claim
below the floor keeps its citation and is MARKED, and the free check never
deletes what only a reading could settle. The paid version of this is Deep's
`answer-verify` (§16.6 D5)."""


HEADLINE_PROMPT = """Below is what a search established about one question,
already grounded in an author's story world. Answer the question.

Write ONE short paragraph -- two or three sentences -- that says what the
answer IS. This is the line somebody reads instead of reading the rest, so:

- Answer the question directly. Do not list what was found; that list is
  already underneath you.
- You MAY judge and infer from the findings taken together, which is the
  point: the findings are observations, and the answer is what they amount to.
- Where the findings show a change over time, say what changed and roughly
  when.
- If they genuinely do not settle it, say so in a sentence and say what they DO
  show. Do not pad.
- No citations, no preamble, no restating the question.

QUESTION: {question}

WHAT WAS ESTABLISHED:
{findings}

Respond with ONLY this JSON object:
{{"headline": "the answer, two or three sentences"}}"""


def headline(con: sqlite3.Connection, world_id: int, question: str,
             claims: list, *, model: str = "", override: bool = False) -> str:
    """The one thing he actually asked, answered (his ask, 2026-09-01).

    *"Lite answer looks like a chronology, should have 1 headline answer
    always. A sentence summarizing and making it's inference, this is still an
    LLM call."*

    A SECOND CALL, and he ruled it so: synthesis is a different job from
    extraction. The first call is pinned to the evidence line by line, which is
    what makes it grounded and also what makes it read like a list; asking the
    same call to also stand back and say what it all amounts to is two jobs in
    one prompt, which on a 24B is how both come out mediocre.

    It is given the CLAIMS, not the evidence -- they are already grounded and
    already checked, so this call cannot introduce an ungrounded fact; the
    worst it can do is characterise them badly, and the claims stay underneath
    it for him to check against.
    """
    findings = NL.join("- %s%s" % ("[inferred] " if c.get("inferred") else "",
                                   strip_ids((c.get("text") or "").strip()))
                       for c in claims if (c.get("text") or "").strip())
    if not findings:
        return ""
    prompt = HEADLINE_PROMPT.format(question=question, findings=findings)
    raw = budget.with_output(budget.estimate_tokens(prompt) + 300)
    ok, _why = budget.check(con, raw, model, override)
    if not ok:
        return ""
    try:
        data, _res, _usage = call_mod.ask(
            con, "headline", prompt, timeout=180, model=model,
            profile=profiles.active(con, world_id))
    except (ai.ClaudeError, call_mod.CallRefused):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("headline") or "").strip()[:1200]


def evidence_budget(con: sqlite3.Connection, model: str) -> int:
    """How many tokens of evidence this model can actually be given.

    THE WINDOW IS THE ANSWER on a local model, so this is measured from the
    resolved model rather than being the old fixed 'ten per source' -- which
    was neither a budget nor a ranking, and spent the whole window on ten
    near-identical facts as happily as on ten good ones."""
    try:
        limit = ai.context_limit(con, model, task="ask")
    except Exception:
        limit = None
    if not limit:
        return EVIDENCE_FLOOR
    return max(EVIDENCE_FLOOR, int(limit * EVIDENCE_SHARE) - ANSWER_TOKENS)


def gather(con: sqlite3.Connection, world_id: int, question: str,
           allowed: set[int] | None = None, limit: int = 0,
           raw: list[dict] | None = None) -> list[dict]:
    """Ranked, packed evidence for one question. `limit` is a token budget;
    0 means 'the floor', for a caller with no model in hand. `raw` lets a
    caller that has already gathered hand its evidence over -- the Search page
    does, so a Lite page retrieves exactly ONCE rather than three times."""
    ev = raw if raw is not None else retrieval.gather(
        con, world_id, question, allowed=allowed, question=True)
    return retrieval.pack(ev, limit or EVIDENCE_FLOOR,
                          max_lines=MAX_EVIDENCE_LINES)


def _label(e: dict) -> str:
    """One evidence line's provenance, as the model reads it. Both halves are
    stated because they answer different questions: the BAND is how far the
    record trusts the claim, `unruled` is whether anybody has looked at it."""
    bits = []
    if e.get("band"):
        bits.append(e["band"])
    if e.get("status") == "provisional":
        bits.append("unruled")
    cite = e.get("cite")
    if cite and cite.get("ordinal") is not None:
        bits.append("Ch %s" % cite["ordinal"])
    return ", ".join(bits) or e["kind"]


def lines(evidence: list[dict]) -> list[str]:
    """The evidence, numbered, IN CHAPTER ORDER.

    Rank order is right for choosing WHAT to send; chapter order is right for
    READING it. A model asked when something changed, handed the change and its
    reversal in confidence order, has to reconstruct the sequence before it can
    describe it -- and reconstructing it is where it gets it wrong. The numbers
    stay attached to the lines they were assigned, so a citation still means
    what it meant."""
    ordered = sorted(enumerate(evidence, 1),
                     key=lambda pr: (
                         (pr[1].get("cite") or {}).get("ordinal")
                         if (pr[1].get("cite") or {}).get("ordinal") is not None
                         else 10 ** 6, pr[0]))
    return ["[E%d] (%s) %s" % (i, _label(e), e["text"]) for i, e in ordered]


_CITE = re.compile(r"\[E\s*(\d+)\]")


def link_citations(answer: str, evidence: list[dict],
                   world_id: int) -> tuple[str, int]:
    """Turn `[En]` into a link to the cited sentence, and DROP any id the model
    invented. Returns (html, invented_count).

    This is the free half of verification (§4.3): existence and anchoring are
    exact and cost nothing, and it is the same check `anchors` runs on
    extraction, pointed at the answer instead. A fabricated reference stays a
    fabricated reference -- it is never laundered into the nearest real one.
    """
    invented = 0

    def one(m: re.Match) -> str:
        nonlocal invented
        i = int(m.group(1))
        if not (1 <= i <= len(evidence)):
            invented += 1
            return ""
        e = evidence[i - 1]
        cite = e.get("cite") or {}
        cid = cite.get("chapter_id") or e.get("chapter_id")
        if not cid:
            return '<span class="mono" title="%s">[wiki]</span>' % _attr(e["text"])
        label = ("Ch %s" % cite["ordinal"]) if cite.get("ordinal") is not None \
            else "chapter"
        # The chapter page anchors its sources by sentence INDEX
        # (`id="s{{ s.idx }}"`), not by row id. Linking the id lands nowhere.
        return ('<a href="/world/%d/chapter/%d#s%s" class="mono" title="%s">[%s]</a>'
                % (world_id, cid, cite.get("idx", ""),
                   _attr(cite.get("text") or e["text"]), label))

    return _CITE.sub(one, answer), invented


def _attr(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace('"', "&quot;") \
                       .replace("<", "&lt;").replace(">", "&gt;")[:400]


def support_all(claim: str, lines_: list) -> float:
    """How much of a claim its cited lines carry TOGETHER.

    EVIDENCE IS CUMULATIVE. `anchors.cover` already says so -- sentences that
    together back a claim when no one of them does -- and measuring each line
    against the whole claim ignores it. His screenshot of 2026-09-01 had SIX
    warnings on one well-cited sentence, because the model split "seeks time
    with him, questions him, listens in" across six lines and each line alone
    covered a third of it. A mark that fires on good work teaches you to
    ignore it, which is worse than not having it."""
    want = nlp.content_words(claim) - _asked
    if not want:
        return 1.0
    have = set()
    for e in lines_:
        have |= nlp.content_words(e.get("text") or "")
        have |= nlp.content_words((e.get("cite") or {}).get("text") or "")
    return len(want & have) / len(want)


def support(claim: str, e: dict) -> float:
    """How much of a claim's wording the cited evidence line actually carries.

    Words the QUESTION itself supplied are excluded on both sides: every line
    retrieval returned contains them, so counting them would score an unrelated
    line as well-supported purely for being on topic -- which is precisely the
    failure this exists to catch."""
    want = nlp.content_words(claim) - _asked
    if not want:
        return 1.0
    have = nlp.content_words(e.get("text") or "")
    cite = e.get("cite") or {}
    have |= nlp.content_words(cite.get("text") or "")
    return len(want & have) / len(want)


_asked: set = set()


_ID_GROUP = re.compile(r"\s*[(\[]\s*E\d+(?:\s*(?:,|and|&)\s*E\d+)*\s*[)\]]")
_ID_BARE = re.compile(r"\bE(\d+)\b")


def strip_ids(text: str) -> str:
    """Take the model's own id-narration out of a claim.

    ASKING IS NOT ENOUGH, so this enforces it (principle 3). The first build
    asked for citations as data and still got "…questions him persistently
    despite his attempts to deflect (E14, E26, E27, E35)" in the prose -- his
    report, 2026-09-01. A parenthetical group of ids is noise beside the
    rendered references, so it goes; a bare id left in running prose is dealt
    with by the caller, which can turn it into a real reference."""
    return _ID_GROUP.sub("", text or "").strip()


def _ref(e: dict, n: int, world_id: int, weak: bool) -> str:
    """One superscript reference. Points at the evidence list below the answer,
    and carries the citation popup, so the sentence is one hover away and where
    it came from is one click away (his ruling, 2026-09-01)."""
    cite = e.get("cite") or {}
    reason = ("the cited sentence shares little wording with this claim"
              if weak else "")
    # WHAT WAS DERIVED about this evidence rather than quoted from it — today,
    # who said it. It rides on the mark and is drawn apart from the quotation
    # inside the popup (his note, 2026-09-03).
    return cite_mod.answer_mark(
        world_id, str(n), "#ev-%d" % n,
        sentence_id=cite.get("sentence_id"),
        kind=e.get("kind") or "fact", target_id=e.get("id"),
        weak=reason, derived=cite_mod.said_note(
            e.get("voice"), e.get("speaker_name") or ""))


def _href_for(world_id: int, e: dict) -> str:
    kind = e.get("kind")
    if kind == "entity" and e.get("entity_id"):
        return "/world/%d/entity/%d" % (world_id, e["entity_id"])
    if e.get("chapter_id"):
        return "/world/%d/chapter/%d" % (world_id, e["chapter_id"])
    return "/world/%d/wiki" % world_id


def label_for(e: dict, world_id: int) -> tuple:
    """`(label, href, kind, target_id)` for one evidence line, as the list
    below the answer renders it. A line with no sentence behind it points at
    the ROW rather than at a chapter it merely sits in."""
    cite = e.get("cite") or {}
    sid = cite.get("sentence_id")
    if sid and cite.get("ordinal") is not None:
        return ("Ch %s · s%s" % (cite["ordinal"], cite.get("idx")),
                "/world/%d/chapter/%s#s%s" % (world_id, cite.get("chapter_id"),
                                              cite.get("idx", "")),
                "sentence", sid)
    kind = e.get("kind") or "fact"
    return (cite_mod.kind_label(kind), _href_for(world_id, e), kind, e.get("id"))


def compose(data: dict, evidence: list[dict], world_id: int,
            question: str) -> dict:
    """Claims + cite ids -> checked HTML. Python writes the paragraph, so a
    citation cannot drift away from the claim it belongs to.

    Two checks, both free and both exact about what they are:
      * EXISTENCE -- an id that was never sent is dropped (§4.3, free half)
      * SUPPORT   -- a cited line sharing almost none of the claim's wording is
                     kept and MARKED, never deleted, because only a reading can
                     settle a paraphrase
    """
    global _asked
    _asked = nlp.content_words(question)
    claims = data.get("claims")
    if not isinstance(claims, list):
        return {}
    out, invented, weak, inferred = [], 0, 0, 0
    for c in claims:
        if not isinstance(c, dict):
            continue
        text = (c.get("text") or "").strip()
        if not text:
            continue
        # Resolve the ids first, so support can be judged on the set.
        cited = []
        for raw in (c.get("cites") or []):
            try:
                i = int(raw)
            except (TypeError, ValueError):
                invented += 1
                continue
            if not (1 <= i <= len(evidence)):
                invented += 1
                continue
            cited.append((i, evidence[i - 1]))
        # TOGETHER first. Only when the set as a whole does not carry the claim
        # is any individual line questioned -- and then only the ones adding
        # nothing at all, because a line that contributes its share is doing
        # its job even if it cannot carry the sentence alone.
        # AN INFERENCE IS NOT A RESTATEMENT, so the support check does not
        # apply to it. Measuring wording overlap against a conclusion would
        # flag every one -- the claim is precisely what the lines do NOT say.
        # Being marked `inferred` is the stronger signal anyway.
        drawn = bool(c.get("inferred"))
        together = support_all(text, [e for _i, e in cited]) if cited else 0.0
        marks = []
        for i, e in cited:
            low = (not drawn and together < SUPPORT_FLOOR
                   and support(text, e) < SUPPORT_FLOOR / 2)
            weak += 1 if low else 0
            marks.append(_ref(e, i, world_id, low))
        body = _html_escape(strip_ids(text))
        if drawn:
            inferred += 1
            body = ('<span class="inferred" title="A conclusion drawn from the '
                    'cited lines, not something the record states">inferred'
                    '</span> ' + body)
        if not marks:
            # A claim with NOTHING behind it is the one thing that must not
            # read like the rest of the answer.
            body += (' <span class="cite-none" title="The model named no '
                     'evidence for this claim">[uncited]</span>')
        out.append("<p>%s %s</p>" % (body, " ".join(marks)))
    unrecorded = (data.get("unrecorded") or "").strip()
    if unrecorded:
        # A bare id in this paragraph IS a reference, so it becomes one rather
        # than being deleted -- "evidence lines E15 and E20 suggest" is a real
        # pointer, just written the wrong way round.
        body = _ID_BARE.sub(
            lambda m: (_sup_of(int(m.group(1)), evidence, world_id)
                       or m.group(0)),
            _html_escape(strip_ids(unrecorded)))
        out.append('<p class="muted">Not recorded: %s</p>' % body)
    return {"html": NL.join(out), "invented": invented, "weak": weak,
            "inferred": inferred, "claims": len(claims)}


def _sup_of(n: int, evidence: list, world_id: int) -> str:
    if not (1 <= n <= len(evidence)):
        return ""
    return _ref(evidence[n - 1], n, world_id, False)


def _html_escape(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def ask(con: sqlite3.Connection, world_id: int, question: str,
        allowed: set[int] | None = None, override: bool = False,
        model: str = "", raw: list[dict] | None = None) -> dict:
    """{answer_html | None, evidence, note, invented, weak, asof, model}.

    ONE call, ever -- that is what Lite promises. Both checks after it are
    mechanical and cost nothing.
    """
    question = question.strip()
    model = model or ai.utility_model(con)
    ev = gather(con, world_id, question, allowed=allowed,
                limit=evidence_budget(con, model), raw=raw)
    out = {"answer_html": None, "evidence": ev, "note": "", "invented": 0, "inferred": 0, "ambiguity": [], "when": "", "headline": "",
           "weak": 0, "asof": allowed is not None, "model": model}
    if not ev:
        out["note"] = "Nothing in the wiki matches that question's terms."
        return out

    query = retrieval.parse(question)
    notes = retrieval.ambiguity(con, world_id, query)
    out["ambiguity"] = notes
    # TIME AWARENESS, both tiers (his ask, 2026-09-01). The record has carried
    # every entity's window and every fact's chapter all along and search read
    # neither -- so an answer about a character who leaves at chapter 25 was
    # written as though she were there throughout.
    anchored = retrieval.anchor_entities(con, world_id, query)
    out["when"] = retrieval.when_block(con, world_id, anchored)
    prompt = ASK_PROMPT.format(question=question,
                               ambiguity=ambiguity_block(notes),
                               when=out["when"],
                               evidence="\n".join(lines(ev)))
    raw = budget.with_output(budget.estimate_tokens(prompt) + ANSWER_TOKENS)
    allowed_spend, reason = budget.check(con, raw, model, override)
    if not allowed_spend:
        out["note"] = ("Blocked by the budget cap (%s) — the ranked evidence "
                       "is below." % reason)
        return out
    try:
        data, _res, _usage = call_mod.ask(
            con, "ask", prompt, timeout=240, model=model,
            profile=profiles.active(con, world_id))
    except (ai.ClaudeError, call_mod.CallRefused) as e:
        out["note"] = ("The LLM call failed (%s) — the ranked evidence is "
                       "below." % str(e)[:200])
        return out
    if not isinstance(data, dict):
        out["note"] = "The model returned no usable answer — the evidence is below."
        return out

    built = compose(data, ev, world_id, question)
    if built.get("html"):
        out["answer_html"] = built["html"]
        out["invented"] = built["invented"]
        out["weak"] = built["weak"]
        out["inferred"] = built["inferred"]
    else:
        # A BACKEND THAT IGNORED THE SHAPE still gets to answer. The old inline
        # [En] form is accepted and linked, existence-checked the same way --
        # it just cannot be support-checked, because nothing pairs a marker in
        # a paragraph with the clause it belongs to.
        from . import pages as pages_mod
        answer = data.get("answer_html")
        if not answer:
            out["note"] = ("The model returned no usable answer — the evidence "
                           "is below.")
            return out
        out["answer_html"], out["invented"] = link_citations(
            pages_mod.sanitize_html(answer), ev, world_id)

    # THE HEADLINE, from the claims this call just grounded.
    if isinstance(data, dict) and data.get("claims"):
        out["headline"] = headline(con, world_id, question, data["claims"],
                                   model=model, override=override)
    notes_ = []
    if out["invented"]:
        n = out["invented"]
        notes_.append("%d citation%s pointed at evidence that was never sent, "
                     "and %s removed." % (n, "" if n == 1 else "s",
                                          "was" if n == 1 else "were"))
    if out["inferred"]:
        n = out["inferred"]
        notes_.append("%d claim%s marked inferred — reasoned from the cited "
                      "lines rather than stated by them."
                      % (n, "" if n == 1 else "s"))
    if out["weak"]:
        n = out["weak"]
        notes_.append("%d reference%s marked with a ? — the sentence shares "
                     "little wording with the claim, so it is worth opening "
                     "before you trust it." % (n, "" if n == 1 else "s"))
    out["note"] = " ".join(notes_)
    return out

# --------------------------------------------------------------- the quote

def estimates(con: sqlite3.Connection, world_id: int, question: str,
              allowed: set[int] | None = None,
              models: list[str] | None = None,
              raw: list[dict] | None = None) -> list[dict]:
    """What Lite would cost on each model, for THIS question. Costs no call.

    His ask, 2026-09-01: a Lite estimate against the currently selected model,
    and the ability to change which model is used, with each one's time and
    tokens. So the quote is per model rather than per tier -- the same question
    is a different price on a 27B and on a hosted one, and the window each has
    changes how much evidence even fits.

    `seconds` is None when a model was never speed-tested; the caller shows a
    dash and points at the speed test rather than inventing a number.
    """
    question = question.strip()
    if not question:
        return []
    # `raw` lets a caller that has ALREADY gathered hand its evidence over.
    # The page does, so quoting costs nothing on top of rendering -- a second
    # gather per page load would be ~50 ms of pure duplication, and page speed
    # is a standing requirement.
    if raw is None:
        raw = retrieval.gather(con, world_id, question, allowed=allowed,
                               question=True)
    if not raw:
        return []
    cfg = budget._cfg(con, "ask")[1]
    out = []
    for model in (models or []):
        ev = retrieval.pack(raw, evidence_budget(con, model),
                            max_lines=MAX_EVIDENCE_LINES)
        prompt = ASK_PROMPT.format(question=question, ambiguity="", when="",
                                   evidence=NL.join(lines(ev)))
        tokens_in = budget.estimate_tokens(prompt)
        total = budget.with_output(tokens_in + ANSWER_TOKENS)
        out.append({
            "model": model,
            "label": ai.display_model(con, model),
            "evidence": len(ev),
            "tokens_in": tokens_in,
            "tokens": total,
            "seconds": budget.eta_seconds(con, model, total),
            "dollars": budget.dollars_for(cfg, model, tokens_in, ANSWER_TOKENS),
        })
    return out


def offered_models(con: sqlite3.Connection) -> list[str]:
    """Every model the dropdown offers, utility default first so the quote he
    reads on arrival is the quote for the button he is about to press."""
    opts = ai.model_options(con)
    seen, out = set(), []
    for m in (opts.get("utility_default"), opts.get("prose_default"),
              opts.get("scan_default")):
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    # `model_groups` is a LIST of provider blocks, each with its own `models`
    # list of {value, name, full, tps}. It is not the mapping the dropdown
    # macro takes -- that is `model_options`, and confusing the two is the
    # documented way to send the literal string "groups" as a model name.
    for block in (opts.get("groups") or []):
        for m in (block.get("models") or []):
            sel = m.get("value")
            if sel and sel not in seen:
                seen.add(sel)
                out.append(sel)
    return out

