"""Deep Search: comprehension, where Lite is rigour (plan §16.6, §16.20).

HIS STRUCTURE, 2026-09-01, and the shape is his:

    1  CANDIDATES   mechanically -- facts that might bear on the question,
                    found by which entities it names. A call only if that
                    finds nothing.
       -- the plan and cost screen. NOTHING HAS BEEN SPENT. --
    2  PICK         one call: which ten of those are worth opening
    3  WIDEN        mechanically -- each chosen fact's citation becomes a real
                    passage, ten sentences of budget around it
    4  JUDGE        one call: with the passages and who these people are,
                    which parts actually bear on the question
    5  ANSWER       one call, then the headline

**CITATIONS ARE PROVENANCE HERE, NOT PROOF.** That is his ruling and it is the
line between the two tiers: *"deep search should be able to do ANY kind of
search, no matter how poorly worded or how little information is explicitly
stated"*. Lite keeps every check -- the support test, the verification pass,
the marks. Deep marks where its material came from and is judged on whether it
ANSWERED. A pass demanding each claim be restated by a cited sentence was
fighting the design, and on his run it marked three of four good claims
unconfirmed; it is gone from this tier and untouched in the other.

**WHAT DEEP IS FOR, in his words:** *figuring out what evidence would answer
the question, even indirectly.* A question about feelings is answered by
behaviour, a question about motive by choices. So every call here is told to
hunt the right KIND of material rather than the matching words.
"""
from __future__ import annotations

import sqlite3

from . import ai, ask as ask_mod, budget, call as call_mod, profiles, retrieval
from . import cite as cite_mod

NL = chr(10)

MAX_FACTS = 10
"""How many candidate facts step 2 may choose. HIS NUMBER."""

WINDOW_BUDGET = 10
"""Total extra sentences a passage may take. HIS RULE: five each way normally,
and **all ten on one side** when the citation sits near the start or end of a
chapter -- so a fact drawn from the first line of a chapter still arrives with
a scene around it rather than half of one. Fewer than ten is fine when the
chapter simply has no more to give."""

MAX_CANDIDATES = 60      # what step 2 chooses from
ANSWER_TOKENS = 1200


PICK_PROMPT = """You are choosing what to read to answer a question about an
author's private story world. You are NOT answering it.

Below are recorded facts that might bear on it. Pick the ones worth opening --
the manuscript around each will be read in full afterwards.

MOST QUESTIONS WORTH ASKING ARE NEVER ANSWERED OUTRIGHT. "What does she think
of him" is not stated anywhere; it is shown, by what she does near him, what
she risks, how she speaks to him, what she leaves unsaid. So choose the facts
whose SURROUNDING SCENE is likely to show the answer, not only the ones whose
words match the question.

QUESTION: {question}
{when}
CANDIDATE FACTS:
{facts}

Respond with ONLY this JSON object:
{{"asking": "one sentence: what this question is really asking",
  "looking_for": "one sentence: what would show the answer, even indirectly",
  "pick": [<the numbers of the facts worth opening, best first, at most {cap}>]}}"""


FIND_PROMPT = """A question was asked about an author's private story world and
NOTHING in the recorded facts matches its words. The manuscript itself must be
searched instead.

QUESTION: {question}

THE CHAPTERS, in order:
{chapters}

WHO IS IN THE STORY:
{cast}

Respond with ONLY this JSON object:
{{"asking": "one sentence: what this question is really asking",
  "looking_for": "one sentence: what would show the answer, even indirectly",
  "chapters": [<the ordinals of the chapters worth reading, best first, at most 6>]}}"""


JUDGE_PROMPT = """Below are passages from an author's manuscript, and who the
people in them are. Decide which parts actually bear on one question.

You are not answering the question yet. You are saying WHERE the answer is, and
what each passage contributes.

A passage counts when it SHOWS something -- an action, a choice, a refusal, a
tone, a thing pointedly not said. It does not have to state the answer. Say
what it shows. A passage that turns out to be irrelevant should be dropped, and
saying so is useful.

QUESTION: {question}
WHAT WOULD SHOW IT: {looking_for}
{when}
WHO THESE PEOPLE ARE:
{cast}

PASSAGES:
{passages}

Respond with ONLY this JSON object:
{{"useful": [{{"passage": <number>, "shows": "what this passage contributes",
               "strength": "direct | shown | background"}}],
  "missing": "what none of these passages answers, or an empty string"}}"""


