"""The story-clock prefilter (item 9).

`date-events` sends a whole chapter to compute one number, and is 28% of
everything this project has ever spent. Cutting what it sends is the largest
token win available — and the only change in the app that alters what the
model is shown, which is why the plan says to verify before trusting it.

What is pinned here is the SAFE direction. A filter that trims too little
costs money; one that trims away a time marker silently changes the story's
clock, and nobody notices until the timeline is wrong. So every test below is
about what must survive.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

from wikimatica import clockfilter as cf

# Real prose is full of incidental time words -- "that night", "by then" --
# so filler without any of them is not filler, it is an unrealistic worst
# case. Measured on 95 real chapters, only 8 are sparse enough to trip the
# full-fat floor; the floor itself is tested on its own below.
# Roughly one sentence in eight carries an incidental time word. Real
# chapters look like this, and the spacing matters to what is being tested:
# closer than full fat's context window (2 either side) and there is nothing
# for it to trim, which is correct behaviour but proves nothing. Filler with
# no markers at all is the floor case, tested separately below.
FILLER = " ".join(
    (f"He walked the wall that night and thought of nothing {i}."
     if i % 8 == 0 else
     f"He considered the stonework and said nothing at all {i}.")
    for i in range(40))
CHAPTER = ("The keep was cold. " + FILLER
           + " Three weeks later the river froze. " + FILLER
           + " She remembered the burning, eighteen months earlier. " + FILLER
           + " By dusk it was over.")

# --- off is genuinely off -------------------------------------------------
out, info = cf.view(CHAPTER, "off")
assert out == CHAPTER and info["saved_pct"] == 0.0
# An unknown level must behave like off, not like the most aggressive one. A
# typo in a setting must not silently start trimming someone's chapters.
out, info = cf.view(CHAPTER, "banana")
assert out == CHAPTER, "an unrecognised level sends the whole chapter"
assert info["level"] == "off"
print("off, and an unknown level, send the chapter untouched OK")

# --- nothing that carries time is ever dropped ---------------------------
for level in ("full", "cheap"):
    out, info = cf.view(CHAPTER, level)
    assert not info["fallback"], f"{level} should have found markers here"
    whole = {m.group(0).lower() for m in cf.MARKER.finditer(CHAPTER)}
    kept = {m.group(0).lower() for m in cf.MARKER.finditer(out)}
    assert not (whole - kept), f"{level} dropped {whole - kept}"
    assert "three weeks" in out.lower(), "elapsed time must survive"
    assert "eighteen months" in out.lower(), "a flashback marker must survive"
    assert len(out) < len(CHAPTER), f"{level} saved nothing"
print("every time marker survives both levels OK")

# --- the opening and the close are always there --------------------------
# chapter_day is where the chapter's PRESENT ENDS, so the last lines decide
# the answer more than anything in the middle.
for level in ("full", "cheap"):
    out, _ = cf.view(CHAPTER, level)
    assert "The keep was cold." in out, f"{level} dropped the opening"
    assert "By dusk it was over." in out, f"{level} dropped the close"
print("the opening and the close always survive OK")

# --- full fat refuses to cut past its floor ------------------------------
# Its promise is near-zero divergence, so when the markers are sparse enough
# that it would be throwing away most of the chapter, it sends everything
# instead. Cheap makes the opposite trade and keeps trimming.
sparse = " ".join(f"He considered the stonework carefully {i}."
                  for i in range(60)) + " Three weeks later, he left."
out, info = cf.view(sparse, "full")
assert info["fallback"] is True, "full fat must not cut past its floor"
assert out == sparse
out, info = cf.view(sparse, "cheap")
assert info["fallback"] is False, "cheap accepts the trade and trims anyway"
assert "Three weeks later" in out, "and still keeps the marker"
print("full fat falls back rather than over-trim; cheap trims on OK")

# --- a chapter with no marker is never guessed at ------------------------
blank = " ".join(f"He considered the wall, and the wall considered him {i}."
                 for i in range(60))
for level in ("full", "cheap"):
    out, info = cf.view(blank, level)
    assert info["fallback"] is True, f"{level} guessed at an unmarked chapter"
    assert out == blank, "a fallback sends everything"
print("a chapter with no detectable marker falls back whole OK")

# --- a short chapter is left alone ---------------------------------------
short = "It was morning. He left. He returned by dusk."
for level in ("full", "cheap"):
    out, info = cf.view(short, level)
    assert out == short, "nothing to gain from trimming a short chapter"
print("a chapter shorter than the kept edges is untouched OK")

# --- omissions are marked, never silently joined -------------------------
out, _ = cf.view(CHAPTER, "cheap")
assert "[...]" in out, \
    "omitted passages must be marked, or two distant scenes read as one"
print("omitted passages are marked with [...] OK")

# --- full keeps more than cheap, which is the whole point of a dial -------
full_out, full_info = cf.view(CHAPTER, "full")
cheap_out, cheap_info = cf.view(CHAPTER, "cheap")
assert len(full_out) > len(cheap_out), "full fat must keep more than cheap"
assert full_info["kept"] > cheap_info["kept"]
print(f"full keeps {full_info['kept']}/{full_info['total']} sentences, "
      f"cheap keeps {cheap_info['kept']} OK")

# --- the marker set covers the phrasings a novel actually uses -----------
for phrase in ("the next morning", "three days later", "a fortnight passed",
               "eighteen months earlier", "at dawn", "by midnight",
               "the following winter", "years ago", "he remembered",
               "on Tuesday", "in June", "at 3:15", "the summer solstice",
               "meanwhile", "since then", "two years"):
    assert cf.MARKER.search(phrase), f"marker regex misses {phrase!r}"
print("the marker set catches the phrasings a novel actually uses OK")

# --- the setting is real, adjustable, and defaults to off ----------------
con = db.connect()
assert "clock_prefilter" in db.DEFAULT_SETTINGS
assert db.get_setting(con, "clock_prefilter") == "off", \
    "it must ship OFF: the plan says verify before trusting it"
for level in cf.LEVELS:
    db.set_setting(con, "clock_prefilter", level)
    con.commit()
    assert db.get_setting(con, "clock_prefilter") == level
    assert level in cf.LEVEL_LABELS, f"{level} needs a label a person can read"
db.set_setting(con, "clock_prefilter", "off")
con.commit()
print("the level is a real setting, defaulting to off OK")

# --- the runner tells the model when it is reading an excerpt ------------
# Without this the model reads a short excerpt believing it is a whole
# chapter, and a short-looking chapter reads as a short span of time.
from wikimatica.runner import DATE_EVENTS_PROMPT, EXCERPT_NOTE
assert "{excerpt_note}" in DATE_EVENTS_PROMPT
assert "EXCERPT" in EXCERPT_NOTE and "[...]" in EXCERPT_NOTE
assert "do not assume" in EXCERPT_NOTE.lower(), \
    "it must warn against reading omissions as uneventful"
print("the prompt admits when it is showing an excerpt OK")


# --- the settings page, and the route that saves it ----------------------
from fastapi.testclient import TestClient
from wikimatica.app import app

client = TestClient(app)
flat = lambda t: " ".join(t.split())            # noqa: E731

page = flat(client.get("/settings").text)
assert "Story clock" in page, "the card must be findable"
assert "verify_clock_filter" in page,     "the card must point at the verification, or 'verify first' is advice "    "with no way to follow it"
for level in cf.LEVELS:
    client.post("/settings/clock", data={"clock_prefilter": level},
                follow_redirects=False)
    assert db.get_setting(con, "clock_prefilter") == level, level
client.post("/settings/clock", data={"clock_prefilter": "banana"},
            follow_redirects=False)
assert db.get_setting(con, "clock_prefilter") == "off",     "an unrecognised level falls back to off, never to the aggressive one"
print("the card renders and every level saves; junk falls back to off OK")

print("test_clockfilter OK")
