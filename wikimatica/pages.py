"""Wiki page generation and article assembly.

Minor entities get Python-templated stubs straight from the database: zero
tokens. Claude prose is reserved for entities above the mention threshold or
explicit request, and every prose page passes the style linter before landing.
"""
import hashlib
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
    # A chronology violation can ONLY be fixed by moving things, so the usual
    # "change nothing but the wording" instruction would make the fix
    # impossible. Detect that case and swap in an instruction that permits
    # exactly the restructuring needed, and nothing else.
    reorder = any(("cut by topic" in v or "History subheading" in v
                   or "belongs under a later chapter" in v
                   or "cites no chapters" in v
                   or "the chapters run" in v) for v in violations)
    how = (
        '{"article_html": "..."}, keeping EVERY fact, sentence and chapter '
        "citation that is already there. Rebuild History so it is divided BY "
        "CHAPTER: every subheading is a chapter or a run of chapters and says "
        "only that (<h3>Ch 1-5</h3>, <h3>Ch 12</h3>), the headings run forward "
        "without overlapping, and each event is told once under the chapter it "
        "happens in AND carries its own inline '(Ch N)' citation. The heading "
        "does not replace those citations. Merge any topic sections into that "
        "order. Do not add, invent or drop any content while reordering it."
        if reorder else
        '{"article_html": "..."}, reproducing the article EXACTLY — same '
        "sections, same sentences — changed only where required to fix "
        "every violation. Do not restructure, retitle, add, or remove content.")
    return (
        "You wrote this wiki-article JSON:\n"
        + json.dumps({"article_html": article})
        + "\n\nIt violates these style rules:\n"
        + "\n".join(f"- {v}" for v in violations)
        + "\n\nRespond with ONLY the same JSON object " + how)


def _clean_article(html_body: str, title: str) -> str:
    """Every mechanical fix a fresh draft gets before the linter sees it:
    heading scale, then the dash rewrite. Dashes are handled here as well as
    in ai.call_json so the article path holds even when a call site is stubbed
    or an article is reassembled rather than generated."""
    return linter.fix_dashes(normalize_article_headings(html_body, title))


def _phase_split(facts: list, n: int) -> list[list]:
    """Split an entity's facts into n contiguous phases of roughly equal
    WEIGHT, cutting only at chapter boundaries. Weight rather than chapter
    span, because a chapter carrying six facts is six times as much story as
    one carrying a single fact."""
    groups: dict = {}
    for f in facts:
        groups.setdefault(f["ordinal"], []).append(f)
    keys = sorted(groups, key=lambda o: (o is None, o))
    if n <= 1 or len(keys) <= 1:
        return [list(facts)]
    target = len(facts) / n
    phases: list[list] = []
    cur: list = []
    for i, key in enumerate(keys):
        cur.extend(groups[key])
        left = len(keys) - i - 1
        if len(phases) < n - 1 and len(cur) >= target and left >= n - len(phases) - 1:
            phases.append(cur)
            cur = []
    if cur:
        phases.append(cur)
    return phases


