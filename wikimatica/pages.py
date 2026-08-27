"""Wiki page generation and article assembly.

Minor entities get Python-templated stubs straight from the database: zero
tokens. Claude prose is reserved for entities above the mention threshold or
explicit request, and every prose page passes the style linter before landing.
"""
import html
import json
import re
import sqlite3
import time

from . import budget, ai, db, ingest, linter, mentions

SCENE_CHAR_CAP = 32000  # ~8k tokens of manuscript scenes per generation

RANK_PROMPT = """Entity: {name} ({etype}). From the numbered facts below, choose the
{k} that most define this character: who they are, their arc, their turning points.
Respond with ONLY a JSON array of fact ids, e.g. [12, 31, 5].

{facts}"""


def _lint_fix_prompt(article: str, violations: list[str]) -> str:
    """The lint-fix pass gets the draft and the violations — and nothing
    else. Calls are stateless: a retry built from the SOURCE material (the
    old approach) never showed the model its own draft, so it could only
    regenerate from scratch — and 'fix the style' came back as a completely
    different article. Withholding the source makes regeneration impossible;
    a minimal edit is the only move left."""
    return (
        "You wrote this wiki-article JSON:\n"
        + json.dumps({"article_html": article})
        + "\n\nIt violates these style rules:\n"
        + "\n".join(f"- {v}" for v in violations)
        + "\n\nRespond with ONLY the same JSON object "
          '{"article_html": "..."}, reproducing the article EXACTLY — same '
          "sections, same sentences — changed only where required to fix "
          "every violation. Do not restructure, retitle, add, or remove "
          "content.")


def rank_facts(con: sqlite3.Connection, run_id: int | None, e, facts: list,
               k: int = 10, overridden: bool = False) -> list:
    """Cheap utility-model pre-call: pick the k facts that define the
    character. Falls back to the k most recent facts if the call misbehaves."""
    if len(facts) <= k:
        return list(facts)
    prompt = RANK_PROMPT.format(
        name=e["name"], etype=e["type"], k=k,
        facts="\n".join(f"[{f['id']}] (Ch {f['ordinal'] or '?'}) {f['statement']}"
                        for f in facts))
    model = ai.utility_model(con)
    try:
        data, usage = ai.call_json(prompt, model, timeout=180,
                                   run_id=run_id, task="fact-rank")
        budget.record(con, run_id, "fact-rank", model, e["world_id"],
                      usage["input_tokens"], usage["output_tokens"], overridden)
        ids = {int(i) for i in data if isinstance(i, (int, str)) and str(i).isdigit()} \
            if isinstance(data, list) else set()
        chosen = [f for f in facts if f["id"] in ids]
        if chosen:
            return chosen[:k]
    except (ai.ClaudeError, ValueError, TypeError):
        pass
    return list(facts)[-k:]


def gather_scenes(con: sqlite3.Connection, e, top_facts: list,
                  aliases: list[str], cap: int = SCENE_CHAR_CAP) -> list[dict]:
    """For each key fact, find the scene (ellipsis-split chapter section) that
    backs it: the scene mentioning the entity with the most keyword overlap
    with the fact statement. Deduped; longest scenes trimmed to fit the cap."""
    names = [n for n in {e["name"], *aliases} if len(n) >= 3]
    chosen: dict[tuple[int, int], dict] = {}
    for f in top_facts:
        if not f["chapter_id"]:
            continue
        ch = con.execute("SELECT id, ordinal, text FROM chapters WHERE id=?",
                         (f["chapter_id"],)).fetchone()
        if not ch:
            continue
        scenes = ingest.split_scenes(ch["text"])
        if not scenes:
            continue
        keywords = {w.lower() for w in re.findall(r"[A-Za-z']{4,}", f["statement"])}
        best_i, best_score = 0, -1.0
        for i, scene in enumerate(scenes):
            low = scene.lower()
            score = sum(1 for w in keywords if w in low)
            if any(n in scene for n in names):
                score += 3
            if score > best_score:
                best_i, best_score = i, score
        key = (ch["id"], best_i)
        if key not in chosen:
            chosen[key] = {"ordinal": ch["ordinal"], "text": scenes[best_i]}

    picked = sorted(chosen.values(), key=lambda s: s["ordinal"] or 0)
    # Trim the longest scene by 20% at a time until the whole set fits the cap.
    while picked and sum(len(s["text"]) for s in picked) > cap:
        longest = max(picked, key=lambda s: len(s["text"]))
        if len(longest["text"]) < 1200:
            break
        longest["text"] = longest["text"][: int(len(longest["text"]) * 0.8)] + " [trimmed]"
    return picked


def link_map(con: sqlite3.Connection, world_id: int) -> dict:
    """Build the world's name->entity resolution maps once; reuse across many
    linkify calls. Two passes so a shared name resolves to its primary owner:
    entity NAMES claim their string first, aliases only fill what's left."""
    exact: dict[str, int] = {}
    lowered: dict[str, int] = {}
    ents = con.execute(
        "SELECT e.id, e.name, e.type FROM entities e WHERE e.world_id=? "
        "AND e.status IN ('active','dormant')", (world_id,)).fetchall()

    def add(n: str, eid: int) -> None:
        n = n.strip()
        if len(n) < 3:
            return
        if " " in n:
            lowered.setdefault(n.lower(), eid)
        else:
            exact.setdefault(n, eid)

    for e in ents:
        add(e["name"], e["id"])
    for e in ents:
        for r in con.execute("SELECT alias FROM aliases WHERE entity_id=?",
                             (e["id"],)).fetchall():
            add(r["alias"], e["id"])

    singles = sorted((re.escape(n) for n in exact), key=len, reverse=True)
    multis = sorted((re.escape(n) for n in lowered), key=len, reverse=True)
    parts_re = list(singles)
    if multis:
        parts_re.append("(?i:" + "|".join(multis) + ")")
    pattern = re.compile(r"\b(?:" + "|".join(parts_re) + r")\b") if parts_re else None
    return {"exact": exact, "lowered": lowered, "pattern": pattern,
            "world_id": world_id,
            "types": {e["id"]: e["type"] for e in ents}}


