"""Record consolidation as its own pass, separate from writing the article.

Generation used to do four jobs in one call: write the article, rewrite the
relationship list, judge which facts were redundant, and propose spin-offs. A
24B local model asked for all four at once did the destructive one worst. One
run retired 90 of a protagonist's 101 facts, keeping almost nothing past
chapter 5, and that included the single fact the article most needed.

So the judging happens here instead, and it is built the other way round:

- Candidates come from the MECHANICAL detector first (extraction.find_duplicate
  _facts), which compares statements in Python and never invents a pairing. The
  model is never handed "here are 101 facts, pick the redundant ones".
- Each candidate group gets ONE small, focused call asking a single question
  about two-to-a-handful of statements. That is a question a small model can
  actually answer.
- The answer is never applied. Confirmed groups and debatable ones alike become
  Queue proposals; the author rules. A model that says "not sure" downgrades
  the card to debatable rather than deciding.
- Anything the model refuses, mis-answers, or times out on stays a proposal
  too. There is no path from this pass to a retired fact without a ruling.
"""
import json
import re
import sqlite3

from . import ai, budget, call as call_mod, db, extraction, profiles
from . import authority as authority_mod

JUDGE_PROMPT = """Two or more statements from an author's story wiki have been
flagged by a text comparison as possibly saying the SAME thing about the same
character. Decide whether they genuinely do.

Respond with ONLY a JSON object:
{{"same": true|false, "confident": true|false, "keep": <id>, "why": "<one short sentence>"}}

"same" is true ONLY if the statements record the same fact about the same
moment, so that keeping one loses nothing. Set it to false when any statement
adds a detail, a number, a name, a consequence, or a different point in time
that the others do not carry. Two things that merely concern the same topic are
NOT the same fact. A later development is NOT a duplicate of an earlier one.

"confident" is false whenever you had to weigh it up. Say so honestly: an
unconfident answer is sent to the author to rule on instead of being trusted,
and that is the correct outcome for a genuinely borderline pair.

"keep" is the id of the wording to keep: the most specific and complete one.

STATEMENTS:
{statements}
"""


def _judge(con, run_id, group, model, overridden):
    """One focused ruling on one mechanically-detected group. Returns
    (same, confident, keep_id, why). Any failure reads as 'unsure', which
    routes the group to the author rather than resolving it."""
    lines = "\n".join(f"[{i}] {group['statements'][i]}" for i in group["members"])
    try:
        # THROUGH THE MATRIX, since 2026-09-05. `dedup-judge` floors at
        # STRICT in `matrix.CALLS` because it merges facts and loses work -
        # and that floor had never once been applied, because this call
        # resolved nothing. `call.ask` writes the ledger itself.
        data, _res, _usage = call_mod.ask(
            con, "dedup-judge", JUDGE_PROMPT.format(statements=lines),
            timeout=180, model=model, run_id=run_id,
            profile=profiles.active(con, group["world_id"]))
    except (ai.ClaudeError, call_mod.CallRefused, ValueError, TypeError):
        return False, False, group["keeper"], "the judge call failed"
    if not isinstance(data, dict):
        return False, False, group["keeper"], "the judge did not answer in the contract"
    keep = data.get("keep")
    if not isinstance(keep, int) or keep not in group["members"]:
        keep = group["keeper"]
    return (bool(data.get("same")), bool(data.get("confident")), keep,
            (data.get("why") or "").strip()[:200])