ANSWER_PROMPT = """Answer a question about an author's private story world,
using the passages below and what a reader made of them.

This is the thorough answer. It may reason, weigh and conclude -- that is what
it is for. Its claims should rest on the passages, but the passages SHOW things
rather than stating them, so drawing the conclusion is your job and not a
liberty.

- Say what the answer IS. Where the evidence only shows it indirectly, say what
  it shows and what you take from it.
- Mark a claim `"inferred": true` when you reasoned to it rather than read it.
- The story MOVES. Where the passages come from different points, say what
  changed and when, rather than flattening it into a contradiction.
- Cite the passage numbers your claims came from. They mark where the material
  came from; they are not a proof, so do not force a claim to match one
  sentence's wording.
- If the passages genuinely do not answer it, say so plainly and say what they
  DO establish.

QUESTION: {question}
WHAT WOULD SHOW IT: {looking_for}
{when}
WHAT THE READER FOUND:
{findings}

PASSAGES:
{passages}

Respond with ONLY this JSON object:
{{"claims": [{{"text": "one claim", "cites": [1, 4], "inferred": false}}],
  "unrecorded": "what the passages do not settle, or an empty string"}}"""


# ------------------------------------------------------- 1. candidates, free

def candidates(con: sqlite3.Connection, world_id: int, question: str,
               allowed=None) -> dict:
    """Step 1, MECHANICALLY: facts that might bear on the question.

    His shape: *"using some mechanical guidance (like when an entity is
    mentioned) but if that doesn't exist, a pure LLM call is fine."* So this
    spends nothing, and `needs_find` says when the fallback is required --
    which is also what lets the cost screen quote a run before a single call.
    """
    query = retrieval.parse(question)
    anchored = retrieval.anchor_entities(con, world_id, query)
    ev = retrieval.gather(con, world_id, question, allowed=allowed,
                          question=True)
    facts = [e for e in ev
             if e["kind"] in ("fact", "event", "relationship", "thread")
             and (e.get("cite") or {}).get("sentence_id")]
    return {"question": question.strip(), "anchored": anchored,
            "facts": facts[:MAX_CANDIDATES], "all": ev,
            "when": retrieval.when_block(con, world_id, anchored),
            "needs_find": not facts}


def plan(con: sqlite3.Connection, world_id: int, question: str, *,
         allowed=None, model: str = "") -> dict:
    """What a Deep run would cost, BEFORE anything is spent (his ruling).

    Step 1 is mechanical, so cancelling here is genuinely free -- where the
    first build spent a planning call just to draw this screen.
    """
    model = model or ai.utility_model(con)
    c = candidates(con, world_id, question, allowed)
    calls = 3 + (1 if c["needs_find"] else 0)    # pick/find, judge, answer
    calls += 1                                    # the headline
    tokens = budget.with_output(
        sum(retrieval.estimate(e["text"]) + 12 for e in c["facts"])
        + MAX_FACTS * WINDOW_BUDGET * 40 + calls * 400 + ANSWER_TOKENS)
    cfg = budget._cfg(con, "ask")[1]
    return {**c, "model": model, "calls": calls, "tokens": tokens,
            "candidates": len(c["facts"]),
            "seconds": budget.eta_seconds(con, model, tokens, calls),
            "dollars": budget.dollars_for(cfg, model, tokens, ANSWER_TOKENS)}


# ------------------------------------------------------------ 3. widen, free

def passage(con: sqlite3.Connection, sentence_id: int,
            budget_: int = WINDOW_BUDGET) -> dict | None:
    """Step 3: one citation becomes a real passage.

    HIS RULE: five sentences either side, and where one side is short the
    remainder is spent on the other -- a fact drawn from the first line of a
    chapter still arrives with a whole scene around it. Fewer than the budget
    is fine when the chapter has no more to give.
    """
    s = con.execute(
        "SELECT s.idx, s.source_id, c.ordinal, c.title FROM sentences s "
        "JOIN chapters c ON c.id = s.source_id WHERE s.id=? AND "
        "s.source_kind='chapter'", (sentence_id,)).fetchone()
    if not s:
        return None
    cid, idx = s["source_id"], s["idx"]
    last = con.execute("SELECT MAX(idx) m FROM sentences WHERE "
                       "source_kind='chapter' AND source_id=?",
                       (cid,)).fetchone()["m"]
    if last is None:
        return None
    half = budget_ // 2
    before = min(half, idx)
    after = min(budget_ - before, max(0, last - idx))
    before = min(idx, before + (budget_ - before - after))   # spend the rest
    lo, hi = max(0, idx - before), min(last, idx + after)
    rows = con.execute(
        "SELECT idx, start_char, end_char FROM sentences WHERE "
        "source_kind='chapter' AND source_id=? AND idx BETWEEN ? AND ? "
        "ORDER BY idx", (cid, lo, hi)).fetchall()
    text = con.execute("SELECT text FROM chapters WHERE id=?",
                       (cid,)).fetchone()
    if not rows or not text or not text["text"]:
        return None
    body = " ".join(text["text"][r["start_char"]:r["end_char"]].strip()
                    for r in rows)
    # THE SENTENCE THE PASSAGE WAS BUILT AROUND, carried through so the mark
    # can point at it. Without it Deep's citations resolved to the chapter and
    # its popup showed the chapter's opening lines.
    return {"chapter_id": cid, "ordinal": s["ordinal"], "title": s["title"],
            "sentence_id": (s["id"] if "id" in s.keys() else None),
            "idx": idx, "first": lo, "last": hi, "text": body.strip()}


