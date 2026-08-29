"""Reader model, chapter pages, timeline, search, recent changes, settings,
and static export."""
import html as html_mod
import json
import re
import time
from urllib.parse import quote, quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import (ai, asof, budget, db, diagnostics, housekeeping, ingest,
                mentions, pages, reader, snapshots, updater, web)
from .. import search as search_mod
from ..web import db_conn, get_or_404, jinja_env, portrait_file, render

router = APIRouter()


@router.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    return render(request, "help.html")


@router.get("/world/{world_id}/stats", response_class=HTMLResponse)
def stats_page(request: Request, world_id: int):
    """Writing stats from already-indexed data: words per chapter, cast
    growth over the reading order, and screen-time share from mentions."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        order = mentions.reading_order(con, world_id)
        pos = {cid: i for i, cid in enumerate(order)}
        chapters = {r["id"]: dict(r) for r in con.execute(
            "SELECT c.id, c.ordinal, c.title, LENGTH(c.text) AS chars, "
            "w.title AS work_title, s.name AS story_name "
            "FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
            (world_id,)).fetchall()}
        ordered = [chapters[cid] for cid in order if cid in chapters]
        for ch in ordered:
            ch["words"] = (ch["chars"] or 0) // 6
        max_words = max((ch["words"] for ch in ordered), default=0) or 1
        # Cast growth: how many entities have appeared by each point.
        first_pos: dict[int, int] = {}
        for r in con.execute(
            "SELECT m.entity_id, m.chapter_id FROM mentions m "
            "JOIN entities e ON m.entity_id=e.id WHERE e.world_id=? "
            "AND e.status IN ('active','dormant')", (world_id,)).fetchall():
            p = pos.get(r["chapter_id"])
            if p is not None and (r["entity_id"] not in first_pos
                                  or p < first_pos[r["entity_id"]]):
                first_pos[r["entity_id"]] = p
        new_at = [0] * len(ordered)
        for p in first_pos.values():
            if p < len(new_at):
                new_at[p] += 1
        running = 0
        for i, ch in enumerate(ordered):
            running += new_at[i]
            ch["cast"] = running
            ch["new_cast"] = new_at[i]
        max_cast = ordered[-1]["cast"] if ordered else 1
        # Screen time: share of all mentions.
        top = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type, COALESCE(SUM(m.count),0) AS n "
            "FROM entities e LEFT JOIN mentions m ON m.entity_id=e.id "
            "WHERE e.world_id=? AND e.status IN ('active','dormant') "
            "GROUP BY e.id ORDER BY n DESC LIMIT 25", (world_id,)).fetchall()]
        total_mentions = sum(t["n"] for t in top) or 1
        max_top = top[0]["n"] if top and top[0]["n"] else 1
        totals = {
            "words": sum(ch["words"] for ch in ordered),
            "chapters": len(ordered),
            "entities": con.execute(
                "SELECT COUNT(*) n FROM entities WHERE world_id=? "
                "AND status IN ('active','dormant')", (world_id,)).fetchone()["n"],
            "facts": con.execute(
                "SELECT COUNT(*) n FROM facts f JOIN entities e ON f.entity_id=e.id "
                "WHERE e.world_id=? AND f.status='canon'", (world_id,)).fetchone()["n"],
        }
    return render(request, "stats.html", world=dict(world), ordered=ordered,
                  max_words=max_words, max_cast=max_cast or 1, top=top,
                  total_mentions=total_mentions, max_top=max_top, totals=totals)


@router.get("/world/{world_id}/facts")
def facts_index(world_id: int):
    """The canon-facts browser lives on the Search page now."""
    return RedirectResponse(f"/world/{world_id}/search?facts=1", status_code=303)


# ---------- Search ----------

@router.get("/world/{world_id}/search", response_class=HTMLResponse)
def search_page(request: Request, world_id: int, q: str = "", ask: str = "",
                do: str = "", facts: int = 0):
    from .. import ask as ask_mod
    # One bar, two buttons: "Ask the wiki" submits the same q with do=ask.
    if do == "ask" and q.strip() and not ask.strip():
        ask, q = q, ""
    ask_result = None
    fact_rows = []
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        allowed = asof_state["allowed"] if asof_state else None
        results = search_mod.search(con, world_id, q, allowed=allowed)
        if asof_state and q.strip():
            visible = asof.visible_entities(con, world_id, asof_state["allowed"])
            results["entities"] = [e for e in results["entities"]
                                   if e["id"] in visible]
            # Summaries are written from the full corpus: spoilers.
            for e in results["entities"]:
                e["summary"] = ""
            results["facts"] = [f for f in results["facts"]
                                if f["entity_id"] in visible]
        # Ask-the-wiki: full-corpus evidence, so keep it out of as-of mode
        # (a capped audience view must not leak later chapters).
        if ask.strip() and not asof_state:
            ask_result = ask_mod.ask(con, world_id, ask)
        # The "show all facts" switch: same canon-only filter as the Stats
        # tile, so the count on the switch always matches the tile.
        facts_total = con.execute(
            "SELECT COUNT(*) n FROM facts f JOIN entities e ON f.entity_id=e.id "
            "WHERE e.world_id=? AND f.status='canon'", (world_id,)).fetchone()["n"]
        fx_ents, fx_chaps = {}, {}
        if facts:
            fact_rows = [dict(r) for r in con.execute(
                "SELECT f.id, f.statement, f.created_at, f.chapter_id, "
                "f.authority, c.ordinal ch_ordinal, c.title ch_title, "
                "w2.title work_title, s2.timeline tl, e.id entity_id, "
                "e.name entity_name, e.type entity_type "
                "FROM facts f JOIN entities e ON f.entity_id=e.id "
                "LEFT JOIN chapters c ON f.chapter_id=c.id "
                "LEFT JOIN works w2 ON c.work_id=w2.id "
                "LEFT JOIN stories s2 ON w2.story_id=s2.id "
                "WHERE e.world_id=? AND f.status='canon' "
                "ORDER BY e.name COLLATE NOCASE, f.id", (world_id,)).fetchall()]
            if asof_state:
                fact_rows = [r for r in fact_rows
                             if r["chapter_id"] in asof_state["allowed"]]
            for r in fact_rows:
                r["source_label"], r["source_key"] = web.fact_source(r)
            # name -> id maps for the drawer's type-aheads.
            fx_ents = {r["name"]: r["id"] for r in con.execute(
                "SELECT id, name FROM entities WHERE world_id=? "
                "AND status IN ('active','dormant') "
                "ORDER BY name COLLATE NOCASE", (world_id,)).fetchall()}
            fx_chaps = web.chapter_labels(con, world_id)
    n = sum(len(v) for v in results.values())
    return render(request, "search.html", world=dict(world), q=q,
                  results=results, n=n, asof=asof_state,
                  ask_q=ask, ask_result=ask_result,
                  facts_open=bool(facts), facts_total=facts_total,
                  fact_rows=fact_rows, fx_ents=fx_ents, fx_chaps=fx_chaps)


@router.get("/world/{world_id}/switcher.json")
def switcher_data(request: Request, world_id: int):
    """Everything the Ctrl+K quick switcher can jump to: entities (with
    aliases as hidden match text), groups, and chapters. As-of aware."""
    from fastapi.responses import JSONResponse
    with db_conn() as con:
        asof_state = asof.get(request, con, world_id)
        items = []
        ents = con.execute(
            "SELECT id, name, type, status FROM entities WHERE world_id=? "
            "AND status IN ('active','dormant') ORDER BY name COLLATE NOCASE",
            (world_id,)).fetchall()
        visible = (asof.visible_entities(con, world_id, asof_state["allowed"])
                   if asof_state else None)
        alias_map: dict[int, list[str]] = {}
        for r in con.execute(
            "SELECT a.entity_id, a.alias FROM aliases a "
            "JOIN entities e ON a.entity_id=e.id WHERE e.world_id=?",
            (world_id,)).fetchall():
            alias_map.setdefault(r["entity_id"], []).append(r["alias"])
        for e in ents:
            if visible is not None and e["id"] not in visible:
                continue
            items.append({"name": e["name"], "kind": e["type"],
                          "extra": " ".join(alias_map.get(e["id"], [])),
                          "url": f"/world/{world_id}/entity/{e['id']}"})
        for g in con.execute(
            "SELECT id, name FROM groups WHERE world_id=? AND status='active' "
            "ORDER BY name COLLATE NOCASE", (world_id,)).fetchall():
            items.append({"name": g["name"], "kind": "group", "extra": "",
                          "url": f"/world/{world_id}/group/{g['id']}"})
        order = mentions.reading_order(con, world_id)
        allowed = asof_state["allowed"] if asof_state else None
        for cid in order:
            if allowed is not None and cid not in allowed:
                continue
            ch = con.execute(
                "SELECT c.id, c.ordinal, c.title FROM chapters c WHERE c.id=?",
                (cid,)).fetchone()
            if ch:
                items.append({"name": f"Ch {ch['ordinal']} · {ch['title'] or 'untitled'}",
                              "kind": "chapter", "extra": "",
                              "url": f"/world/{world_id}/chapter/{ch['id']}"})
    return JSONResponse({"items": items})


# ---------- Timeline ----------

# Event categories for the flat timeline: keyword heuristics in the same
# spirit as the fact appendix. First match wins; order is priority.
EVENT_CATEGORIES = [
    ("combat", "Combat & death", frozenset(
        "kill killed kills fight fights fighting battle battles attack attacks "
        "attacked ambush ambushed siege war defeated defeats defeat slain dies "
        "die died death dead destroys destroyed wounded executes executed "
        "beheaded slaughter massacre raid duel".split())),
    ("travel", "Travel & arrival", frozenset(
        # travelled as well as traveled: matched against the manuscript,
        # so an unlisted spelling is an event the timeline never sees.
        "arrive arrives arrived travels traveled travelled leave leaves "
        "departs departed "
        "escape escapes escaped return returns returned journey flees fled "
        "sails rides marches relocate relocates crash crashes lands".split())),
    ("politics", "Politics & power", frozenset(
        "king queen duke lord council treaty negotiate negotiates negotiations "
        "negotiating crown crowned crowns knight knighted funding petition "
        "petitions decree ruler alliance elected appointed appoints imprisoned "
        "imprisons trial banished tribute taxes oath".split())),
    ("romance", "Romance & family", frozenset(
        "marries married marriage wedding pregnant pregnancy love loves confess "
        "confesses kiss kisses birth born child children family harem wife "
        "husband daughter son adopts adopted".split())),
    ("discovery", "Discovery & lore", frozenset(
        "learns learned discovers discovered reveals revealed realizes realized "
        "finds found uncovers uncovered secret prophecy vision remembers "
        "recalls identifies identified studies studied observes tells "
        "explains explained".split())),
    ("plans", "Plans & schemes", frozenset(
        "plans planned proposes proposed declares declared decides decided "
        "scheme schemes plot plots agrees agreed orders ordered assigns "
        "assigned promises vows pitches demands offers refuses".split())),
]
_EVENT_WORD = re.compile(r"[a-z']+")


def _event_cat(desc: str) -> str:
    words = set(_EVENT_WORD.findall(desc.lower()))
    return next((key for key, _, kws in EVENT_CATEGORIES if words & kws), "other")


def _fmt_day(d) -> str | None:
    """'day 34 (+1.1mo)' — a story-clock value with a human-scale gloss."""
    if d is None:
        return None
    a = abs(d)
    if a < 45:
        rel = f"{d:+.0f}d"
    elif a < 365:
        rel = f"{d / 30:+.1f}mo"
    else:
        rel = f"{d / 365:+.1f}y"
    return f"day {d:g} ({rel})"


_OFFSET_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(minute|hour|day|week|month|year)s?\s*(?:earlier|before|ago|prior)",
    re.I)
_OFFSET_DAYS = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7,
                "month": 30, "year": 365}
# An ABSOLUTE day the text states outright ("Day 42", "day 3.5"). Unlike the
# offset markers above it needs no chapter to count back from, which is what
# lets a world with no chapter spine have a clock at all.
_DECLARED_RE = re.compile(r"\bday\s*[:#]?\s*(-?\d+(?:\.\d+)?)\b", re.I)


def _declared_day(text: str | None) -> float | None:
    """The absolute day an in-world date marker declares, or None."""
    m = _DECLARED_RE.search(text or "")
    return float(m.group(1)) if m else None


def _clock_back(world_id: int) -> RedirectResponse:
    return RedirectResponse(f"/world/{world_id}/timeline#storytime",
                            status_code=303)


@router.post("/world/{world_id}/storytime/chapter/{chapter_id}")
def storytime_chapter(world_id: int, chapter_id: int, day: str = Form(""),
                      action: str = Form("set")):
    """Set or clear one chapter's present. An author edit PINS the value
    (story_day_curated), so a re-clock treats it as an anchor and the LLM
    never overwrites it — the same contract as declaring it on the chapter
    page."""
    with db_conn() as con:
        if not con.execute(
            "SELECT 1 FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE c.id=? AND s.world_id=?",
                (chapter_id, world_id)).fetchone():
            return _clock_back(world_id)
        if action == "clear":
            con.execute("UPDATE chapters SET story_day=NULL, "
                        "story_day_curated=0 WHERE id=?", (chapter_id,))
        else:
            try:
                value = float(day)
            except ValueError:
                return _clock_back(world_id)
            con.execute("UPDATE chapters SET story_day=?, story_day_curated=1 "
                        "WHERE id=?", (value, chapter_id))
        con.commit()
    return _clock_back(world_id)


@router.post("/world/{world_id}/storytime/event/{event_id}")
def storytime_event(world_id: int, event_id: int, day: str = Form(""),
                    action: str = Form("set")):
    """Set or clear one event's day. Pins it the same way a chapter edit does."""
    with db_conn() as con:
        if not con.execute(
            "SELECT 1 FROM events ev JOIN stories s ON ev.story_id=s.id "
            "WHERE ev.id=? AND s.world_id=?", (event_id, world_id)).fetchone():
            return _clock_back(world_id)
        if action == "clear":
            con.execute("UPDATE events SET story_day=NULL, story_day_curated=0 "
                        "WHERE id=?", (event_id,))
        else:
            try:
                value = float(day)
            except ValueError:
                return _clock_back(world_id)
            con.execute("UPDATE events SET story_day=?, story_day_curated=1 "
                        "WHERE id=?", (value, event_id))
        con.commit()
    return _clock_back(world_id)