RELS_PROMPT = """Consolidate ONE character's relationship list for an author's story
wiki. This is the only thing you are doing: do not judge facts, do not write prose.

Respond with ONLY a JSON object:
{{"relationships": [
  {{"with": "<the other entity's name, exactly as listed below>",
    "type": "ally|family|rival|romantic|enemy|other",
    "note": "<optional 3-6 word qualifier, e.g. 'formerly enemy', 'one-sided'>",
    "direction": "mutual|outgoing|incoming",
    "overview": "<ONE broad sentence summarising the two's relationship>"}}
]}}

Output the FINAL list, replacing the accumulated one. ONE entry per other
entity: pick the type describing the current state and put history or nuance in
the note. Omit incidental single-scene contacts entirely.

A relationship joins two entities OF THE SAME KIND: a character to characters, a
faction to factions, a place to places. What this entity does with a skill, a
place or an idea is a FACT about it, not a relationship, and belongs nowhere in
this list. Only the names listed below are eligible. direction says who
drives it: "outgoing" = {name} directs it at the other, "incoming" = the other
directs it at {name}. Most are mutual; direct only clear cases.

ENTITY: {name}

KNOWN ENTITIES (use these names exactly):
{others}

RECORDED FACTS:
{facts}
"""

SPINOFF_PROMPT = """Look at ONE character's recorded facts and decide whether any of
them describe a DISTINCT thing that has accumulated enough material to deserve
its own wiki article: a split-off identity, an organisation they founded, a plan
or deal that became its own subject, an ability that grew into lore.

Respond with ONLY a JSON object:
{{"spinoff_articles": [
  {{"name": "<the distinct thing's name>",
    "type": "character|location|faction|concept|item",
    "aliases": [], "summary": "<one blunt sentence>",
    "reason": "<one sentence: why this deserves its own article>",
    "fact_ids": [<ids of the facts below that belong to it, not to {name}>]}}
]}}

Be conservative. MOST entities need none, and an empty list is the right answer
far more often than not. Never propose something already in the known list. The
author approves or rejects every proposal, so propose only what you would
defend.

ENTITY: {name}

ALREADY EXISTS (never propose these):
{others}

RECORDED FACTS:
{facts}
"""


def _fact_lines(con, entity_id):
    """Every fact this entity holds, for a call that must reason over all of
    them.

    UNRULED ROWS INCLUDED, and marked. A refine writes its findings
    `provisional` -- that is `intake`'s promise -- so a canon-only list hides
    exactly the material a fresh run just produced, which is the material most
    likely to show that a split-off deserves its own article. The mark matters
    as much as the inclusion: a claim nobody has checked is weaker evidence
    than one he has approved, and the model is told which is which.
    """
    return "\n".join(
        f"- [id {r['id']}] (Ch {r['ordinal'] or '?'})"
        f"{' [unruled]' if r['status'] == 'provisional' else ''} {r['statement']}"
        for r in con.execute(
            "SELECT f.id, f.statement, f.status, c.ordinal FROM facts f "
            "LEFT JOIN chapters c ON f.chapter_id=c.id "
            "WHERE f.entity_id=? AND f.status IN ('canon','provisional') "
            "ORDER BY c.ordinal", (entity_id,)).fetchall()) or "- none recorded"


def _other_names(con, world_id, entity_id, same_type_only=False):
    """Names the model may use. For relationships this is same-type only, so
    the eligible list cannot contradict the rule the prompt states."""
    sql = ("SELECT name FROM entities WHERE world_id=? AND id!=? AND "
           "status != 'obsolete'")
    args = [world_id, entity_id]
    if same_type_only:
        sql += " AND type = (SELECT type FROM entities WHERE id=?)"
        args.append(entity_id)
    return "\n".join(f"- {r['name']}" for r in
                     con.execute(sql + " ORDER BY name", args)) or "- none"


