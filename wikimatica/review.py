"""Working the queue: one card, one decision.

The volume problem in one number - a full pass over his corpus produces roughly
2,900 machine decisions - and the bottleneck is DECISIONS PER MINUTE, not
reading speed. A dense list optimises for reading. This optimises for deciding:
one item, everything needed to judge it, four keys.

  YES    approve. Becomes canon and gains `no-destroy`: enrichable forever,
         never merged, moved or obsoleted without a fresh ruling.
  NO     reject. The row goes, and a REJECTION MEMORY stays - keyed on the
         sentence hash, so it holds until that sentence is edited and then
         lapses. Without it every rescan re-asks the same few thousand
         questions.
  SKIP   not now. Not a ruling: no memory written, status untouched, and the
         card sorts to the back rather than out. "I cannot judge this without
         opening the manuscript" is a real answer at this volume.
  EDIT   fix it in place. What you type is yours - locked, canon, origin
         author - because that is what his ruling says about anything he types.

A RULING PROPAGATES, his ruling: approving or rejecting also settles the
unreviewed near-duplicates ON THAT ENTITY, in both directions. Scoped to the
entity because that is where duplicates cluster, and because a ruling should
never change a row on a page you have not looked at.

UNDO exists because a queue worked at a card a second will take a wrong swipe.
"""
import json
import sqlite3

from . import anchors, confidence, db_next, intake, nlp
from . import cite as _cite

# EVERY KIND A SCAN PRODUCES, his ruling 2026-08-30: one queue, and it holds
# all of it. Entities and aliases used to be ruled on somewhere else entirely
# - the old `/world/{id}/queue` screen with its own buttons - which is exactly
# the split he asked to be rid of.
TABLE = {"fact": "facts", "event": "events",
         "relationship": "relationships", "thread": "threads",
         "entity": "entities", "alias": "aliases",
         # A CANDIDATE IS A DECISION WAITING ON HIM, so it belongs here (his
         # note 2026-09-02). It is a THIRD shape inside the one decision
         # model: not a row the record already holds and not a change to one,
         # but a name the book uses that nothing has ruled on yet. The cast
         # list screen stays regardless - it is also the REPORT of what the
         # book holds, which a queue is not.
         "cast": "cast_candidates"}
CLAIM = {"fact": "statement", "event": "description",
         "relationship": "note", "thread": "description",
         "entity": "name", "alias": "alias", "cast": "name"}
# WHICH OF THOSE CLAIMS IS A NAME rather than a sentence. Named rather than
# inferred from the column being called `name`, because `cast` reads from a
# different table and a future kind may store a name under another column.
NAME_CLAIM_KINDS = frozenset({"entity", "alias", "cast"})

# THE KIND WHOSE LIFECYCLE IS ITS OWN. `cast_candidates` predates the shared
# block and carries `ruling` instead of `status`/`origin`, because a census
# ruling is not a lifecycle - a name ruled `word` is not "obsolete", it is
# answered. So the pending query branches once here rather than the table
# growing four columns that mean nothing to it.
CAST_KIND = "cast"

# The two whose score is DERIVED rather than computed from signals - an entity
# is the median of its facts, an alias is how often the book uses it. Both
# still queue; neither is promoted by the sweep's own arithmetic.
DERIVED_KINDS = ("entity", "alias")


def _claim_text(con: sqlite3.Connection, kind: str, row) -> str:
    """What the card SHOWS, which is not always what `edit` WRITES.

    `CLAIM` names the column a correction is typed into, and for a
    relationship that column is `note` — free text, usually a fragment and
    often empty. So a relationship card read as a bare "her brother", or as
    nothing at all, with neither end named and no type: his report, and it
    makes the row unjudgeable. Approving "unlabeled" tells you nothing about
    who it is between.

    The shape is the one the entity page and the article prompt already use,
    so the same tie reads the same way everywhere. Every other kind's claim IS
    its column, unchanged.
    """
    # THREE KINDS WHOSE CLAIM *IS* A NAME, so they take the app's casing
    # (his ruling, 2026-09-04). The other four are prose the book states and
    # must not be touched: capitalising "the green slime effortlessly absorbs"
    # would be editing his manuscript, not drawing a name.
    if kind in NAME_CLAIM_KINDS:
        from .web import display_name
        return display_name(row[CLAIM[kind]] or "")
    if kind != "relationship":
        text = row[CLAIM[kind]]
        # ACCORDING TO WHOM (plan 6.1). A claim whose only source is one
        # character's speech is a different thing from one the narration
        # states, and the queue is where that difference decides a ruling.
        # The STATEMENT stays clean — the prompt is right that a fact should
        # not read "as stated by Henrek" — and the attribution is shown
        # beside it instead.
        # THE CLAIM IS THE CLAIM. Gluing "— according to Henrek" onto the end
        # of it made the card show a sentence the record does not hold, and
        # was a SECOND vocabulary for something `cite.voice` now says in one
        # place on every surface (plan 12.2). Voice rides on the card as its
        # own field, like the band and the sources, and is rendered by the
        # shared mark.
        return text
    keys = row.keys()
    a = con.execute("SELECT name FROM entities WHERE id=?",
                    (row["entity_a"],)).fetchone()
    b = con.execute("SELECT name FROM entities WHERE id=?",
                    (row["entity_b"],)).fetchone()
    from .web import display_name
    a_name = display_name(a["name"]) if a else "(deleted)"
    b_name = b["name"] if b else "(deleted)"
    frm = row["directed_from"] if "directed_from" in keys else None
    arrow = ("→" if frm == row["entity_a"]
             else "←" if frm == row["entity_b"] else "↔")
    # HOW THE TIE READS, not what it is called (plan section 7). `pet` and
    # `member_of` are names for a programmer; "keeps" and "belongs to" are
    # what a writer is being asked to rule on, and the table is where both
    # live so the page, the card and the article prompt say the same words.
    from . import ties
    reading = ties.reads(row["type"] or "other",
                         reversed_=(frm == row["entity_b"]))
    out = (f"{a_name} {arrow} {b_name}: {reading}"
           if row["type"] else f"{a_name} {arrow} {b_name}: unlabeled")
    if (row["note"] or "").strip():
        out += f" ({row['note'].strip()})"
    return out

# WHERE A ROW SITS IN THE BOOK, per kind, for grouping by chapter. Four kinds
# answer with their primary citation; the two derived ones have no citation at
# all and answer with the first chapter that mentions them, which is the only
# honest place to file "this thing exists".
_HOME = {
    "entity": ("(SELECT MIN(m.chapter_id) FROM mentions m "
               "WHERE m.entity_id = t.id)"),
    "alias": ("(SELECT MIN(m.chapter_id) FROM mentions m "
              "WHERE m.entity_id = t.entity_id)"),
}

# What a group of each kind is CALLED. Naive pluralisation renders "entitys",
# which is the sort of thing that makes a screen look unfinished no matter how
# well it works.
PLURAL = {"fact": "facts", "event": "events", "thread": "threads",
          "relationship": "relationships", "entity": "entities",
          "alias": "aliases",
          # NOT "casts". A candidate is a NAME the book uses that nothing has
          # ruled on, and the heading a writer should read is what the
          # decision is about rather than what the table is called.
          "cast": "candidates"}


def label(kind: str, n: int = 2) -> str:
    return kind if n == 1 else PLURAL.get(kind, kind + "s")


# WHAT A DECISION IS CALLED, when it is not simply a new record. The heading
# has to say what the question IS: "4 facts" and "4 duplicate groups" are not
# the same thing to answer, and the classic screen kept them on separate
# screens precisely because mixing them reads as arbitrary.
ACTION_LABEL = {
    # WHAT A NEW RECORD IS CALLED when every kind is counted together, which
    # is what a filter chip does. Per kind it is simply "facts" or "events";
    # across kinds it needs a word, and "proposed create" is not one.
    "create": "new records",
    "dedup": "duplicate groups",
    "obsolete": "facts proposed for retiring",
    "move": "facts proposed to move",
    "update": "proposed rewordings",
    "invalid": "proposed as not real",
    "merge": "proposed merges",
    "sharpen": "proposed sharpenings",
    "retype": "proposed type changes",
    "debut": "proposed debut chapters",
    "retire": "proposed retirements",
    "situational": "aliases proposed as situational",
    "misspelling": "aliases proposed as misspellings",
    "reassign": "aliases proposed to move",
    "drop": "aliases proposed for removal",
    "summary": "proposed summaries",
    "refile": "facts proposed to refile as events",
}


# WHERE ONE ACTION MEANS TWO THINGS. `update` on a fact is a rewording; on a
# THREAD it is the close - the answer the payoff pass exists to find. Labelled
# from the action alone, seven of his threads sat in the queue under "proposed
# rewordings" and he could not find them.
#
# THE SAME WORDS THE RUN LOG USES, so the pass and the queue describe one
# thing one way: "N answered by the book".
KIND_ACTION_LABEL = {
    ("thread", "update"): "threads answered by the book",
    ("thread", "invalid"): "threads proposed as not real",
    ("thread", "sharpen"): "threads proposed to reword",
    ("thread", "merge"): "threads proposed to merge",
    # THE DOOR'S OWN FOLD, recorded rather than applied: a question raised
    # again became a source of the earlier thread, and this is the account
    # of it. Always already accepted, so it never waits in the queue.
    ("thread", "fold"): "questions folded into an earlier thread",
}


def _group_label(kind: str, action: str, n: int = 2) -> str:
    if action == "create":
        return label(kind, n)
    special = KIND_ACTION_LABEL.get((kind, action))
    if special:
        return special
    return ACTION_LABEL.get(action, f"proposed {action}")


# --------------------------------------------------------------------------
# THE VERBS, AND WHAT ELSE A DECISION CAN CARRY
# --------------------------------------------------------------------------
# His ruling, 2026-09-01: *"the List Queue and the Card Queue need to be able
# to do EVERYTHING the same, with the only feature locked to the list queue
# being bulk/group approval and disapprovals."*
#
# So the parity rule is exactly one line long, and it is enforced rather than
# promised: EVERY verb and EVERY option below is reachable in both views;
# BULK is the single exception, because ruling on a run of rows at once is
# what a list IS and a card has nothing to select. `tests/test_queue_parity.py`
# walks these tables and fails when a template offers one and not the other -
# the same move `test_db_next_schema` makes for dropped columns, and the only
# version of this that survives six months of edits.
#
# THE SPINE STAYS FOUR KEYS plus merge. 2,900 decisions is a throughput
# problem, so the common path must not grow a sixth button; anything that
# needs a choice rather than a verdict lives in the OPTIONS drawer, opened
# with a key on the cards and a `⋯` on a list row, rendered from ONE partial.
# Plain Yes takes the default each option already carries, so ruling fast
# never loses anything.
VERBS = (
    {"key": "approve", "label": "Keep", "card_key": "D", "list_key": "y"},
    {"key": "reject", "label": "Remove", "card_key": "A", "list_key": "n"},
    {"key": "skip", "label": "Skip", "card_key": "S", "list_key": "s"},
    # EDIT IS NOT OFFERED ON A CANDIDATE. Editing means "what he types is
    # his: locked, canon, origin author" — which is a ruling about a CLAIM,
    # and a candidate is a name the book already contains. There is nothing
    # to reword: the four rulings ARE the decision, and `edit` would write
    # `status`/`origin` columns `cast_candidates` does not have.
    {"key": "edit", "label": "Edit", "card_key": "W", "list_key": "e",
     "kinds": ("fact", "event", "relationship", "thread", "entity", "alias")},
    # THE FIFTH VERB, and it had to become one: "these two are the same thing"
    # is a ruling, not an edit, and only the classic entity queue could say it.
    {"key": "merge", "label": "Merge", "card_key": "M", "list_key": "m",
     "kinds": ("entity", "cast")},
    # RETIRED FROM THE QUEUE, 2026-12-19: all facts are historical, so Refile
    # left the queue buttons alongside the durability check. `refile_fact` and
    # `refile` stay for accepted proposals and direct calls.
)
BULK_ONLY = ("bulk",)

