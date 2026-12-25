"""Plot threads and authorial notes."""
import html as html_mod
import time
import urllib.parse
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import asof, authority, budget, ingest, mentions, pages, web
from ..web import db_conn, get_or_404, render, world_folder

router = APIRouter()


@router.post("/world/{world_id}/threads/reread")
def threads_reread(request: Request, world_id: int, model: str = Form(""),
                   confirm: bool = Form(False)):
    """The thread pass, by its original address.

    KEPT AND DELEGATING, not removed: this is what the Timeline and Threads
    buttons have posted to since the pass was built, and a bookmark or a
    cached page must not break. The one implementation is the general preset
    launcher - `POST /world/{id}/secondlook/threads` - so there is no second
    place that decides what the threads job needs set.
    """
    from .scans import second_look_preset
    return second_look_preset(request, world_id, "threads", model=model,
                              confirm=confirm)


@router.get("/world/{world_id}/threads", response_class=HTMLResponse)
def threads_view(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)

        def _asof_filter(items: list[dict]) -> list[dict]:
            """Only threads planted by the cap; a payoff past it is unspoiled."""
            if not asof_state:
                return items
            out = []
            for t in items:
                if t["planted_chapter"] not in asof_state["allowed"]:
                    continue
                if t["resolved_chapter"] not in asof_state["allowed"]:
                    t = {**t, "thread_state": ("open" if t["thread_state"] == "paid_off"
                                              else t["thread_state"]),
                         "resolved_chapter": None, "resolved_ord": None}
                out.append(t)
            return out

        lmap = pages.link_map(con, world_id)
        threads = [{**dict(r), "description_html": pages.linkify_text(
                        lmap, html_mod.escape(r["description"]))}
                   for r in con.execute(
            "SELECT t.*, s.name AS story_name, "
            "cp.ordinal AS planted_ord, cr.ordinal AS resolved_ord "
            "FROM threads t JOIN stories s ON t.story_id=s.id "
            "LEFT JOIN chapters cp ON t.planted_chapter=cp.id "
            "LEFT JOIN chapters cr ON t.resolved_chapter=cr.id "
            "WHERE s.world_id=? ORDER BY COALESCE(cp.ordinal, 999), t.id",
            (world_id,)).fetchall()]
        threads = _asof_filter(threads)
        from .. import threadcheck as _tc
        counts = _tc.counts(con, world_id)
        # TWO STATES, AND BOTH DECIDE. `thread_state` says where the
        # QUESTION stands and `status` says where the ROW stands: a thread
        # the reread ruled was never a thread is `obsolete` with its
        # narrative state untouched, so splitting on `thread_state` alone
        # counted it as open. The Timeline had this right and this screen did
        # not, which is how one record answered "how many are open" twice.
        live = [t for t in threads if t["status"] != "obsolete"]
        sections = [
            ("Open", "open", [t for t in live if t["thread_state"] == "open"]),
            ("Paid off", "paid_off",
             [t for t in live if t["thread_state"] == "paid_off"]),
            ("Abandoned", "abandoned",
             [t for t in live if t["thread_state"] == "abandoned"]),
            # LISTED, NOT HIDDEN. Retiring is reversible, and a question
            # wrongly ruled out has to be findable to be put back.
            ("Retired", "retired",
             [t for t in threads if t["status"] == "obsolete"]),
        ]
        # Timeline: bar per thread across world reading order. Always every status,
        # independent of the table's open/all filter.
        all_threads = [dict(r) for r in con.execute(
            "SELECT t.*, cp.ordinal AS planted_ord, cr.ordinal AS resolved_ord "
            "FROM threads t JOIN stories s ON t.story_id=s.id "
            "LEFT JOIN chapters cp ON t.planted_chapter=cp.id "
            "LEFT JOIN chapters cr ON t.resolved_chapter=cr.id "
            "WHERE s.world_id=?", (world_id,)).fetchall()]
        all_threads = _asof_filter(all_threads)
        order = mentions.reading_order(con, world_id)
        if asof_state:
            order = [cid for cid in order if cid in asof_state["allowed"]]
        pos = {cid: i for i, cid in enumerate(order)}
        total = max(1, len(order))
        ordinals = {cid: r["ordinal"] for cid, r in
                    ((cid, con.execute("SELECT ordinal FROM chapters WHERE id=?",
                                       (cid,)).fetchone()) for cid in order)}
        timeline = []
        for t in all_threads:
            p = pos.get(t["planted_chapter"])
            if p is None:
                continue
            r_ = pos.get(t["resolved_chapter"])
            end = r_ if r_ is not None else total - 1
            timeline.append({
                "desc": t["description"], "thread_state": t["thread_state"],
                # RETIRED IS A THIRD THING, not a narrative state. The chart
                # coloured by `thread_state` alone, so a thread ruled never to
                # have been a question kept the live yellow of the question it
                # was raised as - 167 of his 215 bars.
                "retired": t["status"] == "obsolete",
                "left": 100 * p / total, "width": max(1.2, 100 * (end - p + 1) / total),
                "planted_ord": t["planted_ord"], "resolved_ord": t["resolved_ord"],
            })
        timeline.sort(key=lambda x: x["left"])
        # TWO LISTS, so the template folds one away without deciding what
        # retired MEANS - that rule lives here, once, beside the sections.
        retired_bars = [b for b in timeline if b["retired"]]
        timeline = [b for b in timeline if not b["retired"]]
        step = max(1, total // 12)
        axis = [{"left": 100 * i / total, "label": f"Ch {ordinals[order[i]]}"}
                for i in range(0, total, step)]
        chapter_options = [{"id": cid, "label": f"Ch {ordinals[cid]}"} for cid in order]
    return render(request, "threads.html", world=dict(world), sections=sections,
                  timeline=timeline, retired_bars=retired_bars,
                  axis=axis, chapter_options=chapter_options,
                  asof=asof_state,
                  # THE SAME NUMBERS THE TIMELINE SHOWS, from the same
                  # function. Summing the sections here is what let this
                  # screen say 215 while the Timeline said 203.
                  open_count=counts["open"], closed_count=counts["closed"])


@router.post("/world/{world_id}/threads/{thread_id}/edit")
def thread_edit(world_id: int, thread_id: int, planted_chapter: str = Form(""),
                resolved_chapter: str = Form("")):
    with db_conn() as con:
        planted = int(planted_chapter) if planted_chapter.strip().isdigit() else None
        resolved = int(resolved_chapter) if resolved_chapter.strip().isdigit() else None
        row = con.execute("SELECT thread_state FROM threads WHERE id=?",
                          (thread_id,)).fetchone()
        if row:
            if resolved is not None:
                state = "paid_off"
            elif row["thread_state"] == "paid_off":
                state = "open"  # payoff cleared: the thread is open again
            else:
                state = row["thread_state"]
            con.execute(
                "UPDATE threads SET planted_chapter=?, resolved_chapter=?, thread_state=?, "
                "authority=? WHERE id=?",
                (planted, resolved, state, authority.author_default(con), thread_id))
            con.commit()
    return RedirectResponse(f"/world/{world_id}/threads", status_code=303)


@router.post("/world/{world_id}/threads/{thread_id}/close")
def thread_close(request: Request, world_id: int, thread_id: int):
    """Quick-close from the Health page: the payoff already happened on the
    page — mark the thread paid off at the latest chapter of ITS OWN story
    (a payoff can't live in another story). Answers JSON so the Health list
    resolves in place instead of reloading."""
    wants_json = "application/json" in request.headers.get("accept", "")
    ok, msg = False, "Thread not found."
    with db_conn() as con:
        row = con.execute(
            "SELECT t.id, t.story_id FROM threads t JOIN stories s ON t.story_id=s.id "
            "WHERE t.id=? AND s.world_id=?", (thread_id, world_id)).fetchone()
        if row:
            last = con.execute(
                "SELECT c.id, c.ordinal FROM chapters c JOIN works w ON c.work_id=w.id "
                "WHERE w.story_id=? ORDER BY w.ord DESC, c.ordinal DESC LIMIT 1",
                (row["story_id"],)).fetchone()
            con.execute(
                "UPDATE threads SET thread_state='paid_off', resolved_chapter=?, authority=? "
                "WHERE id=?",
                (last["id"] if last else None, authority.author_default(con), thread_id))
            con.commit()
            ok = True
            msg = f"Paid off at Ch {last['ordinal']}." if last else "Paid off."
    if wants_json:
        return JSONResponse({"ok": ok, "detail": msg})
    return RedirectResponse(
        f"/world/{world_id}/health?msg={urllib.parse.quote(msg)}#open-threads",
        status_code=303)


@router.post("/world/{world_id}/threads")
def threads_bulk(world_id: int, action: str = Form(...), thread_ids: list[int] = Form([])):
    if not thread_ids:
        return RedirectResponse(f"/world/{world_id}/threads", status_code=303)
    with db_conn() as con:
        q = ",".join("?" * len(thread_ids))
        if action == "paid_off":
            con.execute(f"UPDATE threads SET thread_state='paid_off' WHERE id IN ({q})",
                        thread_ids)
        elif action == "abandon":
            con.execute(f"UPDATE threads SET thread_state='abandoned' WHERE id IN ({q})",
                        thread_ids)
        elif action == "reopen":
            # AND IT UN-RETIRES. `status='obsolete'` is what the reread's
            # `invalid` verdict writes, and this only ever touched the
            # narrative state - so pressing Reopen on a retired thread
            # changed nothing he could see. Now that Retired is a category on
            # the screen it is a category he will act on, and this is the way
            # back from a ruling the model got wrong.
            #
            # UN-RETIRING RESTORES; IT DOES NOT UNANSWER (2026-09-06). Both
            # statements used to run, so putting back a retired thread wiped
            # its `resolved_chapter` on the way - and 23 of the 33 threads the
            # 24B run retired were PAID OFF, several with the payoff sentence
            # recorded. The way back from a wrong ruling cannot itself destroy
            # the right ones.
            #
            # So a retired row comes back exactly as it was, and that is all.
            # The destructive reading of Reopen is still one press away: the
            # thread is live again, and pressing it a second time clears the
            # payoff the way it always did for a live thread. MY CALL, his to
            # overturn - the alternative is that recovery is lossy.
            retired = [r["id"] for r in con.execute(
                f"SELECT id FROM threads WHERE id IN ({q}) AND "
                f"status='obsolete'", thread_ids)]
            if retired:
                con.execute(
                    "UPDATE threads SET status='provisional' WHERE id IN "
                    f"({','.join('?' * len(retired))})", retired)
                con.execute(
                    "UPDATE threads SET thread_state='open' WHERE id IN "
                    f"({','.join('?' * len(retired))}) AND "
                    "resolved_chapter IS NULL", retired)
            rest = [i for i in thread_ids if i not in set(retired)]
            if rest:
                con.execute(f"UPDATE threads SET thread_state='open', "
                            f"resolved_chapter=NULL WHERE id IN "
                            f"({','.join('?' * len(rest))})", rest)
        elif action == "delete":
            con.execute(f"DELETE FROM threads WHERE id IN ({q})", thread_ids)
        con.commit()
    return RedirectResponse(f"/world/{world_id}/threads", status_code=303)


# ---------- Notes ----------

def _note_categories(con, world_id: int) -> list[dict]:
    """Worldbuilding-note categories: works under the supplemental Notes story,
    with word counts and whether the latest content has been scanned yet."""
    rows = con.execute(
        "SELECT w.id, w.title, w.source_path, "
        " (SELECT COUNT(*) FROM chapters c WHERE c.work_id=w.id) AS n_chapters, "
        " (SELECT SUM(LENGTH(c.text) - LENGTH(REPLACE(c.text, ' ', '')) + 1) "
        "  FROM chapters c WHERE c.work_id=w.id) AS words, "
        " (SELECT COUNT(*) FROM chapters c WHERE c.work_id=w.id "
        "  AND (c.last_extracted_hash IS NULL OR c.last_extracted_hash != c.content_hash)) "
        "  AS pending "
        "FROM works w JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=? AND s.name=? AND s.timeline='supplemental' "
        "ORDER BY w.title COLLATE NOCASE",
        (world_id, ingest.NOTES_STORY["name"])).fetchall()
    out = []
    for r in rows:
        path = Path(r["source_path"]) if r["source_path"] else None
        # File edited since the last sync also counts as pending.
        stale_on_disk = False
        if path and path.is_file() and r["n_chapters"]:
            row = con.execute(
                "SELECT content_hash FROM chapters WHERE work_id=? LIMIT 1",
                (r["id"],)).fetchone()
            try:
                text = "\n\n".join(p.text for p in ingest.parse_manuscript(path))
                stale_on_disk = bool(row) and ingest._hash(text) != row["content_hash"]
            except ingest.IngestError:
                stale_on_disk = True
        out.append({**dict(r), "pending": bool(r["pending"]) or stale_on_disk
                    or not r["n_chapters"]})
    return out


@router.get("/world/{world_id}/notes", response_class=HTMLResponse)
def notes_view(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        entities = [dict(r) for r in con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND entity_state='active' ORDER BY name",
            (world_id,)).fetchall()]
        all_notes = []
        for n in con.execute("SELECT * FROM notes WHERE world_id=? "
                             "ORDER BY created_at DESC", (world_id,)).fetchall():
            target = None
            if n["target_kind"] == "entity" and n["target_id"]:
                row = con.execute("SELECT name FROM entities WHERE id=?",
                                  (n["target_id"],)).fetchone()
                target = row["name"] if row else None
            all_notes.append({**dict(n), "target_name": target})
        categories = _note_categories(con, world_id)
        # A category is not just a word count: read the file back so its notes
        # can be seen, fixed and removed here rather than only appended to.
        folder = world_folder(con, world)
        for cat in categories:
            cat["notes"] = ingest.read_notes(folder, cat["title"])
        groups = web.entity_groups(con, world_id)
    return render(request, "notes.html", world=dict(world), notes=all_notes,
                  entities=entities, categories=categories, groups=groups,
                  n_source=sum(len(c["notes"]) for c in categories))


@router.post("/world/{world_id}/notes/capture")
def capture_source_note(world_id: int, body: str = Form(...),
                        category: str = Form("General"),
                        redirect: str = Form("")):
    """File a worldbuilding note into its category's .md source file; the next
    scan extracts it like any other changed chapter."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        folder = world_folder(con, world)
        if not body.strip():
            return RedirectResponse(f"/world/{world_id}/notes", status_code=303)
        path = ingest.append_note(folder, category, body)
        ingest.discover_world(con, world_id, folder)
    msg = urllib.parse.quote(
        f"Filed under {path.stem} — the next scan will read it.")
    back = redirect if redirect.startswith("/") else f"/world/{world_id}/notes"
    return RedirectResponse(f"{back}?msg={msg}", status_code=303)


@router.post("/world/{world_id}/notes/source/{category}")
def edit_source_note(world_id: int, category: str, index: int = Form(...),
                     original: str = Form(...), body: str = Form(""),
                     action: str = Form("save")):
    """Rewrite or remove one note inside its category file. The note is
    addressed by position AND by the text that was on screen: if the file
    moved under us (a scan, an edit in another tab, the author's own editor)
    the write is refused rather than landing on the wrong note."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        folder = world_folder(con, world)
        notes = ingest.read_notes(folder, category)
        if not (0 <= index < len(notes)) or notes[index].strip() != original.strip():
            msg = urllib.parse.quote(
                "That note changed on disk since the page loaded \u2014 nothing was "
                "written. Reload and try again.")
            return RedirectResponse(f"/world/{world_id}/notes?msg={msg}",
                                    status_code=303)
        if action == "delete" or not body.strip():
            notes.pop(index)
            what = "Deleted"
        else:
            notes[index] = body.strip()
            what = "Saved"
        ingest.write_notes(folder, category, notes)
        # The file changed, so the category is out of sync with the wiki until
        # the next scan; re-discovering keeps the work rows honest either way.
        ingest.discover_world(con, world_id, folder)
        con.commit()
    msg = urllib.parse.quote(
        f"{what}. {category} is out of sync with the wiki until the next scan.")
    return RedirectResponse(f"/world/{world_id}/notes?msg={msg}", status_code=303)


@router.post("/world/{world_id}/notes")
def create_note(world_id: int, type: str = Form(...), body: str = Form(...),
                target_entity: int = Form(None), redirect: str = Form("")):
    with db_conn() as con:
        if target_entity:
            # A target from another world is a stale form; file untargeted.
            row = con.execute("SELECT world_id FROM entities WHERE id=?",
                              (target_entity,)).fetchone()
            if not row or row["world_id"] != world_id:
                target_entity = None
        con.execute(
            "INSERT INTO notes (world_id, type, body, target_kind, target_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (world_id, type, body.strip(), "entity" if target_entity else None,
             target_entity, time.time()))
        con.commit()
        # Notes show on stub pages (Author's layer); refresh unless prose/manual.
        if target_entity:
            row = con.execute("SELECT kind FROM pages WHERE entity_id=?",
                              (target_entity,)).fetchone()
            if not row or row["kind"] == "stub":
                pages.save_page(con, target_entity,
                                pages.render_stub(con, target_entity), "stub")
    dest = redirect if redirect.startswith(f"/world/{world_id}/") \
        else f"/world/{world_id}/notes"
    return RedirectResponse(dest, status_code=303)


@router.post("/world/{world_id}/notes/{note_id}/file")
def file_note(world_id: int, note_id: int, type: str = Form(...),
              target_entity: int = Form(None), body: str = Form(None)):
    """Refile a note, and fix its wording while you are in there \u2014 a typo in
    an intent used to mean deleting it and typing it again."""
    with db_conn() as con:
        if body is not None and body.strip():
            con.execute("UPDATE notes SET body=? WHERE id=? AND world_id=?",
                        (body.strip(), note_id, world_id))
        con.execute("UPDATE notes SET type=?, target_kind=?, target_id=? "
                    "WHERE id=? AND world_id=?",
                    (type, "entity" if target_entity else None, target_entity,
                     note_id, world_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/notes", status_code=303)


@router.post("/world/{world_id}/notes/{note_id}/delete")
def delete_note(world_id: int, note_id: int):
    with db_conn() as con:
        con.execute("DELETE FROM notes WHERE id=?", (note_id,))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/notes", status_code=303)