def cast_of(con: sqlite3.Connection, world_id: int, passages: list,
            anchored: dict) -> str:
    """Who the people in these passages are (his step 4: *"any character entity
    information -- summaries, relationships of entities mentioned"*).

    A passage read without knowing who is in it is a passage half read: the
    same line means different things depending on whether these two are allies,
    rivals, or the same person under a later name.
    """
    ids = set(anchored)
    names = {r["id"]: r for r in con.execute(
        "SELECT id, name, type, summary FROM entities WHERE world_id=? "
        "AND status != 'obsolete'", (world_id,))}
    blob = " ".join(p["text"] for p in passages).lower()
    for eid, r in names.items():
        if r["name"] and len(r["name"]) > 2 and r["name"].lower() in blob:
            ids.add(eid)
    ids = list(ids)[:12]
    if not ids:
        return "- not recorded"
    out = []
    for eid in ids:
        r = names.get(eid)
        if r:
            out.append("- %s (%s): %s"
                       % (r["name"], r["type"],
                          (r["summary"] or "no summary recorded")[:220]))
    marks = ",".join("?" * len(ids))
    for r in con.execute(
        "SELECT a.name na, b.name nb, r.type, r.overview, r.note "
        "FROM relationships r JOIN entities a ON a.id=r.entity_a "
        "JOIN entities b ON b.id=r.entity_b "
        "WHERE r.status != 'obsolete' AND (r.entity_a IN (%s) "
        "OR r.entity_b IN (%s)) LIMIT 14" % (marks, marks), ids + ids):
        out.append("- %s and %s (%s): %s"
                   % (r["na"], r["nb"], r["type"] or "",
                      (r["overview"] or r["note"] or "")[:200]))
    return NL.join(out)


def _call(con, world_id, model, task, prompt, override):
    raw = budget.with_output(budget.estimate_tokens(prompt) + ANSWER_TOKENS)
    ok, _why = budget.check(con, raw, model, override)
    if not ok:
        return None
    # THROUGH THE MATRIX, since 2026-09-05. All four of Deep's tasks -
    # `pick-facts`, `find-chapters`, `judge-passages` and `ask` - reached the
    # model through the legacy door, so none of them resolved a profile, none
    # left a `call_resolutions` row, and the reject ladder never covered them:
    # a reply that was not JSON got one BLIND full re-ask, which is the thing
    # `call.ask` exists to refuse. `call.ask` writes the ledger itself, so the
    # `budget.record` that stood here is gone rather than moved.
    try:
        data, _res, _usage = call_mod.ask(
            con, task, prompt, timeout=300, model=model,
            profile=profiles.active(con, world_id))
        return data if isinstance(data, dict) else None
    except (ai.ClaudeError, call_mod.CallRefused):
        return None


