"""What the World Overview shows beyond its counts. No model, no writes.

The notice board is the point: each notice is one thing waiting on the
author, with the screen that clears it. A notice exists only while its cause
does, so resolving the cause removes it. An empty board is one line.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from . import build, mentions, publish, symbols, web

# Notice groups, most urgent first.
GROUPS = (("intervention", "Intervention required"),
          ("review", "Review required"),
          ("updates", "Updates available"))


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else (many or one + 's')}"


def words(con: sqlite3.Connection, world_id: int) -> int:
    """Words in every chapter the wiki reads. Counted, not estimated."""
    return con.execute(
        "SELECT COALESCE(SUM(WM_WORDS(c.text)),0) n FROM chapters c "
        "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=? AND c.role != 'excluded'",
        (world_id,)).fetchone()["n"]


def manuscripts(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Each manuscript as a row of chapter segments: scanned, revised since
    its last scan, not yet scanned, or excluded."""
    out = []
    for w in con.execute(
            "SELECT w.id, w.title, w.source_path FROM works w "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
            "ORDER BY s.ord, s.sub, w.ord, w.id", (world_id,)).fetchall():
        segs = []
        for c in con.execute(
                "SELECT id, ordinal, label, title, role, content_hash, "
                "last_extracted_hash FROM chapters WHERE work_id=? "
                "ORDER BY ordinal", (w["id"],)).fetchall():
            if c["role"] == "excluded":
                state = "excluded"
            elif not c["last_extracted_hash"]:
                state = "unscanned"
            elif c["last_extracted_hash"] != c["content_hash"]:
                state = "revised"
            else:
                state = "scanned"
            segs.append({"id": c["id"], "state": state,
                         "label": f"Ch {c['label'] or c['ordinal']}"
                                  + (f" · {c['title']}" if c["title"] else "")})
        tally = {s: sum(1 for g in segs if g["state"] == s)
                 for s in ("scanned", "revised", "unscanned", "excluded")}
        missing = bool(w["source_path"]) and not Path(w["source_path"]).exists()
        out.append({"id": w["id"], "title": w["title"], "segments": segs,
                    "missing": missing, **tally})
    return out