def named_in_facts(con, world_id: int, entity_id: int) -> dict:
    """Other entities this one's canon facts actually name, and how often.

    Mechanical, and the candidate list the model should be answering about
    rather than recalling from scratch. It is also the check that caught the
    real hole: sixteen of Utarou's facts name Julia and there was no
    relationship row between them at all."""
    from . import pages
    lmap = pages.link_map(con, world_id)
    text = " ".join(
        r["statement"] for r in con.execute(
            "SELECT statement FROM facts WHERE entity_id=? AND status='canon'",
            (entity_id,))).lower()
    my_type = con.execute("SELECT type FROM entities WHERE id=?",
                          (entity_id,)).fetchone()
    my_type = my_type["type"] if my_type else None
    counts: dict[int, int] = {}
    for name, other in {**lmap["exact"], **lmap["lowered"]}.items():
        if other == entity_id or len(name) < 3:
            continue
        # Same type only. Feeding a character every noun its facts mention
        # produced fifty "relationships", twenty-nine of them with skills,
        # places and concepts including the world he lives in.
        row = con.execute("SELECT type FROM entities WHERE id=?", (other,)).fetchone()
        if not row or row["type"] != my_type:
            continue
        n = text.count(name.lower())
        if n:
            counts[other] = max(counts.get(other, 0), n)
    return counts


def rebuild_relationships(con, run_id, e, model, overridden) -> int:
    """One focused call: the consolidated relationship list.

    It used to DELETE every ai-authored row and re-insert whatever came back,
    so a relationship the model simply failed to mention was destroyed. That
    silently removed the most important connection in a protagonist's story
    while sixteen of his facts still described it. Now an omission is only
    allowed to remove a row when NOTHING in the record supports it: a row whose
    counterpart the facts still name is kept, because a model forgetting
    something is not evidence that it is not there."""
    entity_id, world_id = e["id"], e["world_id"]
    supported = named_in_facts(con, world_id, entity_id)
    names = {r["id"]: r["name"] for r in con.execute(
        "SELECT id, name FROM entities WHERE world_id=?", (world_id,))}
    cues = "\n".join(
        f"- {names[o]} (named in {n} of the facts below)"
        for o, n in sorted(supported.items(), key=lambda kv: -kv[1])
        if o in names) or "- none"
    prompt = RELS_PROMPT.format(
        name=e["name"],
        others=_other_names(con, world_id, entity_id, same_type_only=True),
        facts=_fact_lines(con, entity_id)) + (
        "\n\nTHESE ENTITIES ARE NAMED IN THE FACTS ABOVE. Account for each one: "
        "give it an entry, or leave it out only because the contact really is "
        "incidental.\n" + cues + "\n")
    try:
        data, _res, _usage = call_mod.ask(
            con, "consolidate-rels", prompt, model=model, run_id=run_id,
            profile=profiles.active(con, world_id))
    except (ai.ClaudeError, call_mod.CallRefused, ValueError, TypeError):
        return 0
    rels = data.get("relationships") if isinstance(data, dict) else None
    if not isinstance(rels, list):
        return 0
    latest = con.execute(
        "SELECT MAX(c.ordinal) o FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (world_id,)).fetchone()["o"]
    # Drop only the ai rows this reply replaces or the record no longer
    # supports. A row the model omitted whose counterpart the facts still name
    # stays: that omission is a lapse, not evidence.
    returned: set = set()
    for r in rels:
        if isinstance(r, dict):
            other = extraction.find_entity(con, world_id, (r.get("with") or "").strip())
            if other is not None:
                returned.add(other)
    kept = 0
    for row in con.execute(
        "SELECT id, entity_a, entity_b FROM relationships "
        "WHERE (entity_a=? OR entity_b=?) AND authority='ai'",
            (entity_id, entity_id)).fetchall():
        other = row["entity_b"] if row["entity_a"] == entity_id else row["entity_a"]
        if other in returned or other not in supported:
            con.execute("DELETE FROM relationships WHERE id=?", (row["id"],))
        else:
            kept += 1
    seen: set = set()
    made = 0
    for r in rels:
        if not isinstance(r, dict):
            continue
        other = extraction.find_entity(con, world_id, (r.get("with") or "").strip())
        if other is None or other == entity_id:
            continue
        if not extraction.same_type(con, entity_id, other):
            continue        # a character relates to characters, not to skills
        pair = (min(entity_id, other), max(entity_id, other))
        if pair in seen or con.execute(
                "SELECT 1 FROM relationships WHERE entity_a=? AND entity_b=?",
                pair).fetchone():
            continue
        seen.add(pair)
        direction = (r.get("direction") or "").strip().lower()
        directed_from = (entity_id if direction == "outgoing"
                         else other if direction == "incoming" else None)
        overview = (r.get("overview") or "").strip()
        rtype, leftover = extraction.normalize_rel_type(r.get("type", "other"))
        note = (r.get("note") or "").strip() or leftover
        con.execute(
            "INSERT INTO relationships (entity_a, entity_b, type, note, "
            "directed_from, overview, as_of_chapter) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*pair, rtype, note, directed_from, overview,
             latest if overview else None))
        made += 1
    con.commit()
    return made


