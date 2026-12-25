"""Every dial, declared once: what it is called, what it means, what it may
be set to, and which part of the app it belongs to (plan 11 and 9.5).

WHY THIS EXISTS. Every dial is spread across `matrix.DIRECT`,
`matrix.TIER_TABLE` and `profiles.SETTABLE`, and between them those three say
only a NAME and a DEFAULT. Nothing anywhere says what `lore_reach` means in
words a writer would use, what `cleanup` may be set to, or which screen a
person would look for `payoff_reach` on — so Settings could not render them,
the profile editor could not offer them, and a profile JSON could name a dial
that no longer exists without anything noticing.

THE DIVISION OF LABOUR, and it is deliberate:

  `matrix.DEFAULTS`  owns the VALUE a dial takes when nobody says otherwise.
  this module        owns how it READS: label, one line of help, the values
                     it accepts, and the area it belongs to.

Neither restates the other, and `test_dials.py` fails if either grows an
entry the other lacks. Putting the defaults here as well would have meant two
places to change a number, which is the fault this file exists to prevent
rather than one to repeat.

WHAT A `values` ENTRY MEANS. A tuple is a fixed vocabulary and Settings
renders a picker; `NUMBER` and `RATIO` are free values with a range, and
Settings renders a box that will not take nonsense. A dial with no entry here
is a test failure, not a text input.

HIS UI PHILOSOPHY GOVERNS THE PRESENTATION (2026-09-02): *"as low friction as
possible for a naive user, but still providing options for a power user."*
So every dial carries `advanced`. A dial that is False is one an ordinary
writer might reasonably want to change and it sits on the surface; a dial
that is True is real, reachable and set correctly by the profile, and it
lives in a drawer. Nothing is hidden — the default wins the surface and the
power user wins the reach.
"""

NUMBER = "number"
RATIO = "ratio"

# The areas, in the order Settings shows them. A writer looks for a setting
# by the part of the work it affects, never by which module reads it.
AREAS = (
    ("run", "Run", "What a scan reads, and how much at once."),
    ("names", "Names", "How a name becomes a thing, and when two are one."),
    ("facts", "Facts", "What a claim must prove."),
    ("threads", "Threads", "Plot questions, and how they close."),
    ("groups", "Groups", "Who belongs together."),
    ("second", "Second look", "Going back over the record."),
    ("after", "Cleanup", "Tidying when a run ends."),
    ("oversight", "Oversight", "What waits for your ruling."),
    ("cost", "Cost", "What a run may spend."),
)
AREA_KEYS = tuple(k for k, _l, _h in AREAS)


class Dial:
    """One setting: what it is called, what it means, what it accepts."""

    __slots__ = ("name", "label", "help", "values", "area", "advanced",
                 "low", "high")

    def __init__(self, name, label, help, values, area, advanced=True,
                 low=0, high=0):
        self.name = name
        self.label = label
        self.help = help
        self.values = values
        self.area = area
        self.advanced = advanced
        self.low = low
        self.high = high

    def free(self) -> bool:
        """Is this a number rather than a choice?"""
        return self.values in (NUMBER, RATIO)


def _d(*a, **k):
    return Dial(*a, **k)