def linkify_text(maps: dict, html_body: str, exclude_id: int | None = None,
                 url_template: str = "/world/{world_id}/entity/{eid}",
                 once: bool = True, attrs=None) -> str:
    """Apply wiki-style internal links using a prebuilt link_map. The first
    occurrence of each entity's name/alias becomes a link (every occurrence if
    once=False). Text inside tags and existing anchors is left alone.
    `attrs(eid)` may return extra attributes for the anchor — the chapter
    read-through uses it to tint every match by entity type."""
    if maps["pattern"] is None:
        return html_body
    linked: set[int] = set()

    def repl(m: re.Match) -> str:
        t = m.group(0)
        eid = maps["exact"].get(t) or maps["lowered"].get(t.lower())
        if eid is None or eid == exclude_id or (once and eid in linked):
            return t
        linked.add(eid)
        url = url_template.format(world_id=maps["world_id"], eid=eid)
        return f'<a{attrs(eid) if attrs else ""} href="{url}">{t}</a>'

    out = []
    in_anchor = 0
    for seg in re.split(r"(<[^>]*>)", html_body):
        if seg.startswith("<"):
            if re.match(r"(?i)<a[\s>]", seg):
                in_anchor += 1
            elif re.match(r"(?i)</a\s*>", seg):
                in_anchor = max(0, in_anchor - 1)
            out.append(seg)
        elif in_anchor:
            out.append(seg)
        else:
            out.append(maps["pattern"].sub(repl, seg))
    return "".join(out)


def match_entities(maps: dict, text: str) -> set[int]:
    """Entity ids whose name or alias appears in a plain-text string, using a
    prebuilt link_map. Same matching rules as linkify_text, no markup."""
    if maps["pattern"] is None:
        return set()
    found: set[int] = set()
    for m in maps["pattern"].finditer(text):
        t = m.group(0)
        eid = maps["exact"].get(t) or maps["lowered"].get(t.lower())
        if eid is not None:
            found.add(eid)
    return found


def linkify(con: sqlite3.Connection, world_id: int, html_body: str,
            exclude_id: int) -> str:
    """One-shot convenience wrapper around link_map + linkify_text."""
    return linkify_text(link_map(con, world_id), html_body, exclude_id)

PROSE_PROMPT = """You are performing the FINAL REFINEMENT PASS on one entity of an
author's private story wiki: you write the full article AND consolidate the
entity's structured records, since this is the moment the whole picture is visible.

Respond with ONLY a JSON object:
{{
  "article_html": "<the article as HTML body content: <h2>, <h3>, <p>, <ul> only>",
  "summary": "<one blunt sentence for the wiki index>",
  "clarifier": "<1-2 blunt sentences: this entity's primary purpose in the story,
plus any commonly-misunderstood point about it stated plainly (e.g. 'Legacy Skills
are the skill someone is BORN with; they are never selectable.')>",
  "relationships": [
    {{"with": "<other entity's name exactly as listed>",
      "type": "ally|family|rival|romantic|enemy|other",
      "note": "<optional 3-6 word qualifier, e.g. 'formerly enemy', 'one-sided'>",
      "direction": "mutual|outgoing|incoming",
      "overview": "<ONE broad sentence summarizing the two's relationship, e.g.
'Dryholm is the village where Henrek grew up and still guards.'>"}}
  ],
  "obsolete_fact_ids": [<ids of facts below that are duplicates or superseded.
Facts tagged [LOCKED] are the author's ground truth: never contradict them in the
article and never list them here. Facts tagged [GUARDED] are author-blessed: prefer
not to contradict them; listing one here files a proposal the author must approve>],
  "spinoff_articles": [
    {{"name": "<the distinct thing's name>", "type": "character|location|faction|concept|item",
      "aliases": [], "summary": "<one blunt sentence>",
      "reason": "<one sentence: why this deserves its own article>",
      "fact_ids": [<ids of facts below that belong to the spin-off, not to {name}>]}}
  ]
}}

SPIN-OFF ARTICLES: while consolidating you may notice that some of the facts
describe a DISTINCT identity, variant, faction, or concept that has accumulated
enough independent material to deserve its own article (a split-off self, an
organization the entity founded, a signature ability that grew into lore).
Propose it in spinoff_articles with the facts that should move to it. Be
conservative: most entities need no spin-offs, and the author approves or
rejects every proposal. Never propose something already in the known-entities
context.

RELATIONSHIPS: output the FINAL consolidated list, replacing the raw accumulated
one. ONE entry per other entity: pick the type describing the current state and
put history or nuance in the note. Omit incidental single-scene contacts entirely.
direction captures who drives the dynamic: "outgoing" = {name} directs it at the
other (their one-sided love, their vendetta), "incoming" = the other directs it
at {name}. Use "mutual" (or omit) whenever the dynamic runs both ways or the
text leaves it unclear. Most relationships are mutual; direct only clear cases.

OBSOLETE FACTS: list the ids of facts that restate another fact or that a later
fact supersedes (e.g. "is ill" superseded by "was healed"). Judge conservatively.

LENGTH: roughly {word_lo}-{word_hi} words. This target reflects how much material
exists; do not pad past it. Never restate a point in different words, and state a
gap in the record at most once in the whole article.

DEPTH: do not list facts bare: every fact gets its story context. What was
happening in that scene, what caused it, what it led to. The MANUSCRIPT SCENES
below are verbatim source text behind this entity's key facts: they are the
primary context. Ground the History narration in them. Only state context
supported by the scenes and facts provided. Never invent scenes.

TONE OF THE WORK: {tone}. Record the register honestly: if a scene is comedic,
the article says so and records the joke plainly; do not dramatize comic beats
into grave ones. The article's own voice stays blunt either way.

PROPORTION: weight coverage by actual page-time. A relationship or event that
amounts to a single brief interaction gets one sentence, not a paragraph.

STYLE RULES, STRICT:
- Blunt, factual, declarative sentences. Working notes, not performance.
- Em-dashes and en-dashes are FORBIDDEN. Use commas, periods, or parentheses.
- Banned: "not A, but B" and variants, "less A than B", rhetorical questions,
  rule-of-three flourishes, "little did", "serves as", "plays a role", "it's worth noting",
  hedging (write "unclear" when something is ambiguous).
- Record, do not admire. No "shocking", "poignant", "masterfully".
- article_html is HTML body content only. No <html>, no code fences.
- JSON SAFETY: inside article_html use single quotes for any quoted phrase or
  spoken line (e.g. 'the new Julia'); a literal double quote breaks the JSON.

Sections, scaled to the length target: short articles are Overview plus a single
History paragraph; full articles use Overview (a standalone lead), History
(chronological, <h3> subheadings for phases, chapters cited inline like "(Ch 12)"),
and Relationships (significant connections only; incidental ones get one sentence
inside History instead of a section entry). Add a "Narrative function" section
ONLY if authorial notes describe what the entity is for in the story (comic
relief, lore vehicle, foreshadowing); state that function plainly. Add an
"Author's layer" section ONLY if other authorial notes reveal hidden intent.

ENTITY: {name} ({etype})
Known aliases: {aliases}
In-world status: {narrative_status}

Recorded facts (chapter order; [key] marks the defining ones):
{facts}

FACT WEIGHTING: [key] facts get full narrative treatment, grounded in the scenes
below. Non-key facts are CONTEXT: honor them, never contradict them, weave one in
briefly where it fits, but never expand a non-key fact into its own paragraph.

MANUSCRIPT SCENES (verbatim source text behind the key facts):
{scenes}

REFERENCED ENTRIES (canon clarifiers for things this article mentions; never
contradict these):
{referenced}

Relationships:
{rels}

Authorial notes (private; the truth behind the text):
{notes}
"""


