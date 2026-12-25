"""The relationship vocabulary, as a table (plan section 7, his ruling on
question 9: widen the vocabulary, restrict by kind, harden direction).

THE MEASURED NEED. Twenty of fifty relationship refusals on his record were
one sentence: **"`has` is for things, not people."** Utarou owns Rhiney, May
tames Rhinoplasty — real ties, in a book about people keeping monster girls,
and the vocabulary had nowhere to put them. Seven types, all but one
person-to-person, so everything else became `other` with the meaning in a
note nothing reads, or was refused outright.

WHAT A TABLE BUYS THAT A TUPLE DID NOT:

  - a tie knows which kinds may sit at each END, so `Utarou has Elves` is
    caught for the same reason `Utarou has Hope` was;
  - it knows whether ORDER is the meaning, so a mutual tie normalises and a
    directed one does not;
  - it knows how it READS in each direction, so "Dryholm is Henrek's home
    town" and "Henrek is from Dryholm" become the same row rather than two;
  - and a tie whose ends fit no type is a NOMINATION rather than a refusal
    (rule 4), because the model committed to a real relationship and losing it
    is worse than filing it imprecisely.

THE TABLE IS THE AUTHORITY AND THE PROMPT IS A COPY OF IT. `for_prompt()`
renders the lines the model is shown, so the vocabulary it is offered and the
vocabulary the door accepts cannot drift — which is the fault the threads cap
had (the prompt said two, the dial said six).
"""

# `any` at an end means no restriction. Kinds are the six built-in plus
# whatever the world declares, so a custom kind is never refused by this
# table — `allowed()` treats an unknown kind as satisfying `any` only.
ANY = "any"
PERSONISH = ("character",)
GROUPISH = ("faction", "group")
PLACEISH = ("location",)
THINGISH = ("item", "concept")


class Tie:
    """One relationship type. `a_kinds`/`b_kinds` are what may sit at each
    end; `reads` and `back` are how it reads in each direction."""

    __slots__ = ("name", "symmetric", "a_kinds", "b_kinds", "reads", "back")

    def __init__(self, name, symmetric, a_kinds, b_kinds, reads="", back=""):
        self.name = name
        self.symmetric = symmetric
        self.a_kinds = tuple(a_kinds)
        self.b_kinds = tuple(b_kinds)
        self.reads = reads
        self.back = back


# His table, section 7, in his order. Every line here is a line the model is
# shown, so the wording of `reads` is user-facing prose.
TABLE = (
    Tie("family", True, PERSONISH, PERSONISH, "is family of"),
    Tie("parent", False, PERSONISH, PERSONISH, "is parent of", "is child of"),
    Tie("romantic", True, PERSONISH, PERSONISH, "is romantically tied to"),
    Tie("ally", True, PERSONISH + GROUPISH, PERSONISH + GROUPISH,
        "is allied with"),
    Tie("enemy", True, PERSONISH + GROUPISH, PERSONISH + GROUPISH,
        "is an enemy of"),
    Tie("rival", True, PERSONISH + GROUPISH, PERSONISH + GROUPISH,
        "is a rival of"),
    # THE TWENTY REFUSALS, given somewhere to go. A person keeping a creature
    # is the shape his book is about and `has` explicitly refused it.
    Tie("pet", False, PERSONISH, PERSONISH + ("species",), "keeps",
        "is kept by"),
    Tie("guardian", False, PERSONISH, PERSONISH, "looks after",
        "is looked after by"),
    Tie("serves", False, PERSONISH, PERSONISH + GROUPISH, "serves",
        "is served by"),
    Tie("member_of", False, PERSONISH, GROUPISH, "belongs to", "has member"),
    Tie("leads", False, PERSONISH, GROUPISH + PLACEISH, "leads", "is led by"),
    Tie("is_from", False, PERSONISH, PLACEISH, "is from", "is home to"),
    Tie("lives_in", False, PERSONISH, PLACEISH, "lives in", "houses"),
    Tie("located_in", False, PLACEISH + ("item",), PLACEISH, "is in",
        "contains"),
    # `has` KEEPS ITS OLD JOB and loses the one it was doing badly: a tie to a
    # thing. A person is no longer a thing somebody has.
    Tie("has", False, PERSONISH + GROUPISH + PLACEISH, THINGISH, "holds",
        "is held by"),
    # THE CATCH-ALL, and it must never be removed. A tie the table cannot
    # place lands here WITH ITS NOTE rather than being dropped: the model
    # committed to a real relationship, and losing it is worse than filing it
    # imprecisely (rule 4 - a dial may buy a check, never delete what the
    # check would have ruled on).
    Tie("other", True, (ANY,), (ANY,), "is connected to"),
)