def run(con: sqlite3.Connection, world_id: int, p: dict, *,
        model: str = "", override: bool = False, say=None) -> dict:
    """Steps 2 to 5, then the headline. `p` is what `plan()` returned."""
    def note(msg):
        if say:
            say(msg)

    question = p["question"]
    model = model or p.get("model") or ai.utility_model(con)
    out = {"answer_html": None, "evidence": p.get("all") or [], "note": "",
           "invented": 0, "weak": 0, "inferred": 0, "unsupported": 0,
           "conflicts": [], "readings": [], "asof": False, "model": model,
           "when": p.get("when", ""), "headline": "", "deep": True,
           "passages": [], "looking_for": "", "asking": "", "missing": "",
           "ambiguity": retrieval.ambiguity(con, world_id,
                                            retrieval.parse(question))}

    # -- 2. which facts are worth opening ---------------------------------
    chosen, chapters = [], []
    if p["facts"]:
        note("Choosing which of %d recorded facts to open…" % len(p["facts"]))
        listing = NL.join("%d. (%s) %s" % (i, ask_mod._label(e), e["text"])
                          for i, e in enumerate(p["facts"], 1))
        data = _call(con, world_id, model, "pick-facts",
                     PICK_PROMPT.format(question=question,
                                        when=p.get("when", ""),
                                        facts=listing, cap=MAX_FACTS),
                     override)
        out["asking"] = str((data or {}).get("asking") or "")[:400]
        out["looking_for"] = str((data or {}).get("looking_for") or "")[:400]
        picked = [i for i in ((data or {}).get("pick") or [])
                  if isinstance(i, int) and 1 <= i <= len(p["facts"])]
        chosen = [p["facts"][i - 1] for i in picked[:MAX_FACTS]]
        if not chosen:
            # It picked nothing usable. The candidates are already ranked, so
            # take the best rather than giving up.
            chosen = p["facts"][:MAX_FACTS]
    else:
        # -- 1b. NOTHING MATCHED, so go to the book (his ruling) ----------
        note("No recorded fact matches — asking which chapters to read…")
        chs = con.execute(
            "SELECT c.ordinal, c.title FROM chapters c JOIN works w "
            "ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
            "WHERE s.world_id=? ORDER BY w.ord, c.ordinal", (world_id,)
        ).fetchall()
        cast = NL.join("- %s (%s)" % (r["name"], r["type"])
                       for r in con.execute(
                           "SELECT name, type FROM entities WHERE world_id=? "
                           "AND status != 'obsolete' ORDER BY id LIMIT 60",
                           (world_id,)))
        data = _call(con, world_id, model, "find-chapters",
                     FIND_PROMPT.format(
                         question=question, cast=cast or "- not recorded",
                         chapters=NL.join(
                             "- Ch %s%s" % (r["ordinal"],
                                            " " + r["title"] if r["title"] else "")
                             for r in chs)), override)
        out["asking"] = str((data or {}).get("asking") or "")[:400]
        out["looking_for"] = str((data or {}).get("looking_for") or "")[:400]
        chapters = [o for o in ((data or {}).get("chapters") or [])
                    if isinstance(o, int)][:6]

    # -- 3. widen, mechanically -------------------------------------------
    note("Opening the manuscript around them…")
    seen, passages = set(), []
    for e in chosen:
        sid = (e.get("cite") or {}).get("sentence_id")
        if not sid:
            continue
        pa = passage(con, sid)
        if pa and (pa["chapter_id"], pa["first"]) not in seen:
            seen.add((pa["chapter_id"], pa["first"]))
            passages.append(pa)
    for ordinal in chapters:
        r = con.execute(
            "SELECT s.id FROM sentences s JOIN chapters c ON c.id=s.source_id "
            "JOIN works w ON c.work_id=w.id JOIN stories st ON w.story_id=st.id "
            "WHERE st.world_id=? AND c.ordinal=? AND s.source_kind='chapter' "
            "ORDER BY s.idx LIMIT 1 OFFSET 8", (world_id, ordinal)).fetchone()
        if r:
            pa = passage(con, r["id"], budget_=WINDOW_BUDGET * 3)
            if pa:
                passages.append(pa)
    out["passages"] = passages
    if not passages:
        out["note"] = ("Nothing in the record or the manuscript matched that "
                       "question closely enough to open.")
        return out

    listing = (NL + NL).join(
        "PASSAGE %d — Ch %s%s, sentences %s-%s:%s%s"
        % (i, pa["ordinal"], " (" + pa["title"] + ")" if pa["title"] else "",
           pa["first"], pa["last"], NL, pa["text"])
        for i, pa in enumerate(passages, 1))
    cast = cast_of(con, world_id, passages, p.get("anchored") or {})

    # -- 4. which parts actually bear on it -------------------------------
    note("Reading %d passage%s to see which bear on the question…"
         % (len(passages), "" if len(passages) == 1 else "s"))
    data = _call(con, world_id, model, "judge-passages",
                 JUDGE_PROMPT.format(question=question, cast=cast,
                                     when=p.get("when", ""),
                                     looking_for=out["looking_for"] or "—",
                                     passages=listing), override)
    useful = [u for u in ((data or {}).get("useful") or [])
              if isinstance(u, dict) and isinstance(u.get("passage"), int)
              and 1 <= u["passage"] <= len(passages)]
    out["readings"] = [{"label": "Ch %s" % passages[u["passage"] - 1]["ordinal"],
                        "silent_on": u.get("shows", "")} for u in useful]
    out["missing"] = str((data or {}).get("missing") or "")[:400]
    findings = NL.join(
        "- passage %d (%s): %s" % (u["passage"], u.get("strength") or "",
                                   u.get("shows") or "")
        for u in useful) or "- the reader found nothing decisive"
    keep = [passages[u["passage"] - 1] for u in useful] or passages
    kept = (NL + NL).join(
        "PASSAGE %d — Ch %s, sentences %s-%s:%s%s"
        % (i, pa["ordinal"], pa["first"], pa["last"], NL, pa["text"])
        for i, pa in enumerate(keep, 1))

    # -- 5. the answer -----------------------------------------------------
    note("Writing the answer…")
    data = _call(con, world_id, model, "ask",
                 ANSWER_PROMPT.format(question=question, findings=findings,
                                      when=p.get("when", ""),
                                      looking_for=out["looking_for"] or "—",
                                      passages=kept), override)
    built = _compose(data if isinstance(data, dict) else {}, keep, world_id)
    if not built.get("html"):
        out["note"] = ("The model returned no usable answer — the evidence is "
                       "below.")
        return out
    out["answer_html"] = built["html"]
    out["inferred"] = built["inferred"]

    note("Writing the answer in a sentence…")
    out["headline"] = ask_mod.headline(con, world_id, question,
                                       (data or {}).get("claims") or [],
                                       model=model, override=override)
    bits = []
    if out["inferred"]:
        bits.append("%d claim%s reasoned rather than read"
                    % (out["inferred"], "" if out["inferred"] == 1 else "s"))
    if out["missing"]:
        bits.append("what it could not answer is noted below")
    out["note"] = ("Deep Search opened %d passage%s of the manuscript%s. %s"
                   % (len(passages), "" if len(passages) == 1 else "s",
                      " and kept %d" % len(keep)
                      if len(keep) != len(passages) else "",
                      "; ".join(bits) + "." if bits else ""))
    return out


