"""What a run says about itself, and how much of it to show.

HIS ENGINEERING NOTE, and it mattered more than the toggle it serves: TAG EACH
LINE WITH ITS LEVEL WHEN IT IS WRITTEN. The obvious shortcut - decide at
display time whether a line looks like detail, by whether it starts with four
spaces or contains "answered in" - breaks the first time any of that wording
changes, and the wording changed about ten times in a day. A line that carries
its own level also stays filterable forever, so a run from last month can be
switched between simple and verbose on the Runs page just as well as a live
one.

THREE LEVELS, TWO VIEWS. The levels are what a line IS; the views are what a
person asked to see. `problem` is deliberately not "the loudest kind of
detail" - it is its own thing, because a failure has to survive the simple
view. Filtering on a single verbosity rank would have made "show me less" and
"hide the errors" the same instruction.
"""

HEADLINE = "headline"     # the shape of the run: chapters, the gate, the end
PROBLEM = "problem"       # anything that failed, refused, or fell back
DETAIL = "detail"         # every call, every verdict, every cost

LEVELS = (HEADLINE, PROBLEM, DETAIL)

# What each view admits. Simple is for watching a run; verbose is for
# diagnosing one. Both always carry problems.
VIEWS = {
    "simple": frozenset({HEADLINE, PROBLEM}),
    "verbose": frozenset(LEVELS),
}
DEFAULT_VIEW = "simple"


def level_of(line) -> str:
    """The level of one stored line, tolerating anything written before this
    existed. An untagged line is DETAIL - the old log was the verbose one, so
    reading it as detail keeps an old run looking exactly as it always did."""
    if not isinstance(line, dict):
        return DETAIL
    lv = line.get("lv")
    if lv in LEVELS:
        return lv
    # `err` predates the levels and marked the traceback frames.
    return PROBLEM if line.get("err") else DETAIL


def visible(lines, view: str = DEFAULT_VIEW) -> list:
    """The lines this view admits, in order."""
    allow = VIEWS.get(view, VIEWS[DEFAULT_VIEW])
    return [ln for ln in (lines or []) if level_of(ln) in allow]


def counts(lines) -> dict:
    """How many lines of each level, so a view can say what it is hiding."""
    out = {lv: 0 for lv in LEVELS}
    for ln in lines or []:
        out[level_of(ln)] += 1
    return out
