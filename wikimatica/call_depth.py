"""Call depth: how many LLM calls an article is worth.

An article is described by TWO controls, his ruling (§9.3b), and they are
genuinely independent: how many WORDS (Length) and how many CALLS (this). A
Brief article can be Checked - short and carefully verified - and an Exhaustive
one can be Quick, long and rough.

    Quick        one page call. Python plans the outline arithmetically.
    Planned      a model-planned outline, then the page call.
    Researched   + a model ranking of which facts define the entity.
    Checked      + a verification pass per section against its cited facts.

**DO NOT CONFUSE THIS WITH `pages.DEPTHS`.** That maps Brief/Standard/Full/
Exhaustive to a float and means LENGTH; it used to be passed as a parameter
called `depth`, which is why that parameter is now `length_scale`. One says how
long the article is, the other how much work goes into it. §0.2 lists this
collision beside the two meanings of "Strict".

WHAT EACH STAGE COSTS is the whole point of the ladder. On a local model the
currency is TIME, not money. `Quick` is one call. `Planned` is two. `Researched`
adds one more. `Checked` adds one per section, plus a narrow retry for any
section that fails - so on a six-section article it is the difference between
one call and nine.

The window-fitting digests ride on top of all four and are counted by none of
them, because whether they run is a question about the BACKEND's window, not
about how much work this article deserves.

A NOTE ON `Planned`, and it is a deliberate departure from §9.3b's sketch.
That reads "outline + one page call PER SECTION". The existing writer makes one
page call for the whole article with a validated outline in the prompt, and
splitting it per section changes what the model is asked to do rather than how
often - a different article, not a cheaper one. That is a change to make
deliberately and measure, not to slip in while wiring a dial. Planned here is
"a model plans the shape, then one call writes it", which is still a real step
above Quick's arithmetic outline. Flagged for his ruling.
"""

# In order. `rank()` depends on it, so nothing may be inserted casually.
LEVELS = ("quick", "planned", "researched", "checked")
DEFAULT = "quick"

RANK = {name: i for i, name in enumerate(LEVELS)}

# What each level turns on. Read as: a stage runs when its level is reached.
#
#   outline_model   a model plans the section shape, rather than arithmetic
#   rank_facts      a model picks the defining facts out of a long list
#   verify          a pass per section against the facts it cites
#
# THE DIGESTS ARE NOT HERE, and §9.3b expected them to be. Reading the code
# settled it: `scene-digest` and `fact-digest` are not enrichment stages, they
# are how `_fit_prompt` makes an over-long prompt fit a small window - and they
# already run only when it does not fit. Gating them by depth would not buy a
# cheaper article, it would overflow the window and produce a broken one; and
# the saving the plan wanted from them is already there, because a prompt that
# fits never pays for them at any depth. Flagged for his ruling rather than
# forced to match the sketch.
STAGES = {
    "outline_model": "planned",
    "rank_facts": "researched",
    "verify": "checked",
}

LABELS = {
    "quick": "Quick",
    "planned": "Planned",
    "researched": "Researched",
    "checked": "Checked",
}

BLURB = {
    "quick": "One call. Python plans the shape; the model writes it once.",
    "planned": "The model plans the shape first, then writes it.",
    "researched": "Asks which facts define this entity before writing.",
    "checked": "Everything above, then verifies each section against the "
               "facts it cites.",
}


# WHAT EACH LEVEL COSTS, in the only currency that matters on a local model:
# calls. `checked` is per SECTION, so it is written as a formula rather than a
# number — an article with six sections pays six, plus a narrow retry for each
# section that fails.
CALLS = {"quick": "1 call", "planned": "2 calls", "researched": "3 calls",
         "checked": "3 + 1 per section"}


def offered() -> list:
    """`[(key, calls, blurb)]` for a chooser, cheapest first."""
    return [(k, CALLS[k], BLURB[k]) for k in LEVELS]


def clean(name: str) -> str:
    """A level name, or the default. Never raises: a stale dial from an old
    profile must not take a run down with it."""
    name = (name or "").strip().lower()
    return name if name in RANK else DEFAULT


def runs(stage: str, level: str) -> bool:
    """Does `stage` run at `level`?"""
    need = STAGES.get(stage)
    if need is None:
        return True
    return RANK[clean(level)] >= RANK[need]


def plan(level: str) -> dict:
    """Every stage's on/off for one level, for logging and for the UI. One
    object rather than four `runs()` calls at the call site, so a report of
    what a run WILL do cannot drift from what it does."""
    level = clean(level)
    return {"level": level, "label": LABELS[level],
            **{stage: runs(stage, level) for stage in STAGES}}