def categories(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Entities and written articles per category, with its symbol."""
    labels = web.type_labels(world_id)
    chosen = publish.settings(con, world_id)["category_symbols"]
    rows = {r["type"]: r for r in con.execute(
        "SELECT e.type, COUNT(*) entities, "
        "SUM(CASE WHEN p.kind IN ('prose','manual') THEN 1 ELSE 0 END) articles "
        "FROM entities e LEFT JOIN pages p ON p.entity_id=e.id "
        "WHERE e.world_id=? AND e.status!='obsolete' GROUP BY e.type",
        (world_id,)).fetchall()}
    order = list(labels) + [t for t in rows if t not in labels]
    out = [{"key": t, "label": labels.get(t, t.title()),
            "symbol": symbols.type_svg(t, chosen.get(t), size=16),
            "entities": rows[t]["entities"], "articles": rows[t]["articles"] or 0}
           for t in order if t in rows]
    return sorted(out, key=lambda c: -c["entities"])


def website(con: sqlite3.Connection, world: dict) -> dict:
    """What the last build ON THIS MACHINE made. Nothing here claims to know
    what is live on a host."""
    cfg = publish.settings(con, world["id"])
    out = {"enabled": bool(cfg["enabled"]), "built": None, "pages": 0,
           "cutoff": "", "changed": 0}
    if cfg["cutoff_chapter_id"] is not None:
        row = con.execute("SELECT ordinal, label, title FROM chapters WHERE id=?",
                          (cfg["cutoff_chapter_id"],)).fetchone()
        if row and cfg["cutoff_chapter_id"] in mentions.reading_order(con, world["id"]):
            out["cutoff"] = f"Ch {row['label'] or row['ordinal']}"
        else:
            out["cutoff"] = "Selection required"
    stamp = publish.output_dir(world) / "site.json"
    try:
        out["built"] = stamp.stat().st_mtime
        out["pages"] = len(json.loads(stamp.read_text(encoding="utf-8"))
                           .get("routes") or [])
    except (OSError, ValueError):
        return out
    # Articles rewritten since that build: what a rebuild would change.
    out["changed"] = con.execute(
        "SELECT COUNT(*) n FROM pages p JOIN entities e ON p.entity_id=e.id "
        "WHERE e.world_id=? AND p.generated_at > ?",
        (world["id"], out["built"])).fetchone()["n"]
    return out


def calendar(con: sqlite3.Connection, world_id: int, weeks: int = 12) -> dict:
    """Net manuscript word changes by local date. The first total is a baseline."""
    from datetime import date, timedelta
    from . import writing
    today = date.today()
    start = today - timedelta(days=today.weekday() + 7 * (weeks - 1))
    daily = {}
    history = writing.history(con, world_id)
    for prev, cur in zip(history, history[1:]):
        day = date.fromtimestamp(cur["at"])
        if start <= day <= today:
            daily[day] = daily.get(day, 0) + cur["words"] - prev["words"]
    peak = max(map(abs, daily.values()), default=0)
    cols = []
    for w in range(weeks):
        col = []
        for d in range(7):
            day = start + timedelta(days=w * 7 + d)
            n = daily.get(day, 0)
            col.append({"date": day.strftime("%d %b"), "n": n, "future": day > today,
                        "level": 0 if not n else 1 + (4 * abs(n) - 1) // peak})
        cols.append(col)
    return {"weeks": cols, "total": sum(daily.values()), "peak": peak,
            "samples": len(history)}


def notices(con: sqlite3.Connection, world: dict, *, decisions: int,
            outdated: int, sources: list[dict], site: dict) -> list[dict]:
    """The notice board: `[{group, group_label, text, href, action}]`, most
    urgent group first. `decisions`, `outdated`, `sources` and `site` are
    what the dashboard already counted, passed in so no number on the page
    is computed twice."""
    wid = world["id"]
    wp = f"/world/{wid}"
    out: list[tuple] = []

    def add(group, text, href, action):
        out.append((group, text, href, action))

    st = build.state(con, wid)
    if st["status"] == "failed":
        add("intervention", f"Build failed. {st['note']}".strip(),
            f"{wp}/build", "Build wiki")
    for m in sources:
        if m["missing"]:
            add("intervention", f"Manuscript file missing: {m['title']}",
                f"{wp}/manuscripts", "Manuscripts")
    last = con.execute(
        "SELECT id, kind, status FROM runs WHERE world_id=? "
        "ORDER BY id DESC LIMIT 1", (wid,)).fetchone()
    if last and last["status"] == "failed":
        add("intervention", f"The last {last['kind']} run failed.",
            f"{wp}/runs", "Runs")

    if st["status"] == "paused":
        add("review", f"Build paused. {st['note']}".strip(),
            f"{wp}/build", "Build wiki")
    if decisions:
        add("review", f"{_n(decisions, 'decision')} waiting.",
            f"{wp}/queue", "Queue")
    try:
        dupes = len(mentions.find_duplicates(con, wid))
    except Exception:        # a nominator that cannot run is not a notice
        dupes = 0
    if dupes:
        add("review", f"{_n(dupes, 'possible duplicate')}.",
            f"{wp}/duplicates", "Duplicates")

    unscanned = sum(m["unscanned"] for m in sources)
    revised = sum(m["revised"] for m in sources)
    if unscanned:
        add("updates", f"{_n(unscanned, 'chapter')} not yet read.",
            f"{wp}/build", "Build wiki")
    if revised:
        add("updates", f"{_n(revised, 'chapter')} revised since reading.",
            f"{wp}/build", "Build wiki")
    if outdated:
        add("updates", f"{_n(outdated, 'article')} out of date.",
            f"{wp}/todo", "To run")
    if site["cutoff"] == "Selection required":
        add("intervention", "Publication cutoff unavailable.", f"{wp}/website", "Website")
    if site["enabled"] and site["built"] is None:
        add("updates", "Website not built yet.", f"{wp}/website", "Website")
    elif site["enabled"] and site["changed"]:
        add("updates",
            f"{_n(site['changed'], 'article')} changed since the last website build.",
            f"{wp}/website", "Website")

    labels = dict(GROUPS)
    rank = {k: i for i, (k, _) in enumerate(GROUPS)}
    out.sort(key=lambda n: rank[n[0]])
    return [{"group": g, "group_label": labels[g], "text": t, "href": h,
             "action": a} for g, t, h, a in out]