# IDENTITY TIES (2026-12-19): two articles that are, or were, one individual
# and are kept apart on purpose - a hero and the civilian, a god and the
# mortal, the three a character split into. THE AUTHOR'S ONLY. They are not in
# `TABLE`, so no prompt offers them and no decoder may answer with one: a
# model that could say "alter ego" would be one call away from pooling two
# people. Nothing is pooled across one - not facts, not mentions - and
# `mentions.find_duplicates` never offers a pair that holds one.
IDENTITY = (
    Tie("alter_ego", True, (ANY,), (ANY,), "is another identity of"),
    Tie("incarnation", False, (ANY,), (ANY,), "is an incarnation of",
        "is incarnated as"),
    Tie("counterpart", True, (ANY,), (ANY,), "is the counterpart of"),
    Tie("predecessor", False, (ANY,), (ANY,), "came before", "came after"),
    Tie("fragment", False, (ANY,), (ANY,), "is a part split from",
        "split into"),
    Tie("fusion", False, (ANY,), (ANY,), "was formed from", "became part of"),
)
IDENTITY_TYPES = tuple(t.name for t in IDENTITY)
# Everything a relationship may be typed as BY HAND.
AUTHOR_TABLE = TABLE[:-1] + IDENTITY + TABLE[-1:]

BY_NAME = {t.name: t for t in AUTHOR_TABLE}
TYPES = tuple(t.name for t in TABLE)
DIRECTED = frozenset(t.name for t in TABLE if not t.symmetric)

# Kept so the OLD vocabulary still resolves while `extraction.py` lives. Every
# one of these is in the table above; nothing that used to be accepted is
# refused now, which is what makes this a widening rather than a change.
LEGACY = ("romantic", "family", "enemy", "rival", "ally", "has", "other")


def clean(name: str) -> str:
    """A type name as the table spells it, or `other`. Never raises: a model
    inventing a type is an ordinary event, and `other` is the honest home for
    one this table cannot place."""
    key = (name or "").strip().lower().replace(" ", "_").replace("-", "_")
    if key in BY_NAME:
        return key
    # A few spellings the model reaches for, mapped rather than binned.
    return {"parent_of": "parent", "child": "parent", "child_of": "parent",
            "owns": "has", "owner": "has", "possesses": "has",
            "friend": "ally", "friends": "ally", "sibling": "family",
            "spouse": "romantic", "married": "romantic", "married_to":
            "romantic", "lives": "lives_in", "home": "is_from",
            "born_in": "is_from", "part_of": "member_of",
            "belongs_to": "member_of", "member": "member_of",
            "leader": "leads", "leader_of": "leads", "rules": "leads",
            "protects": "guardian", "guards": "guardian",
            "pet_of": "pet", "keeps": "pet", "tames": "pet",
            "in": "located_in", "inside": "located_in",
            }.get(key, "other")


# Every kind the table itself names. A kind OUTSIDE this set is one the
# vocabulary has no opinion about - a world's own custom kind - and the
# module's promise at the top ("a custom kind is never refused by this
# table") depends on telling it apart from a built-in kind at the wrong end.
_NAMED_KINDS = frozenset(
    k for t in TABLE for k in t.a_kinds + t.b_kinds if k != ANY)


def _fits(kind: str, allowed: tuple) -> bool:
    """Does this end's kind satisfy the type?

    AN UNKNOWN KIND SATISFIES ANYTHING, and that is rule 4 again: a row the
    record has not typed is a gap in the record, not evidence the tie is
    wrong. Retyping on a missing kind would punish exactly the rows that know
    least about themselves, and the entity type check exists to fill that gap
    rather than have this one guess at it.

    A CUSTOM KIND IS UNKNOWN TOO (2026-09-06). The docstring above had
    promised this since P4a and the code checked membership only, so his
    `skills` kind - 20 entities, and the canonical `has` end in his world -
    failed every tuple it was not in: "Utarou has Cooking Magic" landed as
    `other`, cross-type, and the old cleanup then deleted it. Only a kind
    the table itself NAMES can be at the wrong end of anything.
    """
    if ANY in allowed or not (kind or "").strip():
        return True
    if kind not in _NAMED_KINDS:
        return True
    return kind in allowed