def propose_spinoffs(con, run_id, e, model, overridden) -> int:
    """One focused call: distinct things that deserve their own article. Every
    one lands in the Queue as a pending entity for the author to approve."""
    entity_id, world_id = e["id"], e["world_id"]
    # The ids it may cite must match the ids it was SHOWN, or every fact it
    # names from the new material is silently discarded.
    valid = {r["id"] for r in con.execute(
        "SELECT id FROM facts WHERE entity_id=? AND "
        "status IN ('canon','provisional')", (entity_id,))}
    prompt = SPINOFF_PROMPT.format(name=e["name"],
                                   others=_other_names(con, world_id, entity_id),
                                   facts=_fact_lines(con, entity_id))
    try:
        data, _res, _usage = call_mod.ask(
            con, "consolidate-spinoff", prompt, model=model, run_id=run_id,
            profile=profiles.active(con, world_id))
    except (ai.ClaudeError, call_mod.CallRefused, ValueError, TypeError):
        return 0
    filed = 0
    for sp in (data.get("spinoff_articles") if isinstance(data, dict) else None) or []:
        if not isinstance(sp, dict):
            continue
        name = (sp.get("name") or "").strip()
        if not name or extraction.find_entity(con, world_id, name) is not None:
            continue
        if extraction._tombstoned(con, world_id, "entity", name):
            continue
        etype = sp.get("type") if sp.get("type") in (
            "character", "species", "location", "faction", "concept",
            "item") else "concept"
        cur = con.execute(
            "INSERT INTO entities (world_id, type, name, status, summary) "
            "VALUES (?, ?, ?, 'provisional', ?)",
            (world_id, etype, name, (sp.get("summary") or "").strip()))
        sid = cur.lastrowid
        for a in sp.get("aliases") or []:
            if isinstance(a, str) and a.strip():
                con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias) "
                            "VALUES (?, ?)", (sid, a.strip()))
        fact_ids = [i for i in (sp.get("fact_ids") or [])
                    if isinstance(i, int) and i in valid]
        con.execute(
            "INSERT OR REPLACE INTO spinoff_proposals (entity_id, source_entity_id, "
            "reason, fact_ids) VALUES (?, ?, ?, ?)",
            (sid, entity_id, (sp.get("reason") or "").strip(), json.dumps(fact_ids)))
        filed += 1
    con.commit()
    return filed


CLARIFY_PROMPT = """Rewrite ONE recorded fact from an author's story wiki so it says
the same thing more clearly. You are editing wording only.

Respond with ONLY a JSON object:
{{"clearer": "<the rewritten fact>", "changed": true|false}}

Add NOTHING. Do not supply a cause, a motive, a number, a name or an outcome
that the original does not already contain: if the original is vague about
something, the rewrite is vague about the same thing. You are making the
sentence easier to read, not filling in what is missing.

Say who it is about by name rather than "he" or "she". Keep it one blunt
declarative sentence. No em-dashes. If you cannot improve it without inventing
something, set changed to false and return the original.

ENTITY: {name} ({etype})
{chapter}WHY IT WAS FLAGGED: {why}

THE FACT:
{statement}
"""

