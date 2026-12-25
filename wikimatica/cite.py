"""Citation marks: one way to point at anything, from anywhere.

TWO WORDS THAT COLLIDE, and keeping them apart is the whole design:

  * a **citation** in `db_next` is EVIDENCE -- a fact, event, relationship or
    thread backed by a source sentence. `citations.target_kind` is limited to
    those four on purpose, and that table is not what this module is about.
  * a **mark** is a REFERENCE -- a token in some piece of text that points at
    an object and can show what it points at. Its target may be a sentence, a
    chapter, a note, an entity, a fact, an event, a relationship or a thread.

The evidence table is one SOURCE of marks. It is not the vocabulary.

Chapter and sentence marks are the load-bearing case and everything else is
built to the same contract, so a surface that learns to render one renders all
eight. His ruling, 2026-09-01: one shape, with a glyph for the kind.

WHY THIS EXISTS. He asked "What does Penelope think of Utarou", got an answer
whose citations pointed at real sentences attached to unrelated facts, and had
no way to see that without opening each chapter. A mark that cannot show what
it points at is a claim of evidence rather than evidence.
"""
from __future__ import annotations

import sqlite3

from . import confidence

# kind -> (glyph, what it is). The glyph hints at the thing rather than
# decorating it: a pilcrow is prose, a clock is time, an arrow is a tie.
KINDS = {
    "sentence":     ("¶", "sentence"),
    "chapter":      ("▤", "chapter"),
    "note":         ("✎", "note"),
    "entity":       ("◆", "entity"),
    "fact":         ("‣", "fact"),
    "event":        ("◷", "event"),
    "relationship": ("↔", "relationship"),
    "thread":       ("⟡", "plot thread"),
}


def glyph(kind: str) -> str:
    return KINDS.get(kind, ("•", kind))[0]


def kind_label(kind: str) -> str:
    return KINDS.get(kind, ("•", kind))[1]


# ------------------------------------------------------------- the mark

