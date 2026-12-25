"""The rapid-fire review queue, on the rebuilt record.

The volume problem in one number: a full pass over his corpus produces roughly
2,900 machine decisions. The bottleneck is DECISIONS PER MINUTE, so this screen
optimises for deciding rather than for reading - one card, everything needed to
judge it, and four keys.

Cards are sent to the browser in BATCHES and advanced client-side, with the
ruling posted in the background. A round trip per card would put a hundred
milliseconds between every decision, and at 2,900 items that is the difference
between a session and an afternoon.

This router talks to `db_next` and nothing else. It shares the app's shell and
theme through `web.render`, which reads the OLD database for appearance - the
two coexist until cutover.
"""
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import (HTMLResponse, JSONResponse,
                               RedirectResponse)

from .. import (ai, confidence, db_next as dn, dials, matrix, oversight,
                profiles, review, scan, web)
from ..web import render

router = APIRouter()

BATCH = 25


def _con():
    return dn.connect()


def _world_row(con, world_id):
    if world_id is None:
        return None
    row = con.execute("SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone()
    return dict(row) if row else None


def _world(con, world_id=None):
    """The world this screen is about.

    IT USED TO BE `ORDER BY id LIMIT 1`, ALWAYS - and not one route in this
    module took a world, so every rebuilt surface showed the LOWEST-ID world
    whatever world he thought he was in. On a library of three, two of them had
    no rebuilt queue at all: not a hidden one, no URL reached them. The
    sidebar hid it, because the Author nav group is world-scoped and its Queue
    entry renders `/world/{id}/queue` - which was the LEGACY screen. So the
    old approval queue was not merely still present, it was the only queue
    those worlds had. His report, 2026-09-01: *"Unified Queue is only unified
    per world, still have the old approval queue."*

    A NAMED WORLD THAT DOES NOT EXIST IS AN ERROR, not a reason to show him
    somebody else's book. That was the whole failure: a missing answer quietly
    became a wrong one.
    """
    if world_id:
        row = con.execute("SELECT id FROM worlds WHERE id=?",
                          (world_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such world")
        return row["id"]
    row = con.execute("SELECT id FROM worlds ORDER BY id LIMIT 1").fetchone()
    return row["id"] if row else None


def _any_world(con):
    """The world an unprefixed legacy URL should land on.

    The old paths (`/queue`, `/review`, ...) are kept as redirects so a
    bookmark or an old link still works, and they have to choose SOMETHING.
    There is no "current world" in this app - the world lives in the URL, and
    that is the design rather than an omission - so the first one is the only
    honest answer. It is the same answer the old `_world` gave; the difference
    is that it is now one redirect he can see in the address bar instead of a
    silent substitution on every screen.
    """
    row = con.execute("SELECT id FROM worlds ORDER BY id LIMIT 1").fetchone()
    return row["id"] if row else None


def _cards(con, world_id, kind, group, limit=BATCH, skip_ids=()):
    """The next batch, new records and proposed changes together.

    `skip_ids` carries what the browser is already holding, and a proposal and
    a row can share an id - they are different id spaces - so the exclusion
    key is the PAIR. Without that, showing fact 12 would hide proposal 12.
    """
    out = []
    for row in review.stream(con, world_id, kind=kind, group_by=group):
        key = f"{row.get('proposal_id') or 0}:{row['id']}"
        if key in skip_ids or row["id"] in skip_ids:
            continue
        c = review.card(con, kind, row["id"], row.get("action", "create"),
                        row.get("proposal_id"))
        if not c:
            continue          # ruled or gone moot between the two queries
        c["chapter_id"] = row["chapter_id"]
        c["proposal_id"] = row.get("proposal_id")
        c["key"] = key
        out.append(c)
        if len(out) >= limit:
            break
    return out


def _progress(con, world_id, kind, group):
    """How much is left, and WHERE.

    A queue of 2,900 whose only feedback is a number counting down does not
    feel finite. Per-chapter counts turn "107 waiting" into "chapters 1 and 2
    are clear, you are halfway through 3", which is the difference between a
    grind with an end and one without.
    """
    rows = review.pending(con, world_id, kind=kind, group_by=group)
    per: dict = {}
    for r in rows:
        per[r["chapter_id"]] = per.get(r["chapter_id"], 0) + 1
    titles = {c["id"]: (c["title"] or f"Chapter {c['ordinal']}", c["ordinal"])
              for c in con.execute(
                  "SELECT c.id, c.title, c.ordinal FROM chapters c "
                  "JOIN works w ON c.work_id=w.id JOIN stories s "
                  "ON w.story_id=s.id WHERE s.world_id=? ORDER BY c.ordinal",
                  (world_id,))}
    chapters = [{"id": cid, "title": t[0], "ordinal": t[1],
                 "left": per.get(cid, 0)} for cid, t in titles.items()]
    return {"total": len(rows), "chapters": chapters}


@router.get("/world/{world_id}/review", response_class=HTMLResponse)
def review_screen(request: Request, world_id: int, kind: str = "fact",
                  group: str = "chapter"):
    con = _con()
    try:
        world_id = _world(con, world_id)
        if world_id is None:
            return render(request, "review_next.html", world=None, cards=[],
                          waiting=0, kind=kind, group=group, counts={})
        counts = {}
        # EVERY REVIEWABLE KIND, which is `review.TABLE` and NOT
        # `oversight.KINDS`. Those are two different questions: oversight's
        # four are what the sweep may PROMOTE on its own, while entities and
        # aliases are scored differently and only a person rules on them.
        # Using the sweep's list here made three kinds unreachable -
        # relationships, entities and aliases - each supported by
        # `review.pending` the whole time and offered by nothing.
        for k in review.TABLE:
            try:
                counts[k] = len(review.pending(con, world_id, kind=k,
                                               group_by="kind"))
            except Exception:
                counts[k] = 0
        world = con.execute("SELECT * FROM worlds WHERE id=?",
                            (world_id,)).fetchone()
        cards = _cards(con, world_id, kind, group)
        return render(request, "review_next.html", world=dict(world),
                      cards=cards, waiting=counts.get(kind, 0), kind=kind,
                      group=group, counts=counts,
                      progress=_progress(con, world_id, kind, group),
                      groupings=review.GROUPINGS)
    finally:
        con.close()


@router.get("/world/{world_id}/review/cards")
def more_cards(world_id: int, kind: str = "fact", group: str = "chapter",
               exclude: str = ""):
    """The next batch. `exclude` carries what the browser has already shown, so
    a card is never handed out twice while its ruling is still in flight."""
    con = _con()
    try:
        world_id = _world(con, world_id)
        seen = {int(i) for i in exclude.split(",") if i.strip().isdigit()}
        cards = _cards(con, world_id, kind, group, skip_ids=seen)
        return JSONResponse({"cards": cards,
                             "progress": _progress(con, world_id, kind, group)})
    finally:
        con.close()


@router.post("/world/{world_id}/review/act")
async def act(request: Request, world_id: int):
    body = await request.json()
    kind = body.get("kind", "fact")
    target = int(body.get("id", 0))
    action = body.get("action", "")
    con = _con()
    try:
        try:
            return _act(con, body, kind, target, action, world_id)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        con.close()


def _act(con, body, kind, target, action, world_id):
    """One ruling, so the route above can wrap it.

    Split out for the `try` alone: `census.overrule` REFUSES a ruling it
    cannot stand behind — no owner chosen for a nickname, a kind this
    world does not know — and a refusal has to reach him as an error he
    can read. Finding 21a is what happens otherwise: the card vanished,
    the counter went up, and nothing was ruled, because the browser's
    `.json()` threw on a 500 whose body is HTML and the catch treated
    that as success.
    """
    world_id = _world(con, world_id)
    opts = body.get("options") or {}
    # A CHANGE GOES TO THE CHANGE MACHINERY. `authority.resolve` knows all
    # eighteen kind/action pairs; re-deriving any of that here would be a
    # second implementation of what accepting a proposal means, which is
    # the split this port exists to close.
    if body.get("proposal_id"):
        out = review.rule_proposal(
            con, world_id, int(body["proposal_id"]), action,
            keep=opts.get("keep"), send_to=opts.get("send_to") or None,
            delete=bool(opts.get("delete")))
        if out.get("error"):
            return JSONResponse({"error": out["error"]}, status_code=400)
        out["progress"] = _progress(con, world_id, kind,
                                    body.get("group", "chapter"))
        return JSONResponse(out)
    if action == "approve":
        # THE DUPLICATE GUARD, ON THE ORDINARY PATH TOO. It refuses to
        # approve an entity carrying a duplicate hint or a spin-off, and
        # it ran ONLY in bulk - so the normal way of approving one, on
        # both views, skipped the guard that exists to protect exactly
        # this case. (Finding 11, open since the 2026-08-31 queue audit.)
        #
        # A DELIBERATE OVERRIDE IS NOT THE SAME AS SWEEPING PAST IT: the
        # drawer's own merge verb settles a duplicate, and approving with
        # `keep_apart` is him saying he looked and they are two things.
        if (_needs_a_look(con, kind, target)
                and not body.get("keep_apart")):
            return JSONResponse(
                {"error": "needs_a_look",
                 "why": "This looks like a duplicate or a spin-off. "
                        "Merge it, or say they are separate."},
                status_code=409)
        if body.get("keep_apart") and kind == "entity":
            con.execute("UPDATE entities SET dup_hint_entity_id=NULL "
                        "WHERE id=?", (target,))
            con.execute("DELETE FROM spinoff_proposals WHERE entity_id=?",
                        (target,))
            con.commit()
        out = review.approve(con, kind, target, world_id=world_id,
                             options=opts)
    elif action == "merge":
        # A CANDIDATE'S MERGE TARGET COMES FROM ITS OWN OPTION. Same verb,
        # same sentence — "these two are one thing" — and a different
        # field name because the drawer declares one per kind.
        into = opts.get("cast_owner") if kind == "cast"                 else opts.get("merge_into")
        out = review.merge(con, kind, target, world_id=world_id,
                           into=int(into or 0),
                           misspelling=bool(opts.get("misspelling")))
        if not out.get("merged"):
            return JSONResponse({"error": out.get("why", "merge failed")},
                                status_code=400)
    elif action == "reject":
        out = review.reject(con, kind, target, world_id=world_id,
                            options=opts)
    elif action == "skip":
        out = review.skip(con, kind, target, world_id=world_id)
    elif action == "refile":
        out = review.refile(con, kind, target, world_id=world_id)
        if out.get("error"):
            return JSONResponse({"error": out["error"]}, status_code=400)
    elif action == "edit":
        out = review.edit(con, kind, target, body.get("text", ""),
                          world_id=world_id)
    else:
        return JSONResponse({"error": f"unknown action {action!r}"},
                            status_code=400)
    out["progress"] = _progress(con, world_id, kind,
                                body.get("group", "chapter"))
    return JSONResponse(out)


@router.get("/world/{world_id}/queue", response_class=HTMLResponse)
def queue_screen(request: Request, world_id: int, kinds: str = "",
                 bands: str = "", actions: str = ""):
    """THE LIST. Same queue as `/review`, same rulings, different UI.

    His ruling, 2026-08-30: two systems over one queue - *"an overview which
    is the massive queue we have now ... in a long list of facts grouped by
    chapter, then grouped by type within that chapter"*, and the Tinder beside
    it. Both do everything; which one suits depends on the person and the job.
    """
    con = _con()
    try:
        world_id = _world(con, world_id)
        if world_id is None:
            return render(request, "queue_all.html", world=None, blocks=[],
                          total=0, kinds=[], bands=[], counts={},
                          actions=[], action_chips=[])
        want = [k for k in kinds.split(",") if k in review.TABLE] or None
        band = [b for b in bands.split(",") if b] or None
        acts = [a for a in actions.split(",") if a] or None
        blocks = review.everything(con, world_id, kinds=want, bands=band,
                                   actions=acts)
        counts = review.pending_counts(con, world_id)
        world = con.execute("SELECT * FROM worlds WHERE id=?",
                            (world_id,)).fetchone()
        return render(request, "queue_all.html", world=dict(world),
                      blocks=blocks, total=sum(b["count"] for b in blocks),
                      kinds=want or [], bands=band or [], counts=counts,
                      actions=acts or [],
                      # Which kinds offer the fifth verb, read off the ONE
                      # declaration - the row template must not restate it.
                      merge_kinds=next(v["kinds"] for v in review.VERBS
                                       if v["key"] == "merge"),
                      # THE CHIPS ARE BUILT UNFILTERED, so narrowing to one
                      # decision does not leave him on a screen offering only
                      # the decision he already picked.
                      action_chips=review.actions_offered(con, world_id))
    finally:
        con.close()


@router.get("/world/{world_id}/queue/card.json")
def queue_card(world_id: int, kind: str, id: int, action: str = "create",
               proposal_id: int = 0):
    """One row's full detail, for the list's expandable card. The SAME `card`
    the Tinder renders, so the two surfaces can never disagree about what a
    row says."""
    con = _con()
    try:
        return JSONResponse(
            review.card(con, kind, id, action, proposal_id or None) or {})
    finally:
        con.close()


def _needs_a_look(con, kind: str, target_id: int) -> bool:
    """Rows bulk approve must not touch, whatever else it sweeps.

    Only entities can carry either of these today; the check is written per
    kind rather than per table so a second kind growing a duplicate hint does
    not silently walk past it.
    """
    if kind != "entity":
        return False
    row = con.execute("SELECT dup_hint_entity_id FROM entities WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return False
    if row["dup_hint_entity_id"]:
        return True
    try:
        return bool(con.execute(
            "SELECT 1 FROM spinoff_proposals WHERE entity_id=?",
            (target_id,)).fetchone())
    except Exception:                                         # noqa: BLE001
        return False        # the table belongs to the old record's surfaces


@router.post("/world/{world_id}/queue/bulk")
async def queue_bulk(request: Request, world_id: int):
    """Rule on a run of rows at once.

    Carried across from the old entity queue, which had it and the Tinder did
    not - and it is what keeps a sixty-item chapter from being sixty separate
    decisions. Every ruling goes through `review`, so bulk and single leave
    identical records and undo works the same on both.
    """
    body = await request.json()
    action = body.get("action", "")
    items = body.get("items") or []
    if action not in ("approve", "reject", "skip"):
        return JSONResponse({"error": f"unknown action {action!r}"},
                            status_code=400)
    con = _con()
    try:
        world_id = _world(con, world_id)
        done, failed, skipped = 0, [], []
        for it in items:
            kind, target = it.get("kind", ""), int(it.get("id", 0))
            if kind not in review.TABLE:
                failed.append(it)
                continue
            # THE DUPLICATE GUARD, carried over from the old entity queue.
            # Bulk APPROVE refuses anything carrying a duplicate hint or a
            # spin-off proposal: those are exactly the rows a person has to
            # look at, and sweeping one into canon unseen is the mistake the
            # queue exists to prevent. Rejection has no carve-out - clearing
            # junk in bulk is the whole point of bulk.
            if action == "approve" and _needs_a_look(con, kind, target):
                skipped.append({**it, "why": "duplicate or spin-off: judge it "
                                             "on its own"})
                continue
            try:
                getattr(review, action)(con, kind, target, world_id=world_id)
                done += 1
            except Exception as e:                            # noqa: BLE001
                failed.append({**it, "why": str(e)[:120]})
        return JSONResponse({"done": done, "failed": failed,
                             "skipped": skipped})
    finally:
        con.close()


@router.post("/world/{world_id}/queue/group")
async def queue_group(request: Request, world_id: int):
    """Rule on a named group at once - "all of chapter 2", "all its facts".

    His ruling, 2026-09-01. The ids come from the SCREEN rather than from a
    chapter number, because the block he pressed is what he means: entities
    and aliases sit in a chapter block without having a citation, and the list
    is filtered. See `review.rule_group`.
    """
    body = await request.json()
    action = body.get("action", "")
    items = body.get("items") or []
    con = _con()
    try:
        world_id = _world(con, world_id)
        try:
            out = review.rule_group(con, world_id, items, action,
                                    guard=_needs_a_look)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(out)
    finally:
        con.close()


@router.post("/world/{world_id}/review/undo")
def undo(world_id: int):
    con = _con()
    try:
        return JSONResponse(review.undo(con, _world(con, world_id)))
    finally:
        con.close()

# --------------------------------------------------------------------------
# Shape two: a chapter at a time
# --------------------------------------------------------------------------
@router.get("/world/{world_id}/review/blocks", response_class=HTMLResponse)
def blocks_screen(request: Request, world_id: int, scope: str = ""):
    con = _con()
    try:
        world_id = _world(con, world_id)
        sc = oversight.scopes(con)
        d = oversight.dials(con, **sc)
        chosen, came_from = oversight.block_scope(con, **sc)
        if scope in review.BLOCK_SCOPES:
            chosen, came_from = scope, "you"
        return render(request, "review_blocks.html",
                      world=_world_row(con, world_id),
                      chapters=review.blocks(con, world_id, dials=d,
                                             scope=chosen) if world_id else [],
                      scope=chosen, scope_from=came_from,
                      scopes=review.BLOCK_SCOPES, dials=d)
    finally:
        con.close()


@router.post("/world/{world_id}/review/block")
async def rule_block(request: Request, world_id: int):
    body = await request.json()
    con = _con()
    try:
        world_id = _world(con, world_id)
        d = oversight.dials(con, **oversight.scopes(con))
        # `kinds` is the per-group button: "accept all facts" is the same
        # ruling as "accept the chapter", narrowed to one table.
        kinds = tuple(k for k in (body.get("kinds") or ()) if k in review.TABLE)
        out = review.rule_block(con, world_id, int(body.get("chapter_id", 0)),
                                body.get("action", "approve"), dials=d,
                                only_ids=body.get("ids") or None,
                                **({"kinds": kinds} if kinds else {}))
        return JSONResponse(out)
    finally:
        con.close()


# --------------------------------------------------------------------------
# Shape three: the exception list
# --------------------------------------------------------------------------
@router.get("/world/{world_id}/review/exceptions", response_class=HTMLResponse)
def exceptions_screen(request: Request, world_id: int, why: str = ""):
    con = _con()
    try:
        world_id = _world(con, world_id)
        d = oversight.dials(con, **oversight.scopes(con))
        rows = review.exceptions(con, world_id, dials=d) if world_id else []
        if why in review.EXCEPTION_KINDS:
            rows = [r for r in rows if r["why"] == why]
        counts = {}
        for r in (review.exceptions(con, world_id, dials=d) if world_id else []):
            counts[r["why"]] = counts.get(r["why"], 0) + 1
        return render(request, "review_exceptions.html",
                      world=_world_row(con, world_id), rows=rows,
                      why=why, whys=review.EXCEPTION_KINDS, counts=counts,
                      dials=d)
    finally:
        con.close()


# --------------------------------------------------------------------------
# Where the level is set
# --------------------------------------------------------------------------
@router.get("/world/{world_id}/settings/dials", response_class=HTMLResponse)
def dial_screen(request: Request, world_id: int, area: str = "",
                advanced: int = 0):
    """Every dial, grouped by area, with what it resolves to and why (9.5).

    HIS UI PHILOSOPHY, 2026-09-02: *"as low friction as possible for a naive
    user, but still providing options for a power user."* So the page opens
    on the twenty-odd dials an ordinary writer might change, with one control
    to unfold the other forty — not two modes and not a compromise. The
    default wins the surface; the power user wins the reach.

    EVERY ROW SAYS WHERE ITS VALUE CAME FROM. That is the whole point of the
    six-layer matrix: "why did this run behave that way" is meant to be a
    lookup rather than an investigation, and until now the trail was stored
    and shown nowhere.
    """
    con = _con()
    try:
        world_id = _world(con, world_id)
        sc = oversight.scopes(con)
        try:
            res = matrix.resolve(con, "extract", **sc)
        except matrix.UnassignedTask:
            # A LIBRARY IMPORT REFUSES EVERY CALL AND A RUNNING APP DOES NOT
            # (finding 4): `task_strengths` is seeded by `app.py` at startup,
            # deliberately, so `UnassignedTask` refuses rather than guesses.
            # That is right for a CALL and wrong for a screen — a settings
            # page that 500s because the seed has not run yet tells a writer
            # their install is broken when it is merely new. Shipped defaults,
            # honestly labelled.
            res = None
        rows = []
        for key, label, helptext, group in dials.grouped(
                advanced=bool(advanced)):
            if area and key != area:
                continue
            got = []
            for d in group:
                value = res.get(d.name) if res else None
                if value is None:
                    value = matrix.DEFAULTS.get(d.name)
                won = res.won.get(d.name, "default") if res else "default"
                got.append({
                    "d": d, "value": value,
                    "won": won,
                    # ONE WORD FOR WHERE IT CAME FROM. `profile_file` and
                    # `tier:strict` are the matrix's own layer names; the
                    # trail stays on hover for anyone who wants it.
                    "source": web.dial_source(won),
                    "profile_value": profiles.dials_of(
                        sc.get("profile") or "").get(d.name),
                })
            rows.append({"key": key, "label": label, "help": helptext,
                         "dials": got})
        return render(request, "settings_dials.html",
                      world=_world_row(con, world_id), areas=rows,
                      shown_count=sum(len(a["dials"]) for a in rows),
                      total_count=len(dials.TABLE),
                      area=area, advanced=bool(advanced),
                      all_areas=dials.AREAS,
                      profile=sc.get("profile") or "",
                      NUMBER=dials.NUMBER, RATIO=dials.RATIO)
    finally:
        con.close()


@router.post("/world/{world_id}/settings/dials")
async def save_dials(request: Request, world_id: int):
    """Write one profile-layer override per field that changed.

    A BLANK FIELD CLEARS THE OVERRIDE rather than writing an empty value —
    the only way back to what the profile says once something has been typed
    over it. FastAPI hands an absent field its default, so "blank means
    clear" needs the form to post every field it rendered, which it does.

    THE VALUE IS CHECKED AGAINST THE DIAL'S OWN VOCABULARY, in Python, on the
    way in. A form is untrusted: `dials.clean` is the one place that knows
    what `cleanup` may be set to, and a value it refuses is dropped rather
    than stored for the matrix to trip over later.
    """
    form = await request.form()
    con = _con()
    try:
        world_id = _world(con, world_id)
        profile = oversight.active_profile(con)
        saved = cleared = 0
        for name in dials.NAMES:
            field = f"dial_{name}"
            if field not in form:
                continue
            raw = str(form.get(field) or "").strip()
            value = dials.clean(name, raw)
            if value is None:
                con.execute("DELETE FROM dials WHERE layer='profile' AND "
                            "scope=? AND name=?", (profile, name))
                cleared += 1
            else:
                matrix.set_dial(con, "profile", profile, name, value)
                saved += 1
        con.commit()
        confidence.forget_anchor_weights()
        return web.flash(f"/world/{world_id}/settings/dials",
                         f"{saved} setting(s) saved, {cleared} handed back "
                         "to the profile.")
    finally:
        con.close()


@router.get("/world/{world_id}/settings/oversight", response_class=HTMLResponse)
def oversight_screen(request: Request, world_id: int):
    con = _con()
    try:
        world_id = _world(con, world_id)
        sc = oversight.scopes(con)
        d = oversight.dials(con, **sc)
        return render(request, "settings_oversight.html",
                      world=_world_row(con, world_id), dials=d,
                      levels=oversight.LEVELS, table=oversight.LEVEL_TABLE,
                      profile=sc["profile"], scopes_=review.BLOCK_SCOPES,
                      block_scope=oversight.block_scope(con, **sc),
                      would=oversight.preview(con, world_id, **sc)
                            if world_id else None)
    finally:
        con.close()


@router.post("/settings/oversight")
def save_oversight(level: str = Form(""), bar: str = Form(""),
                   protect: str = Form(""), audit: str = Form(""),
                   block: str = Form("")):
    """One profile-layer dial per field. A BLANK field clears the override and
    lets the level's own value stand again, which is the only way back to a
    default once something has been typed over it."""
    con = _con()
    try:
        profile = oversight.active_profile(con)
        for name, value, ok in (
                ("oversight", level, level in oversight.LEVELS),
                ("oversight_bar", bar, _num(bar) is not None),
                ("oversight_protect", protect, _num(protect) is not None),
                ("oversight_audit", audit, _num(audit) is not None),
                ("block_scope", block, block in review.BLOCK_SCOPES)):
            if ok:
                matrix.set_dial(con, "profile", profile, name, value)
            elif value == "":
                con.execute("DELETE FROM dials WHERE layer='profile' AND "
                            "scope=? AND name=?", (profile, name))
        con.commit()
        return RedirectResponse("/settings/oversight?msg=Oversight+saved",
                                status_code=303)
    finally:
        con.close()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@router.post("/world/{world_id}/review/sweep")
def run_sweep(request: Request, world_id: int):
    """Apply the current level to everything already waiting.

    The sweep normally runs at the end of a run. This is the same call for the
    case that matters after a settings change: he has just lowered oversight
    and wants the rows it would now promote promoted, without rescanning."""
    con = _con()
    try:
        world_id = _world(con, world_id)
        return JSONResponse(oversight.sweep(con, world_id,
                                            **oversight.scopes(con)))
    finally:
        con.close()

# --------------------------------------------------------------------------
# Profiles: the card grid
# --------------------------------------------------------------------------
# WHAT THE SPEC CHIPS SAY. A profile's dials are internal vocabulary - `tier`,
# `call_depth`, `block_scope` - and the card is read by someone who has never
# seen any of them. These are the four that change what a run visibly does;
# the rest belong in the editor, not on a card.
SPEC_LABELS = (("oversight", "asks you"), ("call_depth", "article work"),
               ("length", "article length"), ("tier", "guidance"))


def _local(where: str, fallback: str = "/profiles") -> str:
    """A redirect target that cannot leave this app.

    `startswith("/")` is not enough: `//evil.com` passes it and browsers read
    it as protocol-relative, so a one-click control in the shell would be an
    open redirect.
    """
    where = (where or "").strip()
    return where if where.startswith("/") and not where.startswith("//")         else fallback


def _spec(prof: dict) -> list[tuple]:
    """The chips, in the card's language. `call_depth` gets its proper label
    from the module that owns it rather than the raw dial value, so the card
    and the run narration call the same thing by the same name."""
    from .. import call_depth
    out = []
    for name, label in SPEC_LABELS:
        value = prof["dials"].get(name)
        if not value:
            continue
        if name == "call_depth":
            value = call_depth.LABELS.get(call_depth.clean(value), value)
        out.append((label, value))
    return out


@router.get("/profiles", response_class=HTMLResponse)
def profiles_screen(request: Request):
    con = _con()
    try:
        world_id = _any_world(con)
        return render(request, "profiles.html",
                      world=_world_row(con, world_id),
                      categories=profiles.categories(),
                      active=profiles.active(con, world_id),
                      default_key=profiles.DEFAULT_PROFILE,
                      answered=profiles.first_run_answered(con),
                      axes=profiles.STAR_AXES, spec=_spec)
    finally:
        con.close()


@router.get("/profiles/start", response_class=HTMLResponse)
def first_run_screen(request: Request, next: str = "/profiles"):
    con = _con()
    try:
        world_id = _any_world(con)
        return render(request, "profiles_start.html",
                      world=_world_row(con, world_id),
                      intents=profiles.INTENTS, budgets=profiles.BUDGETS,
                      answered=profiles.first_run_answered(con),
                      active_profile=profiles.active(con, world_id),
                      by_key={p["key"]: p for p in profiles.all_profiles()},
                      next=_local(next),
                      submit_label="Save" if profiles.first_run_answered(con)
                                   else "Start")
    finally:
        con.close()


@router.post("/profiles/start")
def first_run_save(intent: str = Form(""), budget: str = Form("medium"),
                   next: str = Form("/profiles")):
    con = _con()
    try:
        out = profiles.answer_first_run(con, intent, budget, _world(con))
        where = _local(next)
        sep = "&" if "?" in where else "?"
        return RedirectResponse(
            f"{where}{sep}msg={out['profile']['name']}+it+is",
            status_code=303)
    finally:
        con.close()


@router.get("/profiles/{key}/export")
def export_profile(key: str):
    text = profiles.export_json(key)
    if text is None:
        return RedirectResponse("/profiles?msg=No+such+profile&sev=warn",
                                status_code=303)
    return Response(
        text, media_type="application/json",
        headers={"content-disposition":
                 f'attachment; filename="{key}.json"'})


@router.post("/profiles/duplicate")
def duplicate_profile(source: str = Form(...)):
    """Fork a profile into one of his own, CARRYING THE DIALS HE HAS CHANGED.

    THE PARITY GAP THIS CLOSES (2026-09-05). `profiles.py` says it is built on
    the theme mechanism, and themes have new / duplicate / save / delete /
    import / export. Profiles had import / export / choose — so `save_user`
    and `delete_user` existed, were tested, and were reachable from no screen.
    Making your own profile meant hand-writing JSON and importing it, which
    is the one thing the design goal rules out.

    IT FOLDS IN THE STORED OVERRIDES, and that is the whole point of forking
    rather than copying the file. Settings → Dials writes what he changes to
    the `profile` LAYER, not to the profile's file; those edits then live on
    a key he does not own and are silently shared with every world using it.
    A fork resolves the file and the layer together and writes the ANSWER, so
    the copy behaves exactly like the thing he was looking at when he pressed
    it — and the original goes back to being what it ships as.
    """
    prof = profiles.get(source)
    if prof is None:
        return RedirectResponse("/profiles?msg=No+such+profile&sev=warn",
                                status_code=303)
    con = _con()
    try:
        stored = matrix.stored_dials(con, "profile", source)
    finally:
        con.close()
    # A key that does not collide, however many times he presses it.
    base = f"{prof['key']}-custom"
    key, n = base, 2
    while profiles.get(key):
        key, n = f"{base}-{n}", n + 1
    data = {k: prof[k] for k in ("category", "shape", "promise", "gain",
                                 "give_up", "stars", "order")}
    data["key"] = key
    data["name"] = f"{prof['name']} (my copy)"[:60]
    data["dials"] = {**prof["dials"], **stored}
    profiles.save_user(key, data)
    return RedirectResponse(
        f"/profiles?msg={quote_plus(data['name'] + ' created')}",
        status_code=303)


@router.post("/profiles/delete")
def delete_profile(key: str = Form(...)):
    """Remove one of his own. A bundled definition is never deleted — a fork
    SHADOWS it, so deleting the fork uncovers the original, which is the
    theme mechanism's rule and the reason an import can never destroy
    anything shipped."""
    con = _con()
    try:
        world_id = _world(con)
        # Never leave a world pointing at a profile that no longer exists.
        # `profiles.active` already degrades to the shipped default, but a
        # stale stored key is a thing to have to reason about later.
        if profiles.active(con, world_id) == key:
            profiles.choose(con, profiles.DEFAULT_PROFILE, world_id)
    finally:
        con.close()
    ok = profiles.delete_user(key)
    msg = ("Profile deleted." if ok else
           "Only your own profiles can be deleted; the shipped ones stay.")
    return RedirectResponse(f"/profiles?msg={quote_plus(msg)}"
                            + ("" if ok else "&sev=warn"), status_code=303)


@router.post("/profiles/import")
async def import_profile(request: Request):
    form = await request.form()
    upload = form.get("file")
    try:
        raw = await upload.read() if hasattr(upload, "read") else b""
        prof = profiles.import_json(raw.decode("utf-8"))
    except Exception as e:                                    # noqa: BLE001
        # A bad file is a bad file, not a crash: the author picked the wrong
        # thing in a file dialog, which is the most ordinary mistake there is.
        return RedirectResponse(
            f"/profiles?msg={quote_plus(f'That file is not a profile: {e}')}"
            "&sev=warn", status_code=303)
    # WHAT THE FILE ASKED FOR AND THIS BUILD DOES NOT HAVE. Dropping it in
    # silence is how an imported profile comes out doing less than it says.
    dropped = prof.get("dropped") or []
    msg = prof["name"] + " imported"
    if dropped:
        msg += (f" — {len(dropped)} setting(s) this version does not have "
                f"were ignored: {', '.join(dropped[:6])}"
                + ("…" if len(dropped) > 6 else ""))
    return RedirectResponse(
        f"/profiles?msg={quote_plus(msg)}" + ("&sev=warn" if dropped else ""),
        status_code=303)


@router.post("/profiles/choose")
def choose_profile(key: str = Form(""), next: str = Form("")):
    """`next` is what makes the shell switcher usable: switching from the
    middle of a wiki page has to put you back on that page, not on the
    picker."""
    con = _con()
    try:
        world_id = _any_world(con)
        where = _local(next)
        try:
            prof = profiles.choose(con, key, world_id)
        except ValueError:
            sep = "&" if "?" in where else "?"
            return RedirectResponse(f"{where}{sep}msg=No+such+profile&sev=warn",
                                    status_code=303)
        sep = "&" if "?" in where else "?"
        return RedirectResponse(
            f"{where}{sep}msg={quote_plus(prof['name'] + ' is now in use')}",
            status_code=303)
    finally:
        con.close()


# --------------------------------------------------------------------------
# The scan lives at /world/{id}/scan
# --------------------------------------------------------------------------
# There was a second scan screen here for a few hours, at /scan/next, with its
# own progress panel and its own three routes. His call was a FULL merge: the
# old preview already had the cost table, the model picker, the budget
# override and the shared run modal, and a second screen meant two of each to
# keep working. `routers/scans.py` now drives the rebuilt record, and this
# redirect is all that is left of the detour.
@router.get("/scan/next")
def scan_moved():
    con = _con()
    try:
        world_id = _any_world(con)
    finally:
        con.close()
    return RedirectResponse(f"/world/{world_id or 1}/scan", status_code=307)


# --------------------------------------------------------------------------
# The rebuilt surfaces moved under the world, 2026-09-01
# --------------------------------------------------------------------------
# They never took a world and so always showed the lowest-id one - see
# `_world`. These keep every old link and bookmark working, and they are
# REDIRECTS rather than aliases on purpose: the world belongs in the address
# bar, so landing here should visibly move him somewhere that says which book
# he is looking at.
_MOVED = ("/review", "/review/cards", "/review/blocks", "/review/exceptions",
          "/queue", "/queue/card.json", "/settings/oversight")


def _moved(path: str):
    def go(request: Request):
        con = _con()
        try:
            world_id = _any_world(con)
        finally:
            con.close()
        if not world_id:
            return RedirectResponse("/", status_code=307)
        q = request.url.query
        return RedirectResponse(f"/world/{world_id}{path}"
                                + (f"?{q}" if q else ""), status_code=307)
    return go


for _p in _MOVED:
    router.add_api_route(_p, _moved(_p), methods=["GET"],
                         include_in_schema=False)


# THE CALLS PAGE (2026-09-02, P0): the batching and thinking dials as visible
# toggles, at the profile layer, the same way oversight is. Rule 5 of the
# plan: no profile may hold a setting that is not a toggle somewhere.
#
# ALL FIVE BATCH DIALS SINCE 2026-09-05, plus `citation_width`. It listed the
# two batch dials that existed when it was written and never grew as the
# other three were built, so `payoff_batch`, `verify_batch` and
# `durability_batch` were on the general Dials screen and missing from the
# one page in the app whose whole subject is what a call costs.
CALL_DIALS = (
    ("citation_batch", "Claims per citation read",
     "1 asks about one claim at a time; higher shares one call between "
     "several claims, each with its own shortlist. The Claude CLI backend "
     "defaults to 6 because every call there is a fresh process."),
    ("sweep_batch", "Entities per missed-facts sweep",
     "1 asks about one entity at a time; 0 or 'all' puts every swept name "
     "in one call."),
    ("payoff_batch", "Questions per payoff call",
     "1 asks about one plot question at a time; 0 or 'all' puts every open "
     "question in one end-of-run call."),
    ("verify_batch", "Sections per article check",
     "1 reads one article section at a time; 0 or 'all' reads every section "
     "in one call. Only articles written at Checked depth pay this."),
    ("durability_batch", "Claims per moment check",
     "1 asks about one claim at a time; 0 or 'all' puts every nominated "
     "claim in one call."),
    ("citation_width", "Sentences offered",
     "How many candidate sentences a citation read chooses between. Wider "
     "costs prompt tokens and gives the reading more to work with."),
    ("think", "Thinking",
     "off, judgements or all. Judgement calls are citation reads, type and "
     "merge checks and thread checks; extraction never thinks."),
    ("empty_reask", "Re-ask an empty answer",
     "once or off. Only entities, events and facts on a chapter of twenty "
     "sentences or more are ever re-asked; an empty thread or alias list is "
     "an answer."),
)


@router.get("/settings/calls")
def calls_screen(request: Request):
    con = _con()
    try:
        profile = oversight.active_profile(con)
        stored = matrix.stored_dials(con, "profile", profile)
        rows = []
        for name, label, what in CALL_DIALS:
            got = matrix.layered(con, name, profile=profile)
            value = got[0] if isinstance(got, (tuple, list)) else got
            layer = (got[1] if isinstance(got, (tuple, list))
                     and len(got) > 1 else "")
            rows.append({"name": name, "label": label, "what": what,
                         "value": value, "layer": layer,
                         "override": stored.get(name, "")})
        # THE BACKEND IN PLAY, not `claude_cli` (2026-09-05). The row exists
        # to say "your backend already answers this differently" — naming a
        # backend he may not be using says it about the wrong one, and shows
        # nothing at all on the one he is.
        return render(request, "settings_calls.html", profile=profile,
                      rows=rows,
                      backend=matrix.stored_dials(
                          con, "backend", ai.active_provider_id(con)))
    finally:
        con.close()


@router.post("/settings/calls")
async def save_calls(request: Request):
    """One profile-layer dial per field; blank clears the override.

    READ OFF `CALL_DIALS` since 2026-09-05, not off a hand-written parameter
    list. The declaration and the saver had already drifted — three dials
    were added to the app and neither this list nor the one above grew — and
    a form field with no parameter is silently dropped, so the page would
    have shown a control that saved nothing.

    AND IT CLEARS THROUGH `matrix.clear_dial`, which is the one place that
    knows a cleared dial may have a cache behind it. The raw DELETE here
    bypassed the anchor-weight invalidation; harmless for these dials and
    exactly the kind of second implementation that stops being harmless.
    """
    form = await request.form()
    con = _con()
    try:
        profile = oversight.active_profile(con)
        for name, _label, _what in CALL_DIALS:
            value = str(form.get(name) or "").strip()
            if value:
                matrix.set_dial(con, "profile", profile, name, value)
            else:
                matrix.clear_dial(con, "profile", profile, name)
        con.commit()
        return RedirectResponse("/settings/calls?msg=Calls+saved",
                                status_code=303)
    finally:
        con.close()