@router.post("/world/{world_id}/storytime/bulk")
def storytime_bulk(world_id: int, op: str = Form(...), start: str = Form(""),
                   end: str = Form(""), amount: str = Form("")):
    """Whole-range clock surgery, for when the story's shape changes rather
    than one date being wrong:
      shift   — move everything in [start, end] by ±amount days;
      anchor  — make `amount` the new day 0 (everything rebases around it,
                keeping the distances between things);
      scale   — multiply the gaps inside [start, end] by amount, pivoting on
                start, so a rushed stretch can breathe or a slow one tighten.
    Every touched value is pinned: this is an author ruling."""
    def num(s, default=None):
        try:
            return float(s)
        except ValueError:
            return default

    lo, hi, amt = num(start, float("-inf")), num(end, float("inf")), num(amount)
    if amt is None or (op == "scale" and amt <= 0):
        return _clock_back(world_id)
    with db_conn() as con:
        chapters = [dict(r) for r in con.execute(
            "SELECT c.id, c.story_day FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
            "AND c.story_day IS NOT NULL", (world_id,)).fetchall()]
        events = [dict(r) for r in con.execute(
            "SELECT ev.id, ev.story_day FROM events ev "
            "JOIN stories s ON ev.story_id=s.id WHERE s.world_id=? "
            "AND ev.story_day IS NOT NULL", (world_id,)).fetchall()]

        def moved(d: float) -> float | None:
            if op == "anchor":
                return d - amt          # every day rebases; nothing is skipped
            if not (lo <= d <= hi):
                return None
            if op == "shift":
                return d + amt
            if op == "scale":
                base = lo if lo != float("-inf") else min(
                    [c["story_day"] for c in chapters]
                    + [e["story_day"] for e in events], default=0.0)
                return base + (d - base) * amt
            return None

        n = 0
        for c in chapters:
            v = moved(c["story_day"])
            if v is not None:
                con.execute("UPDATE chapters SET story_day=?, story_day_curated=1 "
                            "WHERE id=?", (round(v, 4), c["id"]))
                n += 1
        for e in events:
            v = moved(e["story_day"])
            if v is not None:
                con.execute("UPDATE events SET story_day=?, story_day_curated=1 "
                            "WHERE id=?", (round(v, 4), e["id"]))
                n += 1
        con.commit()
    msg = {"shift": "shifted", "anchor": "rebased", "scale": "rescaled"}.get(op, "changed")
    return RedirectResponse(
        f"/world/{world_id}/timeline?msg={quote(f'{n} clock value(s) {msg}.')}"
        "#storytime", status_code=303)


@router.post("/world/{world_id}/storytime/from_dates")
def storytime_from_dates(world_id: int):
    """Clock every event whose own text declares an absolute day ("Day 42").
    Pure Python, no LLM, and no chapter spine required — this is the way into
    a notes-only world's timeline."""
    n = 0
    with db_conn() as con:
        for r in con.execute(
            "SELECT ev.id, ev.in_world_date FROM events ev "
            "JOIN stories s ON ev.story_id=s.id "
            "WHERE s.world_id=? AND ev.story_day IS NULL", (world_id,)).fetchall():
            day = _declared_day(r["in_world_date"])
            if day is not None:
                con.execute("UPDATE events SET story_day=? WHERE id=?",
                            (day, r["id"]))
                n += 1
        con.commit()
    msg = (f"{n} event(s) placed from their own declared dates."
           if n else "No events declare an absolute day (\"Day 42\") yet.")
    return RedirectResponse(
        f"/world/{world_id}/timeline?msg={quote(msg)}#storytime", status_code=303)


@router.post("/world/{world_id}/story/{story_id}/time_base")
def set_time_base(world_id: int, story_id: int, chapter_id: str = Form("")):
    """Anchor a story's relative time markers to a chapter's present.
    Empty selection reverts to the default (the story's first chapter)."""
    with db_conn() as con:
        if chapter_id.strip().isdigit():
            ok = con.execute(
                "SELECT 1 FROM chapters c JOIN works w ON c.work_id=w.id "
                "WHERE c.id=? AND w.story_id=?",
                (int(chapter_id), story_id)).fetchone()
            if ok:
                con.execute("UPDATE stories SET time_base_chapter=? WHERE id=?",
                            (int(chapter_id), story_id))
        else:
            con.execute("UPDATE stories SET time_base_chapter=NULL WHERE id=?",
                        (story_id,))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/timeline", status_code=303)


@router.post("/world/{world_id}/date_events")
def date_events(request: Request, world_id: int, model: str = Form(""),
                override: bool = Form(False), reclock: bool = Form(False)):
    """Launch the story-clock build: one AI call per un-clocked chapter.
    reclock wipes the world's clock first so every chapter is re-judged."""
    from .. import runner
    if not model:
        with db_conn() as con:
            model = ai.utility_model(con)
    run_id = runner.start_date_events(world_id, model, override, reclock=reclock)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)