def esc(t) -> str:
    return (str(t or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# ----------------------------------------------------------------- voice

# HOW A CLAIM REACHED THE RECORD (plan 6.1, shown at last in 12.2). P4b
# computed `facts.voice` and nominated `facts.speaker_id` and NOT ONE SCREEN
# EVER RENDERED EITHER. Measured on his record 2026-09-03: 13 of 143 facts are
# `spoken` and 10 of those name a speaker — four of them King Oldsman
# describing Dracons in dialogue. A wiki that prints a character's claim in the
# same ink as the narrator's is a wiki that cannot be trusted about a liar.
VOICE_LABELS = {"spoken": "Said", "thought": "Thought"}
VOICE_HELP = {
    "spoken": "A character said this aloud. It is what they claimed, not "
              "what the book states.",
    "thought": "A character thought this. It is what they believed, not what "
               "the book states.",
}


def _cased(speaker: str) -> str:
    """A speaker's name as the rest of the app draws it.

    A SPEAKER IS AN ENTITY, so `goblin` must read `Goblin` in the tooltip for
    the same reason it does in the title (his ruling, 2026-09-04). The import
    is local because `web` imports this module at load: the cycle is real, and
    the two `from . import` calls already inside `confidence` and `web` set
    the precedent for breaking one this way.
    """
    from .web import display_name
    return display_name(speaker)


def said_note(kind: str, speaker: str = "") -> str:
    """`Said · King Oldsman`, as plain text, or `""` for narration.

    THE TOOLTIP IS WHERE THIS LIVES NOW (his ruling, 2026-09-03: "move the
    said to live entirely in the tool tip"). It was a mark of its own beside
    the citation; it is a line inside the citation's popup instead, under a
    `Derived` heading, so a reading surface carries the sentence and the
    reader asks for the rest.

    Plain text rather than markup because it travels as a `data-` attribute on
    the mark, and because the popup gives it its own styling — the same words
    either way, from the same place, which is the point of it being here.
    """
    label = VOICE_LABELS.get((kind or "").strip())
    if not label:
        return ""
    return "%s · %s" % (label, _cased(speaker)) if speaker else label


def said_phrase(kind: str, speaker: str = "") -> str:
    """`said by King Oldsman` — the same fact, in the ink a MODEL reads.

    THE PROMPT IS A SURFACE TOO, and it was the one surface still printing a
    king's boast in the narrator's ink: `generate_prose` was handed [LOCKED],
    [GUARDED] and the chapter, and nothing about whose mouth the claim came
    out of. The appendix was fixed for exactly this on 2026-09-03; this is the
    same fault one layer down, where it decides what the article SAYS rather
    than how a row is drawn.

    Beside `said_note` rather than inside it because a screen and a prompt want
    different words for one thing — `Said · King Oldsman` against `said by King
    Oldsman` — and the thing itself is `VOICE_LABELS`, which both read.
    """
    kind = (kind or "").strip()
    if kind not in VOICE_LABELS:
        return ""                       # narration. 130 of his 143 facts.
    verb = "said aloud by" if kind == "spoken" else "thought by"
    if speaker and speaker.strip():
        return "%s %s" % (verb, _cased(speaker.strip()))
    # A VOICE WITH NO SPEAKER IS STILL NOT NARRATION. P4b names a speaker for
    # 10 of the 13, and the other three are still somebody's word rather than
    # the book's — saying so unattributed beats saying nothing.
    return "%s a character, speaker unrecorded" % (
        "said aloud by" if kind == "spoken" else "thought by")


def voice(kind: str, speaker: str = "", href: str = "") -> str:
    """One voice mark, as HTML, or `""` for narration.

    NARRATION IS NOT MARKED. It is 130 of his 143 facts, and a pill on every
    row of every screen saying `Narrator` is noise that hides the thirteen
    that matter — the signal is the exception (his UI rules, 2026-09-03).

    The ONE implementation, beside `mark` for the same reason: two renderings
    of "who said this" is two ways for a screen to disagree about whether a
    claim is the book's or a character's.
    """
    label = VOICE_LABELS.get((kind or "").strip())
    if not label:
        return ""
    title = VOICE_HELP.get(kind, "")
    inner = esc(label)
    if speaker:
        shown = _cased(speaker)
        who = ('<a href="%s">%s</a>' % (esc(href), esc(shown))
               if href else esc(shown))
        inner = "%s · %s" % (esc(label), who)
    return ('<span class="voice voice-%s" title="%s">%s</span>'
            % (esc(kind), esc(title), inner))


def mark(world_id: int, kind: str, target_id, label: str = "",
         href: str = "", weak: str = "", static: bool = False,
         sup: bool = False, derived: str = "",
         show_glyph: bool | None = None) -> str:
    """One citation mark, as HTML. THE only implementation.

    Python callers (a composed Lite answer) and Jinja callers (a results row)
    both come here, because two implementations of a mark is two ways for a
    mark to lie about what it points at.

    Rendering is CHEAP by design -- no database hit. The caller passes the
    label and href it already has, and the popup's contents are fetched from
    `/world/{id}/cite/{kind}/{id}.json` when somebody actually looks.

    `weak` is a reason string, not a boolean: a mark that is doubted has to say
    why on its face. `static` drops the behaviour and leaves a plain link, for
    the export, which has no app behind it (his ruling, 2026-09-01).

    `derived` is what the PIPELINE worked out about this claim rather than what
    the sentence says — today, who said it. The popup renders it apart from the
    quotation and in the derived style, because his note of 2026-09-03 is that
    a reader must be able to tell "what has been derived vs what is actually
    cited" without knowing how the app works.

    `show_glyph` splits what `sup` used to decide on its own. A raised mark
    dropped the glyph because an answer's citations are a run of reference
    NUMBERS and a glyph on each is noise; the article's own "(Ch 12)" is a
    raised mark that keeps it (his ruling, 2026-09-04), because there it is
    the only thing saying what the reference points AT. Default unchanged:
    full marks carry the glyph, raised ones do not.
    """
    g = glyph(kind)
    if show_glyph is None:
        show_glyph = not sup
    text = label or kind_label(kind)
    # A REFERENCE NUMBER, not a chunky mark. Six full marks after one sentence
    # wrapped onto two lines and buried the prose -- his report, 2026-09-01.
    # The number carries the same popup and points at the evidence list, and
    # the chapter it came from is named there.
    cls = "cite-ref" if sup else "cite"
    if weak:
        cls += " cite-weak"
    if show_glyph:
        inner = ('<span class="cite-g" aria-hidden="true">%s</span>%s%s'
                 % (g, esc(text), "?" if weak else ""))
    else:
        inner = "%s%s" % (esc(text), "?" if weak else "")
    if static:
        # No popup, no fetch, no JavaScript -- an exported page is a file.
        body = '<a class="%s" href="%s">%s</a>' % (cls, esc(href), inner)
        return "<sup>%s</sup>" % body if sup else body
    title = ("%s — %s" % (kind_label(kind), weak)) if weak else kind_label(kind)
    body = ('<a class="%s" href="%s" data-cite="%s:%s" data-cite-world="%s"'
            '%s title="%s">%s</a>'
            % (cls, esc(href), esc(kind), esc(target_id), esc(world_id),
               (' data-derived="%s"' % esc(derived)) if derived else "",
               esc(title), inner))
    return "<sup>%s</sup>" % body if sup else body


def answer_mark(world_id: int, label: str, href: str, *,
                sentence_id=None, kind: str = "chapter", target_id=None,
                weak: str = "", derived: str = "") -> str:
    """One superscript reference for an ANSWER — Lite's and Deep's (his note,
    2026-09-03: the citations in Deep Search must use the same thing).

    They had assembled their own `mark` calls with different arguments, so the
    two most expensive screens in the app disagreed about what a citation
    points at: Lite resolved to the SENTENCE and Deep to the CHAPTER, whose
    popup shows the chapter's opening lines rather than the sentence that was
    actually cited. Preferring the sentence is the whole of the difference,
    and it belongs in one place.
    """
    if sentence_id:
        kind, target_id = "sentence", sentence_id
    return mark(world_id, kind, target_id, label, href, weak, sup=True,
                derived=derived)


# --------------------------------------------------------------- resolving

def resolve(con: sqlite3.Connection, world_id: int, kind: str,
            target_id: int) -> dict | None:
    """Everything a mark needs to render itself and its popup.

    `{kind, id, glyph, label, href, title, band, status, rows, quote,
      before, after, backs, meta}` -- fields a kind does not have are absent
    rather than empty, so a renderer can ask rather than guess.
    """
    fn = _RESOLVERS.get(kind)
    if not fn:
        return None
    out = fn(con, world_id, int(target_id))
    if not out:
        return None
    out.setdefault("kind", kind)
    out.setdefault("id", int(target_id))
    out["glyph"] = glyph(kind)
    out["kind_label"] = kind_label(kind)
    return out


def _band(value) -> dict:
    """The record's own confidence, as the five words a writer sees. Absent
    when nothing scored it -- an unscored row and a distrusted one are
    different, and flattening them is how a guess becomes a fact."""
    if value is None:
        return {}
    return {"band": confidence.band(value), "band_key": confidence.band_key(value)}


def _sentence(con, world_id, sid):
    s = con.execute(
        "SELECT s.id, s.idx, s.start_char, s.end_char, s.source_kind, "
        "s.source_id FROM sentences s WHERE s.id=?", (sid,)).fetchone()
    if not s:
        return None
    from . import review
    ctx = review._context(con, sid, window=1)
    out = {"quote": ctx.get("cited", ""), "before": ctx.get("before", ""),
           "after": ctx.get("after", ""), "idx": s["idx"],
           "source_kind": s["source_kind"]}
    if s["source_kind"] == "chapter":
        ch = con.execute("SELECT id, ordinal, title FROM chapters WHERE id=?",
                         (s["source_id"],)).fetchone()
        if ch:
            out["label"] = "Ch %s · s%s" % (ch["ordinal"], s["idx"])
            out["title"] = "Chapter %s%s" % (
                ch["ordinal"], " · " + ch["title"] if ch["title"] else "")
            out["href"] = "/world/%d/chapter/%d#s%s" % (world_id, ch["id"],
                                                        s["idx"])
    else:
        n = con.execute("SELECT id, title FROM notes WHERE id=?",
                        (s["source_id"],)).fetchone()
        out["label"] = "note · s%s" % s["idx"]
        out["title"] = (n["title"] if n and n["title"] else "Authorial note")
        out["href"] = "/world/%d/notes" % world_id
    # WHAT THE RECORD HANGS OFF THIS SENTENCE. The half that would have shown
    # him, without opening a chapter, that a right-looking citation was
    # carrying an unrelated fact.
    out["backs"] = [
        {"kind": r["target_kind"], "id": r["target_id"],
         "text": _statement(con, r["target_kind"], r["target_id"]),
         "glyph": glyph(r["target_kind"]),
         "is_primary": bool(r["is_primary"]),
         "anchor_state": r["anchor_state"]}
        for r in con.execute(
            "SELECT target_kind, target_id, is_primary, anchor_state "
            "FROM citations WHERE sentence_id=? ORDER BY is_primary DESC, id",
            (sid,)).fetchall()]
    out["backs"] = [b for b in out["backs"] if b["text"]]
    return out


def _statement(con, kind, tid) -> str:
    col = {"fact": "statement", "event": "description",
           "thread": "description", "relationship": "overview"}.get(kind)
    table = {"fact": "facts", "event": "events", "thread": "threads",
             "relationship": "relationships"}.get(kind)
    if not col:
        return ""
    r = con.execute("SELECT %s AS t FROM %s WHERE id=?" % (col, table),
                    (tid,)).fetchone()
    if not r:
        return ""
    if kind == "relationship" and not r["t"]:
        r2 = con.execute("SELECT note FROM relationships WHERE id=?",
                         (tid,)).fetchone()
        return (r2["note"] or "") if r2 else ""
    return r["t"] or ""


def _chapter(con, world_id, cid):
    r = con.execute(
        "SELECT ch.id, ch.ordinal, ch.title, ch.text, w.title work_title "
        "FROM chapters ch LEFT JOIN works w ON ch.work_id=w.id "
        "WHERE ch.id=?", (cid,)).fetchone()
    if not r:
        return None
    words = len((r["text"] or "").split())
    return {"label": "Ch %s" % r["ordinal"],
            "title": r["title"] or ("Chapter %s" % r["ordinal"]),
            "href": "/world/%d/chapter/%d" % (world_id, r["id"]),
            "quote": (r["text"] or "")[:300].strip(),
            "meta": [m for m in (r["work_title"],
                                 "%s words" % format(words, ",")) if m]}


def _note(con, world_id, nid):
    r = con.execute("SELECT id, title, text FROM notes WHERE id=?",
                    (nid,)).fetchone()
    if not r:
        return None
    return {"label": r["title"] or "note",
            "title": r["title"] or "Authorial note",
            "href": "/world/%d/notes" % world_id,
            "quote": (r["text"] or "")[:300].strip()}


def _entity(con, world_id, eid):
    r = con.execute(
        "SELECT id, name, type, summary, confidence, status, entity_state, "
        "debut_chapter FROM entities WHERE id=? AND world_id=?",
        (eid, world_id)).fetchone()
    if not r:
        return None
    meta = [r["type"]]
    n = con.execute("SELECT COALESCE(SUM(count),0) n FROM mentions "
                    "WHERE entity_id=?", (eid,)).fetchone()["n"]
    if n:
        meta.append("%s mention%s" % (format(n, ","), "" if n == 1 else "s"))
    aliases = [a["alias"] for a in con.execute(
        "SELECT alias FROM aliases WHERE entity_id=? AND status != 'obsolete' "
        "ORDER BY id LIMIT 4", (eid,))]
    if aliases:
        meta.append("also " + ", ".join(aliases))
    out = {"label": r["name"], "title": r["name"],
           "href": "/world/%d/entity/%d" % (world_id, r["id"]),
           "quote": r["summary"] or "", "meta": meta, "status": r["status"]}
    out.update(_band(r["confidence"]))
    return out


def _fact(con, world_id, fid):
    r = con.execute(
        "SELECT f.id, f.statement, f.status, f.confidence, f.waived, "
        "e.id entity_id, e.name entity_name FROM facts f "
        "JOIN entities e ON f.entity_id=e.id WHERE f.id=?", (fid,)).fetchone()
    if not r:
        return None
    out = {"label": r["entity_name"], "title": r["entity_name"],
           "quote": r["statement"] or "",
           "href": "/world/%d/entity/%d" % (world_id, r["entity_id"]),
           "status": r["status"], "meta": []}
    if r["waived"]:
        out["meta"].append("held back: %s" % r["waived"])
    out.update(_band(r["confidence"]))
    out["source"] = _first_source(con, world_id, "fact", fid)
    return out


def _event(con, world_id, evid):
    r = con.execute(
        "SELECT ev.id, ev.description, ev.status, ev.confidence, "
        "ev.in_world_date, ev.story_day, ch.id chid, ch.ordinal "
        "FROM events ev LEFT JOIN chapters ch ON ev.chapter_id=ch.id "
        "WHERE ev.id=?", (evid,)).fetchone()
    if not r:
        return None
    meta = [m for m in (r["in_world_date"],
                        ("day %s" % r["story_day"]) if r["story_day"] is not None
                        else None) if m]
    out = {"label": ("Ch %s" % r["ordinal"]) if r["ordinal"] is not None
           else "event",
           "title": "Event", "quote": r["description"] or "",
           "href": ("/world/%d/chapter/%d" % (world_id, r["chid"]))
           if r["chid"] else "/world/%d/timeline" % world_id,
           "status": r["status"], "meta": meta}
    out.update(_band(r["confidence"]))
    out["source"] = _first_source(con, world_id, "event", evid)
    return out


def _relationship(con, world_id, rid):
    r = con.execute(
        "SELECT r.id, r.type, r.note, r.overview, r.status, r.confidence, "
        "r.first_seen_chapter, a.id aid, a.name name_a, b.id bid, b.name name_b "
        "FROM relationships r JOIN entities a ON a.id=r.entity_a "
        "JOIN entities b ON b.id=r.entity_b WHERE r.id=?", (rid,)).fetchone()
    if not r:
        return None
    out = {"label": "%s–%s" % (r["name_a"], r["name_b"]),
           "title": "%s and %s" % (r["name_a"], r["name_b"]),
           "quote": r["overview"] or r["note"] or "",
           "href": "/world/%d/entity/%d" % (world_id, r["aid"]),
           "status": r["status"],
           "meta": [m for m in (r["type"], r["note"] if r["overview"] else None)
                    if m],
           "ends": [{"id": r["aid"], "name": r["name_a"]},
                    {"id": r["bid"], "name": r["name_b"]}]}
    out.update(_band(r["confidence"]))
    out["source"] = _first_source(con, world_id, "relationship", rid)
    return out


def _thread(con, world_id, tid):
    r = con.execute(
        "SELECT t.id, t.description, t.thread_state, t.status, t.confidence, "
        "t.planted_chapter, t.resolved_chapter FROM threads t WHERE t.id=?",
        (tid,)).fetchone()
    if not r:
        return None
    def ordinal_of(cid):
        if not cid:
            return None
        row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                          (cid,)).fetchone()
        return row["ordinal"] if row else None
    planted, resolved = ordinal_of(r["planted_chapter"]), ordinal_of(r["resolved_chapter"])
    meta = [r["thread_state"] or "open"]
    if planted is not None:
        meta.append("planted Ch %s" % planted)
    if resolved is not None:
        meta.append("paid off Ch %s" % resolved)
    out = {"label": "thread", "title": "Plot thread",
           "quote": r["description"] or "",
           "href": "/world/%d/threads" % world_id,
           "status": r["status"], "meta": meta}
    out.update(_band(r["confidence"]))
    out["source"] = _first_source(con, world_id, "thread", tid)
    return out


def _first_source(con, world_id, kind, tid) -> dict | None:
    """The sentence a record row was drawn from, so a fact's own mark can show
    the prose behind it without a second click."""
    r = con.execute(
        "SELECT c.sentence_id FROM citations c WHERE c.target_kind=? "
        "AND c.target_id=? ORDER BY c.is_primary DESC, c.id LIMIT 1",
        (kind, tid)).fetchone()
    if not r:
        return None
    s = _sentence(con, world_id, r["sentence_id"])
    if not s:
        return None
    # Only the prose. The `backs` list belongs to a SENTENCE mark; repeating it
    # inside a fact's popup would show the fact quoting itself.
    return {"id": r["sentence_id"], "label": s.get("label", ""),
            "href": s.get("href", ""), "quote": s.get("quote", "")}


_RESOLVERS = {
    "sentence": _sentence, "chapter": _chapter, "note": _note,
    "entity": _entity, "fact": _fact, "event": _event,
    "relationship": _relationship, "thread": _thread,
}
