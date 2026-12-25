"""Present in a chapter, or only mentioned in it.

The mention count says a name occurs. It cannot say whether the character is
IN the scene or is being talked about by the people who are. This reads the
difference off the text, with no model:

    present    named in the NARRATION twice or more, or named in narration
               beside a verb of speech or thought (they speak, or think)
    mentioned  named only inside quotation marks, or once in passing

AN ESTIMATE, and the screen says so. A character referred to only as "he"
for a whole scene reads as mentioned, and a character the narration merely
describes at length reads as present. It is shown in the app and kept off
the published website until it has been measured against an answer key.

Narration is what is left once quoted speech is taken out, paragraph by
paragraph: `writing.py`'s reading of quotation marks, and the same reason
for resetting at each break.
"""
from __future__ import annotations

import re

from . import speakers
from .mentions import literal

PRESENT_MIN = 2
_OPEN, _CLOSE, _STRAIGHT = "“", "”", '"'
_SPEECH_VERB = re.compile(
    r"\b(?:" + speakers.SAID + "|" + speakers.THINKS + r")\b", re.I)
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")


def narration(text: str) -> str:
    """The text with every quoted speech removed."""
    out = []
    for para in re.split(r"\r?\n", text or ""):
        inside, buf = False, []
        for ch in para:
            if ch == _OPEN or (ch == _STRAIGHT and not inside):
                inside = True
                buf.append(" ")
            elif ch == _CLOSE or (ch == _STRAIGHT and inside):
                inside = False
            elif not inside:
                buf.append(ch)
        out.append("".join(buf))
    return "\n".join(out)


def _pattern(names: list[str]):
    names = sorted({n.strip() for n in names if n and n.strip()},
                   key=len, reverse=True)
    if not names:
        return None
    return re.compile(r"(?<![\w'’-])(?:" + "|".join(map(literal, names))
                      + r")(?![\w-])")


def in_chapter(text: str, names: list[str]) -> str:
    """`present`, `mentioned`, or '' when the name does not occur."""
    pat = _pattern(names)
    if pat is None or not pat.search(text or ""):
        return ""
    told = narration(text)
    hits = list(pat.finditer(told))
    if len(hits) >= PRESENT_MIN:
        return "present"
    for m in hits:
        # The one narration use: do they speak or think in that sentence?
        start = max(told.rfind(".", 0, m.start()), told.rfind("\n", 0, m.start()),
                    told.rfind("!", 0, m.start()), told.rfind("?", 0, m.start())) + 1
        end_m = re.search(r"[.!?\n]", told[m.end():])
        end = m.end() + (end_m.start() if end_m else len(told) - m.end())
        if _SPEECH_VERB.search(told[start:end]):
            return "present"
    return "mentioned"


def for_entity(con, entity, aliases, chapter_ids: list[int]) -> dict[int, str]:
    """`{chapter id: present | mentioned}` for one entity. Reliable names
    only: a situational name may mean somebody else in that chapter."""
    if not chapter_ids:
        return {}
    names = [entity["name"]] + [a["alias"] for a in aliases
                                if (a["scope"] or "always") == "always"]
    marks = ",".join("?" * len(chapter_ids))
    return {r["id"]: in_chapter(r["text"], names) for r in con.execute(
        f"SELECT id, text FROM chapters WHERE id IN ({marks})", chapter_ids)}