def place(tie_name: str, kind_a: str, kind_b: str) -> tuple:
    """`(type, swap, why)` — how this tie should actually be filed.

    Three answers, and the third is the one that matters:

      the ends fit                -> (type, False, "")
      the ends fit REVERSED       -> (type, True, "…") and the door swaps them
      the ends fit neither way    -> ("other", False, a reason)

    "Dryholm is Henrek's home town" and "Henrek is from Dryholm" are the same
    fact, and a model asked for one gives whichever the sentence puts first.
    Swapping is not a correction of the model - it is reading its answer.

    A TIE THAT FITS NOTHING IS NOT REFUSED. It lands as `other` carrying its
    note, and the caller may put it to the model where the profile buys that.
    Twenty of his fifty refusals were the vocabulary's fault, not the model's.
    """
    tie = BY_NAME.get(tie_name)
    if tie is None:
        return "other", False, f"unknown type {tie_name!r}"
    if _fits(kind_a, tie.a_kinds) and _fits(kind_b, tie.b_kinds):
        return tie.name, False, ""
    # SYMMETRIC TYPES CANNOT BE "SWAPPED" INTO FITTING in a meaningful sense -
    # both ends take the same kinds - so a symmetric type that does not fit
    # does not fit. Saying otherwise would let `family` join a character and a
    # location by calling it a swap.
    if not tie.symmetric and _fits(kind_b, tie.a_kinds) and \
            _fits(kind_a, tie.b_kinds):
        return tie.name, True, (
            f"the ends were given the wrong way round for `{tie.name}`")
    return "other", False, (
        f"`{tie.name}` joins {' or '.join(tie.a_kinds)} to "
        f"{' or '.join(tie.b_kinds)}, not {kind_a or '?'} to {kind_b or '?'}")


def misfits(tie_name: str, kind_a: str, kind_b: str) -> tuple:
    """`(a_wrong, b_wrong)` — which END is why this tie could not be placed.

    THE POINT OF ASKING (plan 4.4). A tie the table sends to `other` is
    usually not a wrong TIE, it is a wrong KIND: `Utarou leads Dryholm Watch`
    fails only because the Watch is filed as a `concept`, which is the bucket
    `concept` fills whenever the entities ask was unsure — 60% of his first
    complete run. Filing the tie as `other` and saying nothing loses the one
    moment the record had a concrete reason to doubt that kind.

    So the end that does not fit is NOMINATED for the type judge, with the
    sentence. If the judge retypes it the tie is re-placed and admitted; if
    it does not, `other` stands and nothing was lost. A cue, never a verdict:
    the tie's own type could just as easily be the thing that is wrong.
    """
    tie = BY_NAME.get(tie_name)
    if tie is None or tie.name == "other":
        return False, False
    if _fits(kind_a, tie.a_kinds) and _fits(kind_b, tie.b_kinds):
        return False, False
    # A DIRECTED TIE THAT FITS REVERSED IS NOT A TYPING PROBLEM — the ends
    # were given the wrong way round and `place` already swaps them.
    if not tie.symmetric and _fits(kind_b, tie.a_kinds) and \
            _fits(kind_a, tie.b_kinds):
        return False, False
    return (not _fits(kind_a, tie.a_kinds), not _fits(kind_b, tie.b_kinds))


def reads(tie_name: str, reversed_: bool = False) -> str:
    """How this tie reads, in the direction asked for. Used by the prompt, the
    entity page and the queue card, so all three say the same words."""
    tie = BY_NAME.get(tie_name) or BY_NAME["other"]
    if reversed_:
        return tie.back or tie.reads or "is connected to"
    return tie.reads or "is connected to"


def candidates(kind_a: str, kind_b: str) -> list:
    """Every type these two kinds could legitimately hold, in table order.

    What the model is offered when a tie has to be re-typed: asking "which of
    these fits" with a list the ends can actually satisfy is a smaller
    question than asking it to choose from the whole vocabulary.
    """
    out = []
    for tie in TABLE:
        if tie.name == "other":
            continue
        name, _swap, why = place(tie.name, kind_a, kind_b)
        if name == tie.name and not why:
            out.append(tie.name)
        elif not tie.symmetric and _fits(kind_b, tie.a_kinds) and \
                _fits(kind_a, tie.b_kinds):
            out.append(tie.name)
    return out


def for_prompt(kinds: tuple = ()) -> str:
    """The vocabulary as the model is shown it.

    ONE SOURCE. The prompt lists what the table accepts, so the two cannot
    drift - which is exactly the fault the threads cap had, where the prompt
    said "at most 2" and the dial said six.
    """
    lines = []
    for tie in TABLE:
        if tie.name == "other":
            continue
        ends = ("" if ANY in tie.a_kinds else
                f" ({' / '.join(tie.a_kinds)} → {' / '.join(tie.b_kinds)})")
        arrow = f"a {tie.reads} b" if tie.reads else "a and b, either way round"
        lines.append(f"  {tie.name}: {arrow}{ends}"
                     + ("" if tie.symmetric else
                        f"; the other way round, b {tie.back}"))
    lines.append("  other: a real connection none of the above describes — "
                 "use it rather than forcing a wrong type, and say what it "
                 "is in `note`")
    return "\n".join(lines)
