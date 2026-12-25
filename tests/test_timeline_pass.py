"""Timeline polish pass: lifelines folded in, reorderable sections, the
chronological chart welded into one framed instrument (header + filters,
collapsed control bars that read out their own state, event-editor footer),
and a
real story-time editor that works with or without a chapter spine."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import web
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
chs = []
for i in range(1, 5):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'Rell walks. Sabin follows.', ?)",
                (i, f"Ch{i}", f"h{i}"))
    chs.append(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
for name in ("Rell", "Sabin"):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, 'character', ?, 'active', ?)", (name, time.time()))
rell, sabin = [r["id"] for r in con.execute(
    "SELECT id FROM entities ORDER BY id").fetchall()]
for cid in chs:
    for eid in (rell, sabin):
        con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                    "VALUES (?, ?, 12)", (eid, cid))
con.execute("UPDATE chapters SET story_day=? WHERE id=?", (0, chs[0]))
con.execute("UPDATE chapters SET story_day=? WHERE id=?", (10, chs[1]))
con.execute("INSERT INTO events (story_id, chapter_id, description, in_world_date) "
            "VALUES (1, ?, 'Rell recalls the fire.', '2 years earlier')", (chs[1],))
flash = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()

page = c.get("/world/1/timeline").text

# --- (1) lifelines folded in; the old page redirects ---
assert 'id="lifelines"' in page and "Cast lifelines" in page
assert 'class="life-row"' in page or "life-row" in page
r = c.get("/world/1/lifelines", follow_redirects=False)
assert r.status_code == 301 and "/timeline?life_min=10#lifelines" in r.headers["location"]
assert "/lifelines" not in [i["path"] for g in web.NAV_GROUPS for i in g["items"]]
# Item (w2): the threshold is CLIENT state now. The page renders at the
# floor whatever ?life_min= says (no more full reload per notch), the select
# starts on the requested value, and rows carry what the client needs to
# threshold and re-shade without the server.
assert 'id="life-min"' in page and "lifeMinChanged" in page
p50 = c.get("/world/1/timeline?life_min=50").text
assert 'id="lifelines"' in p50, "the section renders; the client thresholds"
assert '<option value="50" selected' in p50
assert 'data-mentions=' in page and 'data-n=' in page, "rows/cells self-describe"
assert 'this.form.submit()' not in page.split('id="lifelines"')[1].split("</section>")[0]
print("lifelines folded in + client threshold OK")

# --- (2) every major section is a draggable, labelled unit ---
for sec in ("arcs", "pacing", "storytime", "lifelines", "chapterlist"):
    if sec == "arcs":
        continue        # no threads in this fixture
    assert 'data-sec="%s"' % sec in page, sec
assert "tlSaveOrder" in page and "wm-timeline-order-1" in page
assert 'id="tl-arrange"' in page and "tl-arranging" in page
# Arranging collapses each section to a title card, so the running order
# fits on one screen instead of dragging past whole charts.
assert "body.tl-arranging .tl-sec > * { display:none; }" in page
assert 'content:"⇅  " attr(data-label)' in page
assert 'id="tl-arrange-hint"' in page
print("sections are reorderable OK")

# --- (3) day-editing is the chart's FOOTER bar; the view select is remembered ---
assert 'id="clock-tools"' in page and 'class="tl-bar edit-ui"' in page
# Named for what an author does in it, not for the data it edits.
assert "Timeline Event Editor" in page and "story clock" not in page.lower()
assert "wm-timeline-view-1" in page
# The build form is INSIDE the bar, and so is the time base that defines day 0.
drawer = page.split('id="clock-tools"')[1].split("</details>")[0]
assert "/world/1/date_events" in drawer
assert "/story/1/time_base" in drawer, "the time base belongs with the clock"
# Closed, it still reports the clock's state: how much of the book is clocked.
assert "of 4 chapters clocked" in drawer and "2 still unclocked" in drawer
print("event editor footer bar + view remembered OK")

# --- (4) chart controls collapsed by default ---
assert 'id="stf-knobs"' in page
knobs = page.split('id="stf-knobs"')[1][:400]
assert "open" not in knobs.split(">")[0], "the controls drawer must start closed"
assert 'id="stf-controls"' in page and 'id="stm-rows-controls"' in page
# The view select and legend stay OUT of the drawer.
assert page.index('id="stm-view"') < page.index('id="stf-knobs"')
# Collapsed is not the same as silent: the bar carries a live state line.
assert 'id="stf-state"' in page and "stfBarState" in page
print("controls header collapsed by default OK")

# --- (4b) header, chart and footer are ONE framed instrument ---
frame = page.split('data-sec="storytime"')[1].split("</section>")[0]
assert 'class="tl-frame"' in frame
for part in ('class="tl-head"', 'class="tl-filters"', 'id="stf-knobs"',
             'id="stf-panel"', 'id="clock-tools"'):
    assert part in frame, part
# Order inside the frame: identity, filters, controls, chart, clock.
order = [frame.index(x) for x in ('class="tl-head"', 'class="tl-filters"',
                                  'id="stf-knobs"', 'id="stf-panel"',
                                  'id="clock-tools"')]
assert order == sorted(order), order
# Filters were folded in from their own section and stay open (no <details>).
assert 'data-sec="filters"' not in page
assert 'id="tl-entpick"' in frame and "tlToggleCat" in frame
print("chronological chart is one welded frame OK")

# --- (4c) thread arcs: a real button, and a card for the hovered thread ---
assert "(manage)" not in page, "the tiny parenthetical link is gone"
if 'data-sec="arcs"' in page:      # only when the fixture has threads
    arcs = page.split('data-sec="arcs"')[1].split("</section>")[0]
    assert 'class="tl-action"' in arcs and "Manage threads" in arcs
    assert 'class="arc-info"' in arcs and 'class="arc-desc"' in arcs
print("thread arcs button + info card OK")

# --- (4d) the axis picks its own unit; days stay the storage unit ---
assert "STF_STEPS" not in page, "the fixed day-ladder is gone"
assert "TL_UNITS" in page and "tlStep" in page and "tlFmt" in page
# Years are the ceiling: no decade or century band, the rounding coarsens.
assert "'dec'" not in page and "steps: [1, 2, 5, 10, 20, 50, 100" in page
# Decimals only where he wants them: days, months, years.
for unit, dec in (("'h'", "false"), ("'d'", "true"), ("'w'", "false"),
                  ("'mo'", "true"), ("'y'", "true")):
    row = page.split("{k: %s," % unit)[1].split("}")[0]
    assert "dec: %s" % dec in row, (unit, row)
# The range inputs still speak days — the backend unit never moved.
assert 'id="stf-from"' in page and "First day shown" in page
print("automatic axis units OK")

# --- (4e) the flat view stacks before it slides ---
assert "STF_LANES_UP = 4, STF_LANES_DN = 2" in page, "4 lanes present, 2 past"
assert "stfAssignLanes" in page and "STF_LANE_PITCH" in page
# Lanes are assigned BEFORE the merge, or overlapping days would be folded
# together for a collision a lane can absorb.
assert page.index("stfAssignLanes(items.filter") < page.index("items = stfMerge(items")
# ...and the merge is then scoped to a lane, so a fold never crosses one.
assert "t.lane + '|'" in page
print("flat-view lanes OK")

# --- (5) per-item editing, pinned like a chapter-page declaration ---
r = c.post("/world/1/storytime/chapter/%d" % chs[2], data={"day": "17.5"},
           follow_redirects=False)
assert r.status_code == 303
row = con.execute("SELECT story_day, story_day_curated FROM chapters WHERE id=?",
                  (chs[2],)).fetchone()
assert (row["story_day"], row["story_day_curated"]) == (17.5, 1), dict(row)
c.post("/world/1/storytime/chapter/%d" % chs[2], data={"action": "clear"},
       follow_redirects=False)
row = con.execute("SELECT story_day, story_day_curated FROM chapters WHERE id=?",
                  (chs[2],)).fetchone()
assert row["story_day"] is None and row["story_day_curated"] == 0
c.post("/world/1/storytime/event/%d" % flash, data={"day": "-730"},
       follow_redirects=False)
ev = con.execute("SELECT story_day, story_day_curated FROM events WHERE id=?",
                 (flash,)).fetchone()
assert (ev["story_day"], ev["story_day_curated"]) == (-730, 1), dict(ev)
# Another world's chapter is untouchable through this route.
con.execute("INSERT INTO worlds (name) VALUES ('Other')")
con.commit()
c.post("/world/2/storytime/chapter/%d" % chs[0], data={"day": "999"},
       follow_redirects=False)
assert con.execute("SELECT story_day FROM chapters WHERE id=?",
                   (chs[0],)).fetchone()["story_day"] == 0
print("per-item story-time editing OK")

# --- bulk: shift a range, re-anchor day 0, scale the gaps ---
con.execute("UPDATE chapters SET story_day=20, story_day_curated=0 WHERE id=?",
            (chs[2],))
con.commit()
c.post("/world/1/storytime/bulk",
       data={"op": "shift", "amount": "5", "start": "5", "end": "50"},
       follow_redirects=False)
days = {r["id"]: r["story_day"] for r in con.execute(
    "SELECT id, story_day FROM chapters").fetchall()}
assert days[chs[0]] == 0, "outside the range, untouched"
assert days[chs[1]] == 15 and days[chs[2]] == 25
# Re-anchor: day 10 becomes day 0, everything keeps its distances.
c.post("/world/1/storytime/bulk", data={"op": "anchor", "amount": "15"},
       follow_redirects=False)
days = {r["id"]: r["story_day"] for r in con.execute(
    "SELECT id, story_day FROM chapters").fetchall()}
assert days[chs[0]] == -15 and days[chs[1]] == 0 and days[chs[2]] == 10
assert con.execute("SELECT story_day FROM events WHERE id=?",
                   (flash,)).fetchone()["story_day"] == -745, "events rebase too"
# Scale: gaps inside the range double, pivoting on its start.
c.post("/world/1/storytime/bulk",
       data={"op": "scale", "amount": "2", "start": "0", "end": "100"},
       follow_redirects=False)
days = {r["id"]: r["story_day"] for r in con.execute(
    "SELECT id, story_day FROM chapters").fetchall()}
assert days[chs[1]] == 0 and days[chs[2]] == 20, days
assert days[chs[0]] == -15, "below the range start, untouched"
# A nonsense multiplier changes nothing.
c.post("/world/1/storytime/bulk", data={"op": "scale", "amount": "0"},
       follow_redirects=False)
assert con.execute("SELECT story_day FROM chapters WHERE id=?",
                   (chs[2],)).fetchone()["story_day"] == 20
print("bulk shift / anchor / scale OK")

# --- a world with NO chapter spine still gets a clock ---
con.execute("INSERT INTO worlds (name) VALUES ('Notes only')")
con.execute("INSERT INTO stories (world_id, name, ord, timeline) "
            "VALUES (3, 'Lore', 0, 'supplemental')")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (2, 'Notes', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (2, 1, 'Lore', 'The founding.', 'n1')")
ncid = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.execute("INSERT INTO events (story_id, chapter_id, description, in_world_date) "
            "VALUES (2, ?, 'The city is founded.', 'Day 12')", (ncid,))
con.execute("INSERT INTO events (story_id, chapter_id, description, in_world_date) "
            "VALUES (2, ?, 'A vague later war.', 'sometime after')", (ncid,))
con.commit()
from wikimatica.mentions import reading_order
assert reading_order(con, 3) == [], "no reading order at all"
r = c.post("/world/3/storytime/from_dates", follow_redirects=False)
assert "1%20event" in r.headers["location"], r.headers["location"]
placed = con.execute("SELECT description, story_day FROM events WHERE story_id=2 "
                     "ORDER BY id").fetchall()
assert placed[0]["story_day"] == 12 and placed[1]["story_day"] is None
# And it now appears on that world's chronological timeline.
npage = c.get("/world/3/timeline").text
assert "The city is founded." in npage
print("notes-only world gets a clock OK")

# ------------- THE ARC CARD SAYS BOTH ENDS, AND STAYS WHERE HE CAN SEE IT
# HIS ASK, 2026-09-04, with a screenshot of a card showing only a status pill,
# the question and "planted Ch 21":
#
#   1. *"always locked to the bottom of the window when the timeline view is
#      visible (IE, it shouldn't go ABOVE or BELOW the limits of the thread
#      window within the timeline)"*
#   2. *"It says the thread open and thread payoff clearly and visibly, with
#      when each happens and the citations it's using"*
#
# AND IT IS THE AUDIT SURFACE. Three of his eight closes that day were wrong -
# a chapter-7 question paid off at chapter 38 by a line about somebody's
# title - and NO lexical test separates those from the good ones: the worst
# offender scored 1.00 on answer-to-line overlap, because the answer quoted
# the line exactly. The line simply did not answer the QUESTION. What does
# separate them is reading both ends at once.
_tl = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
       / "timeline.html").read_text(encoding="utf-8")

# STICKY, AND BOUNDED BY THE CHART. `position:sticky` pins it to the bottom of
# the window while `.chart-panel` is on screen and stops at that panel's own
# edges - which is exactly "not above or below the limits of the thread
# window". `fixed` would have floated it over the rest of the page.
assert "position:sticky" in _tl and "bottom:0.5rem" in _tl

# BOTH ENDS, LABELLED, each carrying WHEN and the LINE.
for _probe in ('class="arc-when">Opened', "Paid off", "arc-asked-at",
               "arc-paid-at", "arc-answer"):
    assert _probe in _tl, _probe
# ...and the line travels with the bar rather than being fetched on hover.
for _probe in ("data-asked=", "data-paid=", "data-answer=", "data-gap=",
               "data-asked-ch=", "data-paid-idx="):
    assert _probe in _tl, _probe

# HOW LONG THE READER WAITED, because that is the one mechanical signal that
# separated his good closes from his bad ones: 0 to 6 chapters against 14
# and 31.
assert "chapters later" in _tl and "answered in the same chapter" in _tl
assert "arc-far" in _tl, "a long wait is marked, not hidden"

# AND THE ROUTE HANDS IT ALL OVER, off `citations.role` - `source` is where
# the thread was asked and `payoff` is what answered it.
_mi = (Path(__file__).resolve().parent.parent / "wikimatica" / "routers"
       / "misc.py").read_text(encoding="utf-8")
assert '"asked_line"' in _mi and '"paid_line"' in _mi and '"gap"' in _mi
print("the arc card is pinned to the chart, and says what was asked, what "
      "answered it, where each is and how long the wait was OK")

# ---------------- A RETIRED THREAD IS FOLDED AWAY, NOT DROPPED (2026-09-06)
# The chart excluded `status='obsolete'` outright, for the good reason that a
# retired thread is not an arc. Then a 24B run retired 33 of 89 in one pass
# and this screen - the one he reads threads on - simply had fewer bars and
# said nothing about it. His report: a thread he knew the book had answered
# was not there. RENDERED, so the query, the flag, the class and the toggle
# have to agree in one place rather than four.
con.execute("INSERT INTO threads (story_id, description, planted_chapter, "
            "resolved_chapter, thread_state, status) "
            "VALUES (1,'Will Rell reach the coast?',?,?,'paid_off','canon')",
            (chs[0], chs[2]))
con.execute("INSERT INTO threads (story_id, description, planted_chapter, "
            "thread_state, status) VALUES (1,?,?,'open','obsolete')",
            ("What is Rell going to do about the fire?", chs[1]))
con.commit()
tpage = c.get("/world/1/timeline").text

assert "Will Rell reach the coast?" in tpage
assert "What is Rell going to do about the fire?" in tpage, \
    "the retired thread must still be ON the chart - it was the one he went " \
    "looking for and could not find"
assert 'class="arc-row retired"' in tpage, "and marked as retired"
assert 'Retired · 1' in tpage, \
    "a total on the surface: a count computed and not rendered is a bug"
assert "paid off · 1" in tpage and "open · 0" in tpage, \
    "retired is its own number - it is not an open question and the book " \
    "never answered it"
assert tpage.index("Will Rell reach the coast?") < tpage.index(
    "What is Rell going to do about the fire?"), \
    "retired bars stay in reading order among the rest, not in a second list"
print("a retired thread is on the chart, marked, counted and folded away OK")

print("all timeline-pass tests passed")