# Every dial in the app. The help is what a WRITER reads, so it says what the
# setting does to their book rather than which function reads it.
TABLE = (
    # ---------------------------------------------------------------- run
    _d("tier", "Care taken", "How much checking one call runs with.",
       ("strict", "medium", "freeform"), "run"),
    _d("granularity", "Kinds per call",
       "How many kinds of finding the app asks for at once. Fewer is more "
       "accurate and costs more time.", NUMBER, "run", low=1, high=7),
    _d("facts_alone", "Separate facts call",
       "Facts get a call of their own. Small models produce few facts in "
       "a shared call.", ("on", "off"), "run"),
    _d("second_pass", "Second pass",
       "A second look at the same chapter, shown what the first one found.",
       ("on", "off"), "run", advanced=False),
    _d("entity_sweep", "Quiet entities",
       "One small question per character a chapter names and says nothing "
       "about.", ("on", "off"), "run", advanced=False),
    _d("book_pass", "Book pass",
       "For names the book uses steadily that no single chapter is about.",
       ("on", "off"), "run", advanced=False),
    _d("rescan_excerpt", "Excerpt rescan",
       "When you revise a chapter, read just the moved part rather than the "
       "whole thing.", ("on", "off"), "run"),
    _d("event_dates", "In-world dates",
       "Collect in-world dates while reading. Needed to place flashbacks "
       "correctly.", ("on", "off"), "run"),
    _d("disambiguate", "Shared names",
       "Tell the model when two characters share a name.", ("on", "off"),
       "run"),
    _d("entity_windows", "Debut windows",
       "Label a character on the cast line as not yet in the story. The "
       "shared-name block is always sent whatever this says.",
       ("on", "off"), "run"),

    # -------------------------------------------------------------- names
    _d("census_rule", "Census ruling",
       "The count of every name is free and always runs. This buys a ruling "
       "on the ones it could not settle.", ("on", "off"), "names",
       advanced=False),
    _d("census_uses", "Minimum uses",
       "Below this a name is not put forward as anything.", NUMBER, "names",
       low=1, high=50),
    _d("census_cap", "Capital ratio",
       "Minimum share of capitalised uses before a word counts as a name.",
       RATIO, "names"),
    _d("census_floor", "Ratio floor",
       "Widens the sweep below the ratio. Never set it under the capital "
       "ratio.", RATIO, "names"),
    _d("census_batch", "Names per call", "How many names ride in one "
       "call.", NUMBER, "names", low=1, high=100),
    _d("entity_check", "Entity check",
       "Ask before turning a doubtful name away.", ("on", "off"), "names",
       advanced=False),
    _d("merge_check", "Merge check",
       "Whether two similar names may be treated as one thing, and on what "
       "evidence.", ("evidence", "ask", "off"), "names", advanced=False),
    _d("type_check", "Type check",
       "Without this, anything the model was unsure about stays a "
       "‘concept’.", ("on", "off"), "names", advanced=False),
    _d("alias_owner", "Nickname owner",
       "When a bare nickname could be two people, how the owner is chosen.",
       ("ask", "nearest", "off"), "names", advanced=False),
    _d("lore_reach", "Vague subjects",
       "A general rule naming no clear subject: ask the model for the "
       "subject, or drop the rule.", ("strict", "ask"), "names"),
    # -------------------------------------------------------------- facts
    _d("fact_voice", "Fact voice",
       "Record whether a claim is narrated or spoken, and by whom.",
       ("model", "mechanical", "off"), "facts", advanced=False),
    _d("fact_wording", "Fact wording",
       "Requires a fact to restate the claim rather than copy a sentence "
       "of the prose.", ("must_restate", "verbatim_ok"), "facts"),
    _d("weak_facts", "Weak claims",
       "Turn them away, or keep them in the queue for you to look at.",
       ("refuse", "hold"), "facts", advanced=False),
    _d("citation_check", "Citation check",
       "Ask whether the cited line really says this.",
       ("on", "off", "full"), "facts", advanced=False),
    _d("citation_cap", "Citation cap",
       "0 means every one of them.", NUMBER, "facts", low=0, high=500),
    _d("citation_width", "Sentences offered",
       "How many the model chooses between when it reads a citation.",
       NUMBER, "facts", low=3, high=30),
    _d("confidence_regime", "Confidence basis",
       "From the wording, or from what the model read.",
       ("python", "python+selfreport", "model"), "facts"),
    _d("anchor_lexical", "Lexical weight",
       "How much a mechanical match counts towards confidence.", RATIO,
       "facts"),
    _d("anchor_model", "Read weight",
       "How much a judgement counts towards confidence.", RATIO, "facts"),
    _d("fact_durability", "Durability check",
       "A fact that reads like a moment is put to the model: hold keeps it "
       "in the queue for you, refile files it as an event.",
       ("off", "hold", "refile"), "facts", advanced=False),

    # ------------------------------------------------------------ threads
    _d("words_per_thread", "Words per thread",
       "One plot question per this many words of chapter, so a long chapter "
       "may raise more than a short one.",
       # A NUMBER, not a free string. It was declared `None`, which is the
       # vocabulary for a model name or a job list - so the Settings box
       # would have taken any text at all for a figure the door divides by.
       NUMBER, "threads", advanced=False, low=50, high=5000),
    _d("thread_cap", "Threads per chapter",
       "Stops a model inventing a plot question per paragraph.", NUMBER,
       "threads", low=0, high=20),
    _d("thread_words", "Thread length",
       "Maximum words in a plot question. Longer ones are cut or refused.",
       NUMBER, "threads", low=5, high=100),
    _d("thread_split", "Compound threads",
       "Keep the first half, or propose both.", ("first", "both"),
       "threads"),
    _d("thread_check", "Thread reread",
       "Is each one real, sharply worded, and not a duplicate.",
       ("on", "off"), "threads", advanced=False),
    _d("thread_close", "Thread closing",
       "While reading the chapter, in a pass at the end, or both.",
       ("off", "chapter", "pass", "both"), "threads", advanced=False),
    _d("thread_apply", "Thread rulings",
       "Wait for you, or let the model decide and show you what it did.",
       ("queue", "auto"), "threads", advanced=False),
    _d("thread_answered", "Already answered",
       "Checks a new plot question against the recorded facts; one they "
       "already settle is not opened.",
       ("ask", "mechanical", "off"), "threads", advanced=False),
    _d("payoff_reach", "Payoff search",
       "Ask anyway, using what happened in the later chapters.",
       ("candidates", "always"), "threads"),
    _d("payoff_verify", "Check the answer",
       "Read the line once more before a question is marked answered.",
       ("on", "off"), "threads", advanced=False),
    _d("payoff_soon", "Answer distance",
       "How many chapters on an answer usually comes. Evidence further "
       "away counts for less; 0 counts every chapter the same.", NUMBER,
       "threads", low=0, high=200),
    _d("payoff_before", "Answered earlier",
       "If nothing after a question answers it, look before it.",
       ("on", "off"), "threads"),
    _d("thread_shape", "Question shape",
       "A question about what something means: turn it away, or ask "
       "whether the book could answer it.", ("refuse", "ask"), "threads"),

    # ------------------------------------------------------------- groups
    _d("groups_pass", "Groups pass",
       "Are these clusters real groups, what are they called, who is in "
       "them.", ("off", "queue", "auto"), "groups", advanced=False),

    # ------------------------------------------------------------- second
    _d("second_look_jobs", "Second look jobs",
       "All of it, or a chosen few of threads, facts, entities and links.",
       None, "second", advanced=False),
    _d("second_look_apply", "Second look actions",
       "Nothing, the reversible things, or everything.",
       ("queue", "reversible", "all"), "second", advanced=False),
    _d("second_look_scope", "Second look scope",
       "The whole world, or a narrower selection.",
       ("world", "chapters", "entities", "below_bar"), "second"),

    # -------------------------------------------------------------- after
    _d("cleanup", "Cleanup level",
       "How far the free mechanical tidying goes.",
       ("rels", "route", "aliases", "full"), "after"),
    _d("sweep_cap", "Sweep cap",
       "0 means all of them.", NUMBER, "after", low=0, high=500),
    # ---------------------------------------------------------- oversight
    _d("oversight", "Oversight level",
       "The named level. The four settings under it can each be overridden.",
       ("maximum", "high", "medium", "low", "off"), "oversight",
       advanced=False),
    _d("oversight_bar", "Approve above",
       "Anything scoring above this is taken as canon without asking.",
       RATIO, "oversight", low=0.0, high=1.01),
    _d("oversight_protect", "Protect above",
       "A row this confident is not quietly overwritten.", RATIO,
       "oversight", low=0.0, high=1.01),
    _d("oversight_audit", "Audit sample",
       "The percentage of automatically approved rows you still see.",
       NUMBER, "oversight", low=0, high=100),
    _d("oversight_bar_fact", "Fact bar", "One bar for facts.",
       RATIO, "oversight", low=0.0, high=1.01),
    _d("oversight_bar_event", "Event bar", "One bar for events.",
       RATIO, "oversight", low=0.0, high=1.01),
    _d("oversight_bar_relationship", "Relationship bar",
       "One bar for relationships.", RATIO, "oversight", low=0.0, high=1.01),
    _d("oversight_bar_thread", "Thread bar",
       "One bar for plot questions.", RATIO, "oversight", low=0.0, high=1.01),
    _d("oversight_bar_entity", "Entity bar", "One bar for names.",
       RATIO, "oversight", low=0.0, high=1.01),
    _d("oversight_bar_alias", "Alias bar",
       "One bar for nicknames.", RATIO, "oversight", low=0.0, high=1.01),
    _d("review_gate", "Review gate",
       "Pause a scan when too much is waiting.", ("off", "on"), "oversight"),
    _d("block_scope", "Chapter view",
       "Everything waiting, everything at all, or a collapsed summary.",
       ("waiting", "all", "collapsed"), "oversight"),

    # ------------------------------------------------- carried by the tier
    # THESE FOUR MOVE TOGETHER WITH `tier`, and two of them are the
    # guarantees a profile may not touch (`profiles.SETTABLE`): a profile
    # that could turn the citation gate off could put an unbacked claim in
    # the record. Declared anyway, because the screen that answers "what is
    # this run actually doing" has to be able to NAME them — showing a
    # setting and letting somebody change it are different things.
    _d("known_facts", "Known facts",
       "How much of what is known is put in front of the model.",
       ("digest", "full"), "run"),
    _d("quote_gate", "Quote gate",
       "Refuse it, hold it in the queue, or admit it marked.",
       ("reject", "hold", "admit"), "facts"),

    # --------------------------------------------------------------- cost
    _d("model", "Scan model",
       "The model a scan uses. Prose and utility calls have their own.",
       None, "cost", advanced=False),
    _d("length", "Article length", "How long a generated article runs.",
       ("brief", "standard", "full", "exhaustive"), "cost", advanced=False),
    _d("call_depth", "Work per article",
       "How many calls an article is worth.",
       ("quick", "planned", "researched", "checked"), "cost",
       advanced=False),
    _d("think", "Thinking",
       "Costs output tokens; helps on judgements.",
       ("off", "judgements", "all"), "cost"),
    _d("empty_reask", "Empty re-ask",
       "A reasoning model that spends its whole budget thinking answers "
       "nothing; this asks once more with thinking off.", ("off", "once"),
       "cost"),
    _d("citation_batch", "Citations per call", "0 means all at once.",
       NUMBER, "cost", low=0, high=100),
    _d("sweep_batch", "Sweeps per call", "0 means all at once.",
       NUMBER, "cost", low=0, high=100),
    _d("payoff_batch", "Payoffs per call", "0 means all at once.",
       NUMBER, "cost", low=0, high=100),
    _d("verify_batch", "Sections per call", "0 means all at once.",
       NUMBER, "cost", low=0, high=100),
    _d("durability_batch", "Moments per call", "0 means all at once.",
       NUMBER, "cost", low=0, high=100),
)

