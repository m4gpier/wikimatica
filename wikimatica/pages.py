"""Wiki page generation and article assembly.

Minor entities get Python-templated stubs straight from the database: zero
tokens. Claude prose is reserved for entities above the mention threshold or
explicit request, and every prose page passes the style linter before landing.
"""
import difflib
import hashlib
import html
import json
import re
import sqlite3
import time

from . import (anchors, authority, budget, ai, call as call_mod, call_depth,
               cite, confidence, db, ingest, linter, mentions, pictures,
               profiles)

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
        "CHAPTER: every subheading names its stretch and then gives its chapter "
        "or run of chapters in brackets, keeping a name it already has, the "
        "headings run forward "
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


def _stratify(ranked: list, facts: list, k: int,
              stable: frozenset = frozenset()) -> list:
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
        # A CLAIM THE BOOK KEEPS RETURNING TO WINS THE TIE (plan 6.3). The
        # ranker's own judgement still comes first - it read the facts and
        # this did not - but among the ones it ignored, a fact three chapters
        # back up is better grounding for a scene than one mentioned once.
        pool = sorted(phase, key=lambda f: (rank_of.get(f["id"], 1 << 30),
                                            0 if f["id"] in stable else 1,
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


def key_fact_count(facts: list, length_scale: float = 1.0) -> int:
    """How many facts are marked [key], and so how much manuscript comes back
    as grounding. Scales with the material: one per ten recorded facts plus one
    per four chapters the entity appears in, because scene diversity is bounded
    by chapters rather than by fact count (124 facts inside five chapters can
    still only yield five scenes). Floor 10, so nothing is grounded worse than
    the old fixed number, and a ceiling so a protagonist's digest pass stays
    affordable."""
    chapters = len({f["ordinal"] for f in facts if f["ordinal"] is not None})
    base = max(10, min(24, len(facts) // 10 + chapters // 4))
    return max(4, min(40, round(base * length_scale)))


def rank_facts(con: sqlite3.Connection, run_id: int | None, e, facts: list,
               k: int = 10, overridden: bool = False,
               use_model: bool = True, model: str = "") -> list:
    """Cheap utility-model pre-call: pick the k facts that define the
    character, then spread them across the arc (see _stratify). If the call
    misbehaves the spread runs on its own, which beats the old fallback of the
    k most recent facts: that just swapped one end of the story for the other."""
    if len(facts) <= k:
        return list(facts)
    # Below `researched` the ranking call does not run. `_stratify` is the same
    # spread the call falls back to when it misbehaves, so this is the existing
    # path taken deliberately rather than after a failure.
    firm = anchors.stable_ids(con, "fact", [f["id"] for f in facts])
    if not use_model:
        return _stratify([], facts, k, firm)
    prompt = RANK_PROMPT.format(
        name=e["name"], etype=e["type"], k=k,
        facts="\n".join(f"[{f['id']}] (Ch {f['ordinal'] or '?'}) {f['statement']}"
                        for f in facts))
    # ONE MODEL FOR THE WHOLE ARTICLE (2026-12-19). This asked the utility
    # model while every other step used the article's own, so a local
    # backend unloaded one model and loaded another inside a single page.
    model = model or ai.utility_model(con)
    try:
        # THROUGH THE MATRIX, since 2026-09-05. The whole article path
        # reached the model through the legacy door: no profile resolved, no
        # `call_resolutions` row, and a reply that was not JSON bought one
        # BLIND full re-ask of a prompt carrying the entity's scenes - the
        # exact path the reject ladder exists to refuse. `call.ask` records
        # the ledger itself, which is why each `budget.record` here is gone
        # rather than moved: keeping both would double every article's cost.
        data, _res, usage = call_mod.ask(
            con, "fact-rank", prompt, timeout=180, model=model,
            run_id=run_id, profile=profiles.active(con, e["world_id"]))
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
            return _stratify(ranked, facts, k, firm)
    except (ai.ClaudeError, ValueError, TypeError):
        pass
    return _stratify([], facts, k, firm)


def gather_scenes(con: sqlite3.Connection, e, top_facts: list,
                  aliases: list[str], cap: int = SCENE_CHAR_CAP) -> list[dict]:
    """For each key fact, find the scene (ellipsis-split chapter section) that
    backs it: the scene mentioning the entity with the most keyword overlap
    with the fact statement. Deduped; longest scenes trimmed to fit the cap.

    Each scene also carries the ids and statements of the facts it backs. One
    scene commonly backs several key facts (10 key facts collapse to 6 scenes
    on a well-covered protagonist), and the digest pass writes one digest per
    SCENE rather than per fact so shared source text is only ever sent once."""
    names = [mentions.plain(n) for n in {e["name"], *aliases} if len(n) >= 3]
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
            if any(n in mentions.plain(scene) for n in names):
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
    """Cache identity of a scene digest: the source text, and nothing else.
    Edit the manuscript and the key changes, so the stale digest is simply not
    found and a fresh one is written over it.

    The facts the scene backs are deliberately NOT in the key, though the
    digest prompt still names them. They used to be, and it made the cache
    useless: `scene_digests` is UNIQUE per (entity, chapter, scene), so one
    scene holds one digest, while `rank_facts` is a model call that picks a
    different set every run. Different facts meant a different key, which meant
    a miss, a re-digest, and an overwrite of the row the last attempt had just
    paid for. Measured on a 184-fact entity: 10 hits out of 31 scenes, and the
    cache had been written twenty minutes earlier by the previous two attempts.
    Thirty-one silent local calls, every time, forever.

    The cost is real and worth stating: a cached digest was written to support
    some earlier selection of facts, so it carries what THAT run needed. The
    prompt asks for a faithful compression of the scene rather than of the
    facts, which is what makes reuse defensible, but a digest is not tailored
    to the facts it is handed on a later run."""
    return hashlib.sha256(scene["text"].encode("utf-8")).hexdigest()


def _digest_cached(con: sqlite3.Connection, e, scene: dict) -> bool:
    """Is this scene's digest already written? Read-only, so the caller can
    count the cold ones BEFORE the loop and say how many calls it is about to
    make. `scene_digest` does the same lookup again; it is one indexed row."""
    return bool(con.execute(
        "SELECT 1 FROM scene_digests WHERE entity_id=? AND chapter_id=? "
        "AND scene_ix=? AND source_hash=?",
        (e["id"], scene["chapter_id"], scene["scene_ix"],
         _digest_key(scene))).fetchone())


def _check_stop(stop) -> None:
    """Raise the same error a killed in-flight call raises, so a run stopped
    BETWEEN calls reports identically to one stopped mid-call. Without this the
    digest loop could only be interrupted by killing the subprocess, which took
    the page down with it."""
    if stop is not None and stop.is_set():
        raise ai.ClaudeError("call cancelled (run stopped)")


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
    data, _res, usage = call_mod.ask(
        con, "scene-digest", prompt, model=model, run_id=run_id,
        chapter_id=scene.get("chapter_id"),
        profile=profiles.active(con, e["world_id"]))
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
        facts="\n".join(f"- (Ch {f['ordinal'] or '?'}) {f['statement']}" + _said(f)
                        for f in batch))
    data, _res, usage = call_mod.ask(
        con, "fact-digest", prompt, model=model, run_id=run_id,
        profile=profiles.active(con, e["world_id"]))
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


def books(con: sqlite3.Connection, world_id: int) -> dict[int, dict]:
    """`{chapter id: {n, book, only}}`: one number per chapter in the world.

    A SIDE STORY STARTS AGAIN AT CHAPTER 1, and an article cites by number
    alone, so in a world of several books "(Ch 1)" was two chapters and the
    writer filed a side story's events under the first book's opening. The
    first book keeps its own numbers. Every other one starts at the next
    hundred and carries its title, which is what a reader is shown: `Diaries
    Ch 1`, or the title alone for a book of one chapter."""
    # THE AUTHOR'S NOTE FILES COME AFTER EVERY BOOK. An article stores these
    # numbers in its prose, and a note file is a work of a supplemental story
    # that sorted AHEAD of a real one: dropping a file into `_notes/` moved
    # every later book up a hundred, and "(Ch 201)" in an article already
    # written then named the note file instead of the book (found 2026-12-25).
    from . import ingest
    works: dict[int, dict] = {}
    late: dict[int, dict] = {}
    for r in con.execute(
            "SELECT c.id, c.ordinal, w.id AS work, w.title, w.source_path "
            "FROM chapters c "
            "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
            "WHERE s.world_id=? AND c.role != 'excluded' "
            "ORDER BY s.timeline != 'main', s.timeline = 'supplemental', "
            "s.ord, s.sub, w.ord, w.id, c.ordinal", (world_id,)):
        into = late if ingest.is_note_file(r["source_path"]) else works
        into.setdefault(r["work"], {"title": (r["title"] or "").strip(),
                                    "chapters": []})["chapters"].append(
            (r["id"], r["ordinal"] or 0))
    works.update(late)
    out: dict[int, dict] = {}
    top = 0
    for i, w in enumerate(works.values()):
        start = 0 if i == 0 else (top // 100 + 1) * 100
        for cid, n in w["chapters"]:
            out[cid] = {"n": start + n, "book": w["title"] if i else "",
                        "only": bool(i) and len(w["chapters"]) == 1}
            top = max(top, start + n)
    return out


def numbered(con: sqlite3.Connection, world_id: int, rows, key: str = "chapter_id",
             ) -> list[dict]:
    """Rows with `ordinal` replaced by the chapter's number in `books`."""
    no = books(con, world_id)
    out = []
    for r in rows:
        r = dict(r)
        if r.get(key) in no:
            r["ordinal"], r["book"] = no[r[key]]["n"], no[r[key]]["book"]
        out.append(r)
    return sorted(out, key=lambda r: (r["ordinal"] is None, r["ordinal"] or 0))


def _world_of(con: sqlite3.Connection, entity_id: int) -> int:
    row = con.execute("SELECT world_id FROM entities WHERE id=?",
                      (entity_id,)).fetchone()
    return row["world_id"] if row else 0


def appears_in(con: sqlite3.Connection, entity_id: int) -> list:
    """The chapters this entity appears in **that the record has READ**.

    HIS REPORT, 2026-09-03: *"articles are including the headers for ALL
    chapters even ones that haven't scanned yet."* Measured on his own record
    the same hour: 8 of his 95 chapters had ever been read, and Henrek
    "appears in" 36 — so his article was outlined across THIRTY chapters the
    record has never opened, with the author's own titles ("Ghaeltifts, Pope
    of The Avoisan Church", "Nihola's Secret") going into the prompt and out
    the other side as headings.

    Two failures in one. It is a SPOILER — the article names what happens in
    chapters he has not scanned — and it is an INVENTION, because a section
    heading for a chapter with no extracted facts is a section the model has
    to fill from nothing.

    `mentions` is indexed over every chapter in the world whether or not
    anything has read it, which is right for a mention COUNT and wrong for
    anything that writes prose. A chapter is read when something cites it,
    which is the same test `scan.deltas` uses to decide what still needs
    scanning.

    ONE QUERY, because `chapter_timeline` and `plan_sections` each had their
    own copy of it — identical, and identically unscoped.

    "READ" IS ANYTHING EXTRACTED FROM IT, not a citation alone. A citation is
    what the REBUILT pipeline leaves, and scoping on that broke two test
    fixtures — which is the cheap version of breaking every article on a
    record built by the old pipeline, where a fact carries `chapter_id` and no
    citation row. A chapter that yielded a fact or an event has been read
    whichever door wrote it.
    """
    return con.execute(
        # `c.id` rides along for `chapter_ids_by_ordinal`, which needs the
        # chapter a number MEANS rather than the number itself.
        "SELECT DISTINCT c.id, c.ordinal, c.title, c.story_day FROM chapters c "
        "JOIN mentions m ON m.chapter_id = c.id "
        "WHERE m.entity_id = ? AND ("
        "  EXISTS (SELECT 1 FROM citations ct JOIN sentences sn "
        "          ON sn.id=ct.sentence_id WHERE sn.source_kind='chapter' "
        "          AND sn.source_id = c.id)"
        "  OR EXISTS (SELECT 1 FROM facts f WHERE f.chapter_id = c.id)"
        "  OR EXISTS (SELECT 1 FROM events ev WHERE ev.chapter_id = c.id)) "
        "ORDER BY c.ordinal", (entity_id,)).fetchall()


def chapter_timeline(con: sqlite3.Connection, entity_id: int) -> str:
    """The chapters this entity appears in, with their titles and story day.

    The author already dated the chapters and named them, so the article should
    group by the story's own clock rather than by arbitrary runs of ten. Day
    numbers make the arc boundaries obvious: Ch 1-2 on day 0, Ch 3 on day 380
    and Ch 4-6 on day 387 is three arcs, not one, and no amount of counting
    chapters would show that. Titles then give each heading a real name.

    READ CHAPTERS ONLY — see `appears_in`."""
    rows = numbered(con, _world_of(con, entity_id), appears_in(con, entity_id), "id")
    out = []
    for r in rows:
        day = "" if r["story_day"] is None else f" (day {int(r['story_day'])})"
        out.append(f"- Ch {r['ordinal']}{day} {r['title'] or ''}".rstrip()
                   + (f" [in another book, {r['book']}]" if r.get("book") else ""))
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
                  target_sections: tuple[int, int] = (4, 8),
                  use_model: bool = True) -> list[dict]:
    """One small call that chooses the article's headings, then Python checks
    them. Structure is decided BEFORE any prose exists, so the writing call
    fills a shape it does not get to invent: that is what stopped a 24B from
    carving the article into topics that each restarted the story."""
    # READ CHAPTERS ONLY. An outline over chapters nothing has scanned names
    # what happens in them and asks the model to fill sections it has no facts
    # for — see `appears_in`.
    rows = numbered(con, e["world_id"], appears_in(con, e["id"]), "id")
    if not rows:
        return []
    lo, hi = target_sections
    # At `quick` the shape is arithmetic: split where the story day jumps most.
    # Same function the outline call falls back to.
    if not use_model:
        return _fallback_sections([dict(r) for r in rows], lo, hi)
    planned: list[dict] = []
    try:
        prompt = OUTLINE_PROMPT.format(
            lo=lo, hi=hi, name=e["name"],
            timeline=chapter_timeline(con, e["id"]),
            facts="\n".join(f"- (Ch {f['ordinal'] or '?'}) {f['statement']}"
                            for f in facts) or "- none recorded")
        data, _res, usage = call_mod.ask(
            con, "outline", prompt, timeout=180, model=model, run_id=run_id,
            profile=profiles.active(con, e["world_id"]))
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
        "AND e.status != 'obsolete'", (world_id,)).fetchall()

    def add(n: str, eid: int) -> None:
        n = mentions.plain(n.strip())
        if len(n) < 3:
            return
        if " " in n:
            lowered.setdefault(n.lower(), eid)
        else:
            exact.setdefault(n, eid)

    for e in ents:
        add(e["name"], e["id"])
    # A SITUATIONAL NAME IS NOT A LINK, for the reason it is not counted: it
    # means this entity only sometimes. "The Hero" is one man's title, and
    # it turned every "the Hero's Guild" into a link to him.
    for e in ents:
        for r in con.execute("SELECT alias FROM aliases WHERE entity_id=? "
                             "AND scope != 'situational'",
                             (e["id"],)).fetchall():
            add(r["alias"], e["id"])

    # An apostrophe in HTML may also be an entity: facts are escaped first.
    def written(n: str) -> str:
        return re.escape(n).replace("'", "(?:['‘’]|&#x27;|&#39;)")

    # LONGEST FIRST ACROSS BOTH KINDS, the rule `mentions` counts by. The
    # one-word names stood ahead of the rest, so where "Demon" had an article
    # "the Demon Lord" was a link on its first word.
    parts_re = [written(n) if n in exact else f"(?i:{written(n)})"
                for n in sorted([*exact, *lowered], key=len, reverse=True)]
    pattern = re.compile(r"\b(?:" + "|".join(parts_re) + r")\b") if parts_re else None
    return {"exact": exact, "lowered": lowered, "pattern": pattern,
            "world_id": world_id,
            "types": {e["id"]: e["type"] for e in ents}}


def _linked(maps: dict, found: str) -> int | None:
    """The entity a matched name belongs to."""
    name = mentions.plain(html.unescape(found))
    return maps["exact"].get(name) or maps["lowered"].get(name.lower())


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
        eid = _linked(maps, t)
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
        eid = _linked(maps, m.group(0))
        if eid is not None:
            found.add(eid)
    return found


def linkify(con: sqlite3.Connection, world_id: int, html_body: str,
            exclude_id: int) -> str:
    """One-shot convenience wrapper around link_map + linkify_text."""
    return linkify_text(link_map(con, world_id), html_body, exclude_id)

# --------------------------------------------------------------------------
# THE ARTICLE'S OWN CITATIONS (his item 1, 2026-09-04)
# --------------------------------------------------------------------------
# The prose prompt orders an inline "(Ch 12)" on every event, *"so the author
# can find the scene"* -- and nothing ever turned one into a link. The fact
# appendix three scrolls down has pointed at the exact sentence since
# 2026-08-30; the citations a reader actually reads, inside the prose, were
# dead text. Field-test item 10, closed for the appendix and open for the
# article it is an appendix to.
#
# AT RENDER TIME, not at save time (his ruling, 2026-09-04). Four things fall
# out of that and each one is a reason:
#
#   * every article he already has gets its citations, with no regeneration;
#   * the STORED article stays the model's own words, so `linter._CITE` still
#     reads plain "(Ch 12)" out of it and the manual-edit box still shows what
#     the model wrote rather than markup it did not;
#   * the export, which has no chapter pages, simply does not run this and
#     keeps the plain text -- rather than being handed links for
#     `_OTHER_APP_HREF` to gut into dead `href="#"`;
#   * as-of mode can restrict it, because the pass is given the same
#     `allowed` set the rest of the view honours.
#
# SINGLE CHAPTERS ONLY. "(Ch 3-6)" names a stretch and a mark points at one
# target, so a range would have to pick a chapter and lie about the other
# three. Ranges are left as they are.

# Not `linter._CITE`, deliberately. That one COUNTS citations and so matches
# the "(Ch 3" inside a range on purpose; this one REPLACES a whole citation
# and must not match half of one.
_CH_CITE = re.compile(r"\(\s*Ch\.?\s*(\d+)\s*\)")
# A heading is not a claim. `<h3>The siege (Ch 12)</h3>` names its stretch,
# the article is cut by chapter, and the linter reads those headings as
# structure -- so the marks go where the events are.
_HEADING_TAG = re.compile(r"(?i)</?h[1-6][\s>]")


def chapter_ids_by_ordinal(con: sqlite3.Connection, world_id: int,
                           entity_id: int | None = None,
                           allowed: set[int] | None = None) -> dict[int, int]:
    """`{12: chapter_id}` for one world, and ONLY where the answer is certain.

    A CHAPTER NUMBER IS NOT UNIQUE IN A WORLD. His second world has 42
    chapters and 38 distinct ordinals, because a side story starts again at 1
    (measured 2026-09-04); his main one has 48 of each. So the map is built
    twice over:

      1. the chapters THIS ENTITY has been READ in (`appears_in`). An
         article about someone read in exactly one chapter 3 means that
         chapter 3, whatever else the world numbers the same — and a chapter
         nothing has opened is not a candidate, because the model can only
         cite what it was shown;
      2. then the rest of the world, for an ordinal step 1 could not settle.

    An ordinal still ambiguous after both is LEFT OUT, and its citation stays
    plain text. A mark that points at the wrong chapter is the exact thing
    this module exists to stop, and an honest non-link beats a confident lie.
    """
    def collect(rows) -> dict[int, int]:
        seen: dict[int, int] = {}
        for r in rows:
            if r["ordinal"] is None:
                continue
            if allowed is not None and r["id"] not in allowed:
                continue
            n = int(r["ordinal"])
            seen[n] = r["id"] if n not in seen else None
        return {n: cid for n, cid in seen.items() if cid is not None}

    world_rows = con.execute(
        "SELECT c.id, c.ordinal FROM chapters c "
        "JOIN works w ON c.work_id = w.id JOIN stories s ON w.story_id = s.id "
        "WHERE s.world_id=?", (world_id,)).fetchall()
    out: dict[int, int] = {}
    if entity_id is not None:
        # `appears_in`, not a second query: ONE implementation of "which
        # chapters has this entity been read in" (`test_unread_chapters`
        # guards it), and read-scoped is the right basis besides — the model
        # can only cite a chapter it was shown.
        out.update(collect(appears_in(con, entity_id)))
    for n, cid in collect(world_rows).items():
        out.setdefault(n, cid)
    # A later book's chapters also answer to their number in the world, which
    # no other chapter has.
    for cid, b in books(con, world_id).items():
        if b["book"] and (allowed is None or cid in allowed):
            out[b["n"]] = cid
    return out


# A chapter named in prose, alone or in a run: "Ch 12", "Ch 3-6", "Ch 3, 5
# and 7". "Ch 7.5" is a book's own number already, and "Ch 3, 18 years later"
# names one chapter.
_CH_NO = re.compile(r"(?<![\d.])\d+(?!\.?\d)")
_CH_RUN = re.compile(
    r"\bCh(?:apters?|s)?\.?\s*" + _CH_NO.pattern
    + r"(?:\s*(?:,|;|&amp;|&|-|–|\bto\b|\band\b)\s*(?:Ch(?:apters?)?\.?\s*)?"
    + _CH_NO.pattern
    + r"(?!\w|\s+(?:years?|months?|weeks?|days?|hours?|minutes?|times|of|other)\b))*")


def _own_numbers(con: sqlite3.Connection, ids: dict[int, int]) -> dict[int, str]:
    """`{position: the chapter's own number}` for the positions that differ."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    no = {r["id"]: db.chapter_no(r) for r in con.execute(
        f"SELECT id, ordinal, label FROM chapters WHERE id IN ({marks})",
        list(ids.values()))}
    world = con.execute(
        "SELECT s.world_id FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE c.id=?",
        (next(iter(ids.values())),)).fetchone()
    book = books(con, world["world_id"]) if world else {}
    out = {n: no[cid] for n, cid in ids.items()
           if cid in no and no[cid] != str(n)}
    for n, cid in ids.items():
        b = book.get(cid) or {}
        if b.get("book") and b["n"] == n:
            out[n] = (b["book"], "" if b["only"] else no.get(cid, ""))
    return out


def cited(own: dict, n: int) -> str:
    """How a reader is given one chapter: `Ch 7.5`, `Diaries Ch 1`, or the
    title of a book with a single chapter."""
    v = own.get(n, str(n))
    if isinstance(v, tuple):
        return f"{v[0]} Ch {v[1]}" if v[1] else v[0]
    return f"Ch {v}"


def _renumber(text: str, own: dict) -> str:
    def run(m: re.Match) -> str:
        said = m.group(0)
        nums = [int(x) for x in _CH_NO.findall(said)]
        named = [n for n in nums if isinstance(own.get(n), tuple)]
        if not named:
            return _CH_NO.sub(lambda n: own.get(int(n.group(0)), n.group(0)), said)
        # Another book's chapters are given apart, under its title.
        plain = [n for n in nums if n not in named]
        parts = ["Ch " + ", ".join(str(own.get(n, n)) for n in plain)] if plain else []
        first, last = own[named[0]], own[named[-1]]
        if (len(named) > 1 and first[0] == last[0] and first[1]
                and re.search(r"[-–]|\bto\b", said)):
            parts.append(f"{first[0]} Ch {first[1]}-{last[1]}")
        else:
            parts += list(dict.fromkeys(cited(own, n) for n in named))
        return "; ".join(parts)
    return _CH_RUN.sub(run, text)


def reader_numbers(con: sqlite3.Connection, world_id: int, html_body: str,
                   entity_id: int | None = None,
                   allowed: set[int] | None = None) -> str:
    """The article with each chapter under the number the BOOK gives it.

    The writer, the outline and the linter all count positions, and a book
    with a Chapter 7.5 has its Chapter 8 ninth: the article said "Ch 22" for
    the chapter readers know as 13, above a fact list that said 13. Done when
    the page is read, like the marks, so the stored article stays as written."""
    if "Ch" not in html_body:
        return html_body
    own = _own_numbers(con, chapter_ids_by_ordinal(con, world_id, entity_id,
                                                   allowed))
    if not own:
        return html_body
    return "".join(seg if seg.startswith("<") else _renumber(seg, own)
                   for seg in re.split(r"(<[^>]*>)", html_body))


def chapter_marks(con: sqlite3.Connection, world_id: int, html_body: str,
                  entity_id: int | None = None,
                  allowed: set[int] | None = None) -> str:
    """Turn every inline "(Ch 12)" in an article into a citation mark.

    Through `cite.mark` like everything else -- raised, with its kind's glyph,
    and carrying the same popup as the appendix's marks, which is the whole
    point of doing it here rather than writing an anchor by hand.
    """
    if "Ch" not in html_body:
        return html_body
    ids = chapter_ids_by_ordinal(con, world_id, entity_id, allowed)
    if not ids:
        return html_body
    own = _own_numbers(con, ids)

    def repl(m: re.Match) -> str:
        n = int(m.group(1))
        cid = ids.get(n)
        if cid is None:
            return m.group(0)
        return cite.mark(world_id, "chapter", cid, cited(own, n),
                         "/world/%d/chapter/%d" % (world_id, cid),
                         sup=True, show_glyph=True)

    def marked(seg: str) -> str:
        """Single citations become marks; ranges only take the book's numbers."""
        out, at = [], 0
        for m in _CH_CITE.finditer(seg):
            out += [_renumber(seg[at:m.start()], own), repl(m)]
            at = m.end()
        return "".join(out) + _renumber(seg[at:], own)

    out = []
    in_anchor = in_heading = 0
    for seg in re.split(r"(<[^>]*>)", html_body):
        if seg.startswith("<"):
            if re.match(r"(?i)<a[\s>]", seg):
                in_anchor += 1
            elif re.match(r"(?i)</a\s*>", seg):
                in_anchor = max(0, in_anchor - 1)
            elif _HEADING_TAG.match(seg):
                in_heading = 0 if seg.startswith("</") else 1
            out.append(seg)
        elif in_anchor or in_heading:
            out.append(_renumber(seg, own))
        else:
            out.append(marked(seg))
    return "".join(out)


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
{voice_rule}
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
its stretch of the story followed by its chapters. Write NO heading that is not
in that list.

KEEP THE NAME. Each heading above is a name followed by its chapters, and it
goes in whole. Do not shorten one to its chapter numbers alone: the numbers
say where the reader is, the name says what that stretch of the story IS, and
a heading of bare numbers tells them nothing the citations underneath it do
not already say.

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
{events_block}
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
    data, _res, usage = call_mod.ask(
        con, "group-page", prompt, model=model, run_id=run_id,
        profile=profiles.active(con, g["world_id"]))
    if not isinstance(data, dict) or not data.get("article_html"):
        raise ai.ClaudeError("group page pass returned no article_html")
    article = _clean_article(data["article_html"], g["name"])
    data["article_html"] = article
    violations = linter.lint(con, article)
    worth_it = linter.needs_rewrite(violations)      # see the article path
    if worth_it:
        retry = _lint_fix_prompt(article, worth_it)
        data2, _r2, usage2 = call_mod.ask(
            con, "group-page", retry, model=model, run_id=run_id,
            call_kind="group-page-lint-retry",
            profile=profiles.active(con, g["world_id"]))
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
    # WHO SAID IT TRAVELS WITH THE CLAIM, all the way to the writer. P4b
    # computes `voice` and `speaker_id`; the appendix joined them on
    # 2026-09-03 and this context did not, so the pass that decides what the
    # ARTICLE SAYS was the last surface handing a king's boast and the
    # narrator's account to the model in the same ink.
    facts = con.execute(
        "SELECT f.id, f.chapter_id, f.statement, f.curated, f.authority, "
        "f.property, f.value, "
        "f.voice, f.speaker_id, sp.name AS speaker_name, "
        "c.title, c.ordinal, c.label FROM facts f "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "LEFT JOIN entities sp ON sp.id = f.speaker_id "
        "WHERE f.entity_id=? AND f.status='canon' ORDER BY c.ordinal", (entity_id,)).fetchall()
    rels = con.execute(
        "SELECT r.id, r.type, r.note, r.overview, r.as_of_chapter, r.status, "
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
    # No fact list here any more. Facts are the appendix's job on every page
    # kind now (see `entity_view`), which buys three things this flat list
    # could not: categories, links to the entities a fact names, and a click
    # through to the sentence that made the claim. Baking them into the stored
    # body also froze them until the next `refresh_stubs`; the appendix is
    # read live.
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


# THE ONLY <h2> HEADINGS AN ARTICLE MAY HAVE. Stated in `PROSE_PROMPT` as a
# fixed list, and stated here because a prompt can only ASK — which his
# Henrek article proved on 2026-09-03.
ARTICLE_SECTIONS = ("overview", "history", "relationships",
                    "narrative function", "author's layer")


def _heading_blocks(html_body: str) -> list[dict]:
    """Every heading with the text that follows it, up to the next heading."""
    out = []
    marks = list(re.finditer(r"<h([1-6])\b[^>]*>(.*?)</h\1>", html_body,
                             re.I | re.S))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(html_body)
        body = html_body[m.end():end]
        out.append({"level": int(m.group(1)),
                    "title": re.sub(r"<[^>]+>", "", m.group(2)).strip(),
                    "start": m.start(), "head_end": m.end(), "end": end,
                    "words": len(re.sub(r"<[^>]+>", " ", body).split())})
    return out


def _same_heading(a: str, b: str) -> bool:
    """Two heading texts naming the same section. Loose on purpose: a model
    that drops the chapter range, or writes `Ch 3–4` with an en dash, has
    still written the planned heading."""
    def key(t):
        return re.sub(r"[^a-z0-9]+", "", re.sub(r"\(.*?\)", "", t).lower())
    ka, kb = key(a), key(b)
    return bool(ka) and ka == kb


def enforce_outline(html_body: str, planned: list, name: str = "") -> tuple:
    """Make the article's headings the PLANNED headings. `(html, [what changed])`.

    `plan_sections` exists so "the writing call fills a shape it does not get
    to invent". It had no enforcement, and on his Henrek article the model
    invented a section that spanned three of the planned ones and flattened
    every <h3> to <h2>: nine sibling headings, two of them empty, no hierarchy
    at all. The verifier then paid to rewrite seven of them.

    WHERE THE INVENTED ONE CAME FROM is worth recording, because it was not
    the model being creative: `PROSE_PROMPT` carried a one-line EXAMPLE of an
    h3 heading, drawn from his own book, sitting directly above the real
    outline in the same shape and unmarked. A 14B model reading two lists of
    headings wrote both. The example is gone; this is the guard that means it
    would not have mattered.

    Three mechanical rules, in order:

      1. A heading naming a PLANNED stretch is an <h3>, whatever level it was
         written at.
      2. An <h2> that is not in `ARTICLE_SECTIONS` is not allowed. With prose
         under it, it becomes an <h3> — demoting keeps the writing, and
         dropping it would throw away paid-for work. With nothing under it, it
         goes.
      3. A heading with no prose AND no subheading under it goes, whatever it
         is called. A heading over nothing is a promise the article does not
         keep.
    """
    titles = [s.get("title", "") for s in (planned or []) if s.get("title")]
    changed: list[str] = []

    # A HEADING THAT IS JUST THE ENTITY'S NAME. The page already shows its
    # name twice — breadcrumb and <h1> — and a third copy inside the body is
    # a heading over the lead paragraph rather than a section. It reached his
    # Henrek article as a stray <h3> above the overview.
    if name:
        drop = [(b["start"], b["head_end"], "") for b in _heading_blocks(html_body)
                if _same_heading(b["title"], name)]
        for start, end, text in sorted(drop, reverse=True):
            html_body = html_body[:start] + text + html_body[end:]
        if drop:
            changed.append(f"dropped the repeated title {name!r}")

    def apply(edits):
        nonlocal html_body
        for start, end, text in sorted(edits, reverse=True):
            html_body = html_body[:start] + text + html_body[end:]

    # PHASE ONE: LEVELS. It has to complete before emptiness is judged, or
    # `History` looks childless — its four stretches are still h2 siblings at
    # that moment — and gets dropped as an empty heading. Which is exactly
    # what happened on the first run of this against his Henrek article.
    blocks = _heading_blocks(html_body)
    # THE PLAN IS WHAT GIVES AUTHORITY TO DEMOTE. With no plan there is no
    # shape to enforce, and only the rule that is true of any article — a
    # heading over nothing — applies.
    #
    # AND NEVER DOWN TO NOTHING. An article whose headings are all unplanned
    # would lose every <h2>, and the section editor, the splicer and the
    # on-this-page list are all h2-based: it would be structurally correct and
    # unusable. Where the demotions would empty the top level, the shape the
    # model wrote stands and `normalize_article_headings` keeps its say.
    keeps_top = any(b["title"].strip().lower() in ARTICLE_SECTIONS
                    for b in blocks)
    may_demote = bool(titles) and keeps_top
    edits = []
    for b in blocks:
        planned_here = any(_same_heading(b["title"], t) for t in titles)
        fixed_section = b["title"].strip().lower() in ARTICLE_SECTIONS
        want = None
        # A FIXED SECTION IS AN h2, WHATEVER LEVEL IT ARRIVED AT. Promoting it
        # back is what heals an article the old scale fix had already pushed
        # to `<h1>History</h1>` — invisible to the on-this-page rail, which
        # reads h2, h3 and h4.
        if fixed_section and b["level"] != 2:
            want = 2
        elif planned_here and b["level"] != 3:
            want = 3
        elif (may_demote and b["level"] == 2 and not planned_here
              and not fixed_section):
            want = 3
        if want and want != b["level"]:
            head = html_body[b["start"]:b["head_end"]]
            fixed = re.sub(r"<h%d\b" % b["level"], f"<h{want}", head, 1,
                           flags=re.I)
            fixed = re.sub(r"</h%d>" % b["level"], f"</h{want}>", fixed,
                           flags=re.I)
            edits.append((b["start"], b["head_end"], fixed))
            changed.append(f"{b['title']!r} h{b['level']} to h{want}")
    apply(edits)

    # PHASE TWO: EMPTINESS, repeatedly — dropping a childless heading can
    # leave its parent childless in turn.
    while True:
        blocks = _heading_blocks(html_body)
        gone = []
        for i, b in enumerate(blocks):
            after = blocks[i + 1:]
            # A CHILD is a deeper heading reached before the next heading at
            # this level or above; anything else belongs to a later section.
            child = None
            for x in after:
                if x["level"] <= b["level"]:
                    break
                child = x
                break
            if b["words"] == 0 and child is None:
                gone.append((b["start"], b["head_end"], ""))
                changed.append(f"dropped the empty heading {b['title']!r}")
        if not gone:
            break
        apply(gone)
    return html_body, changed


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
    # AN ARTICLE THAT ALREADY HAS REAL SECTIONS IS NOT TOO DEEP. This shifted
    # whenever the smallest level appearing twice was deeper than h2 — and an
    # article written CORRECTLY as `<h2>History</h2>` over four `<h3>`
    # stretches has h3 as exactly that level. So it promoted the lot:
    # `History` became an `<h1>`, which the on-this-page rail does not collect
    # at all (it reads h2, h3 and h4), and the four stretches became h2
    # siblings. That is his report of 2026-09-03 — "History isn't appearing on
    # the on this page and isn't rendering properly" — and the article
    # underneath was RIGHT before this touched it.
    #
    # The scale fix is for a draft with no proper h2 at all. One named section
    # at h2 is proof this is not that draft.
    if any(re.sub(r"<[^>]+>", "", m.group(1)).strip().lower()
           in ARTICLE_SECTIONS
           for m in re.finditer(r"<h2\b[^>]*>(.*?)</h2>", html_body,
                                re.I | re.S)):
        section = None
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


VERIFY_PROMPT = """Below is one section of an article about {name} ({etype}),
and the recorded facts it is supposed to rest on.

List every statement in the section that the facts do NOT support - anything
invented, contradicted, or asserted with more certainty than the facts carry.
Judge only against the facts given. Do not object to ordinary connective prose,
to a fact restated in different words, or to something merely left out.

Respond with ONLY a JSON array of short strings, one per problem, e.g.
["says she was born in Ashford; no fact says where she was born"].
An empty array [] means the section is supported.

FACTS
{facts}

SECTION
{section}
"""

VERIFY_BATCH_PROMPT = """Below are several sections of an article about
{name} ({etype}), and the recorded facts they are all supposed to rest on.

For EACH section, list every statement the facts do NOT support - anything
invented, contradicted, or asserted with more certainty than the facts carry.
Judge only against the facts given. Do not object to ordinary connective prose,
to a fact restated in different words, or to something merely left out. Judge
each section on its own: a claim supported in section 2 is not thereby
supported in section 5.

Respond with ONLY a JSON object, one entry per section, using the numbers
below:
{shape}

An empty "problems" array means that section is supported. Answer for every
section.

FACTS
{facts}

SECTIONS
{sections}
"""

REPAIR_PROMPT = """Rewrite this one section of an article about {name} so that
every statement is supported by the facts below. Keep the same <h2> heading,
the same length and the same voice; change only what is unsupported.

Do not add new claims to replace the ones you remove - a shorter, true section
is the goal.

PROBLEMS FOUND
{problems}

FACTS
{facts}

SECTION
{section}

Respond with ONLY the corrected section's HTML, starting at its <h2>."""


VOICE_RULE = """
WHOSE CLAIM IT IS. A fact ending "(said aloud by X)" or "(thought by X)" is
that CHARACTER'S claim, not the book's. Write it as theirs and name them:
"Oldsman says Dracons cannot swim (Ch 12)", never "Dracons cannot swim
(Ch 12)". A character can be wrong, can be lying, or can be repeating a
rumour. A fact carrying no such note is the narration, and is stated plainly.
"""


READER_RULE = """
READERS SEE THIS ARTICLE. It is published for people reading the story, so it
is about the story and never about the working record behind it. This outranks
anything below about gaps and disagreements.
- Never mention the record, the facts, the scenes, the notes, the narration or
  the source, or what any of them does or does not say. Never write "recorded
  as", "the record does not say" or "no events are recorded".
- Where something is not known, leave it out.
- Where the story gives two versions, say who gives which, as in 'He says he
  won (Ch 3). The referee says he lost (Ch 5).'
- Where a heading has nothing to go under it, leave it empty. It is removed.
- The summary and the clarifier follow the same rule and name no chapters.
"""


def published(con: sqlite3.Connection, world_id: int) -> bool:
    """Whether this world's website is switched on, so readers see its articles."""
    from . import publish
    return bool(publish.settings(con, world_id)["enabled"])


def _said(f) -> str:
    """` (said aloud by King Oldsman)`, or `""` for narration.

    ONE PLACE DECIDES THE WORDS, and it is `cite.said_phrase` — the same
    module the appendix's tooltip reads `VOICE_LABELS` from. This is only the
    bracket around them, because every prompt in this module appends it the
    same way, and a fact line that carried the voice on one prompt and not the
    next is how the writer and its own verifier come to disagree about what a
    claim even is.

    Tolerant of a row that has no such column: `rank_facts` and the outline
    are handed fact rows from elsewhere, and a `sqlite3.Row` raises rather
    than returning None for a column that was never selected.
    """
    try:
        kind, who = f["voice"], f["speaker_name"]
    except (IndexError, KeyError):
        return ""
    phrase = cite.said_phrase(kind or "", who or "")
    return " (%s)" % phrase if phrase else ""


def _fact_lines(facts: list) -> str:
    return "\n".join(f"- (Ch {f['ordinal'] or '?'}) {f['statement']}" + _said(f)
                      for f in facts) or "- none recorded"


def _ask_verify(con, run_id, e, bunch: list[tuple[int, str]],
                facts_text: str, model: str, overridden: bool, say) -> dict:
    """`{index: [problems]}` for the sections in `bunch`, or `{}` when the
    check itself did not run.

    ONE SECTION OR SEVERAL, one function, because the two must judge the same
    way. A bunch of one uses the prompt the pass was built with, unchanged, so
    the default depth costs and reads exactly what it did before this existed.

    THE ANSWER IS CHECKED PER SECTION, as `threadcheck._ask_payoff_batch`
    checks its own: a section number outside the list is the model wandering,
    and losing that answer beats filing it against the wrong section. A
    section the model simply did not answer for is ABSENT, not passed, and
    the caller says so.
    """
    single = len(bunch) == 1
    if single:
        prompt = VERIFY_PROMPT.format(
            name=e["name"], etype=e["type"], facts=facts_text,
            section=bunch[0][1])
    else:
        prompt = VERIFY_BATCH_PROMPT.format(
            name=e["name"], etype=e["type"], facts=facts_text,
            shape=json.dumps({"sections": [{"section": 1, "problems": []}]},
                             indent=2),
            sections="\n\n".join(
                "--- SECTION %d ---\n%s" % (n, part)
                for n, (_i, part) in enumerate(bunch, start=1)))
    try:
        data, _res, usage = call_mod.ask(
            con, "section-verify", prompt, timeout=180, model=model,
            run_id=run_id, profile=profiles.active(con, e["world_id"]))
    except (ai.ClaudeError, call_mod.CallRefused, ValueError, TypeError):
        return {}

    def clean(raw) -> list[str]:
        if not isinstance(raw, list):
            return []
        return [str(x)[:300] for x in raw if str(x).strip()][:8]

    if single:
        return {bunch[0][0]: clean(data)}
    rows = (data.get("sections") or []) if isinstance(data, dict) else []
    out: dict[int, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            n = int(row.get("section") or 0)
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= len(bunch):
            continue
        out[bunch[n - 1][0]] = clean(row.get("problems"))
    return out


def verify_sections(con: sqlite3.Connection, run_id: int | None, e,
                    html_body: str, facts: list, model: str,
                    overridden: bool = False, note=None,
                    stop=None, batch: int = 1) -> tuple[str, list]:
    """CHECKED depth: read each section back against the facts it rests on.

    His ruling, and both halves matter: *"A failed verification narrow-retries
    that section once, then notes it."* NARROW - the retry rewrites one
    section, not the article, so a single unsupported sentence cannot cost the
    whole page. ONCE - a model that could not fix it on the second look will
    not fix it on the fifth, and the honest outcome is a flag the author can
    act on rather than a loop.

    `batch` is `verify_batch`: how many sections share one READ call. 1 is the
    shape this was built with and the default, because a model asked to judge
    six sections at once is doing six jobs in one call; 0 puts every section
    in one call, which is what a call-limited backend wants and what an
    article costs at `Minimal Calls`. The REWRITE is never batched.

    Returns (html, problems). The html is byte-identical to the input where
    nothing failed: `split_sections` joins back exactly, so a section that
    passed is never rewritten by this pass.
    """
    def say(msg):
        if note:
            note(msg)

    parts = split_sections(html_body)
    facts_text = _fact_lines(facts)
    unresolved: list[dict] = []

    def is_lead(part: str) -> bool:
        return not re.search(r"<h2\b", part, re.I)

    def title_of(part: str) -> str:
        if is_lead(part):
            return "Lead"
        return re.sub(r"<[^>]+>", "", re.search(
            r"<h2\b[^>]*>(.*?)</h2>", part, re.I | re.S).group(1)).strip()

    # THE LEAD IS VERIFIED TOO (2026-12-20). It has no <h2> and was skipped,
    # though it is the part of an article most often read and the part a
    # model most often embroiders. A heading with no prose under it still has
    # nothing to check.
    todo = [(i, part) for i, part in enumerate(parts)
            if len(part.strip()) >= 80]
    size = len(todo) if batch <= 0 else max(1, batch)
    found: dict[int, list[str]] = {}
    for start in range(0, len(todo), size):
        bunch = todo[start:start + size]
        _check_stop(stop)
        if len(bunch) > 1:
            # AS IT STARTS, not when it lands: a batch to a local model is
            # minutes of silence otherwise.
            say(f"Reading {len(bunch)} sections against the record in one call")
        got = _ask_verify(con, run_id, e, bunch, facts_text, model,
                          overridden, say)
        for i, part in bunch:
            t = title_of(part)
            if i not in got:
                # A verification that could not run is not a failed
                # verification. Saying so is the point: silence here would
                # read as a pass. A batch that failed loses every section in
                # it, and each one says so on its own line.
                say(f"Could not verify “{t}” — the check itself failed")
                unresolved.append({"section": t,
                                   "problems": ["check did not run"]})
            elif got[i]:
                found[i] = got[i]
            else:
                say(f"Verified “{t}” — supported by the record")

    # THE REWRITE STAYS NARROW AND STAYS ITS OWN CALL. Batching the READ is
    # what his item 3 buys; batching the repairs would put several rewritten
    # sections in one answer, which is the whole-article rewrite this pass
    # exists to avoid.
    for i, problems in found.items():
        part = parts[i]
        title = title_of(part)
        _check_stop(stop)
        say(f"“{title}”: {len(problems)} unsupported statement(s); rewriting "
            "that section once")
        try:
            # `raw=True`: this one wants HTML back, and the JSON ladder
            # would try to parse a section of prose. Everything else the
            # door does still applies to it - the matrix, the profile, the
            # ledger and the trail - which is what it was missing while it
            # was the one article call `call.ask` had no shape for.
            fixed, _res, out = call_mod.ask(
                con, "section-verify",
                REPAIR_PROMPT.format(
                    name=e["name"], problems="\n".join(f"- {p}" for p in problems),
                    facts=facts_text, section=part),
                raw=True, timeout=240, model=model, run_id=run_id,
                call_kind="section-repair",
                profile=profiles.active(con, e["world_id"]))
        except (ai.ClaudeError, call_mod.CallRefused, ValueError, TypeError):
            fixed = ""

        fixed = sanitize_html(_clean_article(fixed or "", e["name"]))
        # A rewrite keeps its section's shape: a section comes back under a
        # heading, the lead comes back without one.
        if fixed.strip() and bool(re.search(r"<h2\b", fixed, re.I)) \
                != is_lead(part):
            parts[i] = fixed if fixed.endswith("\n") else fixed + "\n"
            say(f"“{title}” rewritten against the facts")
        else:
            # ONCE, then note it. The original stands: an unsupported section a
            # reader can see beats an empty one they cannot question.
            unresolved.append({"section": title, "problems": problems})
            say(f"“{title}” still unsupported after one rewrite — flagged")

    if unresolved:
        detail = "; ".join(
            f"{u['section']}: " + "; ".join(u["problems"][:2])
            for u in unresolved)[:900]
        con.execute(
            "INSERT INTO flags (kind, detail, entity_id, world_id) "
            "VALUES ('unverified', ?, ?, ?)",
            ("section verification could not support: " + detail,
             e["id"], e["world_id"]))
        con.commit()
    return "".join(parts), unresolved


# --------------------------------------------------------------------------
# SECTION OWNERSHIP (2026-12-19)
# --------------------------------------------------------------------------
# Editing one section of a written article used to make the WHOLE article
# manual, so one corrected sentence froze every other section for good. An
# edited section is now OWNED: it is kept word for word, and a rewrite
# replaces only the sections around it. Ownership is keyed on the section's
# heading ('' is the lead), because a rewrite may reorder sections and an
# index would then protect the wrong one.
#
# ENFORCED AT `save_page`, the one place an article is stored, so no writer
# can go round it. An owned section the new article no longer has is appended
# rather than lost.

def _section_key(part: str) -> str:
    m = re.match(r"\s*<h2\b[^>]*>(.*?)</h2>", part, re.I | re.S)
    if not m:
        return ""
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"<[^>]+>", "", m.group(1)).lower())


def _owned_table(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS section_owned ("
        " entity_id INTEGER NOT NULL, key TEXT NOT NULL, heading TEXT NOT NULL,"
        " html TEXT NOT NULL, edited_at REAL,"
        " PRIMARY KEY (entity_id, key))")
    # An entity's id is reused once it is deleted. The trigger takes its
    # sections with it on every delete path, so a later entity with the same
    # id never inherits them.
    con.execute(
        "CREATE TRIGGER IF NOT EXISTS section_owned_gone AFTER DELETE ON "
        "entities BEGIN DELETE FROM section_owned WHERE entity_id=OLD.id; END")


def owned_sections(con: sqlite3.Connection, entity_id: int) -> list[dict]:
    """The sections of this article the author has edited, oldest first."""
    _owned_table(con)
    return [dict(r) for r in con.execute(
        "SELECT key, heading, html, edited_at FROM section_owned "
        "WHERE entity_id=? ORDER BY edited_at, key", (entity_id,))]


def release_section(con: sqlite3.Connection, entity_id: int, key: str) -> bool:
    """Hand a section back: the next rewrite may replace it."""
    _owned_table(con)
    n = con.execute("DELETE FROM section_owned WHERE entity_id=? AND key=?",
                    (entity_id, key)).rowcount
    con.commit()
    return bool(n)


def keep_owned(con: sqlite3.Connection, entity_id: int, html_body: str) -> str:
    """`html_body` with every owned section put back as the author left it."""
    owned = {o["key"]: o["html"] for o in owned_sections(con, entity_id)}
    if not owned:
        return html_body
    parts = split_sections(html_body)
    seen = set()
    for i, part in enumerate(parts):
        key = _section_key(part) if i or re.match(r"\s*<h2\b", part, re.I) else ""
        if key in owned and key not in seen:
            parts[i] = owned[key]
            seen.add(key)
    for key, kept in owned.items():
        if key and key not in seen:
            parts.append(kept)
    return "".join(parts)


def splice_section(con: sqlite3.Connection, entity_id: int, index: int,
                   new_html: str) -> bool:
    """Replace one section of the stored article (0 = lead).

    On a WRITTEN article the edited section becomes owned and the article
    stays written, so later rewrites update the rest. On a stub the edit makes
    the page manual, as a whole-body edit does. False when the index does not
    exist."""
    row = con.execute("SELECT html, kind FROM pages WHERE entity_id=?",
                      (entity_id,)).fetchone()
    if not row:
        return False
    parts = split_sections(row["html"])
    if not 0 <= index < len(parts):
        return False
    old_key = _section_key(parts[index]) if index else ""
    # The page a section is edited on shows its pictures; the article has none.
    parts[index] = sanitize_html(pictures.strip(new_html))
    if row["kind"] != "prose":
        save_page(con, entity_id, "".join(parts), "manual")
        return True
    key = _section_key(parts[index]) if index else ""
    heading = "Lead"
    m = re.match(r"\s*<h2\b[^>]*>(.*?)</h2>", parts[index], re.I | re.S)
    if index and m:
        heading = re.sub(r"<[^>]+>", "", m.group(1)).strip() or "Section"
    _owned_table(con)
    if old_key != key:          # the heading itself was edited
        con.execute("DELETE FROM section_owned WHERE entity_id=? AND key=?",
                    (entity_id, old_key))
    con.execute(
        "INSERT INTO section_owned (entity_id, key, heading, html, edited_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(entity_id, key) DO UPDATE SET "
        "heading=excluded.heading, html=excluded.html, "
        "edited_at=excluded.edited_at",
        (entity_id, key, heading, parts[index], time.time()))
    # Model and generated_at are left alone: the rest of the article is still
    # what that model wrote, and its age still decides when it is out of date.
    con.execute("UPDATE pages SET prior_html=html, html=? WHERE entity_id=?",
                ("".join(parts), entity_id))
    con.commit()
    return True


def save_page(con: sqlite3.Connection, entity_id: int, html_body: str,
              kind: str, model: str | None = None,
              run_id: int | None = None) -> None:
    """Store one article. `run_id` is which run wrote it — every other
    model-made row carries it, and an article did not, so a generate run's
    own report of what it produced came back empty."""
    prior = con.execute("SELECT html FROM pages WHERE entity_id=?", (entity_id,)).fetchone()
    if kind == "prose":
        # A rewrite never replaces a section the author edited.
        html_body = keep_owned(con, entity_id, html_body)
    con.execute(
        "INSERT INTO pages (entity_id, html, kind, model, generated_at, "
        "run_id, prior_html) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(entity_id) DO UPDATE SET prior_html=pages.html, html=excluded.html, "
        "kind=excluded.kind, model=excluded.model, "
        "generated_at=excluded.generated_at, run_id=excluded.run_id",
        (entity_id, html_body, kind, model, time.time(), run_id,
         prior["html"] if prior else None))
    con.commit()


# --------------------------------------------------------------------------
# WHAT AN ARTICLE WAS WRITTEN FROM (plan 12.2)
# --------------------------------------------------------------------------
# `derivations` was declared on day one of the rebuild — "Summaries and article
# sections are derived from FACTS, not read from text, so their provenance is a
# list of fact ids. That is what makes a stale summary or section mechanically
# detectable" — and NOTHING in the application had ever inserted a row into it.
# The sixth table in that class, after `citations.role`, the contradiction flag
# kind, `run_id`, `uncontradicted` and `search_terms`.
#
# WHAT IS RECORDED IS WHAT THE MODEL WAS GIVEN, exactly. Not what the prose
# "used": that is a judgement about paraphrase, and deciding it mechanically
# needs a bar this codebase cannot calibrate until a real article exists to
# calibrate it on. Provenance is the question this table asks, and the answer
# to it is exact.
#
# ARTICLE-LEVEL, not per section. Section identity is (entity_id, index) and
# this table has one integer for a target, so a per-section record would need a
# column it does not have — and neither thing 12.2 asks of it needs one.

def record_derivation(con: sqlite3.Connection, entity_id: int,
                      facts: list) -> int:
    """The fact ids this article was written from. Replaces the last set."""
    ids = [f["id"] for f in facts
           if (f["id"] if hasattr(f, "keys") else f.get("id"))]
    con.execute("DELETE FROM derivations WHERE target_kind='section' AND "
                "target_id=?", (entity_id,))
    con.executemany(
        "INSERT OR IGNORE INTO derivations (target_kind, target_id, fact_id) "
        "VALUES ('section', ?, ?)", [(entity_id, i) for i in ids])
    con.commit()
    return len(ids)


def staleness_of(con: sqlite3.Connection, entity_id: int) -> dict:
    """`{added, removed, known}` — how far the record has moved since the
    article was written.

    EXACT WHERE THERE IS A DERIVATION, because it compares two sets rather
    than counting one side of a timestamp. What was there before could only
    see facts CREATED after `generated_at`: a fact retired since, or one
    demoted out of canon, left the article silently out of date and the page
    said it was current.

    `known` is False for an article written before this was recorded, where
    the timestamp count is still the best answer available — and saying which
    of the two answered is the difference between a number and a guess.
    """
    row = con.execute(
        "SELECT kind, generated_at FROM pages WHERE entity_id=?",
        (entity_id,)).fetchone()
    if not row or row["kind"] != "prose":
        # A stub regenerates for nothing and a manual page is his own.
        return {"added": 0, "removed": 0, "known": True}
    was = {r["fact_id"] for r in con.execute(
        "SELECT fact_id FROM derivations WHERE target_kind='section' AND "
        "target_id=?", (entity_id,))}
    now = {r["id"] for r in con.execute(
        "SELECT id FROM facts WHERE entity_id=? AND status='canon'",
        (entity_id,))}
    if not was:
        n = con.execute(
            "SELECT COUNT(*) n FROM facts WHERE entity_id=? AND status='canon' "
            "AND created_at IS NOT NULL AND created_at > ?",
            (entity_id, row["generated_at"] or 0)).fetchone()["n"]
        return {"added": n, "removed": 0, "known": False}
    return {"added": len(now - was), "removed": len(was - now), "known": True}


def word_target(facts_n: int, chapters_n: int, mentions_n: int,
                length_scale: float = 1.0) -> int:
    """Article length scales with how much recorded material exists.
    A one-scene extra lands near 100-200 words; a protagonist near 3,000-5,000.
    `length_scale` is the Generation tab's LENGTH control - one of `DEPTHS`.
    It was called `depth`, which collided head-on with §9.3b's CALL DEPTH
    (Quick/Planned/Researched/Checked): one says how many WORDS, the other how
    many CALLS. The 5,000 ceiling holds at
    every setting, so the answer stays bounded however deep the author asks."""
    t = 40 + 15 * facts_n + 35 * chapters_n + 3 * (mentions_n ** 0.5)
    return max(100, min(5000, int(t * length_scale)))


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
                model, overridden, note, stop=None):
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

    # Count the cold ones before starting. This is the headline: the digests
    # are one sequential model call each, and on a local backend the cold set
    # is the whole cost of the generation. Saying "21 to write" up front is the
    # difference between a slow run and a run that looks hung.
    cold = sum(1 for s in kept if not _digest_cached(con, e, s))
    note(f"Prompt plus answer will not fit this backend's {limit:,} token "
         f"window; digesting {len(kept)} manuscript scene(s)"
         + ("" if len(kept) == len(scenes) else f" of {len(scenes)}")
         + (f" — {len(kept) - cold} already cached, {cold} to write, "
            f"one model call each" if cold else " — all already cached"))
    digests, reused = [], 0
    written = 0
    for s in kept:
        _check_stop(stop)
        was_cold = not _digest_cached(con, e, s)
        if was_cold:
            written += 1
            note(f"Digesting scene {written} of {cold} (Ch {s['ordinal']})…")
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
                _check_stop(stop)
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
                   progress=None, length_scale: float = 1.0,
                   call_depth_name: str = "", stop=None,
                   verify_batch: int = 1) -> tuple[str, list[str]]:
    """Claude-drafted page with lint enforcement: one retry with violations
    quoted back, then flag for manual attention. Returns (html, violations).
    `progress` is an optional callback(str) narrating each stage for the UI.

    `stop` is the run's threading.Event. The runner checks it between ENTITIES;
    one entity can be thirty sequential calls on a local backend, so without it
    the only way to interrupt a page was to kill the in-flight process, which
    took the page down with it and reported a failure rather than a stop."""
    def note(msg: str) -> None:
        if progress:
            progress(msg)

    plan = call_depth.plan(call_depth_name)
    # THE WORLD'S WRITING MODE. Section by section hands each section its own
    # small call; the whole-article path below is unchanged.
    from . import sectionwriter
    world_of = con.execute("SELECT world_id FROM entities WHERE id=?",
                           (entity_id,)).fetchone()
    if world_of and sectionwriter.style(
            con, world_of["world_id"])["mode"] in sectionwriter.SECTION_MODES:
        return sectionwriter.write(
            con, run_id, entity_id, model, overridden, progress=progress,
            stop=stop, verify=plan["verify"], verify_batch=verify_batch)
    note(f"Call depth: {plan['label']} — {call_depth.BLURB[plan['level']]}")

    ctx = _entity_context(con, entity_id)
    e = ctx["entity"]
    ctx["facts"] = numbered(con, e["world_id"], ctx["facts"])
    ctx["events"] = numbered(con, e["world_id"], ctx["events"])
    note(f"Assembling context for {e['name']}: {len(ctx['facts'])} facts, "
         f"{len(ctx['rels'])} relationships, {len(ctx['notes'])} authorial notes")
    k = key_fact_count(ctx["facts"], length_scale)
    if len(ctx["facts"]) > k and plan["rank_facts"]:
        util = ai.display_model(con, model or ai.utility_model(con))
        note(f"Ranking {len(ctx['facts'])} facts with {util} to pick the {k} "
             f"defining ones, spread across the arc…")
    elif len(ctx["facts"]) > k:
        note(f"Spreading {len(ctx['facts'])} facts across the arc to pick {k} "
             f"— no ranking call at this depth")
    _check_stop(stop)
    top_facts = rank_facts(con, run_id, e, ctx["facts"], k=k,
                           overridden=overridden, model=model,
                           use_model=plan["rank_facts"])
    top_ids = {f["id"] for f in top_facts}
    # The cap scales with how many scenes were asked for, or raising the key
    # fact count would just slice each scene thinner and digest stubs. Going
    # over the window is now the digest pass's job, not the cap's.
    scenes = numbered(con, e["world_id"], gather_scenes(
        con, e, top_facts, ctx["aliases"], cap=max(SCENE_CHAR_CAP, k * 3000)))
    note(f"{len(top_facts)} key facts; {len(scenes)} manuscript scenes gathered "
         f"({sum(len(s['text']) for s in scenes):,} chars) from chapters "
         + (", ".join(str(s['ordinal']) for s in scenes) or "none"))
    # SIZED BY WHAT WAS READ, not by what the book contains. `mentions` covers
    # every chapter in the world, so an entity with six read chapters and
    # thirty unread ones was given the word target of a thirty-chapter
    # article — and a model asked for three thousand words from six chapters
    # of facts pads to reach them. The same root as the outline leak above.
    sized = con.execute(
        "SELECT COALESCE(SUM(m.count),0) n, COUNT(*) c FROM mentions m "
        "JOIN chapters ch ON ch.id = m.chapter_id "
        "WHERE m.entity_id = ? AND ("
        "  EXISTS (SELECT 1 FROM citations ct JOIN sentences sn "
        "          ON sn.id=ct.sentence_id WHERE sn.source_kind='chapter' "
        "          AND sn.source_id = ch.id)"
        "  OR EXISTS (SELECT 1 FROM facts f WHERE f.chapter_id = ch.id)"
        "  OR EXISTS (SELECT 1 FROM events ev WHERE ev.chapter_id = ch.id))",
        (entity_id,)).fetchone()
    mentions_n, chapters_n = sized["n"], sized["c"]
    target = word_target(len(ctx["facts"]), chapters_n, mentions_n,
                         length_scale)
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
    _check_stop(stop)
    readers = published(con, e["world_id"])
    outline = plan_sections(con, run_id, e, ctx["facts"], model, overridden,
                            use_model=plan["outline_model"])
    if outline and not plan["outline_model"]:
        note(f"Outline: {len(outline)} section(s) planned arithmetically from "
             "the story clock — no outline call at this depth")
    elif outline:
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
            + _said(f)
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
            # ONLY WHERE THERE IS ONE. The fixed prompt is a floor
            # `_fit_prompt` cannot cut, so a paragraph about a kind of fact
            # this article does not contain is manuscript the model never
            # gets to read.
            voice_rule=(VOICE_RULE if any(_said(f) for f in facts_used) else "")
            + (READER_RULE if readers else ""),
            word_lo=max(80, int(target * 0.7)), word_hi=int(target * 1.2),
            tone=tone or "not specified; infer register from the events themselves",
            name=e["name"], etype=e["type"],
            aliases=", ".join(ctx["aliases"]) or "none",
            narrative_status=e["narrative_status"] or "not specified",
            facts=facts_text,
            scenes=scenes_block or "- none available",
            # WHAT HAPPENED, not only what is true. `_entity_context` has
            # fetched these since it was written and the prompt had no slot
            # for them, so 137 recorded events in Henrek's chapters reached
            # the gatherer and stopped there (measured 2026-09-03). Facts are
            # the claims; events are the spine they hang on, and an article
            # narrating a life without them is working from a list.
            #
            # READ CHAPTERS ONLY is already true of these: an event exists
            # because a scan read the chapter that produced it.
            events_block=(
                "\nWHAT HAPPENED IN THOSE CHAPTERS, in order. These are the "
                "recorded EVENTS of the chapters this entity appears in. A "
                "fact says what is true; an event says what occurred and "
                "when. Narrate the History sections from them, and cite the "
                "chapter as you would for a fact. An event that does not "
                "involve this entity is context for the scene, not a claim "
                "about them, and does not go in the article on its own:\n"
                + "\n".join(f"- (Ch {v['ordinal']}) {v['description']}"
                            for v in ctx["events"][:60]) + "\n"
            ) if ctx.get("events") else "",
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
        model, overridden, note, stop=stop)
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
    _check_stop(stop)
    note(f"{model} is writing the article.")
    data, _res, usage = call_mod.ask(
        con, "page", prompt, model=model, run_id=run_id,
        profile=profiles.active(con, e["world_id"]))
    if not isinstance(data, dict) or not data.get("article_html"):
        raise ai.ClaudeError(
            "the model's reply had no article_html — it did not follow the "
            "JSON contract (its full reply is under Call logs)")

    article = _clean_article(data["article_html"], e["name"])
    # THE PLAN IS THE SHAPE, and a prompt can only ask for it. His Henrek
    # article came back with nine sibling <h2>s, no <h3> at all, an empty
    # `History`, and an invented stretch that spanned three planned ones.
    # BEFORE the linter and the verifier on purpose: the verifier priced nine
    # sections and paid to rewrite seven, several of which were not sections.
    def _shape(html):
        """Make the headings the plan's. Called at both ends, because the
        linter retry and the section verifier both hand back model-written
        HTML and can undo it — which is what happened to his Henrek article
        between the two (the log shows enforcement ran, and the saved page
        was still wrong)."""
        html, did = enforce_outline(html, outline, name=e["name"])
        if did:
            note(f"Outline enforced: {'; '.join(did[:6])}"
                 + (f" (+{len(did) - 6} more)" if len(did) > 6 else ""))
        return html

    article = _shape(article)
    data["article_html"] = article
    note(f"Draft received ({usage['output_tokens']:,} tokens out); running style linter")
    violations = linter.lint(con, article, readers=readers)
    # ONLY PAY FOR WHAT A REWRITE CAN FIX. This retried on ANY violation and
    # rewrites the WHOLE article to do it. On his two real generates it fired
    # every time for one advisory rule — a History subheading that named no
    # stretch — spent as much output as the article itself (1,543 and 2,604
    # tokens), and FAILED both times (2026-09-03).
    worth_it = linter.needs_rewrite(violations)
    if violations and not worth_it:
        note(f"{len(violations)} style note(s), none worth a rewrite: "
             + "; ".join(v[:90] for v in violations[:3]))
    if worth_it:
        note(f"{len(worth_it)} style violation(s); requesting a minimal in-place fix")
        retry = _lint_fix_prompt(article, worth_it)
        data2, _r2, usage2 = call_mod.ask(
            con, "page", retry, model=model, run_id=run_id,
            call_kind="page-lint-retry",
            profile=profiles.active(con, e["world_id"]))
        if isinstance(data2, dict) and data2.get("article_html"):
            # Only the fixed article merges back; the first pass's
            # consolidation (summary, relationships, obsolete facts…) is kept.
            article = _clean_article(data2["article_html"], e["name"])
            data["article_html"] = article
        violations = linter.lint(con, article, readers=readers)
        if violations:
            con.execute(
                "INSERT INTO flags (kind, detail, entity_id, world_id) "
                "VALUES ('style', ?, ?, ?)",
                ("page failed lint after retry: " + "; ".join(violations[:5]),
                 entity_id, e["world_id"]))
            con.commit()

    # CHECKED depth: read each section back against the facts before saving.
    # After the linter, because a section rewritten here should not then be
    # re-linted into unsupported prose, and the rewrite prompt already carries
    # the house constraints by keeping the section's shape.
    if plan["verify"]:
        n_sec = len(split_sections(article)) - 1
        calls = (1 if verify_batch <= 0
                 else -(-n_sec // max(1, verify_batch)))
        note(f"Verifying {n_sec} section(s) against the record"
             + (f", {calls} call(s)" if calls != n_sec else ""))
        article, unresolved = verify_sections(
            con, run_id, e, article, ctx["facts"], model, overridden, note,
            stop=stop, batch=verify_batch)
        data["article_html"] = article
        if unresolved:
            note(f"{len(unresolved)} section(s) could not be supported after a "
                 "rewrite — flagged for you rather than quietly kept")

    # AND ONCE MORE AT THE END. The linter retry replaces the whole article
    # with model HTML and the verifier splices model-written sections back in;
    # either can undo the shape. Pure Python, so the second pass costs
    # nothing and is the one that decides what is stored.
    article = _shape(article)
    data["article_html"] = article
    note("Saving the page. No fact was retired and no relationship rewritten: "
         "that is the Consolidate pass, and it rules through the Queue.")
    _apply_page_meta(con, e, ctx, data)
    save_page(con, entity_id, article, "prose", model, run_id=run_id)
    # WHAT IT WAS WRITTEN FROM, recorded at last (plan 12.2). `facts_used` is
    # the set that survived the context fit, so it is exactly what the model
    # was given — and comparing it with the record later is what makes "this
    # article is out of date" a fact rather than a timestamp.
    record_derivation(con, entity_id, facts_used)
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
        "SELECT id FROM entities WHERE world_id=? AND entity_state='active'", (world_id,)).fetchall():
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


def fact_appendix(con: sqlite3.Connection, entity_id: int, world_id: int,
                  allowed: set[int] | None = None,
                  status: str = "canon") -> list[dict]:
    """Facts grouped by Python keyword heuristics, linkified, chapter-ordered.
    Facts naming another entity but matching no keyword land in People & dealings.

    `status` picks one lifecycle bucket. The rebuilt schema defaults a fact to
    'provisional' and only approval makes it 'canon', so the two are rendered
    as separate sections and NEVER merged: an unruled claim carries none of the
    authority an approved one does, and a reader must be able to tell which
    they are looking at without checking anything.

    `allowed` (as-of mode) restricts to chapters the reader has reached. A fact
    with no chapter stamp is hidden there, exactly as `_entity_context` hides
    one, because its spoiler status is unknowable.
    """
    lmap = link_map(con, world_id)
    groups: dict[str, list[dict]] = {}
    # WHERE EACH FACT CAME FROM, so the appendix can send you to the sentence
    # rather than to the chapter and a hunt - his ask, 2026-08-30: *"clicking
    # that should take you to the chapter view where you can see the sentence
    # in its chapter context."* The primary citation is the one the fact
    # itself points at; `sentences.idx` is the anchor the chapter renders.
    for f in con.execute(
        # WHO SAID IT rides with the claim (plan 6.1, shown in 12.2). P4b
        # computed `voice` and `speaker_id` and the appendix printed a king's
        # dialogue in the same ink as the narrator's account of it.
        "SELECT f.statement, f.confidence, f.voice, f.speaker_id, "
        "       sp.name AS speaker_name, c.ordinal, c.label, c.id AS chapter_id, "
        # THE SENTENCE, not just its index. Without the id the appendix could
        # only make a CHAPTER mark, whose popup shows the chapter's opening
        # lines — so the one place a reader most wants the cited sentence was
        # the one mark that could not show it.
        "       s.idx AS sidx, s.id AS sentence_id "
        "FROM facts f "
        "LEFT JOIN chapters c ON f.chapter_id=c.id "
        "LEFT JOIN entities sp ON sp.id = f.speaker_id "
        "LEFT JOIN citations ct ON ct.target_kind='fact' AND ct.target_id=f.id "
        "                      AND ct.is_primary=1 "
        "LEFT JOIN sentences s ON s.id = ct.sentence_id "
        "WHERE f.entity_id=? AND f.status=? ORDER BY c.ordinal",
        (entity_id, status)).fetchall():
        if allowed is not None and f["chapter_id"] not in allowed:
            continue
        category = fact_category(lmap, f["statement"], entity_id)
        groups.setdefault(category, []).append({
            "html": linkify_text(lmap, html.escape(f["statement"]),
                                 exclude_id=entity_id, once=False),
            "ordinal": f["ordinal"],
            "label": f["label"],
            "chapter_id": f["chapter_id"],
            "sidx": f["sidx"],
            "confidence": f["confidence"],
            "band": confidence.band(f["confidence"]),
            "band_key": confidence.band_key(f["confidence"]),
            "sentence_id": f["sentence_id"],
            "voice": f["voice"],
            "speaker_id": f["speaker_id"],
            "speaker_name": f["speaker_name"],
        })
    # THE SECTIONS ARE THE KIND'S OWN (2026-12-19). `category` stays the
    # grouping's name; `heading` is what the kind's template calls it and the
    # order is the template's, so a place leads with its description and a
    # person with their background. No model is asked.
    kind = con.execute("SELECT type FROM entities WHERE id=?",
                       (entity_id,)).fetchone()
    from . import sectionwriter
    template = sectionwriter.template_for(con, world_id,
                                          kind["type"] if kind else "",
                                          entity_id)
    return [{"category": c, "heading": h, "facts": groups[c]}
            for c, h in template if c in groups]


# THE MECHANICAL ARTICLE'S SECTIONS, per kind: which fact grouping comes
# first and what it is called there. A grouping a template leaves out keeps
# its own name and follows the named ones, so no fact is ever dropped by a
# template. A kind with no template (a world's own) takes DEFAULT_SECTIONS.
DEFAULT_SECTIONS = (
    ("Background & identity", "Background"),
    ("Appearance & physiology", "Appearance"),
    ("Abilities & powers", "Abilities"),
    ("Beliefs & goals", "Beliefs and goals"),
    ("People & dealings", "Dealings"),
    ("Deeds & events", "History"),
    ("Miscellaneous", "Other"),
)
SECTION_TEMPLATES = {
    "character": DEFAULT_SECTIONS,
    "species": (
        ("Appearance & physiology", "Physiology"),
        ("Abilities & powers", "Abilities"),
        ("Background & identity", "Origins"),
        ("Beliefs & goals", "Culture"),
        ("People & dealings", "Known members"),
        ("Deeds & events", "History"),
    ),
    "location": (
        ("Background & identity", "Description"),
        ("Appearance & physiology", "Features"),
        ("People & dealings", "People"),
        ("Deeds & events", "History"),
    ),
    "faction": (
        ("Background & identity", "Overview"),
        ("Beliefs & goals", "Aims"),
        ("People & dealings", "Members and dealings"),
        ("Abilities & powers", "Resources"),
        ("Deeds & events", "History"),
    ),
    "item": (
        ("Background & identity", "Description"),
        ("Appearance & physiology", "Appearance"),
        ("Abilities & powers", "Properties"),
        ("People & dealings", "Owners and users"),
        ("Deeds & events", "History"),
    ),
    "concept": (
        ("Background & identity", "Definition"),
        ("Abilities & powers", "Effects"),
        ("People & dealings", "Who it concerns"),
        ("Deeds & events", "History"),
    ),
}


_TAG = re.compile(r"<[^>]+>")


def fact_category(lmap: dict, statement: str, entity_id: int) -> str:
    """Which grouping one fact belongs to, by keyword. A fact matching none
    is People & dealings when it names another entity, else Miscellaneous.
    The appendix and the section writer both sort with this."""
    words = set(_FACT_WORD.findall((statement or "").lower()))
    category = next((name for name, kws in FACT_CATEGORIES if words & kws), None)
    if category is None:
        probe = linkify_text(lmap, html.escape(statement or ""),
                             exclude_id=entity_id)
        category = "People & dealings" if "<a " in probe else "Miscellaneous"
    return category


def section_template(kind: str,
                     own: dict | None = None) -> list[tuple[str, str]]:
    """`[(grouping, heading)]` for a kind, covering every grouping. `own` is
    the world's own templates, which win over the built-in for a kind."""
    named = list((own or {}).get(kind)
                 or SECTION_TEMPLATES.get(kind, DEFAULT_SECTIONS))
    seen = {c for c, _ in named}
    default = dict(DEFAULT_SECTIONS)
    rest = [name for name, _ in FACT_CATEGORIES] + ["People & dealings",
                                                    "Miscellaneous"]
    return named + [(c, default.get(c, c)) for c in rest if c not in seen]


# --------------------------------------------------------------------------
# WHAT CHANGED IN THIS REWRITE (his item 5, 2026-09-04)
# --------------------------------------------------------------------------
# `save_page` has kept `prior_html` on every regenerate since the column was
# declared -- "one step of undo on a regenerated article" -- and nothing in
# the application has ever read it. So a regenerate replaced an article he had
# read with one he had not, and the only way to tell what moved was to
# remember it.
#
# READ-ONLY, and his ruling: this SHOWS the difference, it does not offer to
# put the old one back. There is exactly one step of history, and a restore
# would spend it silently.
#
# BLOCK LEVEL, THEN WORD LEVEL INSIDE A CHANGED ONE. A rewrite usually moves
# a sentence rather than a section, and a diff that can only say "this
# paragraph differs" makes him find the sentence himself.
#
# TAGS ARE STRIPPED for the comparison and for the display. This screen exists
# to be read, not to be re-published: two versions of model-written HTML laid
# out side by side is markup fighting the page's own.

_BLOCK_SPLIT = re.compile(r"(?i)(?=<(?:h[1-6]|p|ul|ol|li|blockquote|div)\b)")
_BLOCK_TAG = re.compile(r"(?i)^<(h[1-6]|p|ul|ol|li|blockquote|div)\b")


def article_blocks(html_body: str) -> list[dict]:
    """`[{tag, text}]` — one entry per block of an article, tags stripped.

    A block with no words of its own (a bare `<ul>` wrapper) is dropped: it
    carries no reading, so a diff that reported it moving would be reporting
    markup rather than prose.
    """
    out: list[dict] = []
    for chunk in _BLOCK_SPLIT.split(html_body or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = _BLOCK_TAG.match(chunk)
        text = " ".join(html.unescape(
            re.sub(r"<[^>]+>", " ", chunk)).split())
        if not text:
            continue
        out.append({"tag": (m.group(1).lower() if m else "p"), "text": text})
    return out


def _word_diff(old: str, new: str) -> tuple[list[dict], list[dict]]:
    """`(old_parts, new_parts)`, each `[{op, text}]` with op `same` or `moved`.

    One pass, both sides, so the two halves of a changed paragraph cannot
    disagree about which words they share.
    """
    a, b = old.split(), new.split()
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    left: list[dict] = []
    right: list[dict] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("equal", "delete", "replace") and i1 != i2:
            left.append({"op": "same" if tag == "equal" else "moved",
                         "text": " ".join(a[i1:i2])})
        if tag in ("equal", "insert", "replace") and j1 != j2:
            right.append({"op": "same" if tag == "equal" else "moved",
                          "text": " ".join(b[j1:j2])})
    return left, right


def page_changes(con: sqlite3.Connection, entity_id: int) -> dict:
    """`{has_prior, rows, counts, meta}` — this article against the one it
    replaced.

    `rows` are in the CURRENT article's order, with a removed block sitting
    where it used to be, so the page reads as the article does.
    """
    row = con.execute(
        "SELECT html, prior_html, kind, model, generated_at "
        "FROM pages WHERE entity_id=?", (entity_id,)).fetchone()
    meta = dict(row) if row else {}
    meta.pop("html", None)
    meta.pop("prior_html", None)
    if not row or row["prior_html"] is None:
        return {"has_prior": False, "rows": [], "counts": {}, "meta": meta}

    old = article_blocks(row["prior_html"])
    new = article_blocks(row["html"])
    sm = difflib.SequenceMatcher(a=[b["text"] for b in old],
                                 b=[b["text"] for b in new], autojunk=False)
    rows: list[dict] = []
    counts = {"same": 0, "added": 0, "removed": 0, "changed": 0}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(j1, j2):
                rows.append({"op": "same", **new[k]})
            counts["same"] += j2 - j1
        elif tag == "insert":
            for k in range(j1, j2):
                rows.append({"op": "added", **new[k]})
            counts["added"] += j2 - j1
        elif tag == "delete":
            for k in range(i1, i2):
                rows.append({"op": "removed", **old[k]})
            counts["removed"] += i2 - i1
        else:
            # PAIRED WHERE THERE IS A PAIR. A replace of three blocks by four
            # is three rewrites and one addition, and calling all seven
            # "changed" would overstate what moved.
            pairs = min(i2 - i1, j2 - j1)
            for n in range(pairs):
                o, w = old[i1 + n], new[j1 + n]
                lo, hi = _word_diff(o["text"], w["text"])
                rows.append({"op": "changed", "tag": w["tag"],
                             "text": w["text"], "was": o["text"],
                             "was_parts": lo, "now_parts": hi})
            counts["changed"] += pairs
            for k in range(i1 + pairs, i2):
                rows.append({"op": "removed", **old[k]})
            counts["removed"] += (i2 - i1) - pairs
            for k in range(j1 + pairs, j2):
                rows.append({"op": "added", **new[k]})
            counts["added"] += (j2 - j1) - pairs
    # RUNS OF UNCHANGED PROSE TRAVEL AS ONE ROW. Nine untouched paragraphs
    # between two edits are one thing a reader skips, not nine; the count
    # rides on the row and the paragraphs are one press behind it, which is
    # the shape every other collapsed count in the app uses.
    packed: list[dict] = []
    for r in rows:
        if r["op"] != "same":
            packed.append(r)
        elif packed and packed[-1]["op"] == "same":
            packed[-1]["blocks"].append(r)
        else:
            packed.append({"op": "same", "blocks": [r]})
    return {"has_prior": True, "rows": packed, "counts": counts, "meta": meta}


def outdated_counts(con: sqlite3.Connection, world_id: int) -> dict[int, int]:
    """entity_id -> how far its prose article has drifted from the record.

    ADDED **plus** REMOVED (plan 12.2). This counted canon facts newer than
    the article and nothing else, so a fact retired or demoted since left the
    article out of date and the wiki index said it was current. The article's
    own provenance is what answers it now; the timestamp is the fallback for
    articles written before provenance was recorded.

    Only prose pages count: stubs regenerate free, manual pages are his.
    """
    out: dict[int, int] = {}
    for r in con.execute(
            "SELECT p.entity_id FROM pages p JOIN entities e "
            "ON p.entity_id=e.id WHERE e.world_id=? AND p.kind='prose'",
            (world_id,)).fetchall():
        s = staleness_of(con, r["entity_id"])
        n = s["added"] + s["removed"]
        if n:
            out[r["entity_id"]] = n
    return out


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
        row = con.execute(
            "SELECT kind, model, generated_at, "
            # WHETHER THERE IS A BEFORE, so the page can offer the comparison
            # rather than a link that leads to "nothing to compare".
            "       prior_html IS NOT NULL AS has_prior "
            "FROM pages WHERE entity_id=?", (entity_id,)).fetchone()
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
    # THE ARTICLE'S OWN CITATIONS, alongside its entity links and for the same
    # reason: both are things the stored text names and a reader wants to
    # open. `page_html` stays as it was -- the manual-edit box, the export and
    # the Obsidian dump all read it, and none of the three wants marks.
    marked = chapter_marks(con, world_id, page, entity_id=entity_id,
                           allowed=allowed)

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
            "SELECT c.ordinal, c.label, c.title, w.title AS work_title FROM chapters c "
            "JOIN works w ON c.work_id=w.id WHERE c.id=?", (cid,)).fetchone()
        # "Facts recorded" is a view of what the chapter yielded, so it counts
        # unruled claims too -- the two stale counts below stay canon-only,
        # because an article is rebuilt from APPROVED facts and a provisional
        # arrival cannot make it out of date.
        facts_n = con.execute(
            "SELECT COUNT(*) n FROM facts WHERE entity_id=? AND chapter_id=? "
            "AND status != 'obsolete'", (entity_id, cid)).fetchone()["n"]
        appearances.append({"chapter_id": cid, "ordinal": ch["ordinal"],
                            "label": ch["label"],
                            "title": ch["title"], "work_title": ch["work_title"],
                            "count": counts.get(cid, 0), "facts_n": facts_n,
                            "position": idx})

    # PRESENT OR ONLY MENTIONED, for characters: read off the text, no model.
    if ctx["entity"]["type"] == "character" and appearances:
        from . import presence
        seen_as = presence.for_entity(con, ctx["entity"], ctx["alias_rows"],
                                      [a["chapter_id"] for a in appearances])
        for a in appearances:
            a["presence"] = seen_as.get(a["chapter_id"], "")

    def _chapter_label(idx: int) -> str | None:
        a = appearances[0] if idx == hits[0] else appearances[-1]
        return f"Ch {db.chapter_no(a)} · {a['title'] or a['work_title']}"
    first_seen = _chapter_label(hits[0]) if hits else None
    last_seen = _chapter_label(hits[-1]) if hits else None
    total_mentions = sum(counts.get(cid, 0) for cid in order)

    # HOW FAR THE RECORD HAS MOVED SINCE IT WAS WRITTEN, by comparing the
    # article's own provenance with the record — not by counting one side of a
    # timestamp, which could only ever see ADDITIONS (plan 12.2).
    stale = staleness_of(con, entity_id) if allowed is None else         {"added": 0, "removed": 0, "known": True}
    new_facts = stale["added"]
    # EVERY page kind gets the appendix, stubs included. It is computed live
    # rather than baked into the stored body, so an approval lands on the page
    # immediately instead of waiting for the next `refresh_stubs`.
    appendix = fact_appendix(con, entity_id, world_id, allowed)
    provisional = fact_appendix(con, entity_id, world_id, allowed,
                                status="provisional")
    return {**ctx, "sparkline": spark, "page_html": page,
            "page_marked": marked,
            "provisional_facts": provisional,
            "page_meta": dict(row) if row else {},
            "first_seen": first_seen, "last_seen": last_seen,
            "total_mentions": total_mentions,
            "chapters_present": len(hits),
            "new_facts_since_page": new_facts,
            # BOTH PARTS, AND WHICH ANSWER IT IS (his rule: no number is
            # hidden). A fact retired since the article was written leaves it
            # just as out of date as a fact added, and the old count could not
            # see one of them.
            "stale": stale,
            # WHICH FIELDS ARE PINNED, so the page can show the pin already
            # on rather than a control whose state it has to guess.
            "pinned": authority.frozen(con, "entities", entity_id),
            "fact_appendix": appendix,
            "owned_sections": owned_sections(con, entity_id),
            # HYBRID FACTS: the properties the facts state, for the infobox.
            "properties": __import__("wikimatica.properties", fromlist=["x"])
            .infobox(con, entity_id, allowed),
            # INFOBOX VIEWS: the same properties per view, with each view's
            # portraits and its three key relationships.
            "infobox": __import__("wikimatica.infobox", fromlist=["x"])
            .resolve(con, entity_id, allowed),
            "appearances": appearances,
            "rel_groups": rel_groups(ctx["rels"], entity_id)}


def _visible_cache(con: sqlite3.Connection, world_id: int,
                   allowed: set[int]) -> set[int]:
    """Entity ids introduced within the allowed chapters (as-of mode)."""
    from . import asof
    return asof.visible_entities(con, world_id, allowed)
