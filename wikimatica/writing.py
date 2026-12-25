"""Writing statistics: what the manuscript's own text can say about itself.

All of it is counted. No model is asked anything, and nothing here reads the
record: the input is chapter text in reading order.

    totals        words, chapters, mean and median chapter length
    reading time  at READING_WPM words a minute
    extremes      the longest and the shortest chapters
    dialogue      the share of words inside quotation marks, per chapter too
    vocabulary    distinct words, and how many each thousand words bring
    frequent      the commonest words and two-word phrases, function words
                  left out
    history       total words each time the count changed, so growth between
                  refreshes can be read back

QUOTATION MARKS ARE READ PER PARAGRAPH. A speech left open at a paragraph
break is a typo or a continued speech; either way the state resets, or one
stray mark paints the rest of a chapter as dialogue (`speakers.py` paid for
that once). An apostrophe is never a quotation mark here.
"""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
import time
from collections import Counter

from . import mentions, nlp

READING_WPM = 250
TOP_WORDS = 25
TOP_PHRASES = 15
EXTREMES = 5
HISTORY_KEEP = 400

_WORD = re.compile(r"[A-Za-zÀ-ÿ]+(?:['’][A-Za-zÀ-ÿ]+)*")
_OPEN, _CLOSE, _STRAIGHT = "“", "”", '"'
# Left out of the frequent lists beside nlp.STOP: words a parser keeps as
# content and a reader would not call the book's vocabulary.
_DULL = {"said", "like", "just", "one", "back", "could", "would", "get", "got",
         "know", "well", "even", "still", "also", "much", "see", "going", "go",
         "went", "want", "think", "thought", "look", "looked", "way", "time",
         "made", "make", "come", "came", "take", "took", "let", "say", "tell",
         "told", "asked", "really", "though", "around", "right", "something",
         "yes", "yeah", "okay", "oh", "mr", "mrs", "sir", "ll", "ve", "re",
         "don", "didn", "isn", "wasn", "couldn", "wouldn", "doesn", "won",
         "can", "t", "s", "d", "m", "out", "not", "into", "down", "before",
         "off", "towards", "toward", "onto", "upon", "away", "over", "under",
         "again", "then", "than", "now", "here", "there", "too", "very",
         "only", "never", "always", "ever", "after", "while", "until",
         "through", "against", "between", "behind", "beside", "along",
         "about", "above", "below", "across", "since", "because", "however",
         "almost", "already", "another", "other", "others", "every", "each",
         "both", "few", "many", "more", "most", "some", "any", "such", "own",
         "same", "first", "last", "next", "two", "three", "little", "bit",
         "thing", "things", "seemed", "felt", "knew", "turned", "began",
         "being", "having", "doing", "done", "put", "give", "gave", "need",
         "sure", "maybe", "perhaps", "quite", "rather", "enough", "anything",
         "nothing", "everything", "someone", "anyone", "everyone", "without",
         "within", "once", "soon", "later", "finally", "suddenly", "simply",
         "actually", "probably", "replied", "answered", "continued", "added"}


def words_of(text: str) -> list[str]:
    return [w.lower().replace("’", "'") for w in _WORD.findall(text or "")]


def dialogue_words(text: str) -> tuple[int, int]:
    """`(words inside quotation marks, all words)`."""
    spoken = total = 0
    for para in re.split(r"\n\s*\n|\r?\n", text or ""):
        inside = False
        buf: list[str] = []

        def flush(as_speech: bool):
            nonlocal spoken, total
            n = len(_WORD.findall("".join(buf)))
            total += n
            if as_speech:
                spoken += n
            buf.clear()

        for ch in para:
            if ch == _OPEN or (ch == _STRAIGHT and not inside):
                flush(False)
                inside = True
            elif ch == _CLOSE or (ch == _STRAIGHT and inside):
                flush(True)
                inside = False
            else:
                buf.append(ch)
        # Open at the paragraph's end: a continued speech. Counted as speech.
        flush(inside)
    return spoken, total


def _duration(minutes: float) -> str:
    minutes = int(round(minutes))
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def _key(world_id: int) -> str:
    return f"words:{world_id}"


def history(con: sqlite3.Connection, world_id: int) -> list[dict]:
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (_key(world_id),)).fetchone()
    try:
        data = json.loads(row["value"]) if row else []
    except (TypeError, ValueError):
        data = []
    return [d for d in data if isinstance(d, dict)
            and isinstance(d.get("words"), int) and isinstance(d.get("at"), (int, float))] if isinstance(data, list) else []