GROUP_PROSE_PROMPT = """You are writing the wiki article for a GROUP in an author's
private story wiki: {name} ({kind} group).

LENGTH: roughly {word_lo}-{word_hi} words. Do not pad.

STYLE RULES, STRICT (same as all wiki prose):
- Blunt, factual, declarative sentences. Em-dashes and en-dashes FORBIDDEN.
- Banned: "not A, but B" and variants, rhetorical questions, "serves as",
  "plays a role", "it's worth noting", hedging (write "unclear" instead).
- Record, do not admire.
- article_html is HTML body content only (<h2>, <h3>, <p>, <ul>). No code fences.
- JSON SAFETY: inside article_html use single quotes for quoted phrases; a
  literal double quote breaks the JSON.

Respond with ONLY this JSON:
{{"article_html": "<the article>",
  "summary": "<one blunt sentence describing the group for the wiki index>"}}

Sections: Overview (what this group is and why it holds together); Members (a
short paragraph per member: their role IN the group, grounded in the facts);
Internal relationships (how members relate to each other, from the relationship
data; skip if thin). Weight coverage by the data provided; never invent.

The work's tone/genre: {tone}

MEMBERS (with their recorded facts):
{members}

RELATIONSHIPS AMONG MEMBERS:
{rels}

AUTHORIAL NOTES on members (private truth; include a "Narrative function" or
"Author's layer" section only if these warrant it):
{notes}"""


def generate_group_prose(con: sqlite3.Connection, run_id: int | None, group_id: int,
                         model: str, overridden: bool = False) -> tuple[str, list[str]]:
    g = con.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
    members = con.execute(
        "SELECT e.* FROM group_members gm JOIN entities e ON gm.entity_id=e.id "
        "WHERE gm.group_id=? ORDER BY e.name", (group_id,)).fetchall()
    member_ids = [m["id"] for m in members]
    member_blocks = []
    for m in members:
        facts = con.execute(
            "SELECT statement FROM facts WHERE entity_id=? AND status='canon' "
            "ORDER BY id DESC LIMIT 8", (m["id"],)).fetchall()
        member_blocks.append(
            f"## {m['name']} ({m['type']}"
            + (f", {m['narrative_status']}" if m["narrative_status"] else "") + ")\n"
            + (m["summary"] or "") + "\n"
            + "\n".join(f"- {f['statement']}" for f in facts))
    q = ",".join("?" * len(member_ids)) or "0"
    rels = con.execute(
        f"SELECT ea.name a, eb.name b, r.type, r.note, r.directed_from, "
        f"r.entity_a aid, r.entity_b bid FROM relationships r "
        f"JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
        f"WHERE r.entity_a IN ({q}) AND r.entity_b IN ({q})",
        (*member_ids, *member_ids)).fetchall()
    notes = con.execute(
        f"SELECT n.type, n.body, e.name FROM notes n JOIN entities e ON n.target_id=e.id "
        f"WHERE n.target_kind='entity' AND n.target_id IN ({q}) AND n.type != 'inbox'",
        member_ids).fetchall()
    tone = con.execute("SELECT tone FROM worlds WHERE id=?",
                       (g["world_id"],)).fetchone()["tone"]
    target = max(250, min(1800, 150 + 130 * len(members)))
    prompt = GROUP_PROSE_PROMPT.format(
        name=g["name"], kind=g["kind"],
        word_lo=int(target * 0.7), word_hi=int(target * 1.2),
        tone=tone or "not specified",
        members="\n\n".join(member_blocks) or "- none",
        rels="\n".join(
            f"- {r['a']} "
            + ("→" if r["directed_from"] == r["aid"]
               else ("←" if r["directed_from"] == r["bid"] else "↔"))
            + f" {r['b']}: {r['type']}"
            + (f" ({r['note']})" if r["note"] else "")
            + ("" if r["directed_from"] is None else " [one-way dynamic]")
            for r in rels) or "- none",
        notes="\n".join(f"- [{n['type']}] {n['name']}: {n['body']}" for n in notes) or "- none",
    )
    data, usage = ai.call_json(prompt, model, run_id=run_id, task="group-page")
    budget.record(con, run_id, "group-page", model, g["world_id"],
                  usage["input_tokens"], usage["output_tokens"], overridden)
    if not isinstance(data, dict) or not data.get("article_html"):
        raise ai.ClaudeError("group page pass returned no article_html")
    article = normalize_article_headings(data["article_html"], g["name"])
    data["article_html"] = article
    violations = linter.lint(con, article)
    if violations:
        retry = _lint_fix_prompt(article, violations)
        data2, usage2 = ai.call_json(retry, model, run_id=run_id, task="group-page")
        budget.record(con, run_id, "group-page-lint-retry", model, g["world_id"],
                      usage2["input_tokens"], usage2["output_tokens"], overridden)
        if isinstance(data2, dict) and data2.get("article_html"):
            # Only the fixed article merges back; the first pass's summary
            # and any other consolidation data survive.
            article = normalize_article_headings(data2["article_html"], g["name"])
            data["article_html"] = article
        violations = linter.lint(con, article)
    con.execute(
        "UPDATE groups SET description_html=?, page_kind='prose', model=?, generated_at=?, "
        "summary=COALESCE(NULLIF(?, ''), summary) WHERE id=?",
        (article, model, time.time(), (data.get("summary") or "").strip(), group_id))
    con.commit()
    return article, violations