@router.get("/world/{world_id}/timeline", response_class=HTMLResponse)
def timeline(request: Request, world_id: int, life_min: int = 10):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        order = mentions.reading_order(con, world_id)
        if asof_state:
            order = [cid for cid in order if cid in asof_state["allowed"]]
        lmap = pages.link_map(con, world_id)
        pos = {cid: i for i, cid in enumerate(order)}
        n = len(order)

        # First appearances: the earliest chapter (reading order) each active
        # entity is mentioned in. Feeds both the filter bar's "first
        # appearance" pills and the pacing strip's "new names" row.
        visible = (asof.visible_entities(con, world_id, asof_state["allowed"])
                   if asof_state else None)
        first_pos: dict[int, int] = {}
        for m in con.execute(
            "SELECT m.entity_id, m.chapter_id FROM mentions m "
            "JOIN entities e ON m.entity_id=e.id "
            "WHERE e.world_id=? AND e.status='active'", (world_id,)).fetchall():
            if visible is not None and m["entity_id"] not in visible:
                continue
            p = pos.get(m["chapter_id"])
            if p is not None and p < first_pos.get(m["entity_id"], n):
                first_pos[m["entity_id"]] = p
        ent_meta = {r["id"]: {"id": r["id"], "name": r["name"], "type": r["type"]}
                    for r in con.execute(
            "SELECT id, name, type FROM entities WHERE world_id=? "
            "AND status='active'", (world_id,)).fetchall()
            if visible is None or r["id"] in visible}
        ch_firsts: dict[int, list[dict]] = {}
        for eid, p in first_pos.items():
            if eid in ent_meta:
                ch_firsts.setdefault(order[p], []).append(ent_meta[eid])
        for lst in ch_firsts.values():
            lst.sort(key=lambda e: (e["type"], e["name"].lower()))
        ent_options = sorted(ent_meta.values(),
                             key=lambda e: e["name"].lower())

        rows = []
        cat_counts: dict[str, int] = {}
        for cid in order:
            ch = con.execute(
                "SELECT c.id, c.ordinal, c.title, w.title AS work_title, s.name AS story_name "
                "FROM chapters c JOIN works w ON c.work_id=w.id "
                "JOIN stories s ON w.story_id=s.id WHERE c.id=?", (cid,)).fetchone()
            events = []
            for r in con.execute(
                "SELECT description, in_world_date FROM events WHERE chapter_id=? "
                "ORDER BY id", (cid,)).fetchall():
                cat = _event_cat(r["description"])
                cat_counts[cat] = cat_counts.get(cat, 0) + 1
                events.append({
                    "html": pages.linkify_text(lmap, html_mod.escape(r["description"])),
                    "date": r["in_world_date"], "cat": cat,
                    "eids": sorted(pages.match_entities(lmap, r["description"]))})
            planted = [{"html": pages.linkify_text(lmap, html_mod.escape(r["description"])),
                        "eids": sorted(pages.match_entities(lmap, r["description"]))}
                       for r in con.execute(
                "SELECT description FROM threads WHERE planted_chapter=?", (cid,)).fetchall()]
            resolved = [{"html": pages.linkify_text(lmap, html_mod.escape(r["description"])),
                         "eids": sorted(pages.match_entities(lmap, r["description"]))}
                        for r in con.execute(
                "SELECT description FROM threads WHERE resolved_chapter=?", (cid,)).fetchall()]
            firsts = ch_firsts.get(cid, [])
            if events or planted or resolved or firsts:
                rows.append({**dict(ch), "events": events, "planted": planted,
                             "resolved": resolved, "firsts": firsts})

        # Thread arc chart: each thread as a span over reading order, grouped
        # by story. In as-of mode, threads planted past the cap vanish and a
        # payoff past the cap shows as still open (same rule as the wiki page).
        chmeta = {r["id"]: dict(r) for r in con.execute(
            "SELECT c.id, c.ordinal, c.title, c.story_day, c.story_day_curated "
            "FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
            (world_id,)).fetchall()}

        def ch_label(cid):
            m = chmeta.get(cid)
            return f"Ch {m['ordinal']}" + (f" · {m['title']}" if m and m["title"] else "")

        story_arcs: dict[int, dict] = {}
        for t in con.execute(
            "SELECT t.*, s.id AS sid, s.name AS story_name FROM threads t "
            "JOIN stories s ON t.story_id=s.id WHERE s.world_id=? "
            "ORDER BY s.ord, s.sub", (world_id,)).fetchall():
            p = pos.get(t["planted_chapter"])
            if p is None:
                continue
            r_pos = pos.get(t["resolved_chapter"])
            status = t["status"]
            if status == "paid_off" and r_pos is None:
                status = "open"
            story_arcs.setdefault(t["sid"], {
                "story": t["story_name"], "threads": []})["threads"].append({
                    "desc": t["description"], "status": status,
                    "p": p, "r": r_pos, "chapter_id": t["planted_chapter"],
                    "p_label": ch_label(t["planted_chapter"]),
                    "r_label": ch_label(t["resolved_chapter"]) if r_pos is not None else None})
        for g in story_arcs.values():
            g["threads"].sort(key=lambda t: (t["p"], t["r"] if t["r"] is not None else n))
        arc_counts = {"open": 0, "paid_off": 0, "abandoned": 0}
        for g in story_arcs.values():
            for t in g["threads"]:
                arc_counts[t["status"]] += 1
        step = max(1, round(n / 10) or 1)
        ticks = [{"pct": 100 * i / n,
                  "label": f"Ch {chmeta[order[i]]['ordinal']}"}
                 for i in range(0, n, step)] if n else []

        # Chapter pacing strip: events, facts, and first appearances per
        # chapter, as three aligned mini bar charts.
        ev_n, fact_n, new_n = [0] * n, [0] * n, [0] * n
        for r in con.execute(
            "SELECT chapter_id, COUNT(*) c FROM events WHERE chapter_id IS NOT NULL "
            "GROUP BY chapter_id").fetchall():
            p = pos.get(r["chapter_id"])
            if p is not None:
                ev_n[p] = r["c"]
        for r in con.execute(
            "SELECT chapter_id, COUNT(*) c FROM facts "
            "WHERE status='canon' AND chapter_id IS NOT NULL "
            "GROUP BY chapter_id").fetchall():
            p = pos.get(r["chapter_id"])
            if p is not None:
                fact_n[p] = r["c"]
        for p in first_pos.values():
            new_n[p] += 1
        mentions.backfill_rel_first_seen(con, world_id)
        rel_n = [0] * n
        for r in con.execute(
            "SELECT r.first_seen_chapter c, COUNT(*) k FROM relationships r "
            "JOIN entities ea ON r.entity_a=ea.id "
            "WHERE ea.world_id=? AND r.first_seen_chapter IS NOT NULL "
            "GROUP BY r.first_seen_chapter", (world_id,)).fetchall():
            p = pos.get(r["c"])
            if p is not None:
                rel_n[p] = r["k"]
        # "series", not "values": dict.values would shadow the key in Jinja.
        pacing = [
            {"label": "events", "series": ev_n, "max": max(ev_n, default=0)},
            {"label": "facts recorded", "series": fact_n, "max": max(fact_n, default=0)},
            {"label": "new names", "series": new_n, "max": max(new_n, default=0)},
            {"label": "connections formed", "series": rel_n, "max": max(rel_n, default=0)},
        ]
        ch_labels = [f"Ch {chmeta[cid]['ordinal']}"
                     + (f" · {chmeta[cid]['title']}" if chmeta[cid]["title"] else "")
                     for cid in order]

        # Story-time map: a true in-world time axis, left = past and right =
        # future relative to the base (day 0). Each chapter's present comes
        # from the story clock; flashback events carry their own day; legacy
        # text markers ("18 months earlier") parse as negative days.
        ev_by_ch: dict[int, list[dict]] = {}
        for r in con.execute(
            "SELECT ev.id, ev.description, ev.in_world_date, ev.story_day, "
            "ev.story_day_curated, ev.chapter_id "
            "FROM events ev JOIN stories s ON ev.story_id=s.id "
            "WHERE s.world_id=? ORDER BY ev.id", (world_id,)).fetchall():
            ev_by_ch.setdefault(r["chapter_id"], []).append(dict(r))
        st_rows, st_flat = [], []
        for i, cid in enumerate(order):
            chday = chmeta[cid]["story_day"]
            evs = []
            for e in ev_by_ch.get(cid, []):
                day, kind = e["story_day"], "flash"
                if day is None:
                    # A text marker counts back from the CHAPTER's present, not
                    # the base ("6 minutes earlier" in a year-7 chapter is still
                    # year 7) — so it can't be placed until the chapter is clocked.
                    if chday is None:
                        continue
                    m = _OFFSET_RE.search(e["in_world_date"] or "")
                    if m:
                        day = chday - (float(m.group(1))
                                       * _OFFSET_DAYS[m.group(2).lower()])
                    elif e["in_world_date"]:
                        day, kind = chday, "marker"
                    else:
                        day, kind = chday, "present"
                st_flat.append({"day": round(day, 2), "desc": e["description"],
                                "date": e["in_world_date"], "id": e["id"],
                                "pinned": bool(e["story_day_curated"]),
                                "ord": chmeta[cid]["ordinal"],
                                "chapter_id": cid, "kind": kind,
                                "cat": _event_cat(e["description"]),
                                "eids": sorted(pages.match_entities(
                                    lmap, e["description"]))})
                if kind != "present":
                    evs.append({"day": day, "date": e["in_world_date"],
                                "desc": e["description"], "kind": kind,
                                "id": e["id"]})
            if chday is None and not evs:
                continue
            st_rows.append({"pos": i, "chapter_id": cid, "label": ch_labels[i],
                            "chday": chday, "events": evs})
        # Worlds with no chapter spine (notes only, or supplemental works
        # alongside one) still get a chronological timeline: any event carrying
        # its own day stands on the axis by itself, with no reading order and
        # no chapter walk involved.
        in_order = set(order)
        for cid, evs_ in ev_by_ch.items():
            if cid in in_order:
                continue
            for e in evs_:
                if e["story_day"] is None:
                    continue
                st_flat.append({"day": round(e["story_day"], 2),
                                "desc": e["description"], "date": e["in_world_date"],
                                "id": e["id"],
                                "pinned": bool(e["story_day_curated"]),
                                "ord": None, "chapter_id": cid, "kind": "flash",
                                "cat": _event_cat(e["description"]),
                                "eids": sorted(pages.match_entities(
                                    lmap, e["description"]))})
        st_flat.sort(key=lambda e: e["day"])
        st_chticks = [{"day": chmeta[cid]["story_day"],
                       "ord": chmeta[cid]["ordinal"], "chapter_id": cid}
                      for cid in order if chmeta[cid]["story_day"] is not None]
        # Filter-bar pills count every recorded event, not just clocked ones.
        st_cats = ([{"key": k, "label": lbl, "n": cat_counts[k]}
                    for k, lbl, _ in EVENT_CATEGORIES if cat_counts.get(k)]
                   + ([{"key": "other", "label": "Other", "n": cat_counts["other"]}]
                      if cat_counts.get("other") else []))
        unclocked = sum(1 for cid in order if chmeta[cid]["story_day"] is None)
        story_bases = []
        for s in con.execute(
            "SELECT id, name FROM stories WHERE world_id=? ORDER BY ord, sub",
            (world_id,)).fetchall():
            chs = [dict(r) for r in con.execute(
                "SELECT c.id, c.ordinal, c.title FROM chapters c "
                "JOIN works w ON c.work_id=w.id WHERE w.story_id=? "
                "ORDER BY w.ord, c.ordinal", (s["id"],)).fetchall()]
            if chs:
                story_bases.append({"id": s["id"], "name": s["name"],
                                    "base": db.story_time_base(con, s["id"]),
                                    "chapters": chs})
        st_present_label = (story_bases[0]["base"]["label"]
                            if len(story_bases) == 1 and story_bases[0]["base"]
                            else None)
        # Editable clock rows: every chapter in reading order, clocked or not,
        # so the editor can SET a day rather than only adjust existing ones.
        st_edit = [{"chapter_id": cid, "ord": chmeta[cid]["ordinal"],
                    "title": chmeta[cid]["title"], "day": chmeta[cid]["story_day"],
                    "pinned": bool(chmeta[cid].get("story_day_curated"))}
                   for cid in order]
        # Events whose day is declared in their own text but never clocked —
        # the mechanical way into a notes-only world's timeline.
        undated = sum(1 for evs_ in ev_by_ch.values() for e in evs_
                      if e["story_day"] is None and _declared_day(e["in_world_date"])
                      is not None)
        # Cast lifelines, folded in from the retired standalone page.
        # Item (w2): rendered at the FLOOR (5) and thresholded client-side —
        # the "at least X mentions" select used to reload an ~800KB page to
        # drop rows the client already had (measured: 18KB, ~2%, for zero
        # reloads). ?life_min= stays the initial state and the deep link.
        life = mentions.lifeline_data(
            con, world_id, entity_ids=visible, min_mentions=5,
            allowed=asof_state["allowed"] if asof_state else None)
        life_types: dict[str, int] = {}
        for r in life["rows"]:
            life_types[r["type"]] = life_types.get(r["type"], 0) + 1
    return render(request, "timeline.html", world=dict(world), rows=rows,
                  arcs=list(story_arcs.values()), n_chapters=n, ticks=ticks,
                  arc_counts=arc_counts, pacing=pacing, ch_labels=ch_labels,
                  chapter_ids=order, st_rows=st_rows, st_flat=st_flat,
                  st_chticks=st_chticks, st_cats=st_cats, unclocked=unclocked,
                  story_bases=story_bases, st_present_label=st_present_label,
                  ent_options=ent_options, asof=asof_state,
                  st_edit=st_edit, undated=undated,
                  life=life, life_types=life_types, life_min=life_min)


