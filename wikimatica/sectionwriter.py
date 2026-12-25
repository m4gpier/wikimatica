"""Writing an article one section at a time, and the world's article style.

THE WHOLE-ARTICLE WRITER asks one call to organise, narrate and format
everything about an entity at once. This is the other arrangement: Python
sorts the facts into the kind's sections, and each section is ONE small call
that is handed only that section's facts and asked for plain paragraphs.

    headings, order, which facts go where     Python
    the relationship list                     Python
    HTML, links, the article's shape          Python
    the prose of each section                 the model, one section a call

So a weak model never sees a character's whole life to write three sentences
about their appearance, and nothing it returns can break the page: it is
asked for text and Python does the rest.

A section whose heading the author owns is not written at all. A section with
one fact is not worth a call and joins the others. Trivia is off unless the
world switches it on, and every trivia line must name facts it was shown or
it is dropped.

`style(con, world_id)` is the world's article style, stored under settings
key `article:<world id>`: the writing `mode`, `trivia`, and the world's own
section `templates` per kind. `pages.generate_prose` reads the mode and hands
the article here.
"""
from __future__ import annotations

import html
import json
import sqlite3

from . import call as call_mod, db, linter, pages, profiles, ties
from .providers.base import (BudgetStopped, CallCancelled, ModelError,
                             ProviderUnavailable)

# What ends the article rather than one section: a stop, no backend, the cap.
STOPS = (CallCancelled, ProviderUnavailable, BudgetStopped)

# What a section's call may fail with and the article still be written. A
# programming error is not in it: that must stop the run and say so.
FAILED = (ModelError, call_mod.CallRefused)

MODES = (("whole", "Whole article"), ("sections", "Section by section"),
         ("batched", "Sections in one call"))
SECTION_MODES = ("sections", "batched")
MODE_KEYS = tuple(k for k, _ in MODES)
MIN_SECTION_FACTS = 2          # fewer than this joins the general section
MAX_SECTION_FACTS = 40         # a section's prompt carries at most this many
TRIVIA_MAX = 5
LEAD_WIDE_AT = 15              # above this the lead takes three a section
THIN_FACTS = 5                 # this few facts: the lead is the article
TRIVIA_MIN_FACTS = 8           # below this an article has no trivia call
LEAD = "Overview"
OTHER = "Other"

SECTION_SCHEMA = {
    "type": "object",
    "properties": {"paragraphs": {"type": "array", "items": {"type": "string"}}},
    "required": ["paragraphs"],
}
TRIVIA_SCHEMA = {
    "type": "object",
    "properties": {"trivia": {"type": "array", "items": {
        "type": "object",
        "properties": {"text": {"type": "string"},
                       "facts": {"type": "array", "items": {"type": "integer"}}},
        "required": ["text", "facts"]}}},
    "required": ["trivia"],
}

SECTION_PROMPT = """You are writing ONE section of a wiki article about {name} ({etype}).
Section: {heading}
Tone of the work: {tone}

Write this section from the numbered facts below and from nothing else.
{lead_rule}
RULES:
- Use only what the facts state. Add no detail, cause, motive or opinion.
- Plain paragraphs. No headings, no lists, no HTML, no markdown.
- Blunt, factual, declarative sentences. No em-dashes or en-dashes.
- Give each statement its chapter inline, as (Ch N), taken from its fact.
- Where two facts disagree, say so. Do not pick a winner.
- Tell things in chapter order.
{voice_rule}
FACTS:
{facts}
"""

LEAD_RULE = ("This is the lead: two to four sentences saying who or what "
             "{name} is, for a reader who has read nothing else.")
BODY_RULE = ("Other sections cover the rest of the article. Do not introduce "
             "{name} and do not summarise.")

BATCH_SCHEMA = {
    "type": "object",
    "properties": {"sections": {"type": "array", "items": {
        "type": "object",
        "properties": {"section": {"type": "integer"},
                       "paragraphs": {"type": "array",
                                      "items": {"type": "string"}}},
        "required": ["section", "paragraphs"]}}},
    "required": ["sections"],
}