_HEDGE = re.compile(r"\b(?:some|something|someone|somehow|apparently|seems?|"
                    r"may have|might have|possibly|unclear|various|certain)\b", re.I)
_PRONOUN_START = re.compile(r"^\s*(?:he|she|it|they|his|her|their|its)\b", re.I)
# Bounded so one click cannot turn into a hundred calls on a big entity.
CLARIFY_CAP = 15


def _vague(statement: str, name: str) -> str | None:
    """Mechanical reasons a fact reads badly. Candidates come from here, never
    from asking a model to survey the record."""
    s = (statement or "").strip()
    if not s:
        return None
    if _PRONOUN_START.match(s) and name.lower() not in s.lower():
        return "it starts with a pronoun and never names the entity"
    if len(s) < 45:
        return "it is very short and may be missing its context"
    if _HEDGE.search(s):
        return "it hedges instead of saying what is recorded"
    return None


def clarify_facts(con, run_id, e, model, overridden, note=lambda m: None) -> dict:
    """Propose clearer wording for facts that mechanically read badly. Every
    rewrite is a Queue proposal showing old against new: nothing is applied,
    because this is the author's record being reworded and a model that
    'clarifies' by inventing a cause is the failure mode to fear."""
    entity_id, world_id = e["id"], e["world_id"]
    rows = con.execute(
        "SELECT f.id, f.statement, c.ordinal FROM facts f "
        "LEFT JOIN chapters c ON f.chapter_id = c.id "
        "WHERE f.entity_id=? AND f.status='canon' AND f.authority='ai' "
        "AND f.curated=0 ORDER BY f.id", (entity_id,)).fetchall()
    candidates = [(r, _vague(r["statement"], e["name"])) for r in rows]
    candidates = [(r, why) for r, why in candidates if why]
    if not candidates:
        return {"clarify_candidates": 0, "clarified": 0, "clarify_skipped": 0}
    over = max(0, len(candidates) - CLARIFY_CAP)
    if over:
        note(f"{len(candidates)} fact(s) read badly; asking about the first "
             f"{CLARIFY_CAP} this time, {over} left for the next run.")
    filed = 0
    for r, why in candidates[:CLARIFY_CAP]:
        # A proposal already waiting keeps its place in the Queue.
        if con.execute("SELECT 1 FROM proposals WHERE target_kind='fact' AND "
                       "action='update' AND status='pending' AND target_id=?",
                       (r["id"],)).fetchone():
            continue
        prompt = CLARIFY_PROMPT.format(
            name=e["name"], etype=e["type"] if "type" in r.keys() or True else "",
            chapter=f"CHAPTER: {r['ordinal']}\n" if r["ordinal"] else "",
            why=why, statement=r["statement"])
        try:
            data, _res, _usage = call_mod.ask(
                con, "clarify-fact", prompt, timeout=180, model=model,
                run_id=run_id, profile=profiles.active(con, world_id))
        except (ai.ClaudeError, call_mod.CallRefused, ValueError, TypeError):
            continue
        if not isinstance(data, dict) or not data.get("changed"):
            continue
        clearer = (data.get("clearer") or "").strip()
        if not clearer or clearer == r["statement"].strip():
            continue
        authority_mod.propose(con, world_id, "fact", r["id"], "update",
                              proposed=clearer,
                              reason=f"clearer wording proposed: {why}",
                              run_id=run_id)
        filed += 1
    con.commit()
    return {"clarify_candidates": len(candidates), "clarified": filed,
            "clarify_skipped": over}


def is_hole(mentions: int, facts: int) -> bool:
    """Is this chapter genuinely under-extracted for this entity?

    Deliberately strict. A first cut at '8 mentions and at most 1 fact' raised
    twenty flags on one protagonist, most of them chapters he is merely present
    in, and drowned the two that mattered. Nothing extracted at all is the
    strong signal; one fact only counts as a hole when he is all over the
    chapter."""
    if facts == 0:
        return mentions >= 8
    return facts <= 1 and mentions >= 20