@router.get("/world/{world_id}/lifelines", response_class=HTMLResponse)
def lifelines(world_id: int, min_mentions: int = 10):
    """Cast lifelines moved INTO the timeline as a section — the two answered
    the same question from opposite ends. The old URL keeps working."""
    return RedirectResponse(
        f"/world/{world_id}/timeline?life_min={min_mentions}#lifelines",
        status_code=301)


# ---------- Recent changes ----------

@router.get("/world/{world_id}/changes", response_class=HTMLResponse)
def recent_changes(request: Request, world_id: int, days: int = 14):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        since = time.time() - days * 86400
        new_entities = [dict(r) for r in con.execute(
            "SELECT id, name, type, status, summary, created_at FROM entities "
            "WHERE world_id=? AND created_at IS NOT NULL AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 100", (world_id, since)).fetchall()]
        fact_groups = []
        for g in con.execute(
            "SELECT e.id, e.name, COUNT(f.id) n, MAX(f.created_at) latest "
            "FROM facts f JOIN entities e ON f.entity_id=e.id "
            "WHERE e.world_id=? AND f.created_at IS NOT NULL AND f.created_at >= ? "
            "AND f.status='canon' GROUP BY e.id ORDER BY latest DESC LIMIT 60",
            (world_id, since)).fetchall():
            samples = [r["statement"] for r in con.execute(
                "SELECT statement FROM facts WHERE entity_id=? AND created_at >= ? "
                "AND status='canon' ORDER BY created_at DESC LIMIT 3",
                (g["id"], since)).fetchall()]
            fact_groups.append({**dict(g), "samples": samples})
        runs = [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else {}}
                for r in con.execute(
            "SELECT * FROM runs WHERE world_id=? ORDER BY id DESC LIMIT 10",
            (world_id,)).fetchall()]
    return render(request, "changes.html", world=dict(world), days=days,
                  new_entities=new_entities, fact_groups=fact_groups, runs=runs)


# ---------- Audience understanding (reader model) ----------

@router.get("/world/{world_id}/reader", response_class=HTMLResponse)
def reader_view(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        stories = []
        for s in con.execute(
            "SELECT * FROM stories WHERE world_id=? ORDER BY ord, sub",
            (world_id,)).fetchall():
            stories.append({**dict(s), "model": reader.get(con, s["id"])})
    return render(request, "reader.html", world=dict(world), stories=stories)


@router.post("/world/{world_id}/reader/{story_id}")
def reader_generate(request: Request, world_id: int, story_id: int,
                    model: str = Form(""), override: bool = Form(False)):
    with db_conn() as con:
        model = model or ai.prose_model(con)
        allowed, reason = budget.check(con, 8000, model, override)
        if not allowed:
            return web.over_cap(request, reason, f"/world/{world_id}/reader",
                                "Back to Reader")
        reader.generate(con, story_id, model, override)
    return RedirectResponse(f"/world/{world_id}/reader", status_code=303)


# ---------- Chapter pages ----------

# One query behind both the shelf and a single book: every chapter with the
# counts the table sorts on, cheap because it never reads c.text itself.
_CH_ROWS = (
    "SELECT c.id, c.ordinal, c.title, c.story_day, LENGTH(c.text) chars, "
    "c.content_hash, c.last_extracted_hash, "
    "w.id work_id, w.title work_title, s.id story_id, s.name story_name, "
    "s.timeline, "
    "(SELECT COUNT(*) FROM mentions m WHERE m.chapter_id=c.id) cast_n, "
    "(SELECT COUNT(*) FROM events ev WHERE ev.chapter_id=c.id) events_n, "
    "(SELECT COUNT(*) FROM facts f WHERE f.chapter_id=c.id AND f.status='canon') facts_n "
    "FROM chapters c JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
    "WHERE s.world_id=? ORDER BY s.ord, s.sub, w.ord, c.ordinal")


def _chapter_rows(con, world_id: int, asof_state):
    rows = [dict(r) for r in con.execute(_CH_ROWS, (world_id,)).fetchall()]
    if asof_state:
        rows = [r for r in rows if r["id"] in asof_state["allowed"]]
    return rows


@router.get("/world/{world_id}/chapters", response_class=HTMLResponse)
def chapters_index(request: Request, world_id: int):
    """The shelf: one card per WORK, grouped by story. A world with four books
    should not present them as one undifferentiated run of chapters."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        rows = _chapter_rows(con, world_id, asof_state)
        # Empty works still belong on the shelf — a book you have not added
        # chapters to yet is exactly the one you go looking for.
        books, order = {}, []
        for w in con.execute(
            "SELECT w.id, w.title, w.source_path, s.id story_id, s.name story_name, "
            "s.timeline FROM works w JOIN stories s ON w.story_id=s.id "
            "WHERE s.world_id=? ORDER BY s.ord, s.sub, w.ord", (world_id,)).fetchall():
            books[w["id"]] = {"id": w["id"], "title": w["title"],
                              "source_path": w["source_path"],
                              "story_id": w["story_id"], "story": w["story_name"],
                              "timeline": w["timeline"], "n": 0, "chars": 0,
                              "scanned": 0, "clocked": 0, "cast": 0, "events": 0,
                              "first": None, "last": None, "opener": None}
            order.append(w["id"])
        for r in rows:
            b = books.get(r["work_id"])
            if b is None:
                continue
            b["n"] += 1
            b["chars"] += r["chars"] or 0
            b["cast"] += r["cast_n"]
            b["events"] += r["events_n"]
            if r["last_extracted_hash"] and r["last_extracted_hash"] == r["content_hash"]:
                b["scanned"] += 1
            if r["story_day"] is not None:
                b["clocked"] += 1
            if b["first"] is None:
                b["first"], b["opener"] = r["ordinal"], r["id"]
            b["last"] = r["ordinal"]
        shelf, seen = [], []
        for wid in order:
            b = books[wid]
            if not shelf or shelf[-1]["story_id"] != b["story_id"]:
                shelf.append({"story_id": b["story_id"], "story": b["story"],
                              "timeline": b["timeline"], "books": []})
            shelf[-1]["books"].append(b)
            seen.append(b)
        # Note categories register as works under the supplemental NOTES story,
        # and it sorts first (ord 0). They ARE sources, so they stay on the
        # shelf — but under the books, because this page is the book. Matched
        # by name the way _note_categories does: a world can carry other
        # supplemental stories (Slacker Lord's "Random Stories" one-shots) and
        # those are books, not notes.
        def _is_notes(g):
            return (g["timeline"] == "supplemental"
                    and g["story"] == ingest.NOTES_STORY["name"])

        supplemental = [g for g in shelf if _is_notes(g)]
        shelf = [g for g in shelf if not _is_notes(g)]
    return render(request, "chapters.html", world=dict(world), shelf=shelf,
                  supplemental=supplemental, n_books=len(seen),
                  n_chapters=sum(b["n"] for b in seen))


@router.get("/world/{world_id}/book/{work_id}", response_class=HTMLResponse)
def book_view(request: Request, world_id: int, work_id: int):
    """One book's chapters — the sortable table the old /chapters page was,
    scoped to a single work so the columns compare like with like."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        work = get_or_404(con.execute(
            "SELECT w.*, s.name story_name, s.timeline, s.id story_id "
            "FROM works w JOIN stories s ON w.story_id=s.id "
            "WHERE w.id=? AND s.world_id=?", (work_id, world_id)).fetchone(), "book")
        asof_state = asof.get(request, con, world_id)
        rows = [r for r in _chapter_rows(con, world_id, asof_state)
                if r["work_id"] == work_id]
    return render(request, "book.html", world=dict(world), work=dict(work),
                  chapters=rows,
                  words=sum(r["chars"] or 0 for r in rows) // 6,
                  scanned=sum(1 for r in rows
                              if r["last_extracted_hash"]
                              and r["last_extracted_hash"] == r["content_hash"]),
                  clocked=sum(1 for r in rows if r["story_day"] is not None))