BY_NAME = {d.name: d for d in TABLE}
NAMES = tuple(d.name for d in TABLE)


def of(name: str):
    """One dial's declaration, or None. Never raises: a stale profile naming
    a dial that has been retired is an ordinary event, and the profile
    loader already ignores what it cannot place."""
    return BY_NAME.get(name)


def in_area(area: str) -> list:
    return [d for d in TABLE if d.area == area]


def label(name: str) -> str:
    d = BY_NAME.get(name)
    return d.label if d else name


def grouped(advanced: bool = True) -> list:
    """`[(area_key, area_label, area_help, [dials])]`, in his reading order.

    `advanced=False` returns only the dials an ordinary writer might change,
    which is what the Settings page shows before anything is unfolded — the
    default wins the surface, the power user wins the reach.
    """
    out = []
    for key, lab, helptext in AREAS:
        got = [d for d in in_area(key) if advanced or not d.advanced]
        if got:
            out.append((key, lab, helptext, got))
    return out


def clean(name: str, value):
    """A value as this dial accepts it, or None if it cannot be read as one.

    NONE MEANS "SAY NOTHING", not "use zero". A dial cleared on a screen must
    hand the decision back to the profile rather than writing a value the
    profile then cannot override — the same distinction `matrix.set_dial`
    makes and the reason blank needs an explicit token in every form here.
    """
    d = BY_NAME.get(name)
    if d is None or value is None or value == "":
        return None
    if d.values is NUMBER:
        try:
            n = int(float(value))
        except (TypeError, ValueError):
            return None
        if d.high and not (d.low <= n <= d.high):
            return None
        return n
    if d.values is RATIO:
        try:
            f = float(value)
        except (TypeError, ValueError):
            return None
        # 0 to 1 unless the dial says otherwise, and one family does:
        # `oversight.LEVEL_TABLE` uses **1.01** as a bar meaning NEVER, above
        # the cap by construction so it is a deliberate no rather than a
        # magic number. A range that refused it would have made the strictest
        # setting in the app unstateable.
        high = d.high or 1.0
        return f if d.low <= f <= high else None
    if d.values is None:
        # A free string: a model name, or the second look's comma-separated
        # job list. Trimmed, never validated here — `ai` and `secondlook` own
        # what a valid one is, and duplicating that would be a second list to
        # keep in step.
        return str(value).strip()
    return str(value) if str(value) in d.values else None