def extraction_holes(con, e, note=lambda m: None) -> int:
    """Chapters where this entity is all over the text and almost nothing was
    extracted. Found by hand once: Ch 8 mentioned Utarou 25 times, as often as
    Ch 7, and produced ZERO facts, so the article had a visible hole that no
    amount of better writing could fill. Flags, so a targeted re-scan is the
    author's call."""
    raised = 0
    for r in con.execute(
        "SELECT c.id, c.ordinal, c.title, m.count, "
        "  (SELECT COUNT(*) FROM facts f WHERE f.entity_id=m.entity_id "
        "   AND f.chapter_id=c.id AND f.status='canon') AS facts "
        "FROM mentions m JOIN chapters c ON m.chapter_id=c.id "
        "WHERE m.entity_id=? ORDER BY c.ordinal", (e["id"],)).fetchall():
        if not is_hole(r["count"], r["facts"]):
            continue
        # Deduped on the CHAPTER, not on the sentence. Keying on the text meant
        # a chapter that went from 0 facts to 1 read as a different flag and
        # got raised a second time, which is how one entity collected twenty.
        if con.execute(
            "SELECT 1 FROM flags WHERE kind='extraction' AND status='open' "
            "AND entity_id=? AND detail LIKE ?",
                (e["id"], f"Ch {r['ordinal']} (%")).fetchone():
            continue
        con.execute(
            "INSERT INTO flags (kind, detail, entity_id, world_id) "
            "VALUES ('extraction', ?, ?, ?)",
            (f"Ch {r['ordinal']} ({r['title'] or 'untitled'}) mentions "
             f"{e['name']} {r['count']} times but only {r['facts']} fact(s) "
             f"were extracted from it. The article will have a hole there. "
             f"Re-scan that chapter.", e["id"], e["world_id"]))
        raised += 1
    con.commit()
    return raised


def stale_chapters(con, e) -> int:
    """Chapters whose manuscript text has CHANGED since it was last read.

    The other half of what this button is for: a record can be wrong because
    the database was manipulated, or because the author rewrote the chapter
    underneath it. content_hash against last_extracted_hash says exactly which
    chapters moved, so the facts taken from them are suspect and the entity's
    article is written on sand. Flagged, not re-scanned: a re-scan costs real
    tokens and is the author's call."""
    raised = 0
    for r in con.execute(
        "SELECT c.ordinal, c.title FROM chapters c "
        "JOIN mentions m ON m.chapter_id = c.id WHERE m.entity_id = ? "
        "AND c.content_hash IS NOT NULL AND c.last_extracted_hash IS NOT NULL "
        "AND c.content_hash != c.last_extracted_hash ORDER BY c.ordinal",
            (e["id"],)).fetchall():
        detail = (f"Ch {r['ordinal']} ({r['title'] or 'untitled'}) has been "
                  f"rewritten since it was last read, so {e['name']}'s facts "
                  f"from it may no longer match the manuscript. Re-scan that "
                  f"chapter, then sort this entity out again.")
        if con.execute("SELECT 1 FROM flags WHERE world_id=? AND kind='stale-source' "
                       "AND detail=? AND status='open'",
                       (e["world_id"], detail)).fetchone():
            continue
        con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) "
                    "VALUES ('stale-source', ?, ?, ?)",
                    (detail, e["id"], e["world_id"]))
        raised += 1
    con.commit()
    return raised