@router.get("/world/{world_id}/chapter/{chapter_id}", response_class=HTMLResponse)
def chapter_view(request: Request, world_id: int, chapter_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        if asof_state and chapter_id not in asof_state["allowed"]:
            return web.notice(
                request, "blocked",
                "That chapter is past the point you are reading as of "
                f"({asof_state['label']}).",
                remedy="Spoiler-safe mode is hiding it on purpose. Move the "
                       "as-of point forward, or turn it off, to read further.",
                actions=[{"href": f"/world/{world_id}/chapters",
                          "label": "Back to Chapters"},
                         {"href": f"/world/{world_id}/wiki",
                          "label": "Change the as-of point"}],
                status_code=403)
        ch = get_or_404(con.execute(
            "SELECT c.*, w.title work_title, s.name story_name, s.id story_id "
            "FROM chapters c "
            "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
            "WHERE c.id=?", (chapter_id,)).fetchone(), "chapter")
        lmap = pages.link_map(con, world_id)

        def lk(text):
            return pages.linkify_text(lmap, html_mod.escape(text))

        cast = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type, m.count FROM mentions m "
            "JOIN entities e ON m.entity_id=e.id WHERE m.chapter_id=? "
            "ORDER BY m.count DESC", (chapter_id,)).fetchall()]
        events = [{"id": r["id"], "html": lk(r["description"]),
                   "date": r["in_world_date"], "day": r["story_day"],
                   "curated": r["story_day_curated"],
                   "day_label": _fmt_day(r["story_day"])}
                  for r in con.execute(
            "SELECT id, description, in_world_date, story_day, story_day_curated "
            "FROM events WHERE chapter_id=? ORDER BY id",
            (chapter_id,)).fetchall()]
        facts = [{"entity": r["name"], "eid": r["entity_id"], "html": lk(r["statement"])}
                 for r in con.execute(
            "SELECT f.statement, f.entity_id, e.name FROM facts f "
            "JOIN entities e ON f.entity_id=e.id "
            "WHERE f.chapter_id=? AND f.status='canon' ORDER BY e.name",
            (chapter_id,)).fetchall()]
        planted = [lk(r["description"]) for r in con.execute(
            "SELECT description FROM threads WHERE planted_chapter=?",
            (chapter_id,)).fetchall()]
        resolved = [lk(r["description"]) for r in con.execute(
            "SELECT description FROM threads WHERE resolved_chapter=?",
            (chapter_id,)).fetchall()]

        order = mentions.reading_order(con, world_id)
        if asof_state:
            order = [cid for cid in order if cid in asof_state["allowed"]]
        prev_id = next_id = None
        if chapter_id in order:
            i = order.index(chapter_id)
            prev_id = order[i - 1] if i > 0 else None
            next_id = order[i + 1] if i < len(order) - 1 else None
        n_scenes = len(ingest.split_scenes(ch["text"]))

        # Story-time context: this chapter's clock, its neighbors', and the
        # story's base, so the author can see and declare where it sits.
        base = db.story_time_base(con, ch["story_id"])
        neighbor_day = {}
        for label, nid in (("prev", prev_id), ("next", next_id)):
            if nid:
                r = con.execute("SELECT ordinal, story_day FROM chapters WHERE id=?",
                                (nid,)).fetchone()
                neighbor_day[label] = {"ordinal": r["ordinal"], "day": r["story_day"],
                                       "label": _fmt_day(r["story_day"])}
        # Reference for relative pinning: the nearest preceding chapter of this
        # story with an author-pinned clock, else the nearest clocked one.
        prior = []
        for r in con.execute(
            "SELECT c.id, c.ordinal, c.story_day, c.story_day_curated "
            "FROM chapters c JOIN works w ON c.work_id=w.id "
            "WHERE w.story_id=? ORDER BY w.ord, c.ordinal",
            (ch["story_id"],)).fetchall():
            if r["id"] == chapter_id:
                break
            if r["story_day"] is not None:
                prior.append(r)
        ref = (next((r for r in reversed(prior) if r["story_day_curated"]), None)
               or (prior[-1] if prior else None))
        rel_ref = ({"day": ref["story_day"], "ordinal": ref["ordinal"],
                    "pinned": bool(ref["story_day_curated"]),
                    "label": _fmt_day(ref["story_day"])} if ref else None)
        if ch["story_day"] is not None and rel_ref:
            pin_prefill = {"amount": round(ch["story_day"] - rel_ref["day"], 2),
                           "mode": "rel"}
        else:
            pin_prefill = {"amount": ch["story_day"],
                           "mode": "rel" if rel_ref else "abs"}
        # Entities whose first indexed appearance is this chapter.
        pos = {cid: i for i, cid in enumerate(order)}
        here = pos.get(chapter_id)
        debuts = []
        if here is not None:
            firsts: dict[int, int] = {}
            for m in con.execute(
                "SELECT m.entity_id, m.chapter_id FROM mentions m "
                "JOIN entities e ON m.entity_id=e.id "
                "WHERE e.world_id=? AND e.status='active'", (world_id,)).fetchall():
                p = pos.get(m["chapter_id"])
                if p is not None and p < firsts.get(m["entity_id"], len(order)):
                    firsts[m["entity_id"]] = p
            ids = [eid for eid, p in firsts.items() if p == here]
            if ids:
                q = ",".join("?" * len(ids))
                debuts = [dict(r) for r in con.execute(
                    f"SELECT id, name, type FROM entities WHERE id IN ({q}) "
                    "ORDER BY name COLLATE NOCASE", ids).fetchall()]
        rels_formed = [dict(r) for r in con.execute(
            "SELECT ea.id a_id, ea.name a_name, eb.id b_id, eb.name b_name, "
            "r.type, r.overview FROM relationships r "
            "JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
            "WHERE r.first_seen_chapter=? ORDER BY ea.name", (chapter_id,)).fetchall()]
    # The manuscript itself, scene by scene, so chapters are readable in-app —
    # and every name and alias marked WHERE IT STANDS, tinted by entity type.
    # linkify_text does the matching it already does for facts and events; the
    # attrs hook adds the type class and tallies what the chapter actually
    # contains, which is what the margin switches are built from.
    mark_n: dict[str, int] = {}

    def _mark(eid: int) -> str:
        t = lmap["types"].get(eid) or "other"
        mark_n[t] = mark_n.get(t, 0) + 1
        return f' class="cmark ct-{t}" data-ct="{t}"'

    scenes = [[pages.linkify_text(lmap, html_mod.escape(par.strip()),
                                  once=False, attrs=_mark)
               for par in sc.split("\n\n") if par.strip()]
              for sc in ingest.split_scenes(ch["text"])]
    mark_types = sorted(({"key": k, "n": v} for k, v in mark_n.items()),
                        key=lambda d: -d["n"])
    return render(request, "chapter.html", world=dict(world), ch=dict(ch), cast=cast,
                  events=events, facts=facts, planted=planted, resolved=resolved,
                  prev_id=prev_id, next_id=next_id, n_scenes=n_scenes, scenes=scenes,
                  words=len(ch["text"].split()), base=base,
                  ch_day_label=_fmt_day(ch["story_day"]), neighbor_day=neighbor_day,
                  rel_ref=rel_ref, pin_prefill=pin_prefill,
                  debuts=debuts, rels_formed=rels_formed,
                  mark_types=mark_types)