BATCH_PROMPT = """You are writing the sections of a wiki article about {name} ({etype}).
Tone of the work: {tone}

Write each numbered section below from ITS OWN facts and from nothing else.
Section 1 is the lead: two to four sentences saying who or what {name} is.
The other sections do not introduce {name} and do not summarise.

RULES:
- Use only what a section's facts state. Add no detail, cause, motive or opinion.
- A fact listed under one section is not used in another, except the lead.
- Plain paragraphs. No headings, no lists, no HTML, no markdown.
- Blunt, factual, declarative sentences. No em-dashes or en-dashes.
- Give each statement its chapter inline, as (Ch N), taken from its fact.
- Where two facts disagree, say so. Do not pick a winner.
{voice_rule}
Answer for every section, by its number.

{sections}
"""

TRIVIA_PROMPT = """Below are the recorded facts about {name} ({etype}).

List up to {limit} small, specific details a reader would enjoy knowing: an
odd habit, a number, a first, a name's origin. Each must be stated by the
facts. Give the numbers of the facts each one rests on.

RULES:
- One plain sentence each. No opinion and no speculation.
- Nothing that is the main point of the article.
- If nothing qualifies, return an empty list.

FACTS:
{facts}
"""


# --- the world's article style ----------------------------------------

def _key(world_id: int) -> str:
    return f"article:{world_id}"


def clean_templates(raw) -> dict:
    """`{kind: [(grouping, heading)]}` from whatever was stored or posted. A
    grouping that is not one of the known ones is dropped; a blank heading
    falls back to the default, so a template can reorder and rename and can
    never invent a grouping no fact is ever filed under."""
    known = {c for c, _ in pages.section_template("")}
    out = {}
    for kind, rows in (raw or {}).items() if isinstance(raw, dict) else ():
        keep, seen = [], set()
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, (list, tuple)) or len(row) != 2:
                continue
            grouping = str(row[0])
            heading = " ".join(str(row[1] or "").split())[:40]
            if grouping in known and grouping not in seen and heading:
                seen.add(grouping)
                keep.append((grouping, heading))
        if keep:
            out[str(kind)[:60]] = keep
    return out