def is_minor(con: sqlite3.Connection, entity_id: int) -> bool:
    threshold = int(db.get_setting(con, "stub_mention_threshold"))
    total = con.execute(
        "SELECT COALESCE(SUM(count),0) AS n FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchone()["n"]
    return total < threshold


def _entity_context(con: sqlite3.Connection, entity_id: int,
                    allowed: set[int] | None = None) -> dict:
    """`allowed` (as-of mode) restricts to what a reader knows at the cap:
    facts and relationships without a chapter stamp are hidden too, because
    their spoiler status is unknowable."""
    e = con.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
    alias_rows = [dict(r) for r in con.execute(
        "SELECT id, alias, misspelling, scope FROM aliases WHERE entity_id=? "
        "ORDER BY alias COLLATE NOCASE", (entity_id,)).fetchall()]
    aliases = [r["alias"] for r in alias_rows]
    facts = con.execute(
        "SELECT f.id, f.chapter_id, f.statement, f.curated, f.authority, "
        "c.title, c.ordinal FROM facts f "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE f.entity_id=? AND f.status='canon' ORDER BY c.ordinal", (entity_id,)).fetchall()
    rels = con.execute(
        "SELECT r.id, r.type, r.note, r.overview, r.as_of_chapter, "
        "r.entity_a, r.entity_b, r.directed_from, r.first_seen_chapter, "
        "ea.name AS a_name, eb.name AS b_name FROM relationships r "
        "JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
        "WHERE r.entity_a=? OR r.entity_b=?", (entity_id, entity_id)).fetchall()
    notes = con.execute(
        "SELECT type, body FROM notes WHERE target_kind='entity' AND target_id=? "
        "AND type != 'inbox'", (entity_id,)).fetchall()
    events = con.execute(
        "SELECT ev.description, c.ordinal, ev.chapter_id FROM events ev "
        "JOIN chapters c ON ev.chapter_id = c.id "
        "WHERE ev.chapter_id IN (SELECT chapter_id FROM mentions WHERE entity_id=?) "
        "ORDER BY c.ordinal LIMIT 80", (entity_id,)).fetchall()
    if allowed is not None:
        facts = [f for f in facts if f["chapter_id"] in allowed]
        rels = [r for r in rels if r["first_seen_chapter"] in allowed]
        events = [ev for ev in events if ev["chapter_id"] in allowed]
    return {"entity": e, "aliases": aliases, "alias_rows": alias_rows,
            "facts": facts, "rels": rels, "notes": notes, "events": events}


# Relationship types are free text ('family', 'family sister', 'sworn enemy'…);
# keyword matching sorts them into reader-facing groups, like FACT_CATEGORIES
# does for facts.
REL_CATEGORIES = [
    ("Family", frozenset(
        "family parent mother father sister brother sibling son daughter child "
        "children cousin aunt uncle grandmother grandfather grandparent kin niece "
        "nephew adopted".split())),
    ("Romantic", frozenset(
        "romantic spouse wife husband lover love married betrothed partner "
        "crush fiancee fiance".split())),
    ("Allies & friends", frozenset(
        "ally allies friend friends friendly mentor student teacher companion "
        "comrade guardian protector member leader follower".split())),
    ("Rivals & enemies", frozenset(
        "rival rivals enemy enemies nemesis foe hostile hunter victim killer".split())),
    ("Variants & copies", frozenset(
        "variant variants copy copies clone clones split".split())),
]

_REL_WORD = re.compile(r"[a-z]+")


def rel_groups(rels, entity_id: int) -> list[dict]:
    """Relationships grouped by type keywords, from this entity's point of
    view: each entry names the OTHER party. Unmatched types (and unlabeled
    links) land in 'Other connections'."""
    groups: dict[str, list[dict]] = {}
    for r in rels:
        words = set(_REL_WORD.findall((r["type"] or "").lower()))
        cat = next((name for name, kws in REL_CATEGORIES if words & kws),
                   "Other connections")
        if r["entity_a"] == entity_id:
            other_id, other_name = r["entity_b"], r["b_name"]
        else:
            other_id, other_name = r["entity_a"], r["a_name"]
        groups.setdefault(cat, []).append(
            {**dict(r), "other_id": other_id, "other_name": other_name})
    order = [name for name, _ in REL_CATEGORIES] + ["Other connections"]
    return [{"category": c, "rels": groups[c]} for c in order if c in groups]


def render_stub(con: sqlite3.Connection, entity_id: int,
                allowed: set[int] | None = None) -> str:
    """Template-only page. No Claude call. With `allowed`, an as-of view:
    summary and status are hidden (they are written from the full corpus)."""
    ctx = _entity_context(con, entity_id, allowed)
    e = ctx["entity"]
    esc = html.escape
    if allowed is None:
        parts = [f"<p><em>{esc(e['summary'] or 'No summary yet.')}</em></p>"]
        if e["narrative_status"]:
            parts.append(f"<p><strong>Status:</strong> {esc(e['narrative_status'])}</p>")
    else:
        parts = []
    if ctx["aliases"]:
        parts.append("<p><strong>Aliases:</strong> " +
                     ", ".join(esc(a) for a in ctx["aliases"]) + "</p>")
    if ctx["facts"]:
        parts.append("<h2>Recorded facts</h2><ul>" + "".join(
            f"<li>{esc(f['statement'])}"
            + (f" <small>(Ch {f['ordinal']})</small>" if f["ordinal"] else "")
            + "</li>" for f in ctx["facts"]) + "</ul>")
    if ctx["rels"]:
        parts.append("<h2>Relationships</h2>")
        for g in rel_groups(ctx["rels"], entity_id):
            parts.append(f"<h3>{esc(g['category'])}</h3><ul>" + "".join(
                f"<li>{esc(r['other_name'])} · {esc(r['type'] or 'linked')}"
                + (f" ({esc(r['note'])})" if r["note"] else "")
                + (f" — {esc(r['overview'])}" if r["overview"] else "")
                + "</li>" for r in g["rels"]) + "</ul>")
    # Authorial notes are spoilers by definition; never show them in as-of mode.
    if ctx["notes"] and allowed is None:
        parts.append("<h2>Author's layer</h2><ul>" + "".join(
            f"<li><strong>[{esc(n['type'])}]</strong> {esc(n['body'])}</li>"
            for n in ctx["notes"]) + "</ul>")
    return "\n".join(parts) or "<p><em>Nothing known yet at this point in the story.</em></p>"


def normalize_article_headings(html_body: str, title: str = "") -> str:
    """Mechanical scale fix for model-written articles whose heading RATIO is
    right but whose SCALE sits too deep — e.g. a lone <h2> title over <h3>
    sections (seen from local models). The dominant section level (the
    smallest level appearing at least twice) is shifted to h2, dragging
    deeper levels with it, so the h2-based section editor, splicer, and
    on-this-page TOC all see the structure they expect. Articles already
    sectioned by h2 pass through untouched. A leading <h1> that merely
    repeats `title` (the page already shows its name) is deleted."""
    counts: dict[int, int] = {}
    for m in re.finditer(r"<h([1-6])\b", html_body, re.I):
        lvl = int(m.group(1))
        counts[lvl] = counts.get(lvl, 0) + 1
    section = next((lvl for lvl in sorted(counts) if counts[lvl] >= 2), None)
    out = html_body
    if section is not None and section > 2:
        shift = section - 2

        def repl(m: re.Match) -> str:
            return f"{m.group(1)}h{max(1, int(m.group(2)) - shift)}"

        out = re.sub(r"(</?)h([1-6])", repl, html_body, flags=re.I)
    if title:
        m = re.match(r"\s*<h1\b[^>]*>(.*?)</h1>\s*", out, re.I | re.S)
        if m and re.sub(r"<[^>]+>", "", m.group(1)).strip().casefold() \
                == title.strip().casefold():
            out = out[m.end():]
    return out


def split_sections(html_body: str) -> list[str]:
    """[lead, section, section…] — the lead is everything before the first
    <h2>, each section starts at its <h2>. Joining the list reproduces the
    input byte-for-byte."""
    parts = re.split(r"(?=<h2\b)", html_body, flags=re.I)
    return parts if parts else [""]


_SCRIPTISH = re.compile(r"<\s*(script|style|iframe|object|embed)\b.*?"
                        r"(</\s*\1\s*>|$)", re.I | re.S)
_ON_ATTR = re.compile(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_JS_HREF = re.compile(r"(href|src)\s*=\s*([\"']?)\s*javascript:[^\"'>\s]*",
                      re.I)


def sanitize_html(fragment: str) -> str:
    """Strip script vectors from author-edited article HTML. This is a local
    single-user app, but a pasted snippet shouldn't be able to run code."""
    fragment = _SCRIPTISH.sub("", fragment)
    fragment = _ON_ATTR.sub("", fragment)
    fragment = _JS_HREF.sub(r"\1=\2#", fragment)
    return fragment


def splice_section(con: sqlite3.Connection, entity_id: int, index: int,
                   new_html: str) -> bool:
    """Replace one section of the stored article (0 = lead) and save it as a
    manual page — the author now owns it, exactly like a whole-body edit.
    Works on stubs too (the edit converts them). Returns False when the
    index doesn't exist."""
    row = con.execute("SELECT html FROM pages WHERE entity_id=?",
                      (entity_id,)).fetchone()
    if not row:
        return False
    parts = split_sections(row["html"])
    if not 0 <= index < len(parts):
        return False
    parts[index] = sanitize_html(new_html)
    save_page(con, entity_id, "".join(parts), "manual")
    return True


def save_page(con: sqlite3.Connection, entity_id: int, html_body: str,
              kind: str, model: str | None = None) -> None:
    prior = con.execute("SELECT html FROM pages WHERE entity_id=?", (entity_id,)).fetchone()
    con.execute(
        "INSERT INTO pages (entity_id, html, kind, model, generated_at, prior_html) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(entity_id) DO UPDATE SET prior_html=pages.html, html=excluded.html, "
        "kind=excluded.kind, model=excluded.model, generated_at=excluded.generated_at",
        (entity_id, html_body, kind, model, time.time(), prior["html"] if prior else None))
    con.commit()


def word_target(facts_n: int, chapters_n: int, mentions_n: int) -> int:
    """Article length scales with how much recorded material exists.
    A one-scene extra lands near 100-200 words; a protagonist near 3,000-5,000."""
    t = 40 + 15 * facts_n + 35 * chapters_n + 3 * (mentions_n ** 0.5)
    return max(100, min(5000, int(t)))


def generate_prose(con: sqlite3.Connection, run_id: int | None, entity_id: int,
                   model: str, overridden: bool = False,
                   progress=None) -> tuple[str, list[str]]:
    """Claude-drafted page with lint enforcement: one retry with violations
    quoted back, then flag for manual attention. Returns (html, violations).
    `progress` is an optional callback(str) narrating each stage for the UI."""
    def note(msg: str) -> None:
        if progress:
            progress(msg)

    ctx = _entity_context(con, entity_id)
    e = ctx["entity"]
    note(f"Assembling context for {e['name']}: {len(ctx['facts'])} facts, "
         f"{len(ctx['rels'])} relationships, {len(ctx['notes'])} authorial notes")
    if len(ctx["facts"]) > 10:
        util = ai.display_model(con, ai.utility_model(con))
        note(f"Ranking {len(ctx['facts'])} facts with {util} to pick the 10 defining ones…")
    top_facts = rank_facts(con, run_id, e, ctx["facts"], overridden=overridden)
    top_ids = {f["id"] for f in top_facts}
    scenes = gather_scenes(con, e, top_facts, ctx["aliases"])
    note(f"{len(top_facts)} key facts; {len(scenes)} manuscript scenes gathered "
         f"({sum(len(s['text']) for s in scenes):,} chars) from chapters "
         + (", ".join(str(s['ordinal']) for s in scenes) or "none"))
    mentions_n = con.execute(
        "SELECT COALESCE(SUM(count),0) n FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchone()["n"]
    chapters_n = con.execute(
        "SELECT COUNT(*) n FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchone()["n"]
    target = word_target(len(ctx["facts"]), chapters_n, mentions_n)
    tone = con.execute("SELECT tone FROM worlds WHERE id=?",
                       (e["world_id"],)).fetchone()["tone"]

    # Referenced entries: entities named in this entity's facts or relationships
    # contribute their clarifier (or summary) so the article can't misuse them.
    lmap = link_map(con, e["world_id"])
    ref_ids: set[int] = set()
    all_text = " ".join(f["statement"] for f in ctx["facts"]).lower()
    for name_l, eid2 in {**lmap["exact"], **{k: v for k, v in lmap["lowered"].items()}}.items():
        low = name_l.lower()
        if eid2 == entity_id:
            continue
        # Plural-tolerant probe: 'Legacy Skills' must match 'Legacy Skill' too.
        if low in all_text or (len(low) > 4 and low.rstrip("s") in all_text):
            ref_ids.add(eid2)
    for r in ctx["rels"]:
        ref_ids.update(i for i in (r["entity_a"], r["entity_b"]) if i != entity_id)
    ref_lines = []
    for eid2 in list(ref_ids)[:20]:
        e2 = con.execute("SELECT name, clarifier, summary FROM entities WHERE id=?",
                         (eid2,)).fetchone()
        if e2 and (e2["clarifier"] or e2["summary"]):
            ref_lines.append(f"- {e2['name']}: {e2['clarifier'] or e2['summary']}")
    note(f"{len(ref_lines)} referenced entries' clarifiers included")
    prompt = PROSE_PROMPT.format(
        word_lo=max(80, int(target * 0.7)), word_hi=int(target * 1.2),
        tone=tone or "not specified; infer register from the events themselves",
        name=e["name"], etype=e["type"],
        aliases=", ".join(ctx["aliases"]) or "none",
        narrative_status=e["narrative_status"] or "not specified",
        facts="\n".join(
            f"- [id {f['id']}]{'[key]' if f['id'] in top_ids else ''}"
            f"{'[LOCKED]' if f['authority'] == 'authorial' else ''}"
            f"{'[GUARDED]' if f['authority'] == 'semi' else ''} "
            f"(Ch {f['ordinal'] or '?'}) {f['statement']}"
            for f in ctx["facts"]) or "- none recorded",
        scenes="\n\n".join(f"--- Scene (Ch {s['ordinal']}) ---\n{s['text']}"
                           for s in scenes) or "- none available",
        rels="\n".join(
            f"- {r['a_name']} "
            + ("→" if r["directed_from"] == r["entity_a"]
               else ("←" if r["directed_from"] == r["entity_b"] else "↔"))
            + f" {r['b_name']}: {r['type'] or 'unlabeled'}"
            + (f" ({r['note']})" if r["note"] else "")
            + (f" — {r['overview']}" if r["overview"] else "")
            for r in ctx["rels"]) or "- none",
        referenced="\n".join(ref_lines) or "- none",
        notes="\n".join(f"- [{n['type']}] {n['body']}" for n in ctx["notes"]) or "- none",
    )
    note(f"Word target {max(80, int(target * 0.7))}-{int(target * 1.2)} words; "
         f"sending ~{budget.estimate_tokens(prompt):,} tokens to {model}")
    note(f"{model} is writing the article and consolidating records…")
    data, usage = ai.call_json(prompt, model, run_id=run_id, task="page")
    budget.record(con, run_id, "page", model, e["world_id"],
                  usage["input_tokens"], usage["output_tokens"], overridden)
    if not isinstance(data, dict) or not data.get("article_html"):
        raise ai.ClaudeError(
            "the model's reply had no article_html — it did not follow the "
            "JSON contract (its full reply is under Call logs)")

    article = normalize_article_headings(data["article_html"], e["name"])
    data["article_html"] = article
    note(f"Draft received ({usage['output_tokens']:,} tokens out); running style linter")
    violations = linter.lint(con, article)
    if violations:
        note(f"{len(violations)} style violation(s); requesting a minimal in-place fix")
        retry = _lint_fix_prompt(article, violations)
        data2, usage2 = ai.call_json(retry, model, run_id=run_id, task="page")
        budget.record(con, run_id, "page-lint-retry", model, e["world_id"],
                      usage2["input_tokens"], usage2["output_tokens"], overridden)
        if isinstance(data2, dict) and data2.get("article_html"):
            # Only the fixed article merges back; the first pass's
            # consolidation (summary, relationships, obsolete facts…) is kept.
            article = normalize_article_headings(data2["article_html"], e["name"])
            data["article_html"] = article
        violations = linter.lint(con, article)
        if violations:
            con.execute(
                "INSERT INTO flags (kind, detail, entity_id, world_id) "
                "VALUES ('style', ?, ?, ?)",
                ("page failed lint after retry: " + "; ".join(violations[:5]),
                 entity_id, e["world_id"]))
            con.commit()

    rels_n = len(data.get("relationships") or [])
    obs_n = len(data.get("obsolete_fact_ids") or [])
    sp_n = len(data.get("spinoff_articles") or [])
    note(f"Applying refinement: {rels_n} consolidated relationships, "
         f"{obs_n} facts marked obsolete"
         + (f", {sp_n} spin-off article(s) proposed to the queue" if sp_n else "")
         + "; saving page")
    _apply_refinement(con, e, ctx, data)
    save_page(con, entity_id, article, "prose", model)
    note("Done")
    return article, violations


def _apply_refinement(con: sqlite3.Connection, e, ctx, data: dict) -> None:
    """Fold the refinement pass's consolidated data back into the database,
    honoring authority: ai items update freely, guarded (semi) items get
    proposals in the Queue, authorial items are never touched (contradictions
    become flags)."""
    from . import authority, extraction

    entity_id, world_id = e["id"], e["world_id"]
    summary = (data.get("summary") or "").strip()
    erow = con.execute("SELECT authority, summary FROM entities WHERE id=?",
                       (entity_id,)).fetchone()
    if summary and summary != (erow["summary"] or "").strip():
        if erow["authority"] == "ai":
            con.execute("UPDATE entities SET summary=? WHERE id=?",
                        (summary, entity_id))
        elif erow["authority"] == "semi":
            authority.propose(con, world_id, "summary", entity_id, "update",
                              proposed=summary,
                              reason="refinement pass rewrote the summary")
    # Clarifier: refinement keeps it fresh unless the author took it over.
    clarifier = (data.get("clarifier") or "").strip()
    if clarifier:
        con.execute("UPDATE entities SET clarifier=? WHERE id=? AND clarifier_curated=0",
                    (clarifier, entity_id))

    latest = con.execute(
        "SELECT MAX(c.ordinal) o FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (world_id,)).fetchone()["o"]
    rels = data.get("relationships")
    if isinstance(rels, list):
        # Only AI-authored relationship rows are rebuilt; guarded and
        # authorial ones survive (re-inserts collide on the UNIQUE key).
        con.execute("DELETE FROM relationships WHERE (entity_a=? OR entity_b=?) "
                    "AND authority='ai'", (entity_id, entity_id))
        seen_pairs: set[tuple[int, int]] = set()
        for r in rels:
            other = extraction.find_entity(con, world_id, (r.get("with") or "").strip())
            if other is None or other == entity_id:
                continue
            pair = (min(entity_id, other), max(entity_id, other))
            # One row per pair, even inside a single response: a model that
            # lists the same counterpart twice used to plant two rows.
            if pair in seen_pairs or con.execute(
                    "SELECT 1 FROM relationships WHERE entity_a=? AND entity_b=?",
                    pair).fetchone():
                continue
            seen_pairs.add(pair)
            # Direction: 'outgoing' = this entity drives the dynamic; 'incoming' =
            # the other does; anything else (mutual, missing, junk) = undirected.
            direction = (r.get("direction") or "").strip().lower()
            directed_from = (entity_id if direction == "outgoing"
                             else other if direction == "incoming" else None)
            overview = (r.get("overview") or "").strip()
            rtype, leftover = extraction.normalize_rel_type(r.get("type", "other"))
            note = (r.get("note") or "").strip() or leftover
            con.execute(
                "INSERT INTO relationships (entity_a, entity_b, type, note, "
                "directed_from, overview, as_of_chapter) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*pair, rtype, note, directed_from,
                 overview, latest if overview else None))

    valid_ids = {f["id"] for f in ctx["facts"]}
    obsolete = [i for i in data.get("obsolete_fact_ids", [])
                if isinstance(i, int) and i in valid_ids]
    if obsolete:
        q = ",".join("?" * len(obsolete))
        for row in con.execute(
                f"SELECT id, statement, authority FROM facts "
                f"WHERE id IN ({q}) AND entity_id=?",
                (*obsolete, entity_id)).fetchall():
            if row["authority"] == "authorial":
                # Locked: never touched, never proposed — flag it for a ruling.
                con.execute(
                    "INSERT INTO flags (kind, detail, entity_id, world_id) "
                    "VALUES ('curated-fact', ?, ?, ?)",
                    (f"Refinement judged your authorial fact duplicated or "
                     f"superseded: \"{row['statement']}\"", entity_id, world_id))
            elif row["authority"] == "semi":
                authority.propose(
                    con, world_id, "fact", row["id"], "obsolete",
                    reason="refinement judged it duplicated or superseded")
            else:
                con.execute("UPDATE facts SET status='obsolete' WHERE id=?",
                            (row["id"],))

    # Spin-off proposals: pending entities the author approves in the queue.
    for sp in data.get("spinoff_articles") or []:
        name = (sp.get("name") or "").strip()
        if not name or extraction.find_entity(con, world_id, name) is not None:
            continue
        if extraction._tombstoned(con, world_id, "entity", name):
            continue
        etype = sp.get("type") if sp.get("type") in (
            "character", "location", "faction", "concept", "item") else "concept"
        cur = con.execute(
            "INSERT INTO entities (world_id, type, name, status, summary) "
            "VALUES (?, ?, ?, 'pending_approval', ?)",
            (world_id, etype, name, (sp.get("summary") or "").strip()))
        sid = cur.lastrowid
        for a in sp.get("aliases") or []:
            if a.strip():
                con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias) VALUES (?, ?)",
                            (sid, a.strip()))
        fact_ids = [i for i in (sp.get("fact_ids") or [])
                    if isinstance(i, int) and i in valid_ids]
        con.execute(
            "INSERT OR REPLACE INTO spinoff_proposals (entity_id, source_entity_id, "
            "reason, fact_ids) VALUES (?, ?, ?, ?)",
            (sid, entity_id, (sp.get("reason") or "").strip(), json.dumps(fact_ids)))
    con.commit()


def ensure_page(con: sqlite3.Connection, entity_id: int) -> str:
    """The page to display: existing page, else a fresh stub (free)."""
    row = con.execute("SELECT html FROM pages WHERE entity_id=?", (entity_id,)).fetchone()
    if row:
        return row["html"]
    body = render_stub(con, entity_id)
    save_page(con, entity_id, body, "stub")
    return body


def refresh_stubs(con: sqlite3.Connection, world_id: int) -> int:
    """Regenerate stub pages for all active minor entities. Zero tokens."""
    n = 0
    for e in con.execute(
        "SELECT id FROM entities WHERE world_id=? AND status='active'", (world_id,)).fetchall():
        row = con.execute("SELECT kind FROM pages WHERE entity_id=?", (e["id"],)).fetchone()
        if row and row["kind"] in ("prose", "manual"):
            continue
        save_page(con, e["id"], render_stub(con, e["id"]), "stub")
        n += 1
    return n


FACT_CATEGORIES = [
    ("Abilities & powers", frozenset(
        "skill skills ability abilities tier legacy magic spell spells power powers "
        "unlock unlocked mana regenerate regeneration transform transformation shapeshift".split())),
    ("Appearance & physiology", frozenset(
        "eyes hair body tall short thin gaunt pale slime goo form appearance wears "
        "physical height pink blue skin face figure diet eats consume consumes digest".split())),
    ("Background & identity", frozenset(
        "born surname sister brother mother father raised origin village title role "
        "named childhood family duke queen king heir age years".split())),
    ("Beliefs & goals", frozenset(
        "believes knows thinks worships fears wants plans hopes dreams goal refuses "
        "intends considers views loves hates trusts".split())),
    ("Deeds & events", frozenset(
        "killed fought defeated traveled arrived escaped attacked defended destroyed "
        "saved rescued built founded led won lost died beheaded smashed caught".split())),
]

_FACT_WORD = re.compile(r"[a-z']{3,}")


def fact_appendix(con: sqlite3.Connection, entity_id: int, world_id: int) -> list[dict]:
    """Facts grouped by Python keyword heuristics, linkified, chapter-ordered.
    Facts naming another entity but matching no keyword land in People & dealings."""
    lmap = link_map(con, world_id)
    groups: dict[str, list[dict]] = {}
    for f in con.execute(
        "SELECT f.statement, c.ordinal FROM facts f "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "WHERE f.entity_id=? AND f.status='canon' ORDER BY c.ordinal",
        (entity_id,)).fetchall():
        words = set(_FACT_WORD.findall(f["statement"].lower()))
        category = next((name for name, kws in FACT_CATEGORIES if words & kws), None)
        if category is None:
            linked_probe = linkify_text(lmap, html.escape(f["statement"]),
                                        exclude_id=entity_id)
            category = "People & dealings" if "<a " in linked_probe else "Miscellaneous"
        groups.setdefault(category, []).append({
            "html": linkify_text(lmap, html.escape(f["statement"]),
                                 exclude_id=entity_id, once=False),
            "ordinal": f["ordinal"],
        })
    order = [name for name, _ in FACT_CATEGORIES] + ["People & dealings", "Miscellaneous"]
    return [{"category": c, "facts": groups[c]} for c in order if c in groups]


def outdated_counts(con: sqlite3.Connection, world_id: int) -> dict[int, int]:
    """entity_id -> number of canon facts newer than its prose article.
    Only prose pages count: stubs regenerate free, manual pages are authorial."""
    return {r["entity_id"]: r["n"] for r in con.execute(
        "SELECT p.entity_id, COUNT(f.id) n FROM pages p "
        "JOIN entities e ON p.entity_id=e.id "
        "JOIN facts f ON f.entity_id=p.entity_id AND f.status='canon' "
        "AND f.created_at IS NOT NULL AND f.created_at > p.generated_at "
        "WHERE e.world_id=? AND p.kind='prose' GROUP BY p.entity_id",
        (world_id,)).fetchall()}


def entity_view(con: sqlite3.Connection, entity_id: int, world_id: int,
                allowed: set[int] | None = None) -> dict:
    """Everything the article template needs: infobox facts, linkified body,
    sparkline, appearances, first/last appearance.

    With `allowed` (as-of mode) the stored article is IGNORED — prose and
    summaries are written from the full corpus — and a filtered stub is
    rendered instead, with every count restricted to the allowed chapters."""
    ctx = _entity_context(con, entity_id, allowed)
    if allowed is None:
        body = ensure_page(con, entity_id)
        row = con.execute("SELECT kind, model, generated_at FROM pages WHERE entity_id=?",
                          (entity_id,)).fetchone()
    else:
        body = render_stub(con, entity_id, allowed)
        row = None
    # Prose follows the wiki first-occurrence-link convention; stubs are
    # structured lists, so every name in every row links.
    once = bool(row and row["kind"] in ("prose", "manual"))
    lmap = link_map(con, world_id)
    if allowed is not None:
        # Never link to entities the reader has not met yet.
        hidden = {eid for eid in set(lmap["exact"].values()) | set(lmap["lowered"].values())
                  if eid not in _visible_cache(con, world_id, allowed)}
        lmap = {**lmap,
                "exact": {k: v for k, v in lmap["exact"].items() if v not in hidden},
                "lowered": {k: v for k, v in lmap["lowered"].items() if v not in hidden}}
    page = linkify_text(lmap, body, exclude_id=entity_id, once=once)

    # Reading order (truncated to the cap in as-of mode).
    order = mentions.reading_order(con, world_id)
    if allowed is not None:
        order = [cid for cid in order if cid in allowed]
    pos = {cid: i for i, cid in enumerate(order)}
    counts = {m["chapter_id"]: m["count"] for m in con.execute(
        "SELECT chapter_id, count FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchall()}
    spark = [counts.get(cid, 0) for cid in order]
    hits = sorted(p for p in (pos.get(c) for c in counts) if p is not None)

    # Appearances: one row per chapter the entity shows up in, reading order.
    appearances = []
    for idx in hits:
        cid = order[idx]
        ch = con.execute(
            "SELECT c.ordinal, c.title, w.title AS work_title FROM chapters c "
            "JOIN works w ON c.work_id=w.id WHERE c.id=?", (cid,)).fetchone()
        facts_n = con.execute(
            "SELECT COUNT(*) n FROM facts WHERE entity_id=? AND chapter_id=? "
            "AND status='canon'", (entity_id, cid)).fetchone()["n"]
        appearances.append({"chapter_id": cid, "ordinal": ch["ordinal"],
                            "title": ch["title"], "work_title": ch["work_title"],
                            "count": counts.get(cid, 0), "facts_n": facts_n,
                            "position": idx})

    def _chapter_label(idx: int) -> str | None:
        a = appearances[0] if idx == hits[0] else appearances[-1]
        return f"Ch {a['ordinal']} · {a['title'] or a['work_title']}"
    first_seen = _chapter_label(hits[0]) if hits else None
    last_seen = _chapter_label(hits[-1]) if hits else None
    total_mentions = sum(counts.get(cid, 0) for cid in order)

    new_facts = 0
    if row and row["kind"] == "prose" and row["generated_at"]:
        new_facts = con.execute(
            "SELECT COUNT(*) n FROM facts WHERE entity_id=? AND status='canon' "
            "AND created_at IS NOT NULL AND created_at > ?",
            (entity_id, row["generated_at"])).fetchone()["n"]
    appendix = (fact_appendix(con, entity_id, world_id)
                if row and row["kind"] in ("prose", "manual") else [])
    return {**ctx, "sparkline": spark, "page_html": page,
            "page_meta": dict(row) if row else {},
            "first_seen": first_seen, "last_seen": last_seen,
            "total_mentions": total_mentions,
            "chapters_present": len(hits),
            "new_facts_since_page": new_facts,
            "fact_appendix": appendix,
            "appearances": appearances,
            "rel_groups": rel_groups(ctx["rels"], entity_id)}


def _visible_cache(con: sqlite3.Connection, world_id: int,
                   allowed: set[int]) -> set[int]:
    """Entity ids introduced within the allowed chapters (as-of mode)."""
    from . import asof
    return asof.visible_entities(con, world_id, allowed)
