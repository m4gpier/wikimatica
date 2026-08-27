"""Ask the wiki: FTS gathers evidence, one utility-model call composes an
answer with chapter citations. With no working backend (or a blocked
budget), the raw evidence list IS the degraded answer."""
import re
import sqlite3

from . import ai, budget
from . import search as search_mod

STOPWORDS = frozenset(
    "the a an and or of in on at by is are was were be been being do does "
    "did has have had who what when where why how which their his her its "
    "they them to from with about into over after before between not no "
    "this that these those there it he she we you your our".split())

ASK_PROMPT = """You answer a question about an author's private story world
using ONLY the evidence lines below (each may carry its chapter as [Ch N]).
Rules:
- Ground every claim in the evidence; never invent or extrapolate beyond it.
- Cite inline with [Ch N] immediately after each claim that has a chapter.
- If the evidence only partially answers, answer what it supports and state
  plainly what is not recorded.
- Blunt declarative prose. No preamble, no hedging filler.

QUESTION: {question}

EVIDENCE:
{evidence}

Respond with ONLY this JSON object:
{{"answer_html": "<the answer as HTML body: <p> and <ul> only, with [Ch N] citations>"}}"""


def _keywords(question: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z][A-Za-z']{2,}", question)
            if w.lower() not in STOPWORDS][:12]


def gather(con: sqlite3.Connection, world_id: int, question: str,
           limit: int = 10) -> list[dict]:
    """Evidence pieces {text, ordinal, chapter_id, source}. OR-match over the
    question's keywords — a natural-language question rarely contains EVERY
    word of the facts that answer it, so plain AND search comes up empty."""
    kws = _keywords(question)
    if not kws:
        return []
    search_mod._rebuild(con)
    match = " OR ".join('"' + k.replace('"', '""') + '"' for k in kws)
    out: list[dict] = []
    for r in con.execute(
        "SELECT f.statement, f.chapter_id, c.ordinal, e.name FROM fts_facts "
        "JOIN facts f ON f.id=fts_facts.rowid JOIN entities e ON f.entity_id=e.id "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE fts_facts MATCH ? AND e.world_id=? AND f.status='canon' "
        "ORDER BY rank LIMIT ?", (match, world_id, limit)).fetchall():
        out.append({"text": f"{r['name']}: {r['statement']}",
                    "ordinal": r["ordinal"], "chapter_id": r["chapter_id"],
                    "source": "fact"})
    for r in con.execute(
        "SELECT ev.description, ev.chapter_id, c.ordinal FROM fts_events "
        "JOIN events ev ON ev.id=fts_events.rowid "
        "JOIN stories s ON ev.story_id=s.id "
        "LEFT JOIN chapters c ON ev.chapter_id=c.id "
        "WHERE fts_events MATCH ? AND s.world_id=? "
        "ORDER BY rank LIMIT ?", (match, world_id, limit)).fetchall():
        out.append({"text": r["description"], "ordinal": r["ordinal"],
                    "chapter_id": r["chapter_id"], "source": "event"})
    like_terms = [f"%{k}%" for k in kws[:4]]
    where = " OR ".join(["e.name LIKE ?", "e.summary LIKE ?"] * len(like_terms[:2]))
    params: list = []
    for t in like_terms[:2]:
        params += [t, t]
    for r in con.execute(
        f"SELECT e.name, e.type, e.summary FROM entities e WHERE e.world_id=? "
        f"AND e.status IN ('active','dormant') AND e.summary != '' AND ({where}) "
        "LIMIT 6", [world_id] + params).fetchall():
        out.append({"text": f"{r['name']} ({r['type']}): {r['summary']}",
                    "ordinal": None, "chapter_id": None, "source": "entity"})
    for r in con.execute(
        "SELECT ch.id, ch.ordinal, "
        "snippet(fts_chapters, 1, '', '', '…', 40) AS snip "
        "FROM fts_chapters JOIN chapters ch ON ch.id=fts_chapters.rowid "
        "JOIN works w ON ch.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE fts_chapters MATCH ? AND s.world_id=? "
        "ORDER BY rank LIMIT 5", (match, world_id)).fetchall():
        out.append({"text": r["snip"], "ordinal": r["ordinal"],
                    "chapter_id": r["id"], "source": "chapter"})
    return out


def ask(con: sqlite3.Connection, world_id: int, question: str,
        override: bool = False) -> dict:
    """{answer_html | None, evidence, note}. answer_html is sanitized and its
    [Ch N] citations are linked to the cited chapters."""
    question = question.strip()
    ev = gather(con, world_id, question)
    if not ev:
        return {"answer_html": None, "evidence": [],
                "note": "Nothing in the wiki matches that question's terms."}
    lines = [("- [Ch %s] %s" % (e["ordinal"], e["text"])) if e["ordinal"]
             else f"- [wiki] {e['text']}" for e in ev]
    prompt = ASK_PROMPT.format(question=question, evidence="\n".join(lines))
    model = ai.utility_model(con)
    raw = budget.with_output(budget.estimate_tokens(prompt) + 700)
    allowed, reason = budget.check(con, raw, model, override)
    if not allowed:
        return {"answer_html": None, "evidence": ev,
                "note": f"Blocked by the budget cap ({reason}) — raw evidence below."}
    try:
        data, usage = ai.call_json(prompt, model, timeout=240, task="ask")
        budget.record(con, None, "ask", model, world_id,
                      usage["input_tokens"], usage["output_tokens"], override)
    except ai.ClaudeError as e:
        return {"answer_html": None, "evidence": ev,
                "note": f"The LLM call failed ({str(e)[:200]}) — raw evidence below."}
    answer = data.get("answer_html") if isinstance(data, dict) else None
    if not answer:
        return {"answer_html": None, "evidence": ev,
                "note": "The model returned no usable answer — raw evidence below."}
    from . import pages as pages_mod
    answer = pages_mod.sanitize_html(answer)
    by_ord: dict[int, int] = {}
    for e in ev:
        if e["ordinal"] is not None and e["chapter_id"]:
            by_ord.setdefault(e["ordinal"], e["chapter_id"])

    def cite(m: re.Match) -> str:
        cid = by_ord.get(int(m.group(1)))
        if not cid:
            return m.group(0)
        return (f'<a href="/world/{world_id}/chapter/{cid}" class="mono">'
                f'[Ch {m.group(1)}]</a>')

    return {"answer_html": re.sub(r"\[Ch\s*(\d+)\]", cite, answer),
            "evidence": ev, "note": ""}
