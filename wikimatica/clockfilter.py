"""Send the clock only the parts of a chapter that can carry time (item 9).

**The largest single token win in the app.** `date-events` sends a WHOLE
CHAPTER to compute one number — the day the chapter ends on — plus any
flashbacks. Measured over this project's history it is 1,640,197 input tokens
across 181 calls, **28% of everything ever spent**, to produce 125,527 tokens
out. Time markers are mechanically findable, so most of what is sent cannot
affect the answer.

WHAT IS KEPT, and why each part:

* **The opening.** A chapter states when it is early or not at all, and the
  first lines are where "the next morning" lives.
* **The close.** `chapter_day` is where the chapter's PRESENT ENDS, so the
  last lines decide the answer more than anything in the middle.
* **Every sentence carrying a time marker**, plus a little of what surrounds
  it, because "three weeks later" means nothing without knowing who it
  happened to.

**IF NOTHING MATCHES, THE WHOLE CHAPTER GOES.** A chapter with no detectable
marker is exactly the chapter where a filter's guess is worst, so it does not
guess. That fallback is not an edge case to tidy away later; it is what makes
the aggressive settings safe to offer at all.

HOW AGGRESSIVE IS THE AUTHOR'S CALL, NOT A CONSTANT (Nate, 2026-08-28):
*"there needs to be a full fat option that minimizes all data divergence to
near 0, and a cheap option that doesn't care and is just doing the best it
can."* So `LEVELS` is a table, not a set of magic numbers, and `off` is a real
setting — this is the one change in the app that alters what the model sees,
so the ability to turn it off is part of shipping it. When profiles arrive
(16c) this becomes a dial they own; until then it is a setting like any other.
"""
from __future__ import annotations

import re

# Ordered widest-first so a UI can render them as a spectrum.
LEVELS = ("off", "full", "cheap")

LEVEL_LABELS = {
    "off": "Send the whole chapter",
    "full": "Full fat — trim the obvious padding",
    "cheap": "Cheap — markers and the edges only",
}

# opening/closing sentences kept, and how many sentences of context to keep
# either side of a marker.
LEVEL_PARAMS = {
    "full": {"open": 8, "close": 6, "context": 2, "min_keep": 0.34},
    "cheap": {"open": 3, "close": 3, "context": 0, "min_keep": 0.0},
}

# What counts as a time marker. Deliberately GENEROUS: a false positive costs
# a sentence, a false negative costs the answer. Anything ambiguous is in.
_UNITS = (r"second|minute|hour|day|night|week|fortnight|month|season|year|"
          r"decade|century|winter|spring|summer|autumn|fall")
_MARKERS = [
    # explicit elapsed time: "three weeks later", "18 months earlier", "2 days"
    rf"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|"
    rf"twelve|a|an|several|a few|many|couple)\s+(?:{_UNITS})s?\b",
    # relative phrasing
    r"\b(?:later|earlier|afterwards?|beforehand|meanwhile|since then|by then|"
    r"since|until|till|already|soon|shortly|presently|eventually|finally|"
    r"at last|now|then|today|tonight|tomorrow|yesterday|ago|henceforth)\b",
    # named points in the day
    r"\b(?:dawn|daybreak|sunrise|morning|midday|noon|afternoon|dusk|sunset|"
    r"twilight|evening|night|nightfall|midnight)\b",
    # days and months
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    r"\b(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december)\b",
    # "the next/following/previous ..."
    rf"\b(?:next|following|previous|last|past|coming|same)\s+(?:{_UNITS}|"
    rf"morning|evening|night|time)\b",
    # framing that introduces a flashback, which is the other half of the task
    r"\b(?:remembered|recalled|flashback|used to|had been|years before|"
    r"back when|in those days|once,|long ago)\b",
    # clock times and dates
    r"\b\d{1,2}[:.]\d{2}\b",
    r"\b(?:in|by|during|after|before)\s+the\s+(?:" + _UNITS + r")\b",
    # season/era words that carry a calendar even alone
    r"\b(?:solstice|equinox|anniversary|birthday|festival|harvest|new year)\b",
]
MARKER = re.compile("|".join(_MARKERS), re.IGNORECASE)

# Sentence split that survives dialogue: end punctuation, optional closing
# quote, then whitespace. Paragraph breaks always split.
_SENT = re.compile(r'(?<=[.!?])["”’\')\]]*\s+|\n{2,}')


def sentences(text: str) -> list:
    parts = [s.strip() for s in _SENT.split(text or "") if s and s.strip()]
    return parts


def view(text: str, level: str = "full") -> tuple:
    """The text a clock call should see, and what happened.

    Returns (text, info). `info` carries enough to explain the decision in a
    run log rather than leaving it invisible: whether it fell back, how many
    sentences were kept, and the character saving.
    """
    text = text or ""
    if level not in LEVEL_PARAMS:
        return text, {"level": "off", "fallback": False, "kept": 0,
                      "total": 0, "before": len(text), "after": len(text),
                      "saved_pct": 0.0}

    p = LEVEL_PARAMS[level]
    sents = sentences(text)
    n = len(sents)
    if n <= p["open"] + p["close"]:
        # Already shorter than the edges we would keep; nothing to gain.
        return text, {"level": level, "fallback": False, "kept": n,
                      "total": n, "before": len(text), "after": len(text),
                      "saved_pct": 0.0}

    hits = [i for i, s in enumerate(sents) if MARKER.search(s)]
    if not hits:
        # THE FALLBACK. No detectable marker means no basis for choosing, so
        # the model gets everything rather than a guess.
        return text, {"level": level, "fallback": True, "kept": n, "total": n,
                      "before": len(text), "after": len(text),
                      "saved_pct": 0.0}

    keep = set(range(min(p["open"], n)))
    keep |= set(range(max(0, n - p["close"]), n))
    for i in hits:
        keep |= set(range(max(0, i - p["context"]),
                          min(n, i + p["context"] + 1)))

    # A floor on how much survives, for the setting whose promise is "near
    # zero divergence": if the filter would cut past it, send everything.
    if p["min_keep"] and len(keep) < n * p["min_keep"]:
        return text, {"level": level, "fallback": True, "kept": n, "total": n,
                      "before": len(text), "after": len(text),
                      "saved_pct": 0.0}

    out, prev = [], -1
    for i in sorted(keep):
        # A gap marker, so the model is never misled into reading two distant
        # passages as consecutive. It is told what this text is in the prompt.
        if prev >= 0 and i > prev + 1:
            out.append("[...]")
        out.append(sents[i])
        prev = i
    built = "\n".join(out)
    return built, {"level": level, "fallback": False, "kept": len(keep),
                   "total": n, "before": len(text), "after": len(built),
                   "saved_pct": round(100 * (1 - len(built) / len(text)), 1)
                   if text else 0.0}