def _compose(data: dict, passages: list, world_id: int) -> dict:
    """Deep's renderer: claims, with PASSAGE markers rather than sentence
    citations.

    HIS RULING: here a citation is provenance, not proof -- it says where the
    material came from, and the claim is judged on whether it answers. So a
    mark points at a passage, and there is no support test: this tier is meant
    to reach past what any single line states, and testing it against one
    line's wording is the check that marked three of four good claims
    unconfirmed on his run. Lite keeps every one of those checks.
    """
    out, inferred = [], 0
    for c in (data.get("claims") or []):
        if not isinstance(c, dict) or not (c.get("text") or "").strip():
            continue
        drawn = bool(c.get("inferred"))
        inferred += 1 if drawn else 0
        marks = []
        for raw in (c.get("cites") or []):
            if not isinstance(raw, int) or not (1 <= raw <= len(passages)):
                continue
            pa = passages[raw - 1]
            # THROUGH THE ONE MARK (plan 12.2, display parity). This built
            # its own `<sup><a class="cite-ref">` and so was the ONE mark in
            # the app with no `data-cite` on it: Deep is the most expensive
            # search and its citations were the only ones you could not open
            # to see what they pointed at.
            marks.append(cite_mod.answer_mark(
                world_id, "Ch %s" % pa["ordinal"],
                "/world/%d/chapter/%d#s%s"
                % (world_id, pa["chapter_id"], pa["idx"]),
                sentence_id=pa.get("sentence_id"),
                kind="chapter", target_id=pa["chapter_id"]))
        body = ask_mod._html_escape(ask_mod.strip_ids(c["text"]))
        if drawn:
            body = ('<span class="inferred" title="Reasoned from the passages, '
                    'not stated in them">inferred</span> ' + body)
        out.append("<p>%s %s</p>" % (body, " ".join(marks)))
    if (data.get("unrecorded") or "").strip():
        out.append('<p class="muted">Not recorded: %s</p>'
                   % ask_mod._html_escape(data["unrecorded"].strip()))
    return {"html": NL.join(out), "inferred": inferred}