@router.post("/world/{world_id}/chapter/{chapter_id}/story_day")
def set_chapter_story_day(world_id: int, chapter_id: int,
                          story_day: str = Form(""), clear: str = Form("")):
    """Authorial story-clock declaration: pin where this chapter's present sits
    (days since the story's base). Clearing re-arms the clock run for it."""
    with db_conn() as con:
        try:
            val = (None if clear else
                   float(story_day.strip()) if story_day.strip() else None)
        except ValueError:
            val = None
        con.execute(
            "UPDATE chapters SET story_day=?, story_day_curated=? WHERE id=?",
            (val, 1 if val is not None else 0, chapter_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/chapter/{chapter_id}",
                            status_code=303)


@router.post("/world/{world_id}/event/{event_id}/time")
def set_event_time(world_id: int, event_id: int, story_day: str = Form(""),
                   marker: str = Form("")):
    """Authorial event dating: place one event on the timeline (days since the
    base; negative = before it) with an optional human marker. Empty day means
    the event sits at its chapter's present."""
    with db_conn() as con:
        ev = get_or_404(con.execute(
            "SELECT chapter_id FROM events WHERE id=?", (event_id,)).fetchone(),
            "event")
        try:
            val = float(story_day.strip()) if story_day.strip() else None
        except ValueError:
            val = None
        con.execute(
            "UPDATE events SET story_day=?, in_world_date=?, story_day_curated=? "
            "WHERE id=?",
            (val, marker.strip() or None, 1 if val is not None else 0, event_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/chapter/{ev['chapter_id']}",
                            status_code=303)


# ---------- Settings ----------

@router.get("/settings", response_class=HTMLResponse)
def settings_view(request: Request):
    from .. import health
    with db_conn() as con:
        settings = {r["key"]: r["value"]
                    for r in con.execute("SELECT * FROM settings").fetchall()}
        active = ai.active_provider_id(con)
        providers = []
        for pid, cls in ai.PROVIDERS.items():
            cfg = ai.provider_config(con, pid)
            providers.append({
                "id": pid, "label": ai.provider_label(con, pid),
                "active": pid == active,
                "cfg": cfg,
                "models_text": "\n".join(
                    ("- " if m in (cfg.get("hidden_models") or []) else "")
                    + m + (f" = {(cfg.get('nicknames') or {})[m]}"
                           if m in (cfg.get("nicknames") or {}) else "")
                    for m in (cfg.get("models") or [])),
                "weights_text": json.dumps(cfg.get("weights") or {}),
                "pricing_text": json.dumps(cfg.get("pricing") or {}),
                "price_changes": budget.price_changes(cfg),
                "argv_text": "\n".join(cfg.get("argv") or []),
            })
        try:
            task_providers = json.loads(db.get_setting(con, "task_providers"))
        except ValueError:
            task_providers = {}
        checks = health.run_checks(con, active)
        upd = updater.cached_state(con)
        channel = db.get_setting(con, "update_channel")
        check_enabled = db.get_setting(con, "update_check_enabled") == "1"
    return render(request, "settings.html", settings=settings, providers=providers,
                  active_provider=active, task_providers=task_providers,
                  health=checks, provider_labels={p: c.label for p, c in ai.PROVIDERS.items()},
                  upd=upd, channel=channel, check_enabled=check_enabled,
                  version=updater.__version__, update_refusal=updater.refusal(),
                  newer=updater.newer(upd.get("latest") or ""))


@router.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    with db_conn() as con:
        for key in db.DEFAULT_SETTINGS:
            if key in form:
                db.set_setting(con, key, str(form[key]))
        # An unchecked box sends nothing, so it can never turn itself off
        # through the loop above — read it explicitly.
        db.set_setting(con, "local_autostart",
                       "1" if form.get("local_autostart") else "0")
        db.set_setting(con, "length_ignores_window",
                       "1" if form.get("length_ignores_window") else "0")
    msg = quote_plus("Settings saved.")
    return RedirectResponse(f"/settings?msg={msg}", status_code=303)


@router.post("/settings/switch_backend")
def switch_backend(ai_provider: str = Form(...), back: str = Form("/")):
    """The sidebar LLM popup's switch: change ONLY the active backend —
    task routing and every provider's config stay untouched."""
    label = ""
    with db_conn() as con:
        if ai_provider in ai.PROVIDERS:
            db.set_setting(con, "ai_provider", ai_provider)
            label = ai.PROVIDERS[ai_provider].label
    back = back if back.startswith("/") else "/"
    msg = quote_plus(f"Active backend: {label}" if label else "Unknown backend.")
    return RedirectResponse(f"{back}?msg={msg}", status_code=303)


@router.post("/settings/activate")
def settings_activate(ai_provider: str = Form(...),
                      task_scan: str = Form(""), task_prose: str = Form(""),
                      task_utility: str = Form("")):
    with db_conn() as con:
        if ai_provider in ai.PROVIDERS:
            db.set_setting(con, "ai_provider", ai_provider)
        db.set_setting(con, "task_providers", json.dumps({
            "scan": task_scan if task_scan in ai.PROVIDERS else "",
            "prose": task_prose if task_prose in ai.PROVIDERS else "",
            "utility": task_utility if task_utility in ai.PROVIDERS else "",
        }))
    msg = quote_plus(f"Active backend: {ai.PROVIDERS[ai_provider].label}."
                     if ai_provider in ai.PROVIDERS else "Backend routing saved.")
    return RedirectResponse(f"/settings?msg={msg}", status_code=303)


@router.post("/settings/provider/{provider_id}")
async def settings_provider_save(request: Request, provider_id: str):
    """Assemble one provider's JSON blob from structured form fields — no
    raw blob editing, so one typo can't brick the backend."""
    if provider_id not in ai.PROVIDERS:
        return web.notice(
            request, "error", "There is no LLM backend by that name.",
            remedy="Pick one from the list in Settings.",
            actions=[{"href": "/settings", "label": "Back to Settings"}],
            status_code=404)
    form = await request.form()
    with db_conn() as con:
        cfg = ai.provider_config(con, provider_id)

        def _set_str(key):
            if key in form:
                cfg[key] = str(form[key]).strip()

        def _set_int(key, lo=1, hi=200000):
            if key in form and str(form[key]).strip():
                try:
                    cfg[key] = max(lo, min(hi, int(str(form[key]))))
                except ValueError:
                    pass

        def _set_json(key, want):
            if key in form:
                try:
                    v = json.loads(str(form[key]) or ("{}" if want is dict else "[]"))
                    if isinstance(v, want):
                        cfg[key] = v
                except ValueError:
                    pass  # keep the previous value rather than brick the blob

        for k in ("base_url", "api_key", "scan_model", "prose_model",
                  "utility_model", "preset", "prompt_via"):
            _set_str(k)
        if "models" in form:
            # One model per line; "id = Nickname" sets a short display name.
            # A leading "-" keeps the model configured but HIDES it from the
            # dropdowns. A line without "=" keeps any existing nickname (so a
            # fetched model list never wipes them); "id =" (empty) clears one.
            models: list[str] = []
            hidden: list[str] = []
            nicks = dict(cfg.get("nicknames") or {})
            for line in str(form["models"]).splitlines():
                line = line.strip()
                if not line:
                    continue
                is_hidden = line.startswith("-")
                if is_hidden:
                    line = line.lstrip("-").strip()
                    if not line:
                        continue
                if "=" in line:
                    mid, _, nick = line.partition("=")
                    mid, nick = mid.strip(), nick.strip()
                    if not mid:
                        continue
                    if nick:
                        nicks[mid] = nick
                    else:
                        nicks.pop(mid, None)
                else:
                    mid = line
                models.append(mid)
                if is_hidden:
                    hidden.append(mid)
            cfg["models"] = models
            cfg["hidden_models"] = hidden
            cfg["nicknames"] = {m: n for m, n in nicks.items() if m in models}
        if "argv" in form:
            cfg["argv"] = [a for a in str(form["argv"]).splitlines() if a.strip()]
        if "budget_mode" in form and str(form["budget_mode"]) in (
                "weighted_window", "dollars", "none"):
            cfg["budget_mode"] = str(form["budget_mode"])
        cfg["json_mode"] = "json_mode" in form and str(form["json_mode"]) == "on" \
            if "has_json_mode" in form else cfg.get("json_mode", False)
        if "max_tokens_param" in form and str(form["max_tokens_param"]) in (
                "max_tokens", "max_completion_tokens", "omit"):
            cfg["max_tokens_param"] = str(form["max_tokens_param"])
        _set_int("max_output_tokens", 256, 200000)
        _set_int("num_ctx", 2048, 262144)
        _set_json("weights", dict)
        _set_json("pricing", dict)
        if "dollar_cap" in form:
            try:
                cfg["dollar_cap"] = max(0.0, float(str(form["dollar_cap"]) or 0))
            except ValueError:
                pass
        # Defaults must point at configured models.
        models = cfg.get("models") or []
        for key in ("scan_model", "prose_model", "utility_model"):
            if models and cfg.get(key) not in models:
                cfg[key] = models[0]
        db.set_setting(con, f"provider_{provider_id}", json.dumps(cfg))
    msg = quote_plus(f"{ai.PROVIDERS[provider_id].label} saved.")
    return RedirectResponse(f"/settings?msg={msg}#backends", status_code=303)


@router.post("/updates/check")
def updates_check(request: Request):
    """Ask GitHub now, rather than waiting for the daily check."""
    with db_conn() as con:
        state = updater.check_and_cache(con, force=True)
    if state.get("error"):
        return web.flash("/settings#updates", state["error"], "warning")
    latest = state.get("latest") or ""
    if not updater.newer(latest):
        return web.flash("/settings#updates",
                         f"You are on the latest version ({latest}).", "success")
    return web.flash("/settings#updates",
                     f"Version {latest} is available.", "info")


@router.post("/updates/settings")
async def updates_settings(request: Request):
    form = await request.form()
    with db_conn() as con:
        db.set_setting(con, "update_check_enabled",
                       "1" if form.get("update_check_enabled") else "0")
        channel = str(form.get("update_channel") or "notable")
        db.set_setting(con, "update_channel",
                       channel if channel in updater.CHANNELS else "notable")
        con.commit()
    return web.flash("/settings#updates", "Update settings saved.", "success")


@router.post("/updates/dismiss")
def updates_dismiss(request: Request):
    """Stop the banner for THIS version only. A later one says its piece.

    Normally reached by a background fetch that has already removed the
    banner from the page, so the redirect below is only for the no-JS path.
    """
    with db_conn() as con:
        state = updater.cached_state(con)
        state["dismissed"] = state.get("latest", "")
        updater.save_state(con, state)
        con.commit()
    return web.flash("/", "Update notice hidden until the next version.",
                     "info")


@router.post("/updates/stage")
def updates_stage(request: Request):
    """Download, verify the signature, and run the new version's own suite.

    Never modifies the install. At the end of this a writer can answer "would
    the new version work on my machine?" without having risked anything.
    """
    with db_conn() as con:
        state = updater.cached_state(con)
    why = updater.refusal()
    if why:
        return web.flash("/settings#updates", why, "blocked")
    if not updater.newer(state.get("latest") or ""):
        return web.flash("/settings#updates",
                         "There is nothing newer to install.", "info")
    try:
        staged = updater.stage(state)
    except updater.UpdateError as e:
        return web.flash("/settings#updates", str(e), "error")
    result = updater.prove(staged)
    with db_conn() as con:
        state = updater.cached_state(con)
        state["tested"] = {
            "version": state.get("latest"), "ok": result["ok"],
            "seconds": result["seconds"], "at": time.time(),
            "output": result["output"][-4000:],
            "deps_changed": updater.deps_changed(staged),
        }
        updater.save_state(con, state)
        con.commit()
    if not result["ok"]:
        return web.flash(
            "/settings#updates",
            f"Version {state.get('latest')} did not pass its own tests on "
            "this machine, so it was not installed. Nothing has changed.",
            "error")
    return web.flash(
        "/settings#updates",
        f"Version {state.get('latest')} downloaded, signature verified, and "
        f"its tests passed in {result['seconds']}s. It is ready to apply.",
        "success")


@router.get("/housekeeping", response_class=HTMLResponse)
def housekeeping_view(request: Request):
    """What a cleanup would clear, and the policy that decides it.

    Counted rather than promised: "prevent databases from bloating" is only
    trustworthy if the author can see what it means before pressing it."""
    with db_conn() as con:
        survey = housekeeping.survey(con)
    return render(request, "housekeeping.html", survey=survey,
                  snaps=snapshots.listing())


@router.post("/housekeeping/policy")
async def housekeeping_policy(request: Request):
    form = await request.form()
    with db_conn() as con:
        for key, default in housekeeping.POLICY.items():
            if key not in form:
                continue
            raw = str(form.get(key) or "").strip()
            # A blank or nonsense box falls back to the default rather than
            # writing a value that would later be read as one.
            try:
                value = max(0, min(3650, int(raw)))
            except ValueError:
                value = default
            db.set_setting(con, key, str(value))
        con.commit()
    return web.flash("/housekeeping", "Cleanup schedule saved.", "success")


@router.post("/housekeeping/snapshots/delete")
async def housekeeping_snapshots_delete(request: Request):
    """Cull snapshots: the selected ones, or all of them.

    Nate, 2026-08-29: "a force clean option, that just culls all snapshots, or
    specific snapshots." Kept apart from the routine cleanup because it is the
    opposite of one — everything else here removes things the app can rebuild,
    and this removes the only copies of things it cannot.

    No safety snapshot is taken. Taking a backup to protect an operation whose
    purpose is deleting backups would either be deleted by it or defeat it.
    """
    form = await request.form()
    rows = snapshots.listing()
    if str(form.get("scope") or "") == "all":
        names = [r["name"] for r in rows]
    else:
        # getlist, so a single tickbox and twelve behave identically.
        names = [n for n in form.getlist("name") if n]

    if not names:
        return web.flash("/housekeeping",
                         "No snapshots were selected, so nothing was removed.",
                         "info")

    result = snapshots.delete(names)
    n = len(result["deleted"])
    if not n:
        return web.flash("/housekeeping",
                         "Those snapshots are already gone.", "info")

    left = len(snapshots.listing())
    said = f"Deleted {n} snapshot{'' if n == 1 else 's'}"
    if result["freed_mb"]:
        said += f", freeing {result['freed_mb']} MB"
    said += "."
    # The count that is left is the part worth saying out loud: it is the
    # difference between tidying up and having no way back.
    if not left:
        return web.flash("/housekeeping", said + " There are now no snapshots "
                         "at all — the next cleanup or restore will make a "
                         "fresh one.", "warning")
    return web.flash("/housekeeping",
                     said + f" {left} remain.", "success")


@router.post("/housekeeping/run")
def housekeeping_run():
    with db_conn() as con:
        result = housekeeping.prune(con)
    n = sum(result["removed"].values())
    if not n:
        return web.flash("/housekeeping",
                         "Nothing needed clearing.", "info")
    shrank = round(result["before_mb"] - result["after_mb"], 1)
    said = f"Cleared {n} old log and cache entries."
    if shrank > 0:
        said += f" The database went from {result['before_mb']} to " \
                f"{result['after_mb']} MB."
    if result.get("safety"):
        said += f" A snapshot was taken first: {result['safety']}."
    return web.flash("/housekeeping", said, "success")


@router.get("/diagnostics", response_class=HTMLResponse)
def diagnostics_view(request: Request, level: str = ""):
    """The bundle, shown before it is saved (item 5b).

    His rule: show the author exactly what is in the file. So this page IS
    the file, rendered — with the ids resolved back to names LOCALLY, which
    the downloaded copy does not carry. What is on screen is therefore
    slightly MORE than what leaves the machine, never less."""
    level = diagnostics.clean_level(level)
    with db_conn() as con:
        data = diagnostics.bundle(con, level)
        events = diagnostics.resolve(con, data)
        # The leak check is meaningless against the tier that ASKED for names.
        leaks = [] if level == "names" else diagnostics.leak_check(data, con)
    return render(request, "diagnostics.html", data=data, events=events,
                  leaks=leaks, level=level, levels=diagnostics.LEVELS,
                  level_labels=diagnostics.LEVEL_LABELS,
                  level_help=diagnostics.LEVEL_HELP,
                  raw=json.dumps(data, indent=2, default=str))


@router.get("/diagnostics.json")
def diagnostics_download(level: str = ""):
    """The file itself, at the chosen tier. Never keys, never prose."""
    level = diagnostics.clean_level(level)
    with db_conn() as con:
        data = diagnostics.bundle(con, level)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # The tier is in the filename: three files that look identical and differ
    # only in whether they name the author's characters is exactly the mix-up
    # this feature exists to prevent.
    tag = {"ids": "", "sweep": "-swept", "names": "-WITH-NAMES"}[level]
    return JSONResponse(
        data, headers={"Content-Disposition": 'attachment; filename='
                       f'"wikimatica-diagnostics-{stamp}{tag}.json"'})


@router.post("/settings/test_speed")
def settings_test_speed(provider_id: str = Form(...), model: str = Form("")):
    """One short timed generation against a provider's model; the measured
    tokens/sec is stored per selector and drives generation-time ETAs."""
    if provider_id not in ai.PROVIDERS:
        return JSONResponse({"ok": False, "sev": "error",
                             "detail": "That LLM backend does not exist."})
    with db_conn() as con:
        # REFUSED WHILE ANYTHING IS RUNNING, and the reason is the stored
        # number rather than the inconvenience: timing a model while a refine
        # is hammering the same backend measures the CONTENTION, not the
        # model, and the result goes into `model_speeds` and drives every run
        # ETA afterwards. A wrong figure is worse than no figure, because
        # nothing downstream says where it came from.
        #
        # INTERIM, at his request 2026-08-29, and it is not what he actually
        # wants: he wants the test QUEUED behind the run (item 25). Refusing
        # is the five-line version that stops the bad number being recorded
        # until the queue exists. Delete this when 25 lands.
        busy = con.execute(
            "SELECT r.kind, w.name AS world FROM runs r "
            "LEFT JOIN worlds w ON w.id = r.world_id "
            "WHERE r.status = 'running' ORDER BY r.created_at LIMIT 1"
        ).fetchone()
        if busy:
            where = f" in {busy['world']}" if busy["world"] else ""
            return JSONResponse({
                "ok": False, "sev": "blocked",
                "detail": f"A {busy['kind']} run is going{where}. Timing a "
                          "model while it is busy would measure the traffic "
                          "jam rather than the model, and that number is "
                          "kept and used for every time estimate afterwards. "
                          "Wait for the run to finish, or stop it, then try "
                          "again."})
        cfg = ai.provider_config(con, provider_id)
        bare = model.strip() or cfg.get("prose_model") or \
            next(iter(cfg.get("models") or []), "")
        if not bare:
            return JSONResponse(
                {"ok": False, "sev": "blocked",
                 "detail": "There is no model to time. Set a prose model "
                           "for this backend first."})
        selector = ai.selector(provider_id, bare)
        prompt = ("Write a plain, factual paragraph of about 150 words "
                  "describing how rivers shape valleys. No preamble.")
        raw = budget.with_output(budget.estimate_tokens(prompt) + 400)
        allowed, reason = budget.check(con, raw, selector, False)
        if not allowed:
            return JSONResponse(
                {"ok": False, "sev": "blocked",
                 "detail": f"The speed test would go over your token "
                           f"budget: {reason}"})
        # A cold local model would charge its whole load time to the
        # measurement and leave every ETA in the app pessimistic, so load it
        # first and time the generation only. Same user-initiated load the
        # wizard offers — a speed test is always a click.
        warm = None
        if provider_id == "openai_compat" and (cfg.get("base_url") or "").strip():
            from .. import health
            warm = health.warm_model(cfg["base_url"].strip(), bare)
            if not warm["ok"]:
                return JSONResponse(
                    {"ok": False, "sev": "error",
                     "detail": f"Could not load {bare}: "
                               f"{warm['detail']}"[:300]})
        start = time.time()
        try:
            result = ai.call(prompt, selector, timeout=180, task="speed-test")
        except ai.ClaudeError as e:
            return JSONResponse({"ok": False, "sev": "error",
                                 "detail": f"{bare} did not answer: "
                                           f"{e}"[:300]})
        duration = max(0.1, time.time() - start)
        budget.record(con, None, "speed-test", selector, None,
                      result["input_tokens"], result["output_tokens"], False)
        tps = round(result["output_tokens"] / duration, 1)
        speeds = json.loads(db.get_setting(con, "model_speeds") or "{}")
        speeds[selector] = {"tps": tps, "at": time.time()}
        db.set_setting(con, "model_speeds", json.dumps(speeds))
    article = budget.fmt_secs(budget.article_seconds(tps))
    note = (f"{tps} tokens/sec ({result['output_tokens']} tokens in "
            f"{duration:.1f}s)")
    if warm and warm.get("seconds"):
        note += f", warmed up in {warm['seconds']}s"
    # The backend's per-article figure is rendered server-side, so hand the
    # fresh one back: a speed test must not leave a stale number on screen.
    return JSONResponse({"ok": True, "tps": tps, "sev": "success",
                         "model": bare,
                         "article_display": article,
                         "is_prose": bare == (cfg.get("prose_model") or ""),
                         "detail": f"{note} → {article}/article",
                         "said": f"{bare}: {tps} tokens/sec, about "
                                 f"{article} per article."})


@router.get("/settings/health.json")
def settings_health(provider: str = "", live: int = 0):
    from .. import health
    with db_conn() as con:
        result = health.run_checks(con, provider or None, live=bool(live))
    return JSONResponse(result)


@router.get("/settings/models.json")
def settings_models(provider: str):
    from .. import health
    with db_conn() as con:
        models = health.discover_models(con, provider)
    return JSONResponse({"provider": provider, "models": models})


# ---------- Static export ----------

TYPE_LABELS = {"character": "Characters", "location": "Locations",
               "faction": "Factions", "concept": "Concepts & Lore", "item": "Items"}

_ENTITY_HREF = re.compile(r'href="/world/\d+/entity/(\d+)"')
_OTHER_APP_HREF = re.compile(r'href="/world/[^"]*"')


@router.post("/world/{world_id}/export_obsidian")
def export_obsidian(request: Request, world_id: int):
    """Markdown export: the wiki as an Obsidian vault — a folder of .md notes
    with [[wikilinks]], YAML frontmatter, and per-category folders. Honours the
    as-of cookie like the static export."""
    from .. import obsidian
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        allowed = asof_state["allowed"] if asof_state else None
        entities = [dict(r) for r in con.execute(
            "SELECT id, name, type, summary FROM entities WHERE world_id=? "
            "AND status='active' ORDER BY name COLLATE NOCASE",
            (world_id,)).fetchall()]
        if allowed is not None:
            visible = asof.visible_entities(con, world_id, allowed)
            entities = [e for e in entities if e["id"] in visible]
        names = obsidian.note_names(entities)
        out = web.EXPORT_DIR / f"{world['name']} (Obsidian)"
        out.mkdir(parents=True, exist_ok=True)
        assets = out / "_assets"
        for e in entities:
            view = pages.entity_view(con, e["id"], world_id, allowed=allowed)
            view["entity"] = dict(view["entity"])
            portrait_ref = None
            p = portrait_file(e["id"])
            if p:
                assets.mkdir(parents=True, exist_ok=True)
                portrait_ref = f"portrait-{e['id']}{p.suffix}"
                (assets / portrait_ref).write_bytes(p.read_bytes())
            folder = out / obsidian.TYPE_LABELS.get(e["type"], e["type"])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{names[e['id']]}.md").write_text(
                obsidian.entity_note(view, names, world["name"],
                                     portrait_ref, asof_state),
                encoding="utf-8")
        labels = web.type_labels(world_id)
        sections = [{"label": labels.get(t, t),
                     "entries": [e for e in entities if e["type"] == t]}
                    for t in labels]
        (out / "Home.md").write_text(
            obsidian.home_note(world["name"], sections, names,
                               time.strftime("%Y-%m-%d"), asof_state),
            encoding="utf-8")
    msg = f"Obsidian vault exported: {len(entities)} notes in {out}"
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/export")
def export_world(request: Request, world_id: int):
    """Static wiki export, styled like the live pages. Honours the as-of cookie:
    with a cap set, the export is a spoiler-safe wiki up to that chapter."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        allowed = asof_state["allowed"] if asof_state else None
        out = web.EXPORT_DIR / world["name"]
        out.mkdir(parents=True, exist_ok=True)
        stale = {s["entity_id"]: s for s in mentions.staleness(con, world_id)}
        alias_map: dict[int, list[str]] = {}
        for r in con.execute(
            "SELECT a.entity_id, a.alias FROM aliases a "
            "JOIN entities e ON a.entity_id=e.id WHERE e.world_id=?",
            (world_id,)).fetchall():
            alias_map.setdefault(r["entity_id"], []).append(r["alias"])
        entities = []
        for r in con.execute(
            "SELECT e.id, e.name, e.type, e.summary, p.kind AS page_kind "
            "FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
            "WHERE e.world_id=? AND e.status='active' "
            "ORDER BY e.name COLLATE NOCASE", (world_id,)).fetchall():
            s = stale.get(r["id"], {})
            entities.append({**dict(r), "aliases": alias_map.get(r["id"], []),
                             "total_mentions": s.get("total_mentions", 0),
                             "chapters_ago": s.get("chapters_ago")})
        if allowed is not None:
            visible = asof.visible_entities(con, world_id, allowed)
            entities = [e for e in entities if e["id"] in visible]
        exported = {e["id"] for e in entities}
        generated = time.strftime("%Y-%m-%d")
        # Exports bypass render(), so the theme rides along explicitly and the
        # static pages match the live wiki's look.
        from .. import themes
        theme_css, _theme = themes.active_css(con)
        labels = web.type_labels(world_id)

        def rewrite(body: str) -> str:
            # Entity links point at their exported page; everything else in the
            # app (chapters, search, ...) has no static counterpart.
            body = _ENTITY_HREF.sub(
                lambda m: (f'href="entity-{m.group(1)}.html"'
                           if int(m.group(1)) in exported else 'href="#"'), body)
            return _OTHER_APP_HREF.sub('href="#"', body)

        for e in entities:
            view = pages.entity_view(con, e["id"], world_id, allowed=allowed)
            view["entity"] = dict(view["entity"])
            view["fact_appendix"] = [
                {**g, "facts": [{**f, "html": rewrite(f["html"])} for f in g["facts"]]}
                for g in view["fact_appendix"]]
            portrait_name = None
            p = portrait_file(e["id"])
            if p:
                portrait_name = f"portrait-{e['id']}{p.suffix}"
                (out / portrait_name).write_bytes(p.read_bytes())
            (out / f"entity-{e['id']}.html").write_text(
                jinja_env.get_template("export_entity.html").render(
                    world=dict(world), v=view, body=rewrite(view["page_html"]),
                    asof=asof_state, portrait_name=portrait_name,
                    exported=exported, generated=generated, theme_css=theme_css,
                    type_label=labels.get(e["type"], e["type"])),
                encoding="utf-8")
        sections = [{"key": t, "label": labels.get(t, t),
                     "entries": [e for e in entities if e["type"] == t]}
                    for t in labels]
        counts = {"prose": 0, "stub": 0, "manual": 0}
        for e in entities:
            kind = e["page_kind"] if e["page_kind"] in ("prose", "manual") else "stub"
            counts[kind] += 1
        (out / "index.html").write_text(
            jinja_env.get_template("export_index.html").render(
                world=dict(world), sections=sections, total=len(entities),
                counts=counts, generated=generated, asof=asof_state,
                theme_css=theme_css),
            encoding="utf-8")
    msg = f"Static wiki exported: {len(entities)} pages in {out}"
    return RedirectResponse(f"/world/{world_id}?msg={quote(msg)}", status_code=303)