def record(con: sqlite3.Connection, world_id: int, words: int,
           chapters: int) -> list[dict]:
    """Keep one sample per change, whether seen at sync or on the Stats page."""
    hist = history(con, world_id)
    if hist and hist[-1]["words"] == words and hist[-1].get("chapters") == chapters:
        return hist
    hist.append({"at": time.time(), "words": words, "chapters": chapters})
    hist = hist[-HISTORY_KEEP:]
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_key(world_id), json.dumps(hist)))
    con.commit()
    return hist


def record_manuscript(con, world_id: int) -> None:
    """Record the same manuscript-only total as Stats at each sync."""
    rows = con.execute(
        "SELECT c.text FROM chapters c JOIN works w ON w.id=c.work_id "
        "JOIN stories s ON s.id=w.story_id WHERE s.world_id=? "
        "AND s.timeline!='supplemental' AND c.role='manuscript'", (world_id,))
    lengths = [len(words_of(r[0])) for r in rows]
    record(con, world_id, sum(lengths), len(lengths))


def stats(con: sqlite3.Connection, world_id: int, keep: bool = True) -> dict:
    """Everything the expanded statistics show, for the reading order."""
    order = mentions.reading_order(con, world_id)
    rows = {}
    if order:
        marks = ",".join("?" * len(order))
        rows = {r["id"]: r for r in con.execute(
            f"SELECT id, ordinal, label, title, text FROM chapters "
            f"WHERE id IN ({marks})", order).fetchall()}
    own_names = set()
    for r in con.execute(
            "SELECT name FROM entities WHERE world_id=? UNION "
            "SELECT a.alias FROM aliases a JOIN entities e ON e.id=a.entity_id "
            "WHERE e.world_id=?", (world_id, world_id)).fetchall():
        own_names.update(words_of(r[0]))
    chapters, counts, pairs = [], Counter(), Counter()
    spoken_all = total_all = 0
    seen: set[str] = set()
    growth = []                      # distinct words after each chapter
    for cid in order:
        r = rows.get(cid)
        if r is None:
            continue
        ws = words_of(r["text"])
        spoken, total = dialogue_words(r["text"])
        spoken_all += spoken
        total_all += total
        seen.update(ws)
        growth.append(len(seen))
        # A contraction or a possessive is grammar, not vocabulary.
        content = [w for w in ws if w not in nlp.STOP and w not in _DULL
                   and len(w) > 2 and "'" not in w]
        counts.update(content)
        for a, b in zip(ws, ws[1:]):
            if (a not in nlp.STOP and b not in nlp.STOP and a not in _DULL
                    and b not in _DULL and len(a) > 2 and len(b) > 2
                    and "'" not in a and "'" not in b):
                pairs[(a, b)] += 1
        chapters.append({"id": cid, "ordinal": r["ordinal"], "label": r["label"],
                         "title": r["title"], "words": len(ws),
                         "dialogue": round(100 * spoken / total) if total else 0})
    lengths = [c["words"] for c in chapters]
    words = sum(lengths)
    by_len = sorted(chapters, key=lambda c: -c["words"])
    out = {
        "chapters": chapters, "words": words, "count": len(chapters),
        "mean": round(statistics.mean(lengths)) if lengths else 0,
        "median": round(statistics.median(lengths)) if lengths else 0,
        "reading": _duration(words / READING_WPM) if words else "",
        "reading_wpm": READING_WPM,
        "longest": by_len[:EXTREMES],
        "shortest": list(reversed(by_len[-EXTREMES:])) if len(by_len) > EXTREMES
        else [],
        "dialogue": round(100 * spoken_all / total_all) if total_all else 0,
        "spoken_words": spoken_all,
        "distinct": len(seen),
        "per_thousand": round(1000 * len(seen) / words, 1) if words else 0,
        "growth": growth,
        # Names are the cast's business; the frequent lists are the prose's.
        "top_words": [{"word": w, "n": n} for w, n in counts.most_common(
            TOP_WORDS * 3) if w not in own_names][:TOP_WORDS],
        "top_phrases": [{"phrase": f"{a} {b}", "n": n}
                        for (a, b), n in pairs.most_common(TOP_PHRASES * 4)
                        if n > 2 and a not in own_names and b not in own_names
                        ][:TOP_PHRASES],
    }
    hist = record(con, world_id, words, len(chapters)) if keep and words \
        else history(con, world_id)
    changes = []
    for prev, cur in zip(hist, hist[1:]):
        changes.append({"date": time.strftime("%d %b %Y",
                                              time.localtime(cur["at"])),
                        "words": cur["words"],
                        "delta": cur["words"] - prev["words"],
                        "chapters": cur.get("chapters", 0)
                        - prev.get("chapters", 0)})
    out["history"] = list(reversed(changes))[:30]
    out["history_n"] = len(changes)
    return out