def _stratify(ranked: list, facts: list, k: int) -> list:
    """Spread the k key facts across the whole arc instead of trusting a flat
    top-k.

    A model handed 124 facts as one chapter-ordered list reaches for the
    opening. On the run that exposed this, all ten picks came from chapters
    1, 2, 3, 4, 5, 15, 26 and 32: 62% of the article's scene grounding went to
    16% of the material, and the eleven chapters where the character's arc
    actually turns got NONE. The article then narrated the wrong character into
    that turning point, because the right one had no scene anywhere in the
    prompt, and the consolidation pass retired the unnarrated half of the
    record as redundant.

    So each phase of the arc gets a share of the slots proportional to the
    facts it holds, and never fewer than one. Inside a phase the ranker's own
    judgement still decides; a phase the ranker ignored contributes its densest
    chapters. Purely mechanical, so it costs nothing and cannot drift."""
    n = 1 if k < 4 else max(2, min(6, k // 3))
    phases = _phase_split(facts, n)
    total = sum(len(p) for p in phases) or 1
    exact = [len(p) * k / total for p in phases]
    slots = [max(1, int(x)) for x in exact]
    while sum(slots) > k and max(slots) > 1:
        slots[slots.index(max(slots))] -= 1
    by_remainder = sorted(range(len(phases)),
                          key=lambda i: exact[i] - int(exact[i]), reverse=True)
    i = 0
    while sum(slots) < k and by_remainder:
        slots[by_remainder[i % len(by_remainder)]] += 1
        i += 1
    rank_of = {f["id"]: i for i, f in enumerate(ranked)}
    out: list = []
    for phase, quota in zip(phases, slots):
        density: dict = {}
        for f in phase:
            density[f["ordinal"]] = density.get(f["ordinal"], 0) + 1
        # The ranker's order first; whatever it ignored, densest chapter first.
        pool = sorted(phase, key=lambda f: (rank_of.get(f["id"], 1 << 30),
                                            -density.get(f["ordinal"], 0)))
        # Spend the slots on distinct chapters first. gather_scenes dedupes by
        # chapter, so a second pick inside a chapter already represented buys
        # little grounding while a new chapter buys a whole scene.
        take: list = []
        seen_ch: set = set()
        for f in pool:
            if len(take) == quota:
                break
            if f["ordinal"] not in seen_ch:
                take.append(f)
                seen_ch.add(f["ordinal"])
        for f in pool:
            if len(take) == quota:
                break
            if f not in take:
                take.append(f)
        # A phase's densest chapter is where the most happened in it, so it is
        # never squeezed out by a ranker that liked several thin ones instead.
        # This is the guard that the failing run needed: chapter 22 held six of
        # Utarou's facts, more than any other, and got no scene at all.
        if quota >= 2:
            densest = max(density, key=lambda o: (density[o], o is not None))
            if not any(f["ordinal"] == densest for f in take):
                take[-1] = min((f for f in phase if f["ordinal"] == densest),
                               key=lambda f: rank_of.get(f["id"], 1 << 30))
        out.extend(take)
    # A phase thinner than its quota leaves slots free; the ranker's remaining
    # picks take them before anything unranked does.
    if len(out) < k:
        have = {f["id"] for f in out}
        for f in ranked + list(facts):
            if f["id"] not in have:
                out.append(f)
                have.add(f["id"])
                if len(out) == k:
                    break
    return sorted(out, key=lambda f: (f["ordinal"] is None, f["ordinal"]))


# The Generation tab's length control. Scales the article's word target AND
# the grounding that supports it together: a longer article asked for from the
# same ten scenes just pads, so depth moves both or neither.
DEPTHS = {"brief": 0.6, "standard": 1.0, "full": 1.5, "exhaustive": 2.0}


def key_fact_count(facts: list, depth: float = 1.0) -> int:
    """How many facts are marked [key], and so how much manuscript comes back
    as grounding. Scales with the material: one per ten recorded facts plus one
    per four chapters the entity appears in, because scene diversity is bounded
    by chapters rather than by fact count (124 facts inside five chapters can
    still only yield five scenes). Floor 10, so nothing is grounded worse than
    the old fixed number, and a ceiling so a protagonist's digest pass stays
    affordable."""
    chapters = len({f["ordinal"] for f in facts if f["ordinal"] is not None})
    base = max(10, min(24, len(facts) // 10 + chapters // 4))
    return max(4, min(40, round(base * depth)))


def rank_facts(con: sqlite3.Connection, run_id: int | None, e, facts: list,
               k: int = 10, overridden: bool = False) -> list:
    """Cheap utility-model pre-call: pick the k facts that define the
    character, then spread them across the arc (see _stratify). If the call
    misbehaves the spread runs on its own, which beats the old fallback of the
    k most recent facts: that just swapped one end of the story for the other."""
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
        # The reply's ORDER is the ranking and has to survive: reading it into
        # a set and re-filtering in chapter order threw the judgement away and
        # then truncated to the earliest k, compounding the same bias.
        by_id = {f["id"]: f for f in facts}
        ranked = []
        if isinstance(data, list):
            for i in data:
                if isinstance(i, (int, str)) and str(i).isdigit():
                    f = by_id.get(int(i))
                    if f is not None and f not in ranked:
                        ranked.append(f)
        if ranked:
            return _stratify(ranked, facts, k)
    except (ai.ClaudeError, ValueError, TypeError):
        pass
    return _stratify([], facts, k)


def gather_scenes(con: sqlite3.Connection, e, top_facts: list,
                  aliases: list[str], cap: int = SCENE_CHAR_CAP) -> list[dict]:
    """For each key fact, find the scene (ellipsis-split chapter section) that
    backs it: the scene mentioning the entity with the most keyword overlap
    with the fact statement. Deduped; longest scenes trimmed to fit the cap.

    Each scene also carries the ids and statements of the facts it backs. One
    scene commonly backs several key facts (10 key facts collapse to 6 scenes
    on a well-covered protagonist), and the digest pass writes one digest per
    SCENE rather than per fact so shared source text is only ever sent once."""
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
            chosen[key] = {"ordinal": ch["ordinal"], "text": scenes[best_i],
                           "chapter_id": ch["id"], "scene_ix": best_i,
                           "facts": []}
        chosen[key]["facts"].append({"id": f["id"], "statement": f["statement"]})

    picked = sorted(chosen.values(), key=lambda s: s["ordinal"] or 0)
    # Trim the longest scene by 20% at a time until the whole set fits the cap.
    while picked and sum(len(s["text"]) for s in picked) > cap:
        longest = max(picked, key=lambda s: len(s["text"]))
        if len(longest["text"]) < 1200:
            break
        longest["text"] = longest["text"][: int(len(longest["text"]) * 0.8)] + " [trimmed]"
    return picked


DIGEST_PROMPT = """You are compressing ONE scene of an author's manuscript into the
narrative it supports, so that a later pass can write a wiki article from it
without re-reading the source.

Respond with ONLY a JSON object: {{"digest": "<the compressed narrative>"}}

The digest REPLACES the scene: anything the article might need has to survive
it. Keep what happens and in what order, what causes it, what it leads to, who
is present, where it happens, and the concrete particulars: names, numbers,
outcomes. Record the register honestly. If the scene is comedic, say so plainly
and keep the joke; never inflate a comic beat into a grave one.

Add nothing the scene does not contain. Where a cause is not shown, do not
supply one. Do not analyse, interpret, rate, or admire. State what is on the
page and stop.

LENGTH: at most {word_hi} words. Blunt declarative sentences, plain prose. No
headings, no lists, no HTML, no em-dashes.

ENTITY THIS SERVES: {name} ({etype}), in chapter {ordinal}.

The recorded facts this scene backs. The digest must support every one of them:
{facts}

SCENE (verbatim manuscript):
{scene}
"""


def _digest_key(scene: dict) -> str:
    """Cache identity of a scene digest: the source text AND the facts it was
    asked to support. Edit either and the key changes, so the stale digest is
    simply not found and a fresh one is written over it."""
    h = hashlib.sha256(scene["text"].encode("utf-8"))
    for f in sorted(scene["facts"], key=lambda f: f["id"]):
        h.update(f"|{f['id']}|{f['statement']}".encode("utf-8"))
    return h.hexdigest()


def scene_digest(con: sqlite3.Connection, run_id: int | None, e, scene: dict,
                 model: str, overridden: bool = False) -> tuple[str, bool]:
    """One scene, compressed to the narrative it supports. Returns
    (digest, from_cache).

    Deliberately the PROSE model rather than the utility one: the article is
    written from this text and never sees the manuscript again, so detail lost
    here is lost from the page with nothing left to catch it."""
    key = _digest_key(scene)
    row = con.execute(
        "SELECT digest FROM scene_digests WHERE entity_id=? AND chapter_id=? "
        "AND scene_ix=? AND source_hash=?",
        (e["id"], scene["chapter_id"], scene["scene_ix"], key)).fetchone()
    if row:
        return row["digest"], True
    prompt = DIGEST_PROMPT.format(
        word_hi=max(120, min(400, len(scene["text"]) // 20)),
        name=e["name"], etype=e["type"], ordinal=scene["ordinal"] or "?",
        facts="\n".join(f"- {f['statement']}" for f in scene["facts"]) or "- none",
        scene=scene["text"])
    data, usage = ai.call_json(prompt, model, run_id=run_id, task="scene-digest")
    budget.record(con, run_id, "scene-digest", model, e["world_id"],
                  usage["input_tokens"], usage["output_tokens"], overridden)
    text = (data.get("digest") or "").strip() if isinstance(data, dict) else ""
    if not text:
        raise ai.ClaudeError(
            "the scene digest pass returned no digest (its full reply is "
            "under Call logs)")
    con.execute(
        "INSERT INTO scene_digests (entity_id, chapter_id, scene_ix, "
        "source_hash, digest, model, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(entity_id, chapter_id, scene_ix) DO UPDATE SET "
        "source_hash=excluded.source_hash, digest=excluded.digest, "
        "model=excluded.model, created_at=excluded.created_at",
        (e["id"], scene["chapter_id"], scene["scene_ix"], key, text, model,
         time.time()))
    con.commit()
    return text, False


FACT_DIGEST_PROMPT = """You are compressing part of a wiki's RECORDED FACT LIST for
one entity into a compact background note, so that a later pass can write the
article on a machine whose context window cannot hold the full list.

Respond with ONLY a JSON object: {{"digest": "<the compressed background>"}}

Keep every distinct thing the facts assert. Merge restatements of the same
event into one sentence, and keep the chapter numbers: the article cites them.
Names, numbers, outcomes and relationships must all survive. Where two facts
disagree, record BOTH and say they disagree; never resolve a contradiction.

Add nothing. Infer nothing. Do not explain, interpret or rate anything. If a
fact is vague, keep it vague rather than sharpening it.

LENGTH: at most {word_hi} words. Blunt declarative sentences, plain prose, no
headings, no lists, no HTML, no em-dashes.

ENTITY: {name} ({etype})

RECORDED FACTS:
{facts}
"""


def fact_digest(con: sqlite3.Connection, run_id: int | None, e, batch: list,
                model: str, overridden: bool = False) -> tuple[str, bool]:
    """One batch of appendix facts, compressed to a background note. Returns
    (digest, from_cache).

    This is the lossiest thing the generator does and it is used only when the
    window leaves no alternative: the compressed facts keep their content but
    lose their ids, so the consolidation pass can no longer mark any of them
    obsolete, and a second compression hop is a second chance to drift. The
    caller flags the page accordingly. It is still strictly better than
    dropping the facts, which loses the content as well."""
    h = hashlib.sha256()
    for f in batch:
        h.update(f"|{f['id']}|{f['statement']}".encode("utf-8"))
    key = h.hexdigest()
    row = con.execute(
        "SELECT digest FROM fact_digests WHERE entity_id=? AND source_hash=?",
        (e["id"], key)).fetchone()
    if row:
        return row["digest"], True
    prompt = FACT_DIGEST_PROMPT.format(
        word_hi=max(80, min(500, len(batch) * 12)),
        name=e["name"], etype=e["type"],
        facts="\n".join(f"- (Ch {f['ordinal'] or '?'}) {f['statement']}"
                        for f in batch))
    data, usage = ai.call_json(prompt, model, run_id=run_id, task="fact-digest")
    budget.record(con, run_id, "fact-digest", model, e["world_id"],
                  usage["input_tokens"], usage["output_tokens"], overridden)
    text = (data.get("digest") or "").strip() if isinstance(data, dict) else ""
    if not text:
        raise ai.ClaudeError("the fact digest pass returned no digest")
    con.execute(
        "INSERT INTO fact_digests (entity_id, source_hash, digest, model, "
        "created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(entity_id, source_hash) "
        "DO UPDATE SET digest=excluded.digest, model=excluded.model, "
        "created_at=excluded.created_at",
        (e["id"], key, text, model, time.time()))
    con.commit()
    return text, False


def chapter_timeline(con: sqlite3.Connection, entity_id: int) -> str:
    """The chapters this entity appears in, with their titles and story day.

    The author already dated the chapters and named them, so the article should
    group by the story's own clock rather than by arbitrary runs of ten. Day
    numbers make the arc boundaries obvious: Ch 1-2 on day 0, Ch 3 on day 380
    and Ch 4-6 on day 387 is three arcs, not one, and no amount of counting
    chapters would show that. Titles then give each heading a real name."""
    rows = con.execute(
        "SELECT DISTINCT c.ordinal, c.title, c.story_day FROM chapters c "
        "JOIN mentions m ON m.chapter_id = c.id WHERE m.entity_id = ? "
        "ORDER BY c.ordinal", (entity_id,)).fetchall()
    out = []
    for r in rows:
        day = "" if r["story_day"] is None else f" (day {int(r['story_day'])})"
        out.append(f"- Ch {r['ordinal']}{day} {r['title'] or ''}".rstrip())
    return "\n".join(out)


OUTLINE_PROMPT = """Plan the section headings for one character's wiki article. You
are ONLY choosing headings here: no prose, no facts, no judgement about the
record.

Respond with ONLY a JSON object:
{{"sections": [{{"from": <first chapter>, "to": <last chapter>, "title": "<short name>"}}]}}

Divide the character's chapters into {lo}-{hi} consecutive stretches. Go by the
STORY CLOCK below, not by counting chapters: chapters sharing a day, or a few
days apart, belong together, and a big jump in day is where one stretch ends
and the next begins. A stretch may be one chapter or many.

Sections run FORWARD and never overlap. The first starts at the first chapter
listed and the last ends at the last one; together they cover every chapter
with no gaps.

"title" NAMES that stretch in 2-5 words, taken from what actually happens in
it. The chapter titles below are the author's own words and are the best source
for them. Do not write "Chapter 1 to 5" or "Early period" or "Part One": those
name nothing. Never use an em-dash or a colon in a title.

CHARACTER: {name}

THE STORY CLOCK, the chapters this character appears in:
{timeline}

WHAT HAPPENS IN THEM:
{facts}
"""


def _fallback_sections(rows: list, lo: int, hi: int) -> list[dict]:
    """Group chapters without asking anyone: split where the story day jumps
    most. Used when the outline call fails or answers off-contract, so an
    article always has a valid structure to fill."""
    if not rows:
        return []
    want = max(1, min(hi, len(rows)))
    gaps = []
    for i in range(1, len(rows)):
        a, b = rows[i - 1]["story_day"], rows[i]["story_day"]
        gaps.append(((b - a) if a is not None and b is not None else 0, i))
    # Cut only where the clock genuinely jumps. Taking the top N gaps outright
    # would split at zero-day boundaries too, chopping one continuous arc into
    # a section per chapter just to reach a section count.
    biggest = max((g for g, _ in gaps), default=0)
    if biggest > 0:
        real = [(g, i) for g, i in gaps if g >= biggest * 0.2]
        cuts = sorted(i for _, i in sorted(real, reverse=True)[:max(0, want - 1)])
    else:
        # No story days recorded: nothing to group by, so even chunks.
        n = max(1, min(want, max(lo, 1)))
        step = len(rows) / n
        cuts = sorted({int(round(step * k)) for k in range(1, n)}
                      & set(range(1, len(rows))))
    out, start = [], 0
    for cut in cuts + [len(rows)]:
        chunk = rows[start:cut]
        if chunk:
            out.append({"from": chunk[0]["ordinal"], "to": chunk[-1]["ordinal"],
                        "title": (chunk[0]["title"] or "").strip()
                        or f"Ch {chunk[0]['ordinal']}"})
        start = cut
    return out


def plan_sections(con: sqlite3.Connection, run_id: int | None, e, facts: list,
                  model: str, overridden: bool = False,
                  target_sections: tuple[int, int] = (4, 8)) -> list[dict]:
    """One small call that chooses the article's headings, then Python checks
    them. Structure is decided BEFORE any prose exists, so the writing call
    fills a shape it does not get to invent: that is what stopped a 24B from
    carving the article into topics that each restarted the story."""
    rows = con.execute(
        "SELECT DISTINCT c.ordinal, c.title, c.story_day FROM chapters c "
        "JOIN mentions m ON m.chapter_id = c.id WHERE m.entity_id = ? "
        "ORDER BY c.ordinal", (e["id"],)).fetchall()
    if not rows:
        return []
    lo, hi = target_sections
    planned: list[dict] = []
    try:
        prompt = OUTLINE_PROMPT.format(
            lo=lo, hi=hi, name=e["name"],
            timeline=chapter_timeline(con, e["id"]),
            facts="\n".join(f"- (Ch {f['ordinal'] or '?'}) {f['statement']}"
                            for f in facts) or "- none recorded")
        data, usage = ai.call_json(prompt, model, timeout=180, run_id=run_id,
                                   task="outline")
        budget.record(con, run_id, "outline", model, e["world_id"],
                      usage["input_tokens"], usage["output_tokens"], overridden)
        raw = data.get("sections") if isinstance(data, dict) else None
        for s in raw or []:
            if not isinstance(s, dict):
                continue
            try:
                a, b = int(s["from"]), int(s["to"])
            except (KeyError, TypeError, ValueError):
                continue
            title = re.sub(r"\s+", " ", str(s.get("title") or "")).strip()
            title = linter.fix_dashes(title).replace(":", "").strip()
            if a > b:
                a, b = b, a
            planned.append({"from": a, "to": b, "title": title})
    except (ai.ClaudeError, ValueError, TypeError, KeyError):
        planned = []

    # Now the mechanical part. Anything the model got wrong is repaired here
    # rather than argued about: sorted, clamped to real chapters, overlaps
    # pushed apart, gaps closed, and a title that names nothing replaced by the
    # author's own chapter title.
    first, last = rows[0]["ordinal"], rows[-1]["ordinal"]
    titles = {r["ordinal"]: (r["title"] or "").strip() for r in rows}
    planned = [s for s in planned if s["to"] >= first and s["from"] <= last]
    planned.sort(key=lambda s: (s["from"], s["to"]))
    clean: list[dict] = []
    for s in planned:
        start = max(s["from"], first, (clean[-1]["to"] + 1) if clean else first)
        end = min(s["to"], last)
        if end < start:
            continue
        title = s["title"]
        if not title or _CH_ONLY.match(title) or len(title) < 3:
            title = titles.get(start) or f"Ch {start}"
        clean.append({"from": start, "to": end, "title": title[:60]})
    if not clean:
        return _fallback_sections([dict(r) for r in rows], lo, hi)
    clean[0]["from"] = first
    clean[-1]["to"] = last
    for i in range(1, len(clean)):          # close any gap left between them
        if clean[i]["from"] > clean[i - 1]["to"] + 1:
            clean[i]["from"] = clean[i - 1]["to"] + 1
    return clean


_CH_ONLY = re.compile(r"^(?:ch(?:apter)?s?\.?\s*\d+\s*(?:[-–—to]+\s*\d+)?|part\s+\w+|"
                      r"early|middle|late|beginning|end)\b\s*$", re.I)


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

PROSE_PROMPT = """You are WRITING THE ARTICLE for one entity of an author's private
story wiki. You are not editing the author's records: take the facts below
exactly as they are, and write.

Respond with ONLY a JSON object:
{{
  "article_html": "<the article as HTML body content: <h2>, <h3>, <p>, <ul> only>",
  "summary": "<one blunt sentence for the wiki index>",
  "clarifier": "<1-2 blunt sentences: this entity's primary purpose in the story,
plus any commonly-misunderstood point about it stated plainly (e.g. 'Legacy Skills
are the skill someone is BORN with; they are never selectable.')>"
}}

Facts tagged [LOCKED] are the author's ground truth and must never be
contradicted. [GUARDED] facts are author-blessed: prefer not to contradict them.
Where two facts disagree, say so in the article rather than picking a winner.
Judging which facts are redundant, rewriting the relationship list, and
proposing spin-off articles are all a SEPARATE pass. Do none of them here.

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

SECTIONS. The <h2> headings are a FIXED LIST. You may use these and no others:

  Overview          (a standalone lead; always)
  History           (the narrative; always, unless the article is a few lines)
  Relationships     (significant connections only; optional)
  Narrative function(ONLY if authorial notes say what the entity is FOR in the
                     story: comic relief, lore vehicle, foreshadowing)
  Author's layer    (ONLY if other authorial notes reveal hidden intent)

Do NOT invent <h2> headings of your own. "Monster Girl Experiments", "Military
Actions", "Governance": every one of those is a TOPIC, and topics are exactly
what this article must not be cut into. Incidental connections get a sentence
inside History rather than a section of their own.

HISTORY IS DIVIDED BY CHAPTER, and this is the single rule that keeps the
article from lying. The chapters are the author's own unit, so the article is
organised the way the manuscript is.

The <h3> headings inside History are ALREADY CHOSEN for you, below. Use them
exactly as given, in that order, all of them and no others. Each is a name for
its stretch of the story followed by its chapters:

  <h3>A Woman Called Hope (Ch 3-6)</h3>

HISTORY SECTIONS TO WRITE, in this order:
{outline}

Under a heading, write only what happens in THOSE chapters, in order, and give
EVERY event its own inline citation: "(Ch 12)". The heading does NOT replace
them. A heading covering Ch 11-20 tells the reader roughly where they are; the
inline "(Ch 17)" tells them exactly, and lets the author find the scene. An
event from Ch 40 must never appear under an earlier heading. Referring BACK to
something already covered is fine when the sentence says so ("as in Ch 4"), but
the event itself is told once, under its own chapters.

THE STORY CLOCK. These are the chapters this entity appears in, with the day
each falls on and the author's own title. Use the days to judge what is close
together in time and what is separated by a gap, and say a real gap out loud
("nearly a year later, in Ch 20"):
{timeline}
An event from Ch 40 must never appear under Ch 1-5. Referring BACK to something
already covered is fine when the sentence says so ("as in Ch 4"), but the
event itself is told once, under its own chapter.

Two events written next to each other read as connected, in time and usually in
cause. So an event from chapter 40 must never sit beside one from chapter 12.
Where two things really are connected across a gap, say the gap out loud:
"years later, in Ch 40". Where you do not know that two events are related,
never place them together, and never imply a link the facts do not state.

ENTITY: {name} ({etype})
Known aliases: {aliases}
In-world status: {narrative_status}

Recorded facts (chapter order; [key] marks the defining ones):
{facts}

FACT WEIGHTING: [key] facts get full narrative treatment, grounded in the scenes
below. Non-key facts are CONTEXT: honour them, never contradict them, weave one in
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
    article = _clean_article(data["article_html"], g["name"])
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
            article = _clean_article(data2["article_html"], g["name"])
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


def word_target(facts_n: int, chapters_n: int, mentions_n: int,
                depth: float = 1.0) -> int:
    """Article length scales with how much recorded material exists.
    A one-scene extra lands near 100-200 words; a protagonist near 3,000-5,000.
    `depth` is the Generation tab's length control; the 5,000 ceiling holds at
    every setting, so the answer stays bounded however deep the author asks."""
    t = 40 + 15 * facts_n + 35 * chapters_n + 3 * (mentions_n ** 0.5)
    return max(100, min(5000, int(t * depth)))


# A digested scene measured ~161 tokens across the first real run; budget 180
# so the plan below never under-estimates what it is about to spend.
DIGEST_TOKENS = 180
# Enough room for a short but real article. Below this a window cannot produce
# a page at all, and the caller says so rather than sending a doomed request.
MIN_ANSWER_TOKENS = 500
# Tried in order. 1.0 is what the author asked for; the rest are how far the
# request bends before any of the record is thrown away.
FIT_SCALES = (1.0, 0.85, 0.7, 0.55, 0.4, 0.3, 0.2, 0.12)


def _spread(items: list, n: int) -> list:
    """n items taken evenly across the list, so trimming a scene set thins the
    arc uniformly instead of lopping off its end."""
    if n >= len(items):
        return list(items)
    if n <= 0:
        return []
    step = len(items) / n
    return [items[min(len(items) - 1, int(i * step))] for i in range(n)]


def _fit_prompt(con, run_id, e, build, scenes, facts_used, top_ids, target,
                model, overridden, note):
    """Make one prose page work inside whatever window the backend has, however
    small. Returns (prompt, target, scenes_used, facts_dropped, digested).

    The order is chosen so the cheapest thing degrades first, and the author's
    RECORD is the last thing touched:

    1. It already fits. Nothing happens, and that is most entities.
    2. Digest the scenes. Every scene is still read by a model, just compressed;
       nothing is lost and the digests are cached against their source.
    3. Ask for less. The word target and the scene count come down together,
       because a long article demanded on thin grounding only pads. This is the
       step that makes a small window WORK rather than fail: the page gets
       shorter and less deeply grounded, and it is still a real page.
    4. Only then drop non-key facts, oldest chapter first. This is the one step
       that loses something the author owns, so it is flagged, not just warned:
       a fact the model cannot see is a fact consolidation cannot rule on.

    Steps 2 and 3 are planned by arithmetic BEFORE any digest call is made, so
    a small window pays for the scenes it will actually keep rather than
    digesting twenty and then discarding fifteen."""
    limit = ai.context_limit(con, model, "page")
    verbatim = "\n\n".join(f"--- Scene (Ch {s['ordinal']}) ---\n{s['text']}"
                           for s in scenes)
    prompt = build(verbatim, facts_used, target)

    def out_tokens(t: int) -> int:
        return int(t * 1.2 * 1.35)      # words -> tokens, HTML and JSON on top

    forced = db.get_setting(con, "length_ignores_window") == "1"

    def need(body: str, t: int) -> int:
        # Forcing length trades the ANSWER's room away, never the prompt's: the
        # prompt overflowing is silent truncation and unrecoverable, while a
        # cut-off answer is merely bad. So once forced, the steps below stop as
        # soon as the PROMPT fits rather than chasing room that cannot exist.
        return int(budget.estimate_tokens(body) * 1.15) + (
            MIN_ANSWER_TOKENS if forced else out_tokens(t))

    if not limit or need(prompt, target) <= limit:
        return prompt, target, scenes, 0, 0, False

    # Plan first, on arithmetic alone: pick the largest scale whose digested
    # form fits. fixed() is everything that is not scenes, measured rather than
    # guessed, because the fact list dominates it on a long-lived entity.
    def fixed(t: int) -> int:
        return budget.estimate_tokens(build("", facts_used, t))

    # With length_ignores_window on, the requested length is not negotiable:
    # only the PROMPT shrinks, and the answer is allowed to run past what the
    # window can return.
    chosen = None
    for scale in FIT_SCALES:
        t = target if forced else max(100, int(target * scale))
        keep = max(1, round(len(scenes) * scale))
        reserve = MIN_ANSWER_TOKENS if forced else out_tokens(t) * 0.88
        if fixed(t) + keep * DIGEST_TOKENS + reserve <= limit / 1.15:
            chosen = (scale, t, keep)
            break
    if chosen is None:
        chosen = (FIT_SCALES[-1],
                  target if forced else max(100, int(target * FIT_SCALES[-1])), 1)
    scale, target, keep_n = chosen
    kept = _spread(scenes, keep_n)

    note(f"Prompt plus answer will not fit this backend's {limit:,} token "
         f"window; digesting {len(kept)} manuscript scene(s)"
         + ("" if len(kept) == len(scenes) else f" of {len(scenes)}"))
    digests, reused = [], 0
    for s in kept:
        text, cached = scene_digest(con, run_id, e, s, model, overridden)
        reused += cached
        digests.append(f"--- Scene (Ch {s['ordinal']}), digested ---\n{text}")
    digest_block = "\n\n".join(digests)
    prompt = build(digest_block, facts_used, target)
    note(f"Scenes digested to ~{budget.estimate_tokens(digest_block):,} tokens "
         f"from ~{budget.estimate_tokens(verbatim):,} ({reused} reused from "
         "cache). The article is grounded on the digests; the verbatim text is "
         "not sent.")
    if forced:
        room = limit - int(budget.estimate_tokens(prompt) * 1.15)
        if out_tokens(target) > room:
            note(f"WARNING, length forced past the window: 'Let length ignore "
                 f"the context window' is on, so this asks for ~{target:,} "
                 f"words (~{out_tokens(target):,} tokens) with only ~{room:,} "
                 f"tokens of answer room. The article will very likely be cut "
                 f"off mid-sentence, and writing long from "
                 f"{len(kept)} digested scene(s) invites invented detail. "
                 f"Turn the setting off to get a shorter but complete page.")
    elif scale < 1.0:
        note(f"WARNING, reduced for the context window: this page is written "
             f"to ~{target:,} words on {len(kept)} of {len(scenes)} scene(s) "
             f"rather than the full request. It is a shorter, less deeply "
             f"grounded article, not a broken one. Raising 'Context window' "
             f"for this backend restores the full version.")

    # Still over: compress the fact appendix as well. Key facts keep their full
    # text and their ids, so consolidation still rules on the ones that matter;
    # the rest become a background note in as many batches as the window needs.
    # Several extra calls and real compression drift, both flagged.
    summarised = 0
    if need(prompt, target) > limit:
        appendix = [f for f in facts_used if f["id"] not in top_ids]
        if appendix:
            room = max(400, (limit - fixed(target)) // 3)
            batches, cur, cur_n = [], [], 0
            for f in appendix:
                n = budget.estimate_tokens(f["statement"]) + 12
                if cur and cur_n + n > room:
                    batches.append(cur)
                    cur, cur_n = [], 0
                cur.append(f)
                cur_n += n
            if cur:
                batches.append(cur)
            note(f"Fact list still over the window: summarising "
                 f"{len(appendix)} non-key fact(s) in {len(batches)} batch(es). "
                 f"This takes extra calls and is the lossiest step here.")
            notes_out, reused_f = [], 0
            for b in batches:
                text, cached = fact_digest(con, run_id, e, b, model, overridden)
                reused_f += cached
                notes_out.append(text)
            keyed = [f for f in facts_used if f["id"] in top_ids]
            summarised = len(appendix)
            prompt = build(digest_block, keyed, target,
                           background="\n\n".join(notes_out))
            facts_used[:] = keyed
            note(f"WARNING, information drift: {summarised} fact(s) reached the "
                 f"model as a summary rather than as themselves. They keep "
                 f"their content but lose their ids, so the consolidation pass "
                 f"cannot mark any of them obsolete, and a second compression "
                 f"hop can blur detail. The {len(keyed)} key facts are "
                 f"unchanged. Raise 'Context window' and regenerate for the "
                 f"full-fidelity version.")

    # True last resort: the record itself, only if even summarising fell short.
    droppable = [f for f in facts_used if f["id"] not in top_ids]
    dropped = 0
    while droppable and need(prompt, target) > limit:
        facts_used.remove(droppable.pop(0))
        dropped += 1
        prompt = build(digest_block, facts_used, target)
    if dropped:
        note(f"WARNING: {dropped} non-key fact(s) still had to be left out "
             f"entirely. The article cannot cover them at all. Raise the "
             f"context window and regenerate to restore full coverage.")
    return prompt, target, kept, dropped, summarised, True


def generate_prose(con: sqlite3.Connection, run_id: int | None, entity_id: int,
                   model: str, overridden: bool = False,
                   progress=None, depth: float = 1.0) -> tuple[str, list[str]]:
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
    k = key_fact_count(ctx["facts"], depth)
    if len(ctx["facts"]) > k:
        util = ai.display_model(con, ai.utility_model(con))
        note(f"Ranking {len(ctx['facts'])} facts with {util} to pick the {k} "
             f"defining ones, spread across the arc…")
    top_facts = rank_facts(con, run_id, e, ctx["facts"], k=k, overridden=overridden)
    top_ids = {f["id"] for f in top_facts}
    # The cap scales with how many scenes were asked for, or raising the key
    # fact count would just slice each scene thinner and digest stubs. Going
    # over the window is now the digest pass's job, not the cap's.
    scenes = gather_scenes(con, e, top_facts, ctx["aliases"],
                           cap=max(SCENE_CHAR_CAP, k * 3000))
    note(f"{len(top_facts)} key facts; {len(scenes)} manuscript scenes gathered "
         f"({sum(len(s['text']) for s in scenes):,} chars) from chapters "
         + (", ".join(str(s['ordinal']) for s in scenes) or "none"))
    mentions_n = con.execute(
        "SELECT COALESCE(SUM(count),0) n FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchone()["n"]
    chapters_n = con.execute(
        "SELECT COUNT(*) n FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchone()["n"]
    target = word_target(len(ctx["facts"]), chapters_n, mentions_n, depth)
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

    # Structure first, in its own small call, and checked in Python before a
    # word of prose exists. Asked to invent headings while writing, a 24B cut
    # the article into topics that each restarted the story; handed a validated
    # outline, it fills a shape it cannot invent.
    timeline = chapter_timeline(con, entity_id)
    outline = plan_sections(con, run_id, e, ctx["facts"], model, overridden)
    if outline:
        note(f"Outline: {len(outline)} section(s) planned from the story clock "
             + "; ".join(f"{s['title']} (Ch {s['from']}"
                         + (f"-{s['to']}" if s['to'] != s['from'] else "") + ")"
                         for s in outline))

    def build(scenes_block: str, facts_used: list, target: int,
              background: str = "") -> str:
        facts_text = "\n".join(
            f"- [id {f['id']}]{'[key]' if f['id'] in top_ids else ''}"
            f"{'[LOCKED]' if f['authority'] == 'authorial' else ''}"
            f"{'[GUARDED]' if f['authority'] == 'semi' else ''} "
            f"(Ch {f['ordinal'] or '?'}) {f['statement']}"
            for f in facts_used) or "- none recorded"
        if background:
            # Labelled so the model knows these are canon but unciteable: it
            # must not contradict them and must not try to retire them either.
            facts_text += (
                "\n\nEARLIER RECORD, SUMMARISED (this backend's context window "
                "could not hold these individually. They are canon and must not "
                "be contradicted, but they have no ids, so never list them "
                "under obsolete_fact_ids):\n" + background)
        return PROSE_PROMPT.format(
            word_lo=max(80, int(target * 0.7)), word_hi=int(target * 1.2),
            tone=tone or "not specified; infer register from the events themselves",
            name=e["name"], etype=e["type"],
            aliases=", ".join(ctx["aliases"]) or "none",
            narrative_status=e["narrative_status"] or "not specified",
            facts=facts_text,
            scenes=scenes_block or "- none available",
            rels="\n".join(
                f"- {r['a_name']} "
                + ("→" if r["directed_from"] == r["entity_a"]
                   else ("←" if r["directed_from"] == r["entity_b"] else "↔"))
                + f" {r['b_name']}: {r['type'] or 'unlabeled'}"
                + (f" ({r['note']})" if r["note"] else "")
                + (f" — {r['overview']}" if r["overview"] else "")
                for r in ctx["rels"]) or "- none",
            referenced="\n".join(ref_lines) or "- none",
            notes="\n".join(f"- [{n['type']}] {n['body']}"
                            for n in ctx["notes"]) or "- none",
            outline="\n".join(
                f"  <h3>{s['title']} (Ch {s['from']}"
                + (f"-{s['to']}" if s['to'] != s['from'] else "") + ")</h3>"
                for s in outline) or "  (one History section, no subheadings)",
            timeline=timeline or "- not recorded",
        )

    facts_used = list(ctx["facts"])
    # A stale 'context' flag describes the page we are about to replace.
    con.execute("DELETE FROM flags WHERE kind='context' AND entity_id=?",
                (entity_id,))
    prompt, target, scenes, dropped, summarised, digested = _fit_prompt(
        con, run_id, e, build, scenes, facts_used, top_ids, target,
        model, overridden, note)
    if dropped or summarised:
        bits = []
        if summarised:
            bits.append(f"{summarised} fact(s) reached the model as a summary "
                        f"rather than individually, carrying compression drift, "
                        f"and consolidation could not rule on them")
        if dropped:
            bits.append(f"{dropped} fact(s) did not reach it at all")
        con.execute(
            "INSERT INTO flags (kind, detail, entity_id, world_id) "
            "VALUES ('context', ?, ?, ?)",
            ("written under a tight context window: " + "; ".join(bits)
             + ". Raise 'Context window' for this backend and regenerate for "
               "the full-fidelity version.", entity_id, e["world_id"]))
    con.commit()
    note(f"Word target {max(80, int(target * 0.7))}-{int(target * 1.2)} words; "
         f"sending ~{budget.estimate_tokens(prompt):,} tokens to {model}")
    note(f"{model} is writing the article.")
    data, usage = ai.call_json(prompt, model, run_id=run_id, task="page")
    budget.record(con, run_id, "page", model, e["world_id"],
                  usage["input_tokens"], usage["output_tokens"], overridden)
    if not isinstance(data, dict) or not data.get("article_html"):
        raise ai.ClaudeError(
            "the model's reply had no article_html — it did not follow the "
            "JSON contract (its full reply is under Call logs)")

    article = _clean_article(data["article_html"], e["name"])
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
            article = _clean_article(data2["article_html"], e["name"])
            data["article_html"] = article
        violations = linter.lint(con, article)
        if violations:
            con.execute(
                "INSERT INTO flags (kind, detail, entity_id, world_id) "
                "VALUES ('style', ?, ?, ?)",
                ("page failed lint after retry: " + "; ".join(violations[:5]),
                 entity_id, e["world_id"]))
            con.commit()

    note("Saving the page. No fact was retired and no relationship rewritten: "
         "that is the Consolidate pass, and it rules through the Queue.")
    _apply_page_meta(con, e, ctx, data)
    save_page(con, entity_id, article, "prose", model)
    note("Done")
    return article, violations


def _apply_page_meta(con: sqlite3.Connection, e, ctx, data: dict) -> None:
    """Fold back the only two things the writing pass is allowed to change: the
    entity's own one-line summary and its clarifier, both authority-gated.

    It used to do far more. The same call wrote the article AND rebuilt the
    relationship list AND judged which facts were redundant AND proposed
    spin-offs, and a 24B model asked to do four jobs at once did the
    destructive one worst: one run retired 90 of Utarou's 101 facts, keeping
    almost nothing past chapter 5. Consolidation is now its own pass with its
    own conservative machinery, and nothing it decides is applied without a
    ruling in the Queue."""
    from . import authority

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
                              reason="the writing pass rewrote the summary")
    # Clarifier: kept fresh unless the author took it over.
    clarifier = (data.get("clarifier") or "").strip()
    if clarifier:
        con.execute("UPDATE entities SET clarifier=? WHERE id=? AND clarifier_curated=0",
                    (clarifier, entity_id))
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
        # Both spellings of travel: these words are matched against the
        # author's own manuscript, so a British "travelled" that is not
        # listed is simply never found.
        "killed fought defeated traveled travelled arrived escaped attacked "
        "defended destroyed "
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