def prune_orphans(con, world_id: int) -> int:
    """Wreckage a split, merge or delete leaves behind: digests and spin-off
    proposals pointing at entities or chapters that are gone."""
    n = 0
    for sql in (
        "DELETE FROM scene_digests WHERE entity_id NOT IN (SELECT id FROM entities)",
        "DELETE FROM scene_digests WHERE chapter_id NOT IN (SELECT id FROM chapters)",
        "DELETE FROM fact_digests WHERE entity_id NOT IN (SELECT id FROM entities)",
        "DELETE FROM spinoff_proposals WHERE entity_id NOT IN (SELECT id FROM entities)",
        "DELETE FROM spinoff_proposals WHERE source_entity_id NOT IN "
        "(SELECT id FROM entities)",
        "DELETE FROM dedup_ok WHERE fact_a NOT IN (SELECT id FROM facts) "
        "OR fact_b NOT IN (SELECT id FROM facts)",
    ):
        n += con.execute(sql).rowcount or 0
    con.commit()
    return n


def sort_out_entity(con: sqlite3.Connection, run_id: int | None, entity_id: int,
                    model: str, overridden: bool = False, progress=None,
                    ask: bool = True) -> dict:
    """The one-click cleanup for a single entity: everything mechanically
    checkable about its record, in one pass, applying nothing that needs a
    judgement.

    ask=False drops the steps that cost an LLM call, so the world-wide sweep
    can run this over every entity for free. The per-entity button runs with
    ask=True, which adds the duplicate judge and the wording proposals."""
    def note(msg: str) -> None:
        if progress:
            progress(msg)

    e = con.execute("SELECT id, name, world_id, type FROM entities WHERE id=?",
                    (entity_id,)).fetchone()
    if e is None:
        return {}
    stats = consolidate_entity(con, run_id, entity_id, model, overridden,
                               progress, ask=ask)
    if ask:
        stats.update(clarify_facts(con, run_id, e, model, overridden, note))
    else:
        stats.update({"clarify_candidates": 0, "clarified": 0, "clarify_skipped": 0})
    stats["stale_chapters"] = stale_chapters(con, e)
    if stats["stale_chapters"]:
        note(f"{stats['stale_chapters']} chapter(s) were rewritten since they "
             f"were last read; {e['name']}'s facts from them may be out of date.")
    stats["extraction_holes"] = extraction_holes(con, e, note)
    if stats["extraction_holes"]:
        note(f"{stats['extraction_holes']} chapter(s) mention {e['name']} heavily "
             f"but recorded almost nothing. Flagged for a re-scan.")
    stats["cross_type_rels"] = extraction.prune_cross_type_relationships(
        con, e["world_id"])
    if stats["cross_type_rels"]:
        note(f"{stats['cross_type_rels']} relationship(s) joined ends their "
             f"type cannot join and were refiled as plain connections.")
    stats["orphans"] = prune_orphans(con, e["world_id"])
    return stats