# WHAT EACH DECISION MAY CARRY BESIDE ITS VERB, declared once.
#
#   control  select | choice | entity | members
#   applies  the verb it modifies; an option on `approve` is read when the
#            ruling is approve and ignored otherwise
#
# A pair with no entry takes the four verbs and nothing else, which is most of
# them - a fact is a claim and the answer is yes or no.
OPTIONS = {
    ("entity", "create"): (
        # Correcting the type WHILE ruling, rather than approving a wrong one
        # and fixing it on the entity page afterwards. The classic queue put
        # this in the approve button itself and it is the single most-used
        # thing on that screen.
        {"key": "type", "label": "It is a", "control": "select",
         "source": "entity_types", "applies": "approve"},
        {"key": "merge_into", "label": "Merge into", "control": "entity",
         "applies": "merge"},
        {"key": "misspelling", "label": "as a misspelling",
         "control": "flag", "applies": "merge"},
    ),
    ("alias", "create"): (
        # `scope` and `misspelling` are two columns and one question, which is
        # why the classic screen asked it as one select and this does too.
        {"key": "alias_kind", "label": "This name is", "control": "choice",
         "applies": "approve", "default": "always", "choices": (
             ("always", "another name for them - count it as a mention"),
             ("situational", "only them in context - “Dad”, “the captain”"),
             ("misspelling", "the same name, spelled differently"))},
        {"key": "belongs_to", "label": "Actually names", "control": "entity",
         "applies": "approve"},
    ),
    ("fact", "create"): (
        {"key": "move_to", "label": "Belongs to", "control": "entity",
         "applies": "approve"},
    ),
    # A CANDIDATE'S RULING IS THE DECISION, not a modifier on it. Yes means
    # "worth an entry" and takes a kind; Merge means "another name for
    # somebody" and takes the owner; No is the two ways of saying not a name,
    # which the drawer separates because "just a word" and "never create
    # this" have different force - the second is a tombstone.
    ("cast", "create"): (
        {"key": "cast_kind", "label": "Kind", "control": "select",
         "source": "entity_types", "applies": "approve"},
        {"key": "cast_owner", "label": "Same as", "control":
         "entity", "applies": "merge"},
        {"key": "banish", "label": "Block",
         "control": "flag", "applies": "reject"},
    ),
}


def verbs_for(kind: str, action: str = "create") -> list:
    """The verbs this decision offers, in order. Both views render from this.

    A CHANGE TAKES A NARROWER SPINE. Yes means "make this change" and no means
    "leave it alone"; there is nothing to merge, and EDIT would be editing the
    proposal rather than the record - which is a second write path into the
    same column, the fault §12.8a was written for. He edits the row itself
    from its own card, where the four verbs mean what they always meant.
    """
    if action != "create":
        keep = {"approve", "reject", "skip"}
        return [v for v in VERBS if v["key"] in keep]
    return [v for v in VERBS if kind in v.get("kinds", (kind,))]