def style(con: sqlite3.Connection, world_id: int) -> dict:
    """`{mode, trivia, templates, articles}`. A world that never chose writes whole
    articles, with no trivia and the built-in templates."""
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_key(world_id),)).fetchone()
    try:
        raw = json.loads(row["value"]) if row else {}
    except (TypeError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    mode = raw.get("mode")
    return {"mode": mode if mode in MODE_KEYS else "whole",
            "trivia": bool(raw.get("trivia")),
            "templates": clean_templates(raw.get("templates")),
            "articles": clean_templates(raw.get("articles"))}


def save_style(con: sqlite3.Connection, world_id: int, **changes) -> dict:
    cur = style(con, world_id)
    for k in ("mode", "trivia", "templates", "articles"):
        if k in changes and changes[k] is not None:
            cur[k] = changes[k]
    cur["templates"] = {k: [list(r) for r in v]
                        for k, v in clean_templates(cur["templates"]).items()}
    cur["articles"] = {k: [list(r) for r in v]
                       for k, v in clean_templates(cur["articles"]).items()}
    if cur["mode"] not in MODE_KEYS:
        cur["mode"] = "whole"
    cur["trivia"] = bool(cur["trivia"])
    db.set_setting(con, _key(world_id), json.dumps(cur))
    con.commit()
    return style(con, world_id)


def template_for(con: sqlite3.Connection, world_id: int, kind: str,
                 entity_id: int | None = None) -> list[tuple[str, str]]:
    """The sections for a kind in this world, most specific first: the
    ARTICLE'S own template, else the world's for its kind, else the
    built-in. Every grouping is covered at every level."""
    st = style(con, world_id)
    own = st["articles"].get(str(entity_id)) if entity_id is not None else None
    if own:
        return pages.section_template(kind, {kind: own})
    return pages.section_template(kind, st["templates"])


def set_article_template(con: sqlite3.Connection, world_id: int,
                         entity_id: int, rows) -> None:
    """One article's own section order and headings. None or a template
    equal to what the kind already gives removes the override."""
    st = style(con, world_id)
    articles = dict(st["articles"])
    articles.pop(str(entity_id), None)
    cleaned = clean_templates({"x": [list(r) for r in rows or []]}).get("x")
    if cleaned:
        kind = con.execute("SELECT type FROM entities WHERE id=?",
                           (entity_id,)).fetchone()
        base = pages.section_template(kind["type"] if kind else "",
                                      st["templates"])
        if pages.section_template(kind["type"] if kind else "",
                                  {(kind["type"] if kind else ""): cleaned}) != base:
            articles[str(entity_id)] = cleaned
    save_style(con, world_id, articles=articles)


# --- sorting facts into sections --------------------------------------

def sort_facts(con: sqlite3.Connection, e, facts: list) -> list[dict]:
    """`[{heading, grouping, facts}]` in the template's order. A section
    with fewer than MIN_SECTION_FACTS gives its facts to `Other`."""
    lmap = pages.link_map(con, e["world_id"])
    groups: dict[str, list] = {}
    for f in facts:
        groups.setdefault(
            pages.fact_category(lmap, f["statement"], e["id"]), []).append(f)
    out, spare = [], []
    for grouping, heading in template_for(con, e["world_id"], e["type"],
                                         e["id"]):
        mine = groups.get(grouping) or []
        if len(mine) >= MIN_SECTION_FACTS:
            out.append({"heading": heading, "grouping": grouping, "facts": mine})
        else:
            spare += mine
    if spare:
        last = next((s for s in out if s["heading"] == OTHER), None)
        if last:
            last["facts"] += spare
        else:
            out.append({"heading": OTHER, "grouping": "", "facts": spare})
    for s in out:
        s["facts"].sort(key=lambda f: (f["ordinal"] or 0, f["id"]))
    return out


def _numbered(facts: list) -> str:
    return "\n".join(
        f"{i}. (Ch {f['ordinal'] or '?'}) {f['statement']}" + pages._said(f)
        for i, f in enumerate(facts, 1))


def _paragraphs(data) -> list[str]:
    """The model's paragraphs as clean text. Anything that is not a
    non-empty string is dropped; a tag it wrote anyway is removed."""
    out = []
    for p in (data or {}).get("paragraphs") or [] if isinstance(data, dict) else []:
        if not isinstance(p, str):
            continue
        text = " ".join(pages._TAG.sub(" ", p).split())
        if text:
            out.append(text)
    return out


def _relationships_html(con: sqlite3.Connection, e, rels: list) -> str:
    """The relationship list, with no call: who, and how it reads from here."""
    if not rels:
        return ""
    items = []
    for r in rels:
        mine_a = r["entity_a"] == e["id"]
        if r["directed_from"] is not None:
            back = r["directed_from"] != e["id"]
        else:
            back = not mine_a
        kind = r["type"] or "other"
        reads = ties.reads(kind if kind in ties.BY_NAME else ties.clean(kind), back)
        other = r["b_name"] if mine_a else r["a_name"]
        tail = f" ({html.escape(r['note'])})" if r["note"] else ""
        items.append(f"<li>{html.escape(reads.capitalize())} "
                     f"{html.escape(other)}{tail}.</li>")
    return "<h2>Relationships</h2>\n<ul>\n" + "\n".join(items) + "\n</ul>"


# --- the writer --------------------------------------------------------

def write(con: sqlite3.Connection, run_id: int | None, entity_id: int,
          model: str, overridden: bool = False, progress=None, stop=None,
          verify: bool = False, verify_batch: int = 1) -> tuple[str, list[str]]:
    """Write one article a section at a time and store it. Returns
    `(html, lint violations)`, the same as `pages.generate_prose`.

    A section whose call fails is written mechanically (its facts as a list)
    rather than losing the article: the run goes on and the log says which."""
    def note(msg: str) -> None:
        if progress:
            progress(msg)

    ctx = pages._entity_context(con, entity_id)
    e = ctx["entity"]
    facts = pages.numbered(con, e["world_id"], ctx["facts"])
    world = con.execute("SELECT tone FROM worlds WHERE id=?",
                        (e["world_id"],)).fetchone()
    tone = (world["tone"] if world else "") or "not stated"
    st = style(con, e["world_id"])
    profile = profiles.active(con, e["world_id"])
    readers = pages.published(con, e["world_id"])
    reader_rule = pages.READER_RULE if readers else ""
    sections = sort_facts(con, e, facts)
    owned = {o["heading"].strip().lower()
             for o in pages.owned_sections(con, entity_id)}
    note(f"Section by section: {len(facts)} facts in {len(sections)} "
         f"section(s), {len(ctx['rels'])} relationships")

    # SECTIONS IN ONE CALL: the same sorting and the same assembly, with
    # every section's prose asked for at once. An answer for a section number
    # that was not asked is dropped; a section left unanswered falls back to
    # its facts as a list, exactly as a failed single call does.
    batched: dict[str, list[str]] | None = None

    def ask_batch(todo: list[tuple[str, list]]) -> dict[str, list[str]]:
        voiced = any(pages._said(f) for _h, mine in todo
                     for f in mine[:MAX_SECTION_FACTS])
        prompt = BATCH_PROMPT.format(
            name=e["name"], etype=e["type"], tone=tone,
            voice_rule=(pages.VOICE_RULE if voiced else "") + reader_rule,
            sections="\n\n".join(
                f"--- SECTION {n}: {h} ---\n"
                + _numbered(mine[:MAX_SECTION_FACTS])
                for n, (h, mine) in enumerate(todo, 1)))
        data, _res, _usage = call_mod.ask(
            con, "page", prompt, schema=BATCH_SCHEMA, model=model,
            run_id=run_id, call_kind="page-sections", profile=profile)
        out: dict[str, list[str]] = {}
        rows = data.get("sections") if isinstance(data, dict) else None
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            n = row.get("section")
            if isinstance(n, bool) or not isinstance(n, int) \
                    or not 1 <= n <= len(todo):
                continue
            paras = _paragraphs(row)
            if paras and todo[n - 1][0] not in out:
                out[todo[n - 1][0]] = paras
        return out

    def ask_section(heading: str, mine: list, lead: bool) -> list[str]:
        if batched is not None:
            return batched.get(heading, [])
        shown = mine[:MAX_SECTION_FACTS]
        voiced = any(pages._said(f) for f in shown)
        prompt = SECTION_PROMPT.format(
            name=e["name"], etype=e["type"], heading=heading, tone=tone,
            lead_rule=(LEAD_RULE if lead else BODY_RULE).format(name=e["name"]),
            voice_rule=(pages.VOICE_RULE if voiced else "") + reader_rule,
            facts=_numbered(shown))
        data, _res, _usage = call_mod.ask(
            con, "page", prompt, schema=SECTION_SCHEMA, model=model,
            run_id=run_id, call_kind="page-section", profile=profile)
        return _paragraphs(data)

    def mechanical(mine: list) -> str:
        return "<ul>\n" + "\n".join(
            f"<li>{html.escape(f['statement'])} (Ch {f['ordinal'] or '?'})</li>"
            for f in mine) + "\n</ul>"

    parts: list[str] = []
    failed: list[str] = []
    used: list = []

    # THE LEAD. From the first facts of every section, so it is about the
    # whole entity while still being a small ask.
    lead_facts = []
    # ONE fact a section while the article is short: found live, a lead
    # given three from each of two sections restated both sections whole.
    per = 3 if len(facts) > LEAD_WIDE_AT else 1
    for s in sections:
        lead_facts += s["facts"][:per]
    lead_facts = lead_facts[:12] or facts[:12]
    # A THIN ARTICLE IS ITS LEAD. Found live: with three facts the lead and
    # the one section were written from the same three and said the same
    # thing twice. With THIN_FACTS or fewer the lead uses every one, so no
    # section is written; the facts still stand in the appendix below.
    thin = "" not in owned and len(facts) <= THIN_FACTS
    if thin:
        lead_facts = list(facts)
        sections = [s_ for s_ in sections
                    if s_["heading"].strip().lower() in owned]
    if st["mode"] == "batched":
        todo = ([] if "" in owned or not lead_facts else [(LEAD, lead_facts)]) \
            + [(s["heading"], s["facts"]) for s in sections
               if s["heading"].strip().lower() not in owned]
        if todo:
            pages._check_stop(stop)
            note(f"Writing {len(todo)} section(s) in one call")
            try:
                batched = ask_batch(todo)
            except STOPS:
                raise
            except FAILED as exc:
                batched = {}
                failed.append(f"every section ({type(exc).__name__})")
            missing = [h for h, _m in todo if h not in batched]
            if missing and batched:
                failed += [f"{h} (not answered)" for h in missing]
        else:
            batched = {}
    if "" in owned:
        note("Lead: yours, left as it is")
    elif lead_facts:
        pages._check_stop(stop)
        note(f"Writing the lead from {len(lead_facts)} fact(s)")
        try:
            paras = ask_section(LEAD, lead_facts, True)
        except STOPS:
            raise
        except FAILED as exc:
            paras = []
            failed.append(f"lead ({type(exc).__name__})")
        if paras:
            parts.append("\n".join(f"<p>{html.escape(p)}</p>" for p in paras))
            used += lead_facts
        elif e["summary"]:
            parts.append(f"<p>{html.escape(e['summary'])}</p>")
        # A THIN ARTICLE HAS NO SECTIONS TO FALL BACK ON. Every section whose
        # call fails becomes its fact list; the thin lead had no such net, so
        # one bad reply saved an empty page over the article that was there
        # (found 2026-12-25). Its facts, listed, are the same fallback.
        if not paras and thin:
            parts.append(mechanical(lead_facts))
            used += lead_facts

    for s in sections:
        if s["heading"].strip().lower() in owned:
            note(f"{s['heading']}: yours, left as it is")
            continue
        pages._check_stop(stop)
        note(f"Writing {s['heading']} from {len(s['facts'])} fact(s)")
        try:
            paras = ask_section(s["heading"], s["facts"], False)
        except STOPS:
            raise
        except FAILED as exc:
            paras = []
            failed.append(f"{s['heading']} ({type(exc).__name__})")
        body = ("\n".join(f"<p>{html.escape(p)}</p>" for p in paras)
                if paras else mechanical(s["facts"]))
        parts.append(f"<h2>{html.escape(s['heading'])}</h2>\n{body}")
        used += s["facts"]

    if "relationships" not in owned:
        rel = _relationships_html(con, e, ctx["rels"])
        if rel:
            parts.append(rel)

    # Trivia needs material to be small beside: on a handful of facts it can
    # only repeat the article (found live).
    if st["trivia"] and len(facts) >= TRIVIA_MIN_FACTS and "trivia" not in owned:
        pages._check_stop(stop)
        note("Looking for trivia")
        shown = facts[:MAX_SECTION_FACTS * 2]
        try:
            data, _res, _usage = call_mod.ask(
                con, "page", TRIVIA_PROMPT.format(
                    name=e["name"], etype=e["type"], limit=TRIVIA_MAX,
                    facts=_numbered(shown)),
                schema=TRIVIA_SCHEMA, model=model, run_id=run_id,
                call_kind="page-trivia", profile=profile)
        except STOPS:
            raise
        except FAILED as exc:
            data = {}
            failed.append(f"trivia ({type(exc).__name__})")
        items = trivia_items(data, len(shown))
        if items:
            parts.append("<h2>Trivia</h2>\n<ul>\n" + "\n".join(
                f"<li>{html.escape(t)}</li>" for t in items) + "\n</ul>")

    article = pages.normalize_article_headings("\n".join(parts), e["name"])
    if failed:
        note(f"{len(failed)} section(s) fell back to a fact list: "
             + ", ".join(failed))
    if verify:
        n_sec = len(pages.split_sections(article)) - 1
        note(f"Verifying {n_sec} section(s) against the record")
        article, unresolved = pages.verify_sections(
            con, run_id, e, article, facts, model, overridden, note,
            stop=stop, batch=verify_batch)
        if unresolved:
            note(f"{len(unresolved)} section(s) could not be supported after "
                 "a rewrite: flagged")
    violations = linter.lint(con, article, readers=readers)
    if violations:
        note(f"{len(violations)} style note(s): "
             + "; ".join(v[:90] for v in violations[:3]))
    pages.save_page(con, entity_id, article, "prose", model, run_id=run_id)
    pages.record_derivation(con, entity_id, facts)
    note("Done")
    return article, violations


def trivia_items(data, shown: int) -> list[str]:
    """Trivia the model may keep: each line must rest on at least one fact
    NUMBER it was actually shown. A prompt can only ask for that; this is
    where it is enforced."""
    out = []
    rows = (data or {}).get("trivia") if isinstance(data, dict) else None
    for row in rows or []:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            continue
        nums = [n for n in (row.get("facts") or [])
                if isinstance(n, int) and not isinstance(n, bool)
                and 1 <= n <= shown]
        text = " ".join(pages._TAG.sub(" ", row["text"]).split())
        if nums and text and text not in out:
            out.append(text)
    return out[:TRIVIA_MAX]