def consolidate_entity(con: sqlite3.Connection, run_id: int | None, entity_id: int,
                       model: str, overridden: bool = False,
                       progress=None, ask: bool = True) -> dict:
    """Judge one entity's record. Files Queue proposals and applies nothing.
    Returns {'candidates', 'duplicates', 'debatable', 'distinct', 'calls'}."""
    def note(msg: str) -> None:
        if progress:
            progress(msg)

    e = con.execute("SELECT id, name, world_id, type FROM entities WHERE id=?",
                    (entity_id,)).fetchone()
    if e is None:
        return {"candidates": 0, "duplicates": 0, "debatable": 0,
                "distinct": 0, "calls": 0, "relationships": 0, "spinoffs": 0}
    world_id = e["world_id"]
    n_facts = con.execute(
        "SELECT COUNT(*) n FROM facts WHERE entity_id=? AND "
        "status IN ('canon','provisional')", (entity_id,)).fetchone()["n"]
    note(f"Comparing {e['name']}'s {n_facts} facts in Python; no model sees "
         "the whole list.")
    # UNRULED FACTS ARE JUDGED TOO, and this is the whole job.
    #
    # The duplicate judge read `status='canon'` only, so a refine that had just
    # written ninety PROVISIONAL facts -- which is what `intake` writes, at
    # every insert -- was judged as though none of them existed. Measured on
    # his run 11: 90 new facts, and the judge saw none of them against the 138
    # canon ones they restate. His report: "repeating facts that already exist
    # ... not properly judging and combining them itself before suggesting
    # them."
    #
    # Safe by construction: this function FILES PROPOSALS AND APPLIES NOTHING,
    # so including an unruled row can only ever put a ruling in front of him --
    # which is the one thing that was missing.
    groups = [g for g in extraction.find_duplicate_facts(
        con, [entity_id], include_unruled=True)]
    if not groups:
        note("No statement pairs look alike; nothing to rule on there.")
        stats = {"candidates": 0, "duplicates": 0, "debatable": 0, "distinct": 0,
                 "calls": 0, "relationships": 0, "spinoffs": 0}
        if ask:
            stats["relationships"] = rebuild_relationships(con, run_id, e, model, overridden)
            stats["spinoffs"] = propose_spinoffs(con, run_id, e, model, overridden)
            stats["calls"] = 2
        return stats
    note(f"{len(groups)} candidate group(s) found. Each gets its own small "
         f"call; the author rules on every one.")

    stats = {"candidates": len(groups), "duplicates": 0, "debatable": 0,
             "distinct": 0, "calls": 0, "relationships": 0, "spinoffs": 0}
    for g in groups:
        g["world_id"] = world_id
        # A group already waiting in the Queue keeps its card: re-filing would
        # reset the author's place and report old work as new.
        q = ",".join("?" * len(g["members"]))
        if con.execute(
            f"SELECT 1 FROM proposals WHERE target_kind='fact' AND action='dedup' "
            f"AND status='pending' AND target_id IN ({q})", g["members"]).fetchone():
            continue
        if not ask:
            # No call: file the mechanical finding as it stands, which is what
            # the world-wide sweep has always done.
            authority_mod.propose(
                con, world_id, "fact", g["keeper"], "dedup",
                proposed=",".join(str(i) for i in g["members"]),
                reason=f"mechanical duplicate ({int(g['score'] * 100)}% text match)",
                run_id=run_id)
            stats["duplicates"] += 1
            continue
        same, confident, keep, why = _judge(con, run_id, g, model, overridden)
        stats["calls"] += 1
        if same and confident:
            stats["duplicates"] += 1
            reason = (f"duplicate: {why}" if why else
                      "the judge found these say the same thing")
        elif same:
            stats["debatable"] += 1
            reason = ("DEBATABLE, the judge was unsure these are the same: "
                      + (why or "no reason given"))
        else:
            # Told apart: record the ruling through the same memory the
            # author's own rulings use, so the next sweep does not re-ask, and
            # file nothing. This is the answer for most flagged pairs.
            stats["distinct"] += 1
            authority_mod.remember_coexist(con, g["members"])
            continue
        authority_mod.propose(
            con, world_id, "fact", keep, "dedup",
            proposed=",".join(str(i) for i in g["members"]),
            reason=f"{reason} ({int(g['score'] * 100)}% text match)",
            run_id=run_id)
    con.commit()
    # The other two record jobs, each its own focused call rather than a
    # fourth thing bolted onto the article prompt.
    if ask:
        stats["relationships"] = rebuild_relationships(con, run_id, e, model, overridden)
        stats["calls"] += 1
        note(f"Relationship list consolidated: {stats['relationships']} row(s).")
        stats["spinoffs"] = propose_spinoffs(con, run_id, e, model, overridden)
        stats["calls"] += 1
    if stats["spinoffs"]:
        note(f"{stats['spinoffs']} spin-off article(s) proposed to the Queue.")
    note(f"Done: {stats['duplicates']} confirmed duplicate group(s) and "
         f"{stats['debatable']} debatable one(s) filed to the Queue; "
         f"{stats['distinct']} group(s) judged genuinely distinct and remembered. "
         f"Nothing was retired.")
    return stats