def options(con: sqlite3.Connection, kind: str, target_id: int,
            action: str = "create") -> list:
    """The declaration above, filled in for ONE row.

    The declaration says what an option IS; this says what it currently offers
    - this world's entity types, the cast a merge could target, the value the
    row already holds. Both views call it through `card`, so neither can
    render a control the other does not have.
    """
    out = []
    row = con.execute(f"SELECT * FROM {TABLE[kind]} WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return out
    keys = row.keys()
    world_id = _world_of_row(con, kind, row)
    for spec in options_for(kind, action):
        o = dict(spec)
        if spec["control"] == "select" and spec.get("source") == "entity_types":
            from . import extract
            o["choices"] = [(t, t) for t in extract.allowed_types(con, world_id)]
            # A CANDIDATE HAS NO TYPE, it has a CUE — what the mechanics
            # noticed about how the book uses the name. Offering it as the
            # preselected answer is the whole shape of this codebase: the
            # mechanics nominate, and he rules by pressing Yes or changing it.
            o["value"] = (row["kind_cue"] if kind == CAST_KIND
                          else (row["type"] if "type" in keys else "")) or ""
        elif spec["control"] == "choice":
            o["choices"] = [list(c) for c in spec.get("choices", ())]
            o["value"] = _alias_kind(row, keys) if kind == "alias"                 else spec.get("default", "")
        elif spec["control"] == "entity":
            # THE CAST, NOT THE QUEUE. Offering one unruled row as the home
            # for another is not a decision - it is two guesses stacked. The
            # classic screen's merge picker made the same restriction.
            o["choices"] = [(r["id"], r["name"]) for r in con.execute(
                "SELECT id, name FROM entities WHERE world_id=? AND "
                "status='canon' AND id != ? ORDER BY name COLLATE NOCASE",
                (world_id, target_id if kind == "entity" else 0))]
            o["value"] = ""
        else:                                   # flag
            o["value"] = ""
        out.append(o)
    return out


def _alias_kind(row, keys) -> str:
    """The alias's kind as ONE value, out of the two columns that hold it.

    `scope` and `misspelling` are separate columns because they answer
    different questions to the machinery, and ONE question to a person: what
    sort of name is this. The classic queue asked it once and wrote both, and
    so does this.
    """
    if "misspelling" in keys and row["misspelling"]:
        return "misspelling"
    if "scope" in keys and row["scope"] == "situational":
        return "situational"
    return "always"


def _world_of_row(con: sqlite3.Connection, kind: str, row) -> int:
    """Which world a queued row belongs to, whatever kind it is.

    Five different joins, because the record hangs off entities for some kinds
    and off stories for others - the same asymmetry `_scope` already walks.
    Wrong here means offering him another book's cast as a merge target.
    """
    keys = row.keys()
    if kind == "cast":
        return row["world_id"]
    if kind == "entity":
        return row["world_id"]
    if "entity_id" in keys and row["entity_id"]:
        r = con.execute("SELECT world_id FROM entities WHERE id=?",
                        (row["entity_id"],)).fetchone()
        return r["world_id"] if r else 0
    if "entity_a" in keys and row["entity_a"]:
        r = con.execute("SELECT world_id FROM entities WHERE id=?",
                        (row["entity_a"],)).fetchone()
        return r["world_id"] if r else 0
    if "story_id" in keys and row["story_id"]:
        r = con.execute("SELECT world_id FROM stories WHERE id=?",
                        (row["story_id"],)).fetchone()
        return r["world_id"] if r else 0
    return 0


def options_for(kind: str, action: str = "create") -> tuple:
    return OPTIONS.get((kind, action), ())


GROUPINGS = ("chapter", "kind", "confidence")


# --------------------------------------------------------------------------
# What is waiting
# --------------------------------------------------------------------------
def _pending_filter(kind: str) -> str:
    if kind == CAST_KIND:
        return "t.world_id=? AND t.ruling='pending' AND t.ruled_by='none'"
    return f"t.status='provisional' AND t.origin='ai' AND {_world(kind)}=?"


def pending_counts(con: sqlite3.Connection, world_id: int) -> dict:
    """Count the same rows as pending without formatting every claim."""
    counts = {}
    for kind, table in TABLE.items():
        scope = "" if kind == CAST_KIND else _scope(kind)
        counts[kind] = con.execute(
            f"SELECT COUNT(*) FROM {table} t {scope} WHERE {_pending_filter(kind)}",
            (world_id,)).fetchone()[0]
    return counts


def pending(con: sqlite3.Connection, world_id: int, *, kind: str = "fact",
            group_by: str = "chapter") -> list[dict]:
    """Everything unruled, in the order it should be asked about.

    Grouping is his choice, chapter by default: reading a chapter's worth in
    one go is how a manuscript is actually held in the head, and it means the
    surrounding context on each card stays familiar rather than jumping about.
    """
    if group_by not in GROUPINGS:
        group_by = "chapter"
    order = {
        # Earliest source first, so the queue walks the book.
        "chapter": "chapter_id, sidx, t.id",
        "kind": "t.id",
        # Worst first: the confidence gate's whole purpose is to put the
        # doubtful in front of you, and this is where that pays.
        "confidence": "COALESCE(t.confidence, 0), t.id",
    }[group_by]

    # WHERE IT SITS IN THE BOOK. Four kinds answer with their primary
    # citation's sentence; entities and aliases have no citation at all and
    # answer with the first chapter that mentions them, so a queue grouped by
    # chapter can still place them rather than dropping them into a null
    # bucket at the end.
    if kind == CAST_KIND:
        return _pending_cast(con, world_id, group_by)
    if kind in _HOME:
        home, sidx = _HOME[kind], "0"
    else:
        home, sidx = "src.source_id", "src.idx"
    rows = con.execute(
        f"""SELECT t.id, t.confidence, t.{CLAIM[kind]} AS claim,
                   sk.skipped_at, {home} AS chapter_id, {sidx} AS sidx
            FROM {TABLE[kind]} t
            LEFT JOIN review_skips sk
              ON sk.target_kind=? AND sk.target_id=t.id
            LEFT JOIN citations c
              ON c.target_kind=? AND c.target_id=t.id AND c.is_primary=1
            LEFT JOIN sentences src ON src.id=c.sentence_id
            {_scope(kind)}
            WHERE {_pending_filter(kind)}
            ORDER BY (sk.skipped_at IS NOT NULL), {order}""",
        (kind, kind, world_id)).fetchall()
    out = [dict(r) for r in rows]
    # PARITY: the List Queue names both ends too. `CLAIM['relationship']` is
    # `note`, so this listing showed a fragment or an empty cell where the
    # card now shows "A → B: type". Same rule, one function, both views —
    # a tie that is unjudgeable on one screen is unjudgeable on both.
    if kind == "relationship" and out:
        ids = [r["id"] for r in out]
        q = ",".join("?" * len(ids))
        shown = {r["id"]: _claim_text(con, kind, r) for r in con.execute(
            f"SELECT * FROM relationships WHERE id IN ({q})", ids)}
        for r in out:
            r["claim"] = shown.get(r["id"], r["claim"])
    # THE SAME PARITY FOR THE NAME KINDS. The card cases them through
    # `_claim_text` and this listing read the column directly, so the queue
    # showed `the King` beside a card saying `The King`.
    elif kind in NAME_CLAIM_KINDS and out:
        from .web import display_name
        for r in out:
            r["claim"] = display_name(r["claim"] or "")
    # PARITY AGAIN, on voice this time. The card says whose claim it is; the
    # list has to say the same or the two screens disagree about whether a
    # sentence is the book's or a character's (plan 12.2).
    if kind in ("fact", "event") and out:
        ids = [r["id"] for r in out]
        q = ",".join("?" * len(ids))
        cols = {c["name"] for c in con.execute(
            f"PRAGMA table_info({TABLE[kind]})")}
        if "voice" in cols:
            spoke = {r["id"]: r for r in con.execute(
                f"SELECT t.id, t.voice, t.speaker_id, sp.name speaker_name "
                f"FROM {TABLE[kind]} t LEFT JOIN entities sp "
                f"ON sp.id=t.speaker_id WHERE t.id IN ({q})", ids)}
            for r in out:
                got = spoke.get(r["id"])
                r["voice"] = (got["voice"] if got else None) or "narrator"
                r["speaker_id"] = got["speaker_id"] if got else None
                r["speaker_name"] = (got["speaker_name"] if got else "") or ""
    return out


def _pending_cast(con: sqlite3.Connection, world_id: int,
                  group_by: str) -> list[dict]:
    """Cast candidates still waiting on a ruling.

    ONLY THE ONES A PERSON HAS TO SETTLE. A candidate the count or the model
    already ruled is not waiting - `ruled_by` says who ruled it, and only
    `none` means nobody has. Putting the mechanically settled ones in the
    queue would bury the four names that genuinely need him under two hundred
    that do not, which is the volume failure the whole review surface is
    designed against.

    It sorts by USES, not by confidence: a candidate has no score, and how
    often the book says a name is the closest thing to one. The commonest
    unruled name is the one worth his attention first.
    """
    order = ("t.first_chapter, t.uses DESC" if group_by == "chapter"
             else "t.uses DESC, t.id")
    rows = con.execute(
        f"""SELECT t.id, t.name AS claim, t.uses, t.cap_ratio,
                   t.kind_cue, t.first_chapter AS chapter_id,
                   0 AS sidx, NULL AS confidence, sk.skipped_at
            FROM cast_candidates t
            LEFT JOIN review_skips sk
              ON sk.target_kind='cast' AND sk.target_id=t.id
            WHERE {_pending_filter(CAST_KIND)}
            ORDER BY (sk.skipped_at IS NOT NULL), {order}""",
        (world_id,)).fetchall()
    return [dict(r) for r in rows]


def _cast_lines(con: sqlite3.Connection, world_id: int, name: str,
                chapter_id, limit: int = 2) -> list:
    """A sentence or two the book actually uses this name in.

    NOT A CITATION — nothing has cited anything yet, and calling it one would
    put a fabricated reference in the same shape as a real one. It is a
    sample of the prose, which is what a person needs to tell `Pinklia` from
    `Duke` without leaving the queue.
    """
    if not chapter_id:
        return []
    text = None
    out = []
    from . import anchors
    for r in con.execute(
            "SELECT id FROM sentences WHERE source_kind='chapter' AND "
            "source_id=? ORDER BY idx", (chapter_id,)):
        if text is None:
            text = True
        line = anchors.text_of(con, r["id"])
        if name.lower() in line.lower():
            out.append(r["id"])
            if len(out) >= limit:
                break
    return out


def _home_chapter(con: sqlite3.Connection, kind: str, target_id: int):
    """Where a row sits in the book, for a decision that is ABOUT that row.

    A proposal has no citation of its own - it is a change to something that
    already has one - so it inherits its target's place. Without this every
    proposed change would pile into the "not tied to a chapter" block, which
    is where the old screen effectively kept them.
    """
    if kind in ("entity", "alias"):
        col = "id" if kind == "entity" else "entity_id"
        row = con.execute(
            f"SELECT MIN(m.chapter_id) c FROM mentions m WHERE m.entity_id="
            f"(SELECT {col} FROM {TABLE[kind]} WHERE id=?)",
            (target_id,)).fetchone()
        return row["c"] if row else None
    row = con.execute(
        "SELECT s.source_id c FROM citations ct JOIN sentences s "
        "ON s.id=ct.sentence_id WHERE ct.target_kind=? AND ct.target_id=? "
        "AND s.source_kind='chapter' ORDER BY ct.is_primary DESC, ct.id "
        "LIMIT 1", (kind, target_id)).fetchone()
    return row["c"] if row else None


def proposals(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Pending PROPOSALS, shaped as decisions the two queues can render.

    THE SECOND DATA MODEL, and folding it in is what the retirement of the
    classic screen was waiting on. `review` approves a ROW - the thing itself
    sits `provisional` and four verbs act on it. `authority` approves a
    CHANGE - a `proposals` row carrying an action against something that is
    usually already canon. Every other difference between the two screens was
    downstream of that split.

    A DECISION IS A TARGET, AN ACTION AND A PAYLOAD (§8.7). A provisional row
    is `action='create'`; a proposal contributes its own action. Once both are
    that shape they are one stream, and nothing can be approvable but
    unreachable, because there is only one place to be listed.

    `authority.pending` stays the source: it already resolves each proposal's
    target label, its current value and a dedup group's surviving members, and
    it already drops the moot ones. Re-deriving that here would be a second
    implementation of what a proposal IS.
    """
    from . import authority
    out = []
    for p in authority.pending(con, world_id):
        kind = p["target_kind"]
        # `summary` IS AN ENTITY DECISION. The proposal's target_id is an
        # entity id - `pages` proposes a rewritten summary against one - but
        # `summary` is not a queue kind, so skipping what is not in `TABLE`
        # would have made every one of them invisible the moment the classic
        # screen retired. It renders against the entity and rules by its
        # proposal id, which is the only thing `authority.resolve` needs.
        action = p["action"]
        if kind == "summary":
            kind, action = "entity", "summary"
        if kind not in TABLE:
            continue
        sk = con.execute(
            "SELECT skipped_at FROM review_skips WHERE target_kind='proposal' "
            "AND target_id=?", (p["id"],)).fetchone()
        out.append({
            "id": p["target_id"], "proposal_id": p["id"], "kind": kind,
            "action": action,
            # THE CLAIM IS WHAT THE DECISION IS ABOUT, which for a change is
            # the row as it stands - the proposed value is the other half and
            # the card shows them together.
            "claim": p.get("current") or p.get("target_label") or "",
            "proposed": p.get("proposed"),
            "target_label": p.get("target_label"),
            "reason": p.get("reason") or "",
            "members": p.get("members"),
            "confidence": None, "band": None, "band_key": None,
            "chapter_id": _home_chapter(con, kind, p["target_id"]),
            "sidx": 0,
            "skipped_at": sk["skipped_at"] if sk else None,
        })
    return out


def actions_offered(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """`[{action, label, n}]` - the decisions actually waiting, commonest last.

    BUILT FROM WHAT IS THERE, not from `ACTION_LABEL`: a chip for a decision
    this world does not hold is a filter that empties the screen, and the
    vocabulary is long enough that most of it is absent most of the time.
    """
    seen: dict = {}
    for r in everything(con, world_id):
        for g in r["groups"]:
            act = g.get("action") or "create"
            key = (g["kind"], act)
            seen[key] = seen.get(key, 0) + len(g["rows"])
    # ONE CHIP PER (KIND, ACTION), because that pair IS the decision. Per
    # action alone a thread's close and a fact's rewording share a chip, and
    # a chip covering two meanings has to use the generic word - which is
    # "proposed rewordings", the label that hid the closes to begin with.
    #
    # CREATE IS THE EXCEPTION and gathers across kinds: "new records" is one
    # decision however many tables it lands in, and six chips saying facts,
    # events, relationships... is the kind filter again in another row.
    out = []
    made = 0
    for (kind, act), n in seen.items():
        if act == "create":
            made += n
            continue
        out.append({"action": f"{kind}:{act}", "n": n,
                    "label": _group_label(kind, act, n)})
    if made:
        out.append({"action": "create", "n": made,
                    "label": ACTION_LABEL["create"]})
    return sorted(out, key=lambda d: -d["n"])


def everything(con: sqlite3.Connection, world_id: int, *,
               kinds=None, bands=None, actions=None) -> list[dict]:
    """The whole queue, every kind, grouped by chapter and then by kind.

    HIS SHAPE, 2026-08-30: *"a long list of facts grouped by chapter, then
    grouped by type within that chapter"*. The same rows the Tinder serves and
    the same rulings apply to them - two UIs over one queue, not two queues.

    A chapter is the unit because it is how a manuscript is held in the head:
    everything chapter 3 produced sits together, so the context you built up
    reading its facts is still loaded when you reach its entities.
    """
    want = tuple(kinds) if kinds else tuple(TABLE)
    rows = []
    for kind in want:
        for r in pending(con, world_id, kind=kind, group_by="chapter"):
            r["kind"] = kind
            r["action"] = "create"
            r["band"] = confidence.band(r["confidence"])
            r["band_key"] = confidence.band_key(r["confidence"])
            if bands and r["band_key"] not in bands:
                continue
            rows.append(r)
    # THE CHANGES, beside the new records they are changes to. One stream, so
    # a proposed rewording of a fact sits in the same chapter block as the
    # facts that chapter produced - which is the whole argument for grouping
    # by chapter, applied to the kind of decision that never got it.
    #
    # BAND FILTERS DO NOT APPLY. A proposal has no confidence of its own: it
    # is a change someone suggested, not a claim the machine scored, so
    # filtering by band would silently hide every one of them the moment he
    # narrowed to a band. `kinds` DOES apply, because a proposal is about a
    # fact or an entity and that is the question the kind filter asks.
    if not bands:
        for r in proposals(con, world_id):
            if r["kind"] in want:
                rows.append(r)

    # Chapter order, then a stable kind order, then worst first inside that -
    # so the thing most likely to need you is the first one your eye lands on
    # in each block.
    # NARROWED TO ONE DECISION. His report, 2026-09-04: seven threads the
    # book had answered, in a queue of sixty-four, as seven groups of one
    # scattered among two hundred events. Filtering by KIND does not reach
    # them - they are threads either way - and the question he is asking is
    # "show me the closes", which is the action.
    #
    # APPLIED HERE, after both streams are gathered, so a new record and a
    # change are filtered by the same rule rather than each stream inventing
    # one.
    if actions:
        # EITHER FORM. `thread:update` is one decision; a bare `update` is
        # every kind of it, which is what a link kept from before the chips
        # became per-kind still means.
        pairs, bare = set(), set()
        for a in actions:
            a = str(a).strip()
            if not a:
                continue
            (pairs if ":" in a else bare).add(a)
        rows = [r for r in rows
                if (r.get("action") or "create") in bare
                or f"{r['kind']}:{r.get('action') or 'create'}" in pairs]

    order = {k: i for i, k in enumerate(TABLE)}
    chapters = {r["id"]: r for r in con.execute(
        "SELECT c.id, c.ordinal, c.label, c.title FROM chapters c JOIN works w "
        "ON c.work_id=w.id JOIN stories st ON w.story_id=st.id "
        "WHERE st.world_id=?", (world_id,)).fetchall()}
    def _ord(r):
        ch = chapters.get(r["chapter_id"])
        return (ch["ordinal"] if ch else 10 ** 6,
                order.get(r["kind"], 99),
                # A CHANGE SORTS AFTER THE NEW RECORDS of its kind: read what
                # the chapter produced, then what is being proposed about it.
                1 if r.get("action", "create") != "create" else 0,
                r["confidence"] if r["confidence"] is not None else 0)
    rows.sort(key=_ord)

    out, seen = [], {}
    for r in rows:
        ch = chapters.get(r["chapter_id"])
        key = ch["ordinal"] if ch else None
        if key not in seen:
            seen[key] = {
                "ordinal": key, "label": ch["label"] if ch else "",
                "chapter_id": r["chapter_id"],
                # A row whose chapter cannot be resolved is not dropped: it is
                # gathered under its own heading, because a queue that hides
                # rows is worse than one that admits it does not know.
                "title": (ch["title"] if ch else "Not tied to a chapter"),
                "groups": [], "count": 0}
            out.append(seen[key])
        block = seen[key]
        # NOT "items". In Jinja `g.items` resolves to the dict METHOD, not the
        # key, so `g.items|length` asks a bound method for its length and dies
        # at render time - invisible to every Python-side test.
        # GROUPED BY WHAT THE DECISION IS, not only by kind: "12 facts" and
        # "4 duplicate groups" are different questions and answering them in
        # one run is how a queue starts feeling arbitrary.
        act = r.get("action", "create")
        if (not block["groups"] or block["groups"][-1]["kind"] != r["kind"]
                or block["groups"][-1].get("action", "create") != act):
            block["groups"].append({"kind": r["kind"], "action": act,
                                    "label": _group_label(r["kind"], act),
                                    "rows": []})
        block["groups"][-1]["rows"].append(r)
        block["count"] += 1
    return out


def _scope(kind: str) -> str:
    if kind == "fact":
        return "JOIN entities e ON e.id=t.entity_id"
    if kind == "relationship":
        return "JOIN entities e ON e.id=t.entity_a"
    if kind == "alias":
        return "JOIN entities e ON e.id=t.entity_id"
    if kind == "entity":
        return ""                      # entities carry their own world_id
    return "JOIN stories s ON s.id=t.story_id"


def _world(kind: str) -> str:
    if kind == "entity":
        return "t.world_id"
    return ("e.world_id" if kind in ("fact", "relationship", "alias")
            else "s.world_id")


def stream(con: sqlite3.Connection, world_id: int, *, kind: str = "fact",
           group_by: str = "chapter") -> list[dict]:
    """One kind's decisions - new records AND the changes proposed to them.

    The card stream's half of the unification. `pending` answers "what rows of
    this kind are unruled"; a proposal is not a row of that kind, it is a
    change to one, and until this existed the Card Queue could not show a
    single one of them.
    """
    rows = []
    for r in pending(con, world_id, kind=kind, group_by=group_by):
        r["kind"], r["action"] = kind, "create"
        rows.append(r)
    rows += [r for r in proposals(con, world_id) if r["kind"] == kind]
    # IN CHAPTER ORDER, like the list. Sorting every change to the END of the
    # stream was the first version and it hid them completely: with 49 facts
    # waiting he would have ruled all 49 before meeting a single duplicate
    # group. A change belongs beside the chapter it is about, after that
    # chapter's new records - the same order `everything` puts them in, so the
    # two views walk the queue the same way.
    #
    # Skipped to the back regardless, the rule `pending` already applies: a
    # skip is "not now", so it must not be the next thing offered.
    ordinals = {r["id"]: r["ordinal"] for r in con.execute(
        "SELECT c.id, c.ordinal FROM chapters c JOIN works w "
        "ON c.work_id=w.id JOIN stories st ON w.story_id=st.id "
        "WHERE st.world_id=?", (world_id,))}
    rows.sort(key=lambda r: (
        r.get("skipped_at") is not None,
        ordinals.get(r.get("chapter_id"), 10 ** 6),
        r.get("action", "create") != "create",
        r.get("sidx") or 0, r["id"]))
    return rows



def _shown(ent: dict) -> dict:
    """An entity block on its way to a SCREEN, with the name cased.

    The review stream draws its cards in JavaScript, so the `named` filter
    cannot reach them - this is the same rule applied at the last point
    Python still holds the row. The record itself is untouched: only this
    copy, on its way out.
    """
    from .web import display_name
    ent["name"] = display_name(ent.get("name") or "")
    return ent

def card(con: sqlite3.Connection, kind: str, target_id: int,
         action: str = "create", proposal_id: int | None = None) -> dict:
    """Everything needed to judge one item without opening the manuscript.

    The neighbours matter as much as the claim: a sentence read alone is easy
    to misjudge, and a near-duplicate you cannot see is one you will approve
    twice.
    """
    row = con.execute(f"SELECT * FROM {TABLE[kind]} WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return {}
    claim = _claim_text(con, kind, row)
    keys = row.keys()
    # A CHANGE IS A BEFORE AND AN AFTER, and the card has to hold both or the
    # question is unanswerable: "is this rewording better" cannot be judged
    # from the rewording alone. Everything else on the card - the citations,
    # the neighbours, the score - is about the TARGET and is exactly as
    # useful, which is the argument for one card rather than two designs.
    change = None
    if proposal_id:
        from . import authority
        for p in authority.pending(con, _world_of_row(con, kind, row)):
            if p["id"] == proposal_id:
                act = ("summary" if p["target_kind"] == "summary"
                       else p["action"])
                change = {"proposal_id": p["id"], "action": act,
                          "proposed": p.get("proposed"),
                          "reason": p.get("reason") or "",
                          "members": p.get("members"),
                          "label": _group_label(kind, act)}
                break
        if change is None:
            return {}          # ruled or gone moot while he was reading
    # A COLUMN THIS KIND MIGHT NOT HAVE. Five of the six kinds carry the
    # shared lifecycle block, and `cast_candidates` does not: it predates it
    # and its `ruling` is not a lifecycle. Reading `row["confidence"]` off it
    # raises rather than returning None, so every one of these is asked for
    # by name — the same `"x" in row.keys()` guard the rest of this module
    # already uses, applied to the header it had been trusting.
    def _col(name, fallback=None):
        return row[name] if name in row.keys() else fallback

    out = {"kind": kind, "id": target_id, "claim": claim,
           # WHOSE CLAIM IT IS, as a field rather than glued into the text —
           # the one thing that decides whether "Dracons has zero natural
           # resources" is the book speaking or a king unloading a province.
           "voice": _col("voice") or "narrator",
           # RENDERED HERE, not in the card's JavaScript. The card view builds
           # its DOM in JS and the list is Jinja; both take the mark from
           # `cite.voice` so there is still exactly one implementation of
           # "who said this" in the app.
           "voice_html": _cite.voice(
               _col("voice") or "narrator",
               (con.execute("SELECT name FROM entities WHERE id=?",
                            (_col("speaker_id"),)).fetchone()
                or {"name": ""})["name"] if _col("speaker_id") else ""),
           "speaker_id": _col("speaker_id"),
           "speaker_name": (con.execute(
               "SELECT name FROM entities WHERE id=?",
               (_col("speaker_id"),)).fetchone() or {"name": ""})["name"]
           if _col("speaker_id") else "",
           "confidence": _col("confidence"),
           "band": confidence.band(_col("confidence") or 0.0),
           "band_key": confidence.band_key(_col("confidence") or 0.0),
           "stated": _col("stated"),
           "model": _col("model", ""), "tier": _col("tier", ""),
           "waived": _col("waived", "") or "",
           "sources": [], "why": [], "similar": [],
           # ONE PAYLOAD, BOTH VIEWS. The card screen and the list both render
           # their drawer from these, so a control cannot exist on one and not
           # the other - which is the parity rule made structural rather than
           # promised.
           "verbs": verbs_for(kind, action),
           "action": action,
           "change": change,
           "options": options(con, kind, target_id, action)}

    if kind == "fact":
        ent = con.execute("SELECT id, name, type FROM entities WHERE id=?",
                          (row["entity_id"],)).fetchone()
        out["entity"] = _shown(dict(ent)) if ent else None

    # THE TWO DERIVED KINDS CARRY THEIR OWN EVIDENCE. An entity has no
    # citation to show and no sentence to read: what tells you whether it is
    # real is how often the book names it and what was actually said about it.
    # An alias is judged against the name it claims to be another form of.
    if kind == "entity":
        out["entity"] = _shown({"id": target_id, "name": row["name"],
                                "type": row["type"]})
        out["mentions"] = con.execute(
            "SELECT COALESCE(SUM(count), 0) n FROM mentions WHERE entity_id=?",
            (target_id,)).fetchone()["n"]
        out["earned"] = [dict(r) for r in con.execute(
            "SELECT id, statement, confidence FROM facts WHERE entity_id=? "
            "AND status != 'obsolete' ORDER BY COALESCE(confidence, 0) DESC "
            "LIMIT 8", (target_id,)).fetchall()]
        out["chapters"] = [dict(r) for r in con.execute(
            "SELECT c.ordinal, c.title, m.count FROM mentions m "
            "JOIN chapters c ON c.id=m.chapter_id WHERE m.entity_id=? "
            "ORDER BY c.ordinal", (target_id,)).fetchall()]
        # THE THREE THINGS ONLY THE CLASSIC SCREEN EVER SHOWED. Their absence
        # here is not cosmetic: the card stream was approving past collisions
        # the record had already found, and a spin-off card gave no hint that
        # saying yes MOVES FACTS off another entity.
        out["aliases"] = [r["alias"] for r in con.execute(
            "SELECT alias FROM aliases WHERE entity_id=? ORDER BY alias",
            (target_id,))]
        if "dup_hint_entity_id" in keys and row["dup_hint_entity_id"]:
            hint = con.execute("SELECT id, name FROM entities WHERE id=?",
                               (row["dup_hint_entity_id"],)).fetchone()
            if hint:
                out["dup_hint"] = dict(hint)
        sp = con.execute(
            "SELECT sp.reason, sp.fact_ids, se.name AS source_name "
            "FROM spinoff_proposals sp JOIN entities se "
            "ON sp.source_entity_id=se.id WHERE sp.entity_id=?",
            (target_id,)).fetchone()
        if sp:
            try:
                fids = [int(i) for i in json.loads(sp["fact_ids"] or "[]")]
            except (ValueError, TypeError):
                fids = []
            facts = []
            if fids:
                q = ",".join("?" * len(fids))
                facts = [r["statement"] for r in con.execute(
                    f"SELECT statement FROM facts WHERE id IN ({q})", fids)]
            out["spinoff"] = {"source": sp["source_name"],
                              "reason": sp["reason"], "facts": facts}
    if kind == "alias":
        ent = con.execute("SELECT id, name, type FROM entities WHERE id=?",
                          (row["entity_id"],)).fetchone()
        out["entity"] = _shown(dict(ent)) if ent else None
        out["scope"] = row["scope"]
        out["misspelling"] = row["misspelling"]

    # THE PLANT AND THE PAYOFF SIDE BY SIDE (plan 8). A thread's citations
    # were an undifferentiated list, so the ONE line that answers the
    # question read exactly like the lines that asked it — and judging "was
    # this really paid off?" means reading those two against each other.
    # `role` has carried the distinction since P1 and nothing wrote it until
    # now, which is why the card could not show it.
    #
    # `source` first, whatever the id order says: the question comes before
    # its answer on the card the way it does in the book.
    for c in con.execute(
            "SELECT * FROM citations WHERE target_kind=? AND target_id=? "
            "ORDER BY CASE role WHEN 'source' THEN 0 ELSE 1 END, "
            "is_primary DESC, id", (kind, target_id)):
        out["sources"].append({
            "state": c["anchor_state"], "kind": c["source_kind"],
            "source_id": c["source_id"],
            "role": c["role"] if "role" in c.keys() else "source",
            # WHAT THE ROLE MEANS, in his words rather than the column's.
            # `payoff` is a programmer's name for it; "the line that answers
            # it" is what a writer is being asked to rule on.
            "role_label": {"payoff": "Answered by",
                           "contradiction": "Contradicted by"}.get(
                               c["role"] if "role" in c.keys() else "", ""),
            "cited_by": c["cited_by"],
            "context": _context(con, c["sentence_id"])})

    # `score` only knows the four signal-based kinds. The derived two carry
    # their working as a sentence rather than a weighted table, because there
    # is no weighted table behind them to show.
    if kind == CAST_KIND:
        # WHAT A COUNT CAN SAY, AND NOTHING MORE. A candidate has no
        # citation, no score and nothing anybody wrote about it — it is a
        # name the book uses, and the only evidence there is is how often,
        # how it is written, and where it starts. Showing a confidence band
        # here would be showing a number that does not exist.
        out["why"] = []
        out["uses"] = row["uses"]
        out["cap_ratio"] = row["cap_ratio"]
        out["kind_cue"] = row["kind_cue"] or ""
        out["derived_from"] = (
            f"{row['uses']} use" + ("s" if row["uses"] != 1 else "")
            + f" · {round((row['cap_ratio'] or 0) * 100)}% capitalised")
        # THE LINE IT FIRST APPEARS IN, because a name alone is not a
        # decision. "Duke" and "Pinklia" look identical as strings, and the
        # sentence is what tells them apart at a glance.
        for sid in _cast_lines(con, row["world_id"], row["name"],
                               row["first_chapter"]):
            out["sources"].append({
                "state": "ok", "kind": "chapter",
                "source_id": row["first_chapter"], "role": "source",
                "role_label": "", "cited_by": "lexical",
                "context": _context(con, sid)})
    elif kind in DERIVED_KINDS:
        out["why"] = []
        out["derived_from"] = (
            "the median of its facts" if kind == "entity" and out.get("earned")
            else "how often the book names it" if kind == "entity"
            else "how often the book uses this form rather than the name")
    else:
        _, breakdown = confidence.current(con, kind, target_id)
        out["why"] = [{"name": k, **v} for k, v in sorted(
            breakdown.items(), key=lambda kv: -kv[1]["contributed"])]

    if kind == "fact":
        out["similar"] = _similar(con, row)
    return out


def _context(con: sqlite3.Connection, sentence_id: int, window: int = 1) -> dict:
    """The cited sentence WITH its neighbours. A sentence read alone is easy to
    misjudge, and the cost of the extra two is nothing."""
    s = con.execute("SELECT * FROM sentences WHERE id=?",
                    (sentence_id,)).fetchone()
    if not s:
        return {"before": "", "cited": "", "after": ""}
    text = anchors.source_text(con, s["source_kind"], s["source_id"])

    def at(idx):
        r = con.execute(
            "SELECT start_char, end_char FROM sentences WHERE source_kind=? "
            "AND source_id=? AND idx=?",
            (s["source_kind"], s["source_id"], idx)).fetchone()
        return text[r["start_char"]:r["end_char"]] if r else ""

    return {"idx": s["idx"],
            "before": at(s["idx"] - window),
            "cited": text[s["start_char"]:s["end_char"]],
            "after": at(s["idx"] + window)}


def _similar(con: sqlite3.Connection, row) -> list[dict]:
    """Facts already on this entity that nearly say the same thing.

    Shown because "is this worth keeping" cannot be judged without knowing what
    is already there - and because these are exactly the rows a ruling is about
    to propagate to.
    """
    sk = nlp.sketch(row["obj"] or row["statement"])
    out = []
    for r in con.execute(
            "SELECT id, statement, obj, status, confidence FROM facts WHERE "
            "entity_id=? AND id!=?", (row["entity_id"], row["id"])):
        # `obj` on BOTH sides. An earlier version selected only the statement
        # and compared this row's OBJECT sketch against the other's WHOLE
        # STATEMENT, which is not a comparison of like with like and found
        # nothing.
        sim = nlp.similarity(sk, nlp.sketch(r["obj"] or r["statement"]))
        if sim >= intake.OBJECT_MATCH * 0.6:
            out.append({**dict(r), "similarity": round(sim, 2)})
    return sorted(out, key=lambda d: -d["similarity"])[:5]


# --------------------------------------------------------------------------
# Deciding
# --------------------------------------------------------------------------
def rule_group(con: sqlite3.Connection, world_id: int, items, action: str,
               *, guard=None) -> dict:
    """Rule on a named GROUP of rows at once - "all of chapter 2", "all the
    facts in chapter 2" - as ONE decision per kind.

    His ruling, 2026-09-01: the List Queue must approve, reject and skip in
    groups, not only row by row. Bulk already existed but only over TICKED
    rows, so clearing a chapter meant ticking forty boxes or leaving for the
    blocks screen.

    IT RULES WHAT THE SCREEN SHOWED, and that is the whole reason this takes
    explicit ids rather than a chapter number. `rule_block` resolves a chapter
    through the CITATION, and two things break if a group button used it:

      - entities and aliases have no citation at all. They appear in a chapter
        block anyway - `pending` gives them the first chapter that MENTIONS
        them - so a citation-based chapter rule would silently skip exactly
        the rows he can see in the group he pressed.
      - the list is FILTERED. Under `?bands=coin-toss` a block shows a subset,
        and ruling the whole chapter would rule rows that are not on screen.

    Approving something you cannot see is the worst thing a queue can do, so
    the ids come from the DOM and the answer is exactly the question.

    ONE UNDO STEP PER KIND, the same arrangement `rule_block` uses and for the
    same reason: `undo` restores a whole snapshot, so a forty-row chapter
    comes back in at most six presses rather than forty. It cannot be one step
    for everything, because a snapshot restores into one table.
    """
    if action not in ("approve", "reject", "skip"):
        raise ValueError(f"a group is approved, rejected or skipped, "
                         f"not {action!r}")
    by_kind: dict = {}
    for it in items:
        kind = it.get("kind")
        if kind in TABLE:
            by_kind.setdefault(kind, []).append(int(it.get("id", 0)))

    out = {"done": 0, "skipped": [], "steps": 0, "by_kind": {}}
    for kind, ids in by_kind.items():
        ids = [i for i in ids if i]
        if guard:
            # THE DUPLICATE GUARD APPLIES TO A GROUP TOO, and louder: a row
            # the record thinks is already here is precisely what must not be
            # swept past forty at a time. Held back and REPORTED, so the
            # group rule says what it did not do.
            held = [i for i in ids if guard(con, kind, i)]
            if held and action == "approve":
                out["skipped"] += [{"kind": kind, "id": i,
                                    "why": "duplicate or spin-off: judge it "
                                           "on its own"} for i in held]
                ids = [i for i in ids if i not in set(held)]
        if not ids:
            continue
        before = _snapshot(con, kind, ids, going=action == "reject")
        ids, refused = _apply_group(con, world_id, kind, ids, action)
        out["skipped"] += refused
        if not ids:
            continue
        # ONE ROW IN THE LOG for the whole kind, with the rest carried as
        # `propagated` - which is the field undo already walks.
        _log(con, world_id, kind, ids[0], action, before, ids[1:])
        out["steps"] += 1
        out["done"] += len(ids)
        out["by_kind"][kind] = len(ids)
    con.commit()
    return out


def _apply_group(con, world_id: int, kind: str, ids: list, action: str) -> tuple:
    """One kind's worth of a group ruling: `(ids ruled, rows it could not rule)`.

    Deliberately NOT a loop over `approve`/`reject`: those each snapshot and
    log per row, which is the cost this whole function exists to avoid. What
    they do to the ROW is reproduced here, and `test_queue_parity` holds the
    two in step.
    """
    if action == "skip":
        # NOT A RULING. Nothing changes and nothing is remembered; the rows
        # stop occupying this screen and sort to the back of the card stream.
        con.executemany(
            "INSERT OR REPLACE INTO review_skips (target_kind, target_id, "
            "skipped_at) VALUES (?,?,?)",
            [(kind, i, db_next.now()) for i in ids])
        return ids, []
    if action == "reject" or kind == CAST_KIND:
        # THESE ARE NOT BULK UPDATES. Rejecting deletes, and what has to go
        # with the row - citations, an entity's whole record, the tombstone
        # that stops it being offered again - is per row and already correct
        # in one place. Approving a noticed name makes an entity, and that has
        # one implementation too. The saving this function exists for is in
        # the LOG, so the rows are ruled unrecorded and `rule_group` writes
        # the one entry.
        verb = reject if action == "reject" else approve
        ruled, refused = [], []
        for i in ids:
            try:
                verb(con, kind, i, world_id=world_id, propagate=False,
                     record=False)
                ruled.append(i)
            except ValueError as e:
                refused.append({"kind": kind, "id": i, "why": str(e)[:120]})
        return ruled, refused
    if action == "approve":
        con.executemany(
            f"UPDATE {TABLE[kind]} SET status='canon', "
            "protection='no-destroy' WHERE id=? AND protection='open'",
            [(i,) for i in ids])
        con.executemany(f"UPDATE {TABLE[kind]} SET status='canon' WHERE id=?",
                        [(i,) for i in ids])
        if kind == "entity":
            for i in ids:
                _approve_entity(con, i)
    con.executemany("DELETE FROM review_skips WHERE target_kind=? AND "
                    "target_id=?", [(kind, i) for i in ids])
    return ids, []


def _children(con, parent: str) -> list[tuple]:
    """`(table, column, on_delete)` for every column that points at `parent`.

    Read from the schema rather than listed here, so a table added later is
    covered the day it is added.
    """
    return [(t["name"], f["from"], f["on_delete"])
            for t in con.execute("SELECT name FROM sqlite_master WHERE "
                                 "type='table'").fetchall()
            for f in con.execute(f"PRAGMA foreign_key_list({t['name']})")
            if f["table"] == parent]


def _taken_with(con, table: str, ids) -> dict:
    """What else goes when these rows are deleted.

    `rows` is every dependent row by table, followed as far as the schema's
    references go, plus the citations, which have no foreign key. `blanked` is
    every reference the schema clears instead: `[table, id, column, value]`.
    """
    kinds = {t: k for k, t in TABLE.items()}
    rows, blanked, seen = {}, [], set()
    todo = [(table, list(ids))]
    while todo:
        parent, keys = todo.pop(0)
        marks = ",".join("?" * len(keys))
        for child, col, rule in _children(con, parent):
            fresh = []
            for r in con.execute(f"SELECT * FROM {child} WHERE {col} IN "
                                 f"({marks})", keys).fetchall():
                r = dict(r)
                if rule == "SET NULL":
                    blanked.append([child, r["id"], col, r[col]])
                elif (child, *r.values()) not in seen:
                    seen.add((child, *r.values()))
                    rows.setdefault(child, []).append(r)
                    fresh.append(r.get("id"))
            fresh = [i for i in fresh if i is not None]
            if not fresh:
                continue
            todo.append((child, fresh))
            if child in kinds:
                rows.setdefault("citations", []).extend(
                    dict(c) for c in con.execute(
                        "SELECT * FROM citations WHERE target_kind=? AND "
                        f"target_id IN ({','.join('?' * len(fresh))})",
                        (kinds[child], *fresh)))
    return {"rows": rows, "blanked": blanked}


def _put_back(con, taken: dict) -> None:
    """Restore what `_taken_with` kept.

    Order does not matter: the references are checked once everything is in.
    A row whose other end has gone since stays gone, and a row the record has
    replaced since is left alone.
    """
    con.execute("PRAGMA defer_foreign_keys=ON")
    tables = taken.get("rows") or {}
    put: dict[str, set] = {}
    for table, rows in tables.items():
        for r in rows:
            cur = con.execute(
                f"INSERT OR IGNORE INTO {table} ({', '.join(r)}) "
                f"VALUES ({', '.join('?' * len(r))})", list(r.values()))
            if cur.rowcount == 1:
                put.setdefault(table, set()).add(cur.lastrowid)
    # ONLY A ROW THIS JUST PUT BACK. The check reads the whole table, and a
    # row that was already there with a reference to nothing is not this
    # undo's to delete.
    for table in tables:
        for bad in con.execute(f"PRAGMA foreign_key_check({table})").fetchall():
            if bad["rowid"] in put.get(table, ()):
                con.execute(f"DELETE FROM {table} WHERE rowid=?",
                            (bad["rowid"],))
    for table, rid, col, value in taken.get("blanked") or []:
        con.execute(f"UPDATE {table} SET {col}=? WHERE id=? AND {col} IS NULL",
                    (value, rid))


def _standing(con, world_id: int, name: str) -> dict:
    """What a name already had before a ruling on it."""
    return {
        "entities": [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND name=? "
            "COLLATE NOCASE", (world_id, name))],
        "aliases": [r["id"] for r in con.execute(
            "SELECT a.id FROM aliases a JOIN entities e ON e.id=a.entity_id "
            "WHERE e.world_id=? AND a.alias=? COLLATE NOCASE",
            (world_id, name))],
        "blocked": con.execute(
            "SELECT 1 FROM tombstones WHERE world_id=? AND kind='entity' AND "
            "value=? COLLATE NOCASE", (world_id, name)).fetchone() is not None}


def _block(con, world_id: int, name: str, on: bool) -> None:
    """Lay or lift the tombstone that stops a scan making this name."""
    con.execute("DELETE FROM tombstones WHERE world_id=? AND kind='entity' "
                "AND value=? COLLATE NOCASE", (world_id, name))
    if on:
        con.execute("INSERT INTO tombstones (world_id, kind, value, "
                    "created_at) VALUES (?,'entity',?,?)",
                    (world_id, name, db_next.now()))


def _undo_name(con, world_id: int, rows: list, standing: dict) -> None:
    """Take back a ruling on a noticed name, with whatever the ruling made.

    A stub or another name it created goes too, unless the record has written
    something for that entity since. The block on the name returns to what it
    was. An entry logged before `standing` was kept restores the row alone.
    """
    for r in rows:
        now = con.execute("SELECT ruling, ruled_owner FROM cast_candidates "
                          "WHERE id=?", (r["id"],)).fetchone()
        con.execute(f"INSERT OR REPLACE INTO cast_candidates ({', '.join(r)}) "
                    f"VALUES ({', '.join('?' * len(r))})", list(r.values()))
        was = standing.get(str(r["id"]))
        if now is None or was is None:
            continue
        owner = now["ruled_owner"]
        if now["ruling"] == "entity" and owner and owner not in was["entities"]:
            grown = _taken_with(con, "entities", [owner])["rows"]
            grown.pop("mentions", None)
            if all(p["kind"] == "stub" for p in grown.pop("pages", [])) \
                    and not grown:
                con.execute("DELETE FROM entities WHERE id=?", (owner,))
        if now["ruling"] == "alias" and owner:
            for a in con.execute("SELECT id FROM aliases WHERE entity_id=? AND "
                                 "alias=?", (owner, r["name"])).fetchall():
                if a["id"] not in was["aliases"]:
                    con.execute("DELETE FROM aliases WHERE id=?", (a["id"],))
        _block(con, world_id, r["name"], was["blocked"])


def _snapshot(con, kind, ids, going: bool = False) -> str:
    """Everything a ruling is about to touch, rows AND citations.

    Citations are included because rejecting DELETES the row, and a citation
    left pointing at a fact that no longer exists is an orphan the schema
    cannot catch - `citations.target_id` has no foreign key, deliberately, so
    one table can cite four. Snapshotting both is also what makes undo a
    restore rather than a guess.

    `going` says the rows are about to be DELETED, so what goes with them is
    kept as well: an entity takes its facts, relationships, other names,
    mentions and article. A name's standing is kept because ruling on one can
    make an entity, write another name, and lay or lift a tombstone.
    """
    if isinstance(ids, int):
        ids = [ids]
    rows, cites = [], []
    for i in ids:
        r = con.execute(f"SELECT * FROM {TABLE[kind]} WHERE id=?",
                        (i,)).fetchone()
        if r:
            rows.append(dict(r))
        cites += [dict(c) for c in con.execute(
            "SELECT * FROM citations WHERE target_kind=? AND target_id=?",
            (kind, i))]
    snap = {"rows": rows, "citations": cites}
    if going and kind != CAST_KIND:
        snap["with"] = _taken_with(con, TABLE[kind], ids)
    if kind in ("entity", CAST_KIND):
        snap["names"] = {str(r["id"]): _standing(con, r["world_id"], r["name"])
                         for r in rows}
    return json.dumps(snap)


def _log(con, world_id, kind, target_id, action, before, propagated=()):
    con.execute(
        "INSERT INTO review_actions (world_id, target_kind, target_id, action, "
        "before_json, propagated, created_at) VALUES (?,?,?,?,?,?,?)",
        (world_id, kind, target_id, action, before,
         ",".join(str(i) for i in propagated), db_next.now()))


def _near(con, kind: str, target_id: int) -> list[int]:
    """Unreviewed near-duplicates a ruling should also settle.

    Same entity only. These survived intake's merge, so they are close but not
    identical - exactly the population a human judgement generalises to, and
    exactly the one it should not generalise PAST.
    """
    if kind != "fact":
        return []
    row = con.execute("SELECT * FROM facts WHERE id=?", (target_id,)).fetchone()
    if row is None:
        return []
    sk = nlp.sketch(row["obj"] or row["statement"])
    out = []
    for r in con.execute(
            "SELECT id, obj, statement FROM facts WHERE entity_id=? AND id!=? "
            "AND status='provisional' AND origin='ai'",
            (row["entity_id"], target_id)):
        if nlp.similarity(sk, nlp.sketch(r["obj"] or r["statement"])) \
                >= intake.OBJECT_MATCH:
            out.append(r["id"])
    return out


def rule_proposal(con: sqlite3.Connection, world_id: int, proposal_id: int,
                  action: str, *, keep=None, send_to=None,
                  delete: bool = False) -> dict:
    """Rule on a proposed CHANGE, from either queue.

    `authority.resolve` stays the only implementation of what accepting a
    proposal DOES - it knows all eighteen kind/action pairs and it is where
    the three dead branches were found and fixed. This is the adapter that
    lets the two rebuilt queues reach it, so a proposal is ruled with the same
    keys as everything else instead of on a screen of its own.

    SKIP IS OURS, not `authority`'s. It is not a ruling - nothing changes and
    nothing is remembered - so it belongs to the queue's own deferral rather
    than to the proposal's status. `review_skips` keys on (kind, id) and
    `proposal` is a kind no table uses, so a skipped proposal and a skipped
    row of the same id cannot collide.
    """
    from . import authority
    if action == "skip":
        con.execute("INSERT OR REPLACE INTO review_skips (target_kind, "
                    "target_id, skipped_at) VALUES ('proposal',?,?)",
                    (proposal_id, db_next.now()))
        con.commit()
        return {"skipped": 1}
    if action not in ("approve", "reject"):
        return {"error": f"a proposal is applied, left alone or skipped, "
                         f"not {action!r}"}
    # THE THIRD RULING, and it is not a nicety: refusing a bad fact UPDATE
    # keeps the wrong original, and before `delete` existed the author had no
    # way out of the queue - the fact had to be hunted down on the entity page
    # afterwards. It rides on `reject` with a flag rather than becoming a
    # sixth key, because it IS a rejection, of a stronger sort.
    ruling = "accept" if action == "approve" else "reject"
    if ruling == "reject" and delete:
        ruling = "delete"
    msg = authority.resolve(con, proposal_id, ruling,
                            keep=keep, send_to=send_to)
    con.execute("DELETE FROM review_skips WHERE target_kind='proposal' "
                "AND target_id=?", (proposal_id,))
    con.commit()
    return {"ruled": 1, "message": msg}


def merge(con: sqlite3.Connection, kind: str, target_id: int, *,
          world_id: int, into: int = 0, misspelling: bool = False,
          **_) -> dict:
    """THE FIFTH VERB: these two are the same thing.

    His ruling of 2026-09-01 that both views do everything: only the classic
    entity queue could ever say this, so a duplicate found from the card
    stream had to be remembered and dealt with on another screen. Duplicate
    hints, spin-offs and the ordinary "that is just Julia again" are all this
    one ruling.

    `mentions.merge_entities` is the existing implementation and it stays the
    only one - it moves facts, relationships, mentions and aliases, and
    records the absorbed name as an alias of the survivor. A spin-off proposal
    on the absorbed row is dropped first: it proposed taking facts OFF an
    entity that is now going away.
    """
    if kind == CAST_KIND:
        # MERGE MEANS "ANOTHER NAME FOR SOMEBODY" here, which is the same
        # sentence it means for an entity — these two are one thing. The
        # ruling writes a situational alias, because a name he is redirecting
        # is one the book uses loosely and `always` is unique per world.
        from . import census
        before = _snapshot(con, kind, target_id)
        ok, said = census.overrule(con, world_id, target_id, "alias",
                                   owner=into)
        if not ok:
            raise ValueError(said)
        con.execute("DELETE FROM review_skips WHERE target_kind='cast' "
                    "AND target_id=?", (target_id,))
        _log(con, world_id, kind, target_id, "merge", before)
        con.commit()
        return {"merged": 1, "said": said}
    from . import mentions
    if kind != "entity" or not into:
        # SAY WHAT TO DO, not what went wrong. This answer used to be
        # swallowed by the card queue, so pressing Merge simply ate the card;
        # now that it is shown, it is the only instruction he gets.
        return {"merged": 0,
                "why": "Pick the entity to merge this one into first, under "
                       "“Merge into” below the card, then press Merge."}
    keep = con.execute("SELECT id, name FROM entities WHERE id=? AND "
                       "world_id=?", (into, world_id)).fetchone()
    if keep is None or into == target_id:
        return {"merged": 0, "why": "no such entity to merge into"}
    before = _snapshot(con, kind, [target_id])
    con.execute("DELETE FROM spinoff_proposals WHERE entity_id=?",
                (target_id,))
    merge_id = mentions.merge_entities(con, world_id, target_id, into,
                                       as_misspelling=bool(misspelling))
    con.execute("DELETE FROM review_skips WHERE target_kind=? AND target_id=?",
                (kind, target_id))
    # `propagated` carries the merge's own log id: that row holds everything
    # `mentions.unmerge` needs, which is what `undo` calls.
    _log(con, world_id, kind, target_id, "merge", before,
         [merge_id] if merge_id else [])
    con.commit()
    return {"merged": 1, "into": keep["name"]}


def _apply_options(con: sqlite3.Connection, kind: str, target_id: int,
                   opts: dict, world_id: int) -> None:
    """Write what the drawer chose, BEFORE the row is ruled on.

    Before, because the ruling is what makes it canon: correcting a type and
    then approving is one decision, and approving and then correcting is two -
    the second of which acts on a protected row.

    Every value is CHECKED against what the option actually offered. The
    drawer is a form and a form is untrusted: a type outside this world's list
    or an entity from another book must not be written because it arrived in
    a POST body.
    """
    if not opts:
        return
    offered = {o["key"]: o for o in options(con, kind, target_id)}
    for key, value in opts.items():
        spec = offered.get(key)
        if not spec or value in (None, ""):
            continue
        allowed = {str(c[0]) for c in spec.get("choices", ())}
        if spec["control"] in ("select", "choice", "entity")                 and str(value) not in allowed:
            continue
        if key == "type":
            con.execute("UPDATE entities SET type=? WHERE id=?",
                        (value, target_id))
        elif key == "alias_kind":
            con.execute(
                "UPDATE aliases SET scope=?, misspelling=? WHERE id=?",
                ("situational" if value == "situational" else "always",
                 1 if value == "misspelling" else 0, target_id))
        elif key == "belongs_to":
            con.execute("UPDATE aliases SET entity_id=? WHERE id=?",
                        (int(value), target_id))
        elif key == "move_to":
            con.execute("UPDATE facts SET entity_id=? WHERE id=?",
                        (int(value), target_id))
    con.commit()


def approve(con: sqlite3.Connection, kind: str, target_id: int, *,
            world_id: int, propagate: bool = True, options: dict | None = None,
            record: bool = True, **_) -> dict:
    """Canon, and protected from destruction.

    Approval grants `no-destroy` rather than `locked`: the machine may still
    ENRICH it - a new citation, a corroborating source - but never merge, move
    or obsolete it without asking again. That is the distinction the old
    three-state `authority` column could not express, which is why it was never
    once used.
    """
    # A CANDIDATE IS RULED BY `census.overrule`, WHICH IS THE ONE
    # IMPLEMENTATION. It creates the entity, writes the alias, lifts or lays
    # the tombstone and stamps `ruled_by='author'` so no later census or
    # model batch touches it again. Doing any of that a second time here is
    # finding 14 — approving an entity did four things on one screen and one
    # on another for a fortnight, and each looked right on its own.
    if kind == CAST_KIND:
        from . import census
        before = _snapshot(con, kind, target_id)
        ok, said = census.overrule(con, world_id, target_id, "entity", (options or {}).get("cast_kind", ""))
        if not ok:
            raise ValueError(said)
        con.execute("DELETE FROM review_skips WHERE target_kind='cast' "
                    "AND target_id=?", (target_id,))
        if record:
            _log(con, world_id, kind, target_id, "approve", before)
        con.commit()
        return {"approved": 1, "said": said}
    if options:
        _apply_options(con, kind, target_id, options, world_id)
    also = _near(con, kind, target_id) if propagate else []
    ids = [target_id] + also
    before = _snapshot(con, kind, ids)
    con.executemany(
        f"UPDATE {TABLE[kind]} SET status='canon', protection='no-destroy' "
        "WHERE id=?", [(i,) for i in ids])
    con.execute("DELETE FROM review_skips WHERE target_kind=? AND target_id=?",
                (kind, target_id))
    if kind == "entity":
        for i in ids:
            _approve_entity(con, i)
    _log(con, world_id, kind, target_id, "approve", before, also)
    con.commit()
    return {"approved": len(ids), "propagated": also}


def _approve_entity(con: sqlite3.Connection, entity_id: int) -> None:
    """The four things approving an ENTITY means beyond the row going canon.

    THE TWO QUEUES DISAGREED ABOUT THIS, and the new one was the thin half.
    `routers/entities._approve_pending` has always done all four; `approve`
    above set `status` and `protection` and stopped - so every entity ruled
    from `/review` or `/queue` came out half-approved: canon, with no article,
    its aliases still waiting, and a spin-off's facts still filed under the
    entity they were being taken OFF.

    It went unnoticed because each half looks right on its own screen. The
    entity is in the wiki; the aliases are in the alias list; nothing errors.
    Found 2026-09-01 while inventorying the legacy queue for retirement, and
    it is why that retirement is a behaviour port rather than a redirect.

    ONSTAGE IS NOT THE SAME AS REAL. `status` says the row has been ruled on
    and `entity_state` says the story currently has them in it - the split
    that replaced the old single `status='active'` saying both in one word.
    Approving answers both.
    """
    con.execute("UPDATE entities SET entity_state='active' WHERE id=?",
                (entity_id,))
    con.execute("UPDATE aliases SET approved=1 WHERE entity_id=?",
                (entity_id,))
    # AN APPROVED SPIN-OFF MOVES ITS FACTS. The proposal names the facts that
    # belong to the new entity rather than the one they were extracted under,
    # and approving it IS the move - leaving them behind makes the new row an
    # empty name and the ruling a no-op.
    sp = con.execute(
        "SELECT source_entity_id, fact_ids FROM spinoff_proposals "
        "WHERE entity_id=?", (entity_id,)).fetchone()
    if sp:
        con.execute("DELETE FROM spinoff_proposals WHERE entity_id=?",
                    (entity_id,))
        try:
            fact_ids = [int(i) for i in json.loads(sp["fact_ids"] or "[]")]
        except (ValueError, TypeError):
            fact_ids = []
        if fact_ids:
            q = ",".join("?" * len(fact_ids))
            con.execute(
                f"UPDATE facts SET entity_id=? WHERE id IN ({q}) AND "
                "entity_id=?", (entity_id, *fact_ids, sp["source_entity_id"]))
    # THE STUB APPEARS THE MOMENT IT IS APPROVED. Free, no call - and without
    # it an approved entity has a page that says nothing until a generate run
    # reaches it, which on a 119-entity world is a long time to look broken.
    try:
        from . import pages
        pages.save_page(con, entity_id, pages.render_stub(con, entity_id),
                        "stub")
    except Exception:                                         # noqa: BLE001
        # A page that cannot be rendered must not cost the ruling. The entity
        # is approved either way; the article is a consequence, not the act.
        pass


def reject(con: sqlite3.Connection, kind: str, target_id: int, *,
           world_id: int, propagate: bool = True,
           options: dict | None = None, record: bool = True, **_) -> dict:
    """The row goes; the ruling stays.

    A provisional row never entered the record, so rejecting DELETES it rather
    than leaving an obsolete husk - a few thousand of those a year would be
    worse than useless. What survives is the rejection memory, keyed on the
    sentence hash so it holds until that sentence is edited and then lapses.
    """
    # A CANDIDATE IS RULED BY `census.overrule`, WHICH IS THE ONE
    # IMPLEMENTATION. It creates the entity, writes the alias, lifts or lays
    # the tombstone and stamps `ruled_by='author'` so no later census or
    # model batch touches it again. Doing any of that a second time here is
    # finding 14 — approving an entity did four things on one screen and one
    # on another for a fortnight, and each looked right on its own.
    if kind == CAST_KIND:
        from . import census
        before = _snapshot(con, kind, target_id)
        ok, said = census.overrule(con, world_id, target_id, "banished" if (options or {}).get("banish") else "word")
        if not ok:
            raise ValueError(said)
        con.execute("DELETE FROM review_skips WHERE target_kind='cast' "
                    "AND target_id=?", (target_id,))
        if record:
            _log(con, world_id, kind, target_id, "reject", before)
        con.commit()
        return {"rejected": 1, "said": said}
    also = _near(con, kind, target_id) if propagate else []
    ids = [target_id] + also
    before = _snapshot(con, kind, ids, going=True) if record else ""
    for i in ids:
        _remember(con, world_id, kind, i)
    # The citations go WITH the row. `citations.target_id` has no foreign key -
    # one table cites four kinds - so nothing would clean these up, and an
    # orphaned citation is invisible until something counts support and finds
    # evidence for a fact that no longer exists.
    con.executemany("DELETE FROM citations WHERE target_kind=? AND target_id=?",
                    [(kind, i) for i in ids])
    if kind == "fact":
        _release_facts(con, ids)
    # AN ENTITY TAKES ITS RECORD WITH IT. Every fact names an entity and every
    # relationship names two, so deleting the row alone leaves claims pointing
    # at nothing - invisible until something counts them and finds a fact
    # belonging to nobody. The old entity queue said this out loud: reject
    # "drops the entity and everything extracted for it".
    if kind == "entity":
        for i in ids:
            # AND IT IS REMEMBERED BY NAME. "It will not be offered again" is
            # what the entity queue's reject has always told him, and on the
            # rebuilt pipeline it was false twice over: `review` wrote no
            # tombstone at all, and `extract` never read the table even when
            # the legacy screen wrote one. Both halves are fixed - this one,
            # and `extract.new_entity`.
            #
            # BY NAME, not by id: the id dies with the row, and the thing he
            # ruled on was the name. Same reasoning as `refused_before`
            # matching a fact on its fingerprint rather than its row.
            row = con.execute("SELECT name FROM entities WHERE id=?",
                              (i,)).fetchone()
            if row and (row["name"] or "").strip():
                con.execute(
                    "INSERT OR IGNORE INTO tombstones (world_id, kind, value, "
                    "created_at) VALUES (?,'entity',?,?)",
                    (world_id, row["name"].strip(), db_next.now()))
            # A SPIN-OFF PROPOSAL DIES WITH ITS ENTITY, and it has to go
            # FIRST: `spinoff_proposals.entity_id` is a real foreign key, so
            # the delete below trips on it and takes the whole ruling down.
            con.execute("DELETE FROM spinoff_proposals WHERE entity_id=?",
                        (i,))
            kids = [r["id"] for r in con.execute(
                "SELECT id FROM facts WHERE entity_id=?", (i,)).fetchall()]
            for fid in kids:
                con.execute("DELETE FROM citations WHERE target_kind='fact' "
                            "AND target_id=?", (fid,))
            _release_facts(con, kids)
            rels = [r["id"] for r in con.execute(
                "SELECT id FROM relationships WHERE entity_a=? OR entity_b=?",
                (i, i)).fetchall()]
            for rid in rels:
                con.execute("DELETE FROM citations WHERE "
                            "target_kind='relationship' AND target_id=?", (rid,))
            con.execute("DELETE FROM facts WHERE entity_id=?", (i,))
            con.execute("DELETE FROM relationships WHERE entity_a=? OR "
                        "entity_b=?", (i, i))
            con.execute("DELETE FROM aliases WHERE entity_id=?", (i,))
            con.execute("DELETE FROM mentions WHERE entity_id=?", (i,))
            # Older databases do not delete the article with its entity.
            con.execute("DELETE FROM pages WHERE entity_id=?", (i,))
    con.executemany(f"DELETE FROM {TABLE[kind]} WHERE id=?",
                    [(i,) for i in ids])
    con.execute("DELETE FROM review_skips WHERE target_kind=? AND target_id=?",
                (kind, target_id))
    if record:
        _log(con, world_id, kind, target_id, "reject", before, also)
    con.commit()
    return {"rejected": 1 + len(also), "propagated": also}


def _release_facts(con: sqlite3.Connection, fact_ids) -> None:
    """Clear what REFERENCES a fact, so the fact can be deleted.

    `dedup_ok.fact_a`/`fact_b` and `derivations.fact_id` both reference
    `facts(id)` with NO ACTION, and `db.connect` runs with FKs ON — so
    deleting a fact either points at raises `FOREIGN KEY constraint failed`
    and takes the whole ruling down with it.

    `dedup_ok` is his "these two are not duplicates" rulings, which means it
    fills up as he works the queue: rejecting an entity was fine on a fresh
    world and broke once he had ruled on a few pairs. It is the same fault as
    finding 20 in `_wipe_wiki_data`, in the other place that deletes facts.
    """
    ids = list(fact_ids)
    if not ids:
        return
    q = ",".join("?" * len(ids))
    # THE TWO TABLES COME FROM DIFFERENT SCHEMAS AND NEITHER IS A SUPERSET:
    # `dedup_ok` is `db.SCHEMA`'s, `derivations` is `db_next.SCHEMA`'s, and
    # either may build the file first (§2.1). A caller that ran only one of
    # them — every test that does `db_next.init()` alone — has one table and
    # not the other, so this asks rather than assuming.
    have = {r["name"] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('dedup_ok','derivations')")}
    if "dedup_ok" in have:
        con.execute(
            f"DELETE FROM dedup_ok WHERE fact_a IN ({q}) OR fact_b IN ({q})",
            (*ids, *ids))
    if "derivations" in have:
        con.execute(f"DELETE FROM derivations WHERE fact_id IN ({q})", ids)


def _remember(con, world_id, kind, target_id):
    row = con.execute(f"SELECT * FROM {TABLE[kind]} WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return
    keys = row.keys()
    fp = (nlp.fingerprint(row["entity_id"], row["pred"] or "", row["obj"] or "")
          if "entity_id" in keys and "pred" in keys
          else nlp.normalise(row[CLAIM[kind]]))
    for c in con.execute("SELECT sentence_id FROM citations WHERE "
                         "target_kind=? AND target_id=?", (kind, target_id)):
        s = con.execute("SELECT hash FROM sentences WHERE id=?",
                        (c["sentence_id"],)).fetchone()
        con.execute(
            "INSERT OR IGNORE INTO rejections (world_id, target_kind, "
            "fingerprint, sentence_id, source_hash, ruled_at) "
            "VALUES (?,?,?,?,?,?)",
            (world_id, kind, fp, c["sentence_id"],
             s["hash"] if s else None, db_next.now()))


def skip(con: sqlite3.Connection, kind: str, target_id: int, *,
         world_id: int) -> dict:
    """Not a ruling. Nothing changes, nothing is remembered, and the card sorts
    to the back rather than out of the queue."""
    con.execute(
        "INSERT INTO review_skips (target_kind, target_id, skipped_at) "
        "VALUES (?,?,?) ON CONFLICT(target_kind, target_id) DO UPDATE SET "
        "skipped_at=excluded.skipped_at", (kind, target_id, db_next.now()))
    _log(con, world_id, kind, target_id, "skip",
         _snapshot(con, kind, [target_id]))
    con.commit()
    return {"skipped": 1}


def edit(con: sqlite3.Connection, kind: str, target_id: int, text: str, *,
         world_id: int) -> dict:
    """What he types is his. Locked, canon, origin author, confidence 1.0.

    The citation SURVIVES the edit: he chose "offer to cite, never require it",
    and a corrected fact that still points at the passage it came from is
    strictly better than one that does not.
    """
    before = _snapshot(con, kind, [target_id])
    text = (text or "").strip()
    if not text:
        return {"edited": 0}
    sets = [f"{CLAIM[kind]}=?", "status='canon'", "protection='locked'",
            "origin='author'", "confidence=1.0", "confidence_regime='python'"]
    args = [text]
    if kind == "fact":
        subj, pred, obj = nlp.structure(text)
        sets += ["subj=?", "pred=?", "obj=?"]
        args += [subj, pred, obj]
    args.append(target_id)
    con.execute(f"UPDATE {TABLE[kind]} SET {', '.join(sets)} WHERE id=?", args)
    con.execute("DELETE FROM review_skips WHERE target_kind=? AND target_id=?",
                (kind, target_id))
    _log(con, world_id, kind, target_id, "edit", before)
    con.commit()
    return {"edited": 1}


def refile_fact(con: sqlite3.Connection, fact_id: int, *, world_id: int,
                by: str = "author", run_id: int | None = None) -> dict:
    """Fact -> event: it happened; it is not a lasting truth. THE ONE
    IMPLEMENTATION - the queue verb, the entity page, an accepted proposal
    and the second look's auto path all land here.

    `by` decides the force of it, on the same line every ruling draws:

      author   his ruling. The event is canon and no-destroy the way an
               approval is, the fact is DELETED (its content lives on as the
               event, snapshotted for undo), and the rejection memory keeps
               the claim from returning as a fact next scan.
      model    the machine's own judgement (`fact_durability: refile` on the
               retro sweep). Reversible by construction: the fact retires to
               `obsolete` with its citations intact, the event enters
               `provisional` with COPIES of them, and no memory is written -
               a model must not be able to ban a claim from the record.
    """
    row = con.execute("SELECT * FROM facts WHERE id=?", (fact_id,)).fetchone()
    if row is None:
        return {"error": "That fact is gone."}
    cites = con.execute(
        "SELECT * FROM citations WHERE target_kind='fact' AND target_id=? "
        "ORDER BY is_primary DESC, id", (fact_id,)).fetchall()
    # THE CHAPTER COMES FROM THE EVIDENCE. A fact's own table has no chapter
    # on purpose; its primary citation says where it was read, and an event
    # without a story to belong to cannot exist (`events.story_id NOT NULL`).
    chapter_id = None
    for c in cites:
        s = con.execute("SELECT source_id FROM sentences WHERE id=? AND "
                        "source_kind='chapter'", (c["sentence_id"],)).fetchone()
        if s:
            chapter_id = s["source_id"]
            break
    if chapter_id is None:
        return {"error": "No chapter cites this fact, so there is no moment "
                         "to file the event at."}
    story = con.execute(
        "SELECT w.story_id FROM chapters c JOIN works w ON w.id=c.work_id "
        "WHERE c.id=?", (chapter_id,)).fetchone()
    if story is None:
        return {"error": "That chapter is gone."}

    before = _snapshot(con, "fact", [fact_id]) if by == "author" else ""
    if by == "author":
        # While the citations still hang on the fact - the memory is keyed on
        # their sentences, and it is what stops the same claim walking back
        # in as a fact on the next scan.
        _remember(con, world_id, "fact", fact_id)
    cur = con.execute(
        "INSERT INTO events (story_id, chapter_id, description, voice, "
        "speaker_id, status, protection, origin, model, tier, profile, "
        "run_id, via, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (story["story_id"], chapter_id, row["statement"], row["voice"],
         row["speaker_id"],
         "canon" if by == "author" else "provisional",
         "no-destroy" if by == "author" else "open",
         row["origin"], row["model"], row["tier"], row["profile"],
         run_id if run_id is not None else row["run_id"],
         row["via"] if "via" in row.keys() else "", db_next.now()))
    event_id = cur.lastrowid
    if by == "author":
        # The citations MOVE: the fact is about to be deleted, and a moved
        # row keeps how it was established (`cited_by`, `certainty`) intact.
        con.execute("UPDATE citations SET target_kind='event', target_id=? "
                    "WHERE target_kind='fact' AND target_id=?",
                    (event_id, fact_id))
        _release_facts(con, [fact_id])
        con.execute("DELETE FROM facts WHERE id=?", (fact_id,))
        con.execute("DELETE FROM review_skips WHERE target_kind='fact' AND "
                    "target_id=?", (fact_id,))
        _log(con, world_id, "fact", fact_id, "refile", before, [event_id])
    else:
        from . import anchors as _anchors
        for c in cites:
            _anchors.cite(con, "event", event_id, c["sentence_id"],
                          primary=bool(c["is_primary"]),
                          cited_by=c["cited_by"] or "lexical",
                          certainty=c["certainty"])
        con.execute("UPDATE facts SET status='obsolete' WHERE id=?",
                    (fact_id,))
    from . import confidence as _confidence
    _confidence.apply(con, "event", event_id)
    con.commit()
    return {"refiled": 1, "event_id": event_id}


def refile(con: sqlite3.Connection, kind: str, target_id: int, *,
           world_id: int, **_) -> dict:
    """THE SIXTH VERB, facts only: keep it, on the events shelf."""
    if kind != "fact":
        return {"error": "Only a fact can be refiled as an event."}
    return refile_fact(con, target_id, world_id=world_id, by="author")


def undo(con: sqlite3.Connection, world_id: int) -> dict:
    """Put the last decision back, including anything it propagated to.

    A restore from the stored snapshot rather than a guess at the inverse: a
    rejected row was DELETED, and nothing can be inferred from a row that is no
    longer there.
    """
    act = con.execute(
        "SELECT * FROM review_actions WHERE world_id=? AND undone=0 "
        "ORDER BY id DESC LIMIT 1", (world_id,)).fetchone()
    if act is None:
        return {"undone": None}

    kind, tid = act["target_kind"], act["target_id"]
    snap = json.loads(act["before_json"] or "{}")
    rows = snap.get("rows", [])
    cites = snap.get("citations", [])
    also = [int(i) for i in act["propagated"].split(",") if i.strip()]
    names = snap.get("names") or {}

    if kind == CAST_KIND and act["action"] in ("approve", "reject", "merge"):
        _undo_name(con, world_id, rows, names)
    elif act["action"] == "reject":
        # Restore every row the ruling removed, and every citation with it.
        for r in rows:
            cols = ", ".join(r)
            con.execute(f"INSERT OR REPLACE INTO {TABLE[kind]} ({cols}) "
                        f"VALUES ({', '.join('?' * len(r))})", list(r.values()))
        for c in cites:
            cols = ", ".join(c)
            con.execute(f"INSERT OR REPLACE INTO citations ({cols}) "
                        f"VALUES ({', '.join('?' * len(c))})", list(c.values()))
        # AN ENTITY COMES BACK WITH ITS RECORD, and its name is allowed again
        # unless it was already blocked before the ruling.
        _put_back(con, snap.get("with") or {})
        if kind == "entity":
            for r in rows:
                _block(con, world_id, r["name"],
                       names.get(str(r["id"]), {}).get("blocked", False))
        # Every memory the ruling wrote, not just the one for the card he was
        # looking at - a propagated rejection is still a rejection.
        con.executemany(
            "DELETE FROM rejections WHERE world_id=? AND target_kind=? AND "
            "sentence_id=?",
            [(world_id, kind, c["sentence_id"]) for c in cites])
    elif act["action"] == "refile":
        # The event the ruling created goes, with the citations that moved
        # onto it; the fact and its citations come back from the snapshot;
        # the rejection memory the ruling wrote is unwritten. `propagated`
        # holds the event id - the one row a refile makes.
        for eid in also:
            con.execute("DELETE FROM citations WHERE target_kind='event' "
                        "AND target_id=?", (eid,))
            con.execute("DELETE FROM events WHERE id=?", (eid,))
        for r in rows:
            cols = ", ".join(r)
            con.execute(f"INSERT OR REPLACE INTO {TABLE[kind]} ({cols}) "
                        f"VALUES ({', '.join('?' * len(r))})", list(r.values()))
        for c in cites:
            cols = ", ".join(c)
            con.execute(f"INSERT OR REPLACE INTO citations ({cols}) "
                        f"VALUES ({', '.join('?' * len(c))})", list(c.values()))
        con.executemany(
            "DELETE FROM rejections WHERE world_id=? AND target_kind=? AND "
            "sentence_id=?",
            [(world_id, kind, c["sentence_id"]) for c in cites])
    elif act["action"] in ("approve", "edit"):
        for r in rows:
            sets = [f"{k}=?" for k in r if k != "id"]
            args = [v for k, v in r.items() if k != "id"] + [r["id"]]
            con.execute(f"UPDATE {TABLE[kind]} SET {', '.join(sets)} "
                        "WHERE id=?", args)
    elif act["action"] == "merge" and kind == "entity":
        # A merge was logged as undone and put nothing back until 2026-12-19.
        from . import mentions
        for merge_id in also:
            mentions.unmerge(con, world_id, merge_id)
    elif act["action"] == "skip":
        # EVERY row the skip cleared, not only the one it was logged against.
        # A single-card skip propagates to nothing, so this is the same
        # statement for it; a block skip would otherwise come back one row at
        # a time and leave the rest invisible with no way to reach them.
        con.executemany("DELETE FROM review_skips WHERE target_kind=? AND "
                        "target_id=?", [(kind, i) for i in [tid] + also])

    con.execute("UPDATE review_actions SET undone=1 WHERE id=?", (act["id"],))
    con.commit()
    return {"undone": act["action"], "kind": kind, "id": tid,
            "propagated": also}

# --------------------------------------------------------------------------
# Shape two: a chapter at a time, ruled as a block
# --------------------------------------------------------------------------
# 2,900 items become ~70 chapter reviews, and the grouping is already in the
# data. The card stream is for judging one claim well; this is for the far more
# common case where a chapter is simply fine.
#
# THE SCOPE IS A CHOICE WITH A PER-PROFILE DEFAULT, his ruling 2026-08-30 - not
# one shape argued into being universal:
#
#   waiting    only what the sweep left. The same population the gate holds him
#              for, so the two surfaces agree about what is outstanding.
#   all        everything the chapter produced, promoted included, so the block
#              doubles as an AUDIT of the sweep and what it let through can be
#              taken back.
#   collapsed  waiting in full, promoted behind an expander.
BLOCK_SCOPES = ("waiting", "all", "collapsed")


def _chapter_rows(con: sqlite3.Connection, world_id: int, chapter_id: int,
                  kind: str, statuses=("provisional",),
                  skipped: bool | None = False) -> list:
    """One chapter's machine rows of one kind, through the citation.

    The citation is what ties a row to a chapter - a fact's own table has no
    chapter, and giving it one would duplicate any fact two chapters support.

    `skipped` filters on the deferral: False leaves out what he has already
    cleared off this screen, True returns only those, None returns both. A
    skip is not a ruling, so the row is still `provisional` and status alone
    cannot tell them apart.
    """
    marks = ",".join("?" * len(statuses))
    clause = {False: "AND sk.target_id IS NULL",
              True: "AND sk.target_id IS NOT NULL"}.get(skipped, "")
    return con.execute(
        f"SELECT DISTINCT t.id, t.{CLAIM[kind]} AS claim, t.confidence, "
        f"t.status, t.protection, "
        # `waived` is on `facts` alone, so the other kinds are handed a
        # constant rather than the caller branching on the kind.
        + ("t.waived " if kind == "fact" else "'' AS waived ")
        + f"FROM {TABLE[kind]} t {_scope(kind)} "
        "JOIN citations ct ON ct.target_kind=? AND ct.target_id=t.id "
        "JOIN sentences sn ON sn.id=ct.sentence_id "
        "LEFT JOIN review_skips sk ON sk.target_kind=ct.target_kind "
        "AND sk.target_id=t.id "
        f"WHERE t.origin='ai' AND t.status IN ({marks}) "
        f"AND {_world(kind)}=? AND sn.source_kind='chapter' "
        f"AND sn.source_id=? {clause} ORDER BY t.id",
        (kind, *statuses, world_id, chapter_id)).fetchall()


def blocks(con: sqlite3.Connection, world_id: int, *, dials: dict,
           scope: str = "waiting", kinds=("fact", "event", "relationship",
                                          "thread")) -> list[dict]:
    """Every chapter, with what it produced and what of it still waits.

    `dials` is `oversight.dials()` - the block has to agree with the sweep
    about what "waiting" means, and the only way to guarantee that is to ask
    the same object.
    """
    from . import confidence as _conf, oversight as _ov

    if scope not in BLOCK_SCOPES:
        scope = "waiting"
    out = []
    for ch in con.execute(
            "SELECT c.id, c.title, c.ordinal, c.label FROM chapters c "
            "JOIN works w ON c.work_id=w.id JOIN stories st ON w.story_id=st.id "
            "WHERE st.world_id=? ORDER BY c.ordinal", (world_id,)):
        waiting, promoted, groups, skipped_n = [], [], [], 0
        for kind in kinds:
            bar = dials["bars"][kind]
            statuses = ("provisional", "canon") if scope != "waiting" \
                else ("provisional",)
            group: list[dict] = []
            skipped_n += len(_chapter_rows(con, world_id, ch["id"], kind,
                                           skipped=True))
            for r in _chapter_rows(con, world_id, ch["id"], kind, statuses):
                item = {"kind": kind, "id": r["id"], "claim": r["claim"],
                        "confidence": r["confidence"], "status": r["status"],
                        "protection": r["protection"]}
                if r["status"] != "provisional":
                    promoted.append(item)
                    continue
                score, _ = _conf.current(con, kind, r["id"])
                item["confidence"] = score
                item["band"] = _conf.band(score)
                item["band_key"] = _conf.band_key(score)
                if r["waived"]:
                    # IT WILL NEVER BE SWEPT, so it must not say "not yet
                    # swept". A waived row is here because the door let a
                    # fault through on purpose, and the fault is the first
                    # thing he needs to read.
                    item["why"] = f"held: {r['waived']}"
                    item["waived"] = r["waived"]
                elif score < bar:
                    item["why"] = "below the bar"
                elif _ov.audited(kind, r["id"], dials["audit"]):
                    item["why"] = "audit sample"
                else:
                    # It clears the bar and was not sampled: the sweep has not
                    # run yet, or ran before this row existed.
                    item["why"] = "not yet swept"
                waiting.append(item)
                group.append(item)
            if group:
                # GROUPED BY KIND, his call: "accept all facts, all events, all
                # things for a chapter". A chapter's facts are one decision and
                # its events are another - a fact and an event sitting next to
                # each other are two different questions wearing one list.
                # `rows`, NOT `items`: Jinja resolves an attribute before a
                # key, so `g.items` finds dict.items - the METHOD - and the
                # template iterates a bound builtin instead of the group.
                groups.append({"kind": kind, "rows": group, "n": len(group)})
        out.append({"chapter_id": ch["id"], "ordinal": ch["ordinal"],
                    "label": ch["label"],
                    "title": ch["title"] or f"Chapter {ch['label'] or ch['ordinal']}",
                    "waiting": waiting, "promoted": promoted, "groups": groups,
                    "waiting_n": len(waiting), "promoted_n": len(promoted),
                    "skipped_n": skipped_n})
    return out


def rule_block(con: sqlite3.Connection, world_id: int, chapter_id: int,
               action: str, *, dials: dict, kinds=("fact", "event",
                                                   "relationship", "thread"),
               only_ids=None) -> dict:
    """Rule a whole chapter at once. Returns how many UNDO steps it took.

    One `review_actions` row PER KIND, not one per row: `undo` restores every
    row in a snapshot, so a forty-item block comes back in as many presses as
    the block touched kinds - at most four - rather than forty. It cannot be a
    single row because `undo` restores into `target_kind`, and one table is one
    kind.

    `only_ids` is "pick out the bad ones": the rest of the block still goes
    through as one ruling.
    """
    if action not in ("approve", "reject", "skip"):
        raise ValueError(f"a block is approved, rejected or skipped, "
                         f"not {action!r}")
    picked = set(only_ids or ())
    steps, touched = 0, 0
    for kind in kinds:
        ids = [r["id"] for r in _chapter_rows(con, world_id, chapter_id, kind)
               if not picked or r["id"] in picked]
        if not ids:
            continue
        before = _snapshot(con, kind, ids)
        if action == "approve":
            # A BLOCK APPROVAL IS STILL HIS RULING, so it grants `no-destroy`
            # the same as a card does - unlike the sweep, which gates that on
            # a second, higher bar because nobody looked.
            con.executemany(
                f"UPDATE {TABLE[kind]} SET status='canon', "
                "protection='no-destroy' WHERE id=? AND protection='open'",
                [(i,) for i in ids])
            con.executemany(f"UPDATE {TABLE[kind]} SET status='canon' "
                            "WHERE id=?", [(i,) for i in ids])
        elif action == "skip":
            # NOT A RULING, and that is the point: he does not want to decide
            # these now. Nothing changes, nothing is remembered, and the rows
            # simply stop occupying this screen. They are still in the card
            # stream, sorted to the back, and `skipped_n` says how many.
            now = db_next.now()
            con.executemany(
                "INSERT INTO review_skips (target_kind, target_id, skipped_at) "
                "VALUES (?,?,?) ON CONFLICT(target_kind, target_id) DO UPDATE "
                "SET skipped_at=excluded.skipped_at",
                [(kind, i, now) for i in ids])
        else:
            for i in ids:
                _remember(con, world_id, kind, i)
            con.executemany("DELETE FROM citations WHERE target_kind=? AND "
                            "target_id=?", [(kind, i) for i in ids])
            if kind == "fact":
                con.executemany("DELETE FROM derivations WHERE fact_id=?",
                                [(i,) for i in ids])
            con.executemany(f"DELETE FROM {TABLE[kind]} WHERE id=?",
                            [(i,) for i in ids])
        if action != "skip":
            con.executemany("DELETE FROM review_skips WHERE target_kind=? AND "
                            "target_id=?", [(kind, i) for i in ids])
        _log(con, world_id, kind, ids[0], action, before, ids[1:])
        steps += 1
        touched += len(ids)
    con.commit()
    return {"action": action, "chapter_id": chapter_id, "ruled": touched,
            "undo_steps": steps}


# --------------------------------------------------------------------------
# Shape three: the exception list
# --------------------------------------------------------------------------
# HIS RULING on what an exception is: below the confidence bar, a broken or
# drifted anchor, or something intake refused or merged. The AUDIT SAMPLE is
# deliberately absent - nothing is wrong with those rows, and listing them
# among problems would teach him to distrust the one mechanism whose whole job
# is to be trustworthy. They stay in the ordinary queue.
EXCEPTION_KINDS = ("below-bar", "anchor", "refused")


def exceptions(con: sqlite3.Connection, world_id: int, *, dials: dict,
               kinds=("fact", "event", "relationship", "thread"),
               run_id: int | None = None, limit: int = 500) -> list[dict]:
    """Everything that went wrong, in one list, worst first."""
    from . import confidence as _conf, intake as _intake

    out = []

    # 1. Below the bar. Actionable: these are rows, and they are the reason the
    #    queue exists at all.
    for kind in kinds:
        bar = dials["bars"][kind]
        for r in con.execute(
                f"SELECT t.id, t.{CLAIM[kind]} AS claim, t.confidence "
                f"FROM {TABLE[kind]} t {_scope(kind)} "
                f"WHERE t.origin='ai' AND t.status='provisional' "
                f"AND {_world(kind)}=?", (world_id,)):
            score, _ = _conf.current(con, kind, r["id"])
            if score < bar:
                out.append({"why": "below-bar", "kind": kind, "id": r["id"],
                            "claim": r["claim"], "confidence": score,
                            "band": _conf.band(score), "band_key": _conf.band_key(score),
                            "actionable": True,
                            "detail": f"{score:.2f} against a bar of {bar:.2f}"})

    # 2. Anchors that no longer hold. The claim may be perfectly true; its
    #    EVIDENCE is not, and that is a different problem from a low score.
    for kind in kinds:
        for r in con.execute(
                f"SELECT DISTINCT t.id, t.{CLAIM[kind]} AS claim, t.confidence, "
                "ct.anchor_state FROM citations ct "
                f"JOIN {TABLE[kind]} t ON t.id=ct.target_id {_scope(kind)} "
                "WHERE ct.target_kind=? AND ct.anchor_state IN "
                f"('drifted','broken') AND {_world(kind)}=?",
                (kind, world_id)):
            out.append({"why": "anchor", "kind": kind, "id": r["id"],
                        "claim": r["claim"], "confidence": r["confidence"],
                        "band": _conf.band(r["confidence"]),
                        "band_key": _conf.band_key(r["confidence"]),
                        "actionable": True,
                        "detail": f"citation {r['anchor_state']}"})

    # 3. What the door turned away or folded together. Mostly NOT actionable -
    #    a refused item was never written - but it is the only record that the
    #    model tried, and a refusal with no trace of its text is a counter
    #    rather than something he can judge.
    q = ("SELECT kind, target_kind, target_id, detail, created_at "
         "FROM instrument_events WHERE kind IN "
         "('rejected','collision','cap_exceeded')")
    args: list = []
    if run_id is not None:
        q += " AND run_id=?"
        args.append(run_id)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    for e in con.execute(q, args):
        reason, text = _intake.split_detail(e["detail"])
        out.append({"why": "refused", "kind": e["target_kind"] or "",
                    "id": e["target_id"], "claim": text,
                    "confidence": None, "band": None,
                    "actionable": e["kind"] == "collision" and e["target_id"],
                    "detail": f"{e['kind']}: {reason}"})

    # Worst first: no score sorts before the lowest score, because a thing that
    # never got written is further from being right than a weak row.
    out.sort(key=lambda x: (x["confidence"] is not None, x["confidence"] or 0))
    return out[:limit]
