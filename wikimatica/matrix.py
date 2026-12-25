"""The selection matrix: what a call resolves to, and why.

Six layers, most specific wins:

    run  >  entity  >  model  >  task  >  backend  >  profile

He took that order knowing its cost: a Fast run lowers guards on an entity he
deliberately marked, and nothing stops it. The mitigations he chose instead of a
fairness rule are all here - `preview()` before spending, and `record()` after,
storing WHICH LAYER won each dial so "why did this call behave that way" is a
lookup rather than an investigation.

TWO KINDS OF SETTING, resolved differently, because they are different things:

  RULE settings   go through the matrix to a TIER, and the profile's table turns
                  that tier into per-rule dials. A tier is a posture.
  DIRECT settings resolve by plain most-specific-wins across the same six
                  layers, no tier involved. A model is a choice, not a posture.

Keeping them apart is what stops a profile's tier table having to name a model,
which would reintroduce exactly the hardcoded-model drift item 6 exists to stop.
"""
import json
import sqlite3

from . import db_next

# Most specific first. This IS the precedence order; nothing else encodes it.
#
# `profile_file` is the seventh and least specific: a PROFILE'S OWN SHIPPED
# DEFAULTS, read from its JSON. The stored `profile` layer sits above it because
# that is where an override HE TYPED goes - so clearing an override hands the
# dial back to the profile rather than to nothing, and a profile can ship a
# value without that value being indistinguishable from an edit.
LAYERS = ("run", "entity", "model", "task", "backend", "profile",
          "profile_file")
STORED_LAYERS = ("entity", "model", "task", "backend", "profile")

# Ordered by how much mechanical scaffolding they apply, so a FLOOR is a
# simple comparison. Freeform leans on the model; Strict leans on Python.
TIERS = ("freeform", "medium", "strict")
TIER_RANK = {t: i for i, t in enumerate(TIERS)}

# Settings that are a CHOICE rather than a posture. Everything not listed here
# comes from the profile's table for the resolved tier.
# `granularity` moved here from the tier table on 2026-08-30, his ruling.
# It was welded to tier, and `extract` is floored at strict, so EVERY profile
# ran extraction at one output kind per call - Quick and Exacting alike. That
# turned out to make the record WORSE, not stricter: a call asked only for
# relationships has nowhere to put a fact, so it puts it there. One real
# chapter produced 41 events, three relationships whose notes were facts, and
# no facts at all.
#
# The floor still clamps TIER, and tier still decides the guarantees that
# matter - the quote gate, the confidence regime, repair. How many kinds ride
# in one call is a separate axis, and it belongs to the profile.
# `token` WAS HERE AND IS NOT ANY MORE (2026-09-05), for the reason
# `paid_guards` and `repair` left the tier table: every profile stated it, the
# first-run budget question wrote it to all nine, Settings rendered it - and
# not one line of code ever read it. What the budget answer actually buys is
# the five batch dials it pins beside it, and those are real.
DIRECT = ("model", "length", "call_depth", "oversight", "review_gate",
          "granularity", "disambiguate", "entity_windows", "fact_wording",
          "facts_alone", "entity_check", "citation_check", "merge_check",
          # The two passes that buy COVERAGE with time - see extract. Direct
          # rather than tier-carried for the same reason as the rest of this
          # list: `extract` floors at `strict`, so anything the tier carries
          # is identical at every profile and cannot express a trade.
          "second_pass", "entity_sweep", "citation_cap", "thread_cap",
          "words_per_thread",
          "sweep_cap", "thread_check", "type_check",
          "book_pass",
          # Added 2026-08-31, his ruling on the old-scan parity pass: whether
          # the scan itself collects in-world dates, whether a revised chapter
          # is re-read whole or only where it changed, and how far the
          # end-of-run mechanical cleanup goes.
          "event_dates", "rescan_excerpt", "cleanup", "weak_facts",
          "thread_close", "thread_apply",
          # 2026-09-01, the audit of where a linguistic test had come to rule
          # instead of nominate. All five are choices about how far the model
          # gets to reach, so they are DIRECT for the same reason as the rest
          # of this list.
          "anchor_lexical", "anchor_model", "lore_reach", "thread_split",
          "thread_words", "payoff_reach",
          # 2026-09-04, the thread handover. Four more choices about how far
          # the model reaches on a plot question: whether a close is READ
          # before it lands, how far past the planting the evidence leans,
          # whether the book is searched BEFORE the question for an answer
          # the reader missed, and whether a shape the door would refuse is
          # put to the model instead.
          "payoff_verify", "payoff_soon", "payoff_before", "thread_shape",
          # THE SECOND LOOK (2026-08-31): a pass that judges what a scan
          # produced instead of adding to it. All three are DIRECT because
          # they are choices, not postures, and all three are overridable at
          # launch the same way a scan's oversight is.
          "second_look_jobs", "second_look_apply", "second_look_scope",
          # 2026-09-02, P0 of the manuscript-to-wiki plan: how many items
          # share a call, whether a call may think, and whether an empty
          # answer is re-asked - choices a profile makes and a run may
          # override, and a per-process backend may default.
          # `payoff_batch` joined 2026-09-04, his ruling: how many payoff
          # questions share one end-of-run call is a profile option, the
          # same axis as the other two batch dials.
          # `verify_batch` joined 2026-09-04, his item 3: an article at
          # `checked` depth spends one verification call PER SECTION, and it
          # was the one article cost the batching axis did not reach.
          "citation_batch", "sweep_batch", "payoff_batch", "verify_batch",
          "think", "empty_reask", "citation_width",
          # 2026-09-04, the durability check: whether a fact that reads like
          # a MOMENT ("Utarou is naked") is put to the model, and what a
          # `momentary` verdict does - hold for his eye, or refile as the
          # event it is. DIRECT like every other check, and for the same
          # reason: extract floors at strict, so the tier cannot express it.
          # `durability_batch` is the question's own batching axis, exactly
          # as its five siblings above.
          "fact_durability", "durability_batch",
          # 2026-09-02, P2b: whether the model rules on the names the census
          # could not settle, and the two lines the mechanics rule at. All
          # three are choices about reach and cost - no setting of them can
          # put an unbacked claim on the record, because the census writes no
          # claim at all.
          "census_rule", "census_uses", "census_cap",
          # 2026-09-02, his correction: the FLOOR is what a profile actually
          # chooses. Between it and the cap a name is nominated to the model
          # rather than dropped, which is how "things that fail the machine
          # test still get a chance on max" is expressed as a number.
          "census_floor", "census_batch",
          # P2c: who a bare situational nickname means in one line.
          # `ask` puts the lines the cues cannot settle to the model,
          # `nearest` takes the nearest full name, `off` records the use
          # with no owner. It writes `alias_uses` and nothing else.
          "alias_owner",
          # P4b: who a claim is attributed to. `model` puts `said_by` on the
          # facts ask and lets the model override the mechanical reading;
          # `mechanical` reads the sentence for free; `off` records nothing.
          "fact_voice",
          # P5: is this question already answered by the record? A
          # thread is a question the story RAISES and has NOT
          # answered, so `ask` puts the candidate facts to the model,
          # `mechanical` acts on a strong match alone, `off` admits
          # every question as open the way it always did.
          "thread_answered",
          # P5: the groups pass at the end of a run. `queue` proposes,
          # `auto` applies as it proposes (his ruling on question 10 -
          # like threads, per profile), `off` leaves the mechanical
          # groups exactly as `grouping.py` built them.
          "groups_pass")

# What a tier means, per rule. This is the profile's table - phase 9 makes it
# editable and per-profile; until then one shipped default stands in, and it is
# the only place tier turns into behaviour.
#
# TEMPORARY, like every other number in this rebuild.
#
# `paid_guards` AND `repair` WERE HERE AND ARE NOT ANY MORE (2026-09-05).
# Both were resolved on every call, stored in every `call_resolutions` row and
# rendered on Settings, and NEITHER WAS READ BY ANY CODE. `repair` offered
# off | warn | fix | ask and the reject ladder always repaired regardless, so
# Freeform's `warn` warned nobody; `paid_guards` named a distinction between a
# guard that may ask and one that must decide mechanically, and the guards
# make that choice from their own dials instead.
#
# `test_dials` already states the rule they broke - "a control that reaches
# nothing is worse than no control: it tells a writer the app can do something
# it cannot" - and enforced it only in the direction of a dial with no
# DECLARATION. The assert below it now closes the other direction.
TIER_TABLE = {
    "strict": {
        "known_facts": "digest",
        # An unverifiable citation never enters the record.
        "quote_gate": "reject",    # reject | hold | admit
        "confidence_regime": "python+selfreport",
    },
    "medium": {
        "known_facts": "digest",
        # It enters, provisional and low-scoring, and waits in the queue.
        "quote_gate": "hold",
        "confidence_regime": "python+selfreport",
    },
    "freeform": {
        "known_facts": "full",
        # It enters and counts, marked. The thinnest guarantee, deliberately.
        "quote_gate": "admit",
        # Freeform trusts the model to score its own work - which is what
        # Freeform means. A Fast PROFILE overrides this to plain "python",
        # because he ruled Fast should not even ask for a self-report.
        "confidence_regime": "model",
    },
}

DEFAULTS = {
    "model": "", "length": "standard", "call_depth": "quick",
    "oversight": "medium", "review_gate": "off",
    "tier": "medium",
    # Entities are always their own first call, so 4 means "everything else in
    # ONE call" - as close to the old pipeline's single request as the
    # entities-first rule allows, and the setting that lets the model sort
    # material BETWEEN the kinds instead of forcing it into whichever bucket
    # is on offer. Lower it only for a model that cannot hold a combined
    # schema; the cost of doing so is the bleed described above.
    "granularity": 4,
    # Items per call (0 = all), thinking (off | judgements | all), and the
    # empty-answer re-ask (off | once). See extract and call.think_for.
    # `payoff_batch` is the payoff pass's own: 1 keeps one question per
    # call, which is the shape the pass was built with; 0 puts every
    # question in one call, which is what a call-limited backend wants.
    # `verify_batch` is the article verifier's own, and 1 for the same
    # reason: one section per call is the shape it was built with, and one
    # job per call is what a 24B judges best. 0 reads every section at once.
    "citation_batch": 1, "sweep_batch": 1, "payoff_batch": 1,
    "verify_batch": 1, "durability_batch": 1, "think": "off",
    # HOW WIDE THE CITATION CHECK'S CHOICE IS. Five is what both call sites
    # hardcoded; a profile that pays for a reading of every claim can offer
    # the reading more than a lexical ranker's top five to read.
    "citation_width": 5,
    "empty_reask": "once",
    # THE CENSUS (P2b). The COUNT is not a dial - it is free, it writes
    # nothing anything reads as evidence, and his ruling was that it runs on
    # every profile. What a profile buys is whether the MODEL rules the names
    # the count would not call, and where the count draws its two lines.
    # `off` by default, so a profile that says nothing spends nothing; three
    # uses and 80% capitalised are his starting numbers.
    "census_rule": "off", "census_uses": 3, "census_cap": 0.8,
    # The floor defaults EQUAL to the cap: a profile that says nothing
    # nominates nothing extra and spends nothing extra, which is the same
    # bargain `census_rule: off` makes beside it.
    "census_floor": 0.8, "census_batch": 20,
    # `nearest` by default: free, and it is right far more often than
    # not. `off` is for a profile that does not want the rows at all.
    "alias_owner": "nearest",
    # Free by default: reading the sentence costs nothing and is right
    # most of the time. `model` buys output tokens on every fact.
    "fact_voice": "mechanical",
    # Free by default: the comparison is a sketch against facts the
    # record already holds, and it only ACTS on a match well above
    # the bar it nominates at.
    "thread_answered": "mechanical",
    # It costs one call per world, not per group, so it is on by
    # default and proposes rather than acting.
    "groups_pass": "queue",
    # `must_restate` | `verbatim_ok`. A fact should be a STATEMENT about its
    # subject, not a sentence of the manuscript copied out - and the anchor
    # gate cannot tell the difference, because a copy anchors perfectly. His
    # ruling: medium and above must restate; a cheap run may keep the copies
    # as an accepted trade.
    "fact_wording": "must_restate",
    # OFF by default: each costs a call per chapter (the sweep, several), and
    # they exist to be turned on by a profile that has decided time is the
    # cheap thing. Measured need is in `extract.second_pass`.
    "second_pass": "off",
    "entity_sweep": "off",
    # How many claims in one chapter may buy a citation question. Ten is a
    # bound for an ordinary run; a coverage profile raises it because its
    # extra findings are exactly the ones that would fall past it. 0 means no
    # bound at all - the same vocabulary `sweep_cap` already uses, and what
    # `citation_check: full` needs, since that asks about every claim by
    # design rather than only the ones the mechanics could not place.
    "citation_cap": 10,
    # Plot questions one chapter may plant. Two stops a model inventing one
    # per paragraph; a coverage profile raises it.
    "thread_cap": 2,
    # ONE THREAD PER THIS MANY WORDS (his ruling, 2026-09-04). The cap a
    # chapter actually gets is its length divided by this, floored at one and
    # capped by `thread_cap` - so length decides and the profile keeps a
    # ceiling.
    "words_per_thread": 500,
    # How many barren entities one chapter may buy a question for. 0 means
    # no bound, which is what a coverage profile wants: the set is the
    # entities that earned NOTHING anywhere, and it shrinks as it works.
    "sweep_cap": 12,
    # The end-of-run pass that asks which threads the book paid off.
    # v0.3.0 asked this and the rebuild stopped; `threadcheck` was written
    # for it, tested, and called by nothing until 2026-08-31.
    "thread_check": "off",
    # Ask what KIND of thing each new entity is. 86 of 144 entities on his
    # first complete run came back `concept` - 60%, with King Oldsman among
    # them and a cave typed `character` - so `concept` had become the bucket
    # for "unsure" and every guard that could key on type was worthless.
    "type_check": "off",
    # One pass over the WHOLE text after the chapters, for names the book
    # uses steadily and no chapter is ever about. Nugenesis appears three
    # times in 48 chapters and so cleared no per-chapter threshold at all.
    "book_pass": "off",
    # Facts get a call of their own. One more call per chapter, and the only
    # arrangement in which the model reliably produces any - see extract.SOLO.
    "facts_alone": "on",
    # Whether a doubtful entity gets a semantic opinion before it is turned
    # away. Off on the cheap profiles: one more call a chapter.
    "entity_check": "on",
    # WHETHER A NAME MAY BE FOLDED INTO ANOTHER, and on what evidence.
    # `evidence` | `ask` | `off`.
    #
    #   evidence   the check is asked, and shown what the record and the
    #              chapter already say about both names
    #   ask        the check is asked, names only
    #   off        a containment is never folded. Plurals still are - they are
    #              mechanical, cost nothing, and are not a guess
    #
    # ACCURACY FIRST: the default is the fullest version, and the cheap
    # profiles reduce it. This was `entity_check` until 2026-08-31, where off
    # meant "fold every proposal unasked" - the opposite of what the same dial
    # meant twenty lines earlier, and the reason `Barney` was folded into his
    # infant son on Everything, the most accurate profile there is.
    #
    # DIRECT rather than tier-carried, for the reason the whole list above is:
    # `extract` floors at strict, so a tier-carried rule would be identical on
    # every profile and could not express the trade at all.
    "merge_check": "evidence",
    # Whether a claim the mechanics cannot anchor gets a semantic opinion
    # before it is turned away. Off on the cheap profiles.
    "citation_check": "on",
    # Whether the prompt carries a disambiguation block for names shared by
    # several entities, and the debut/retirement windows. Both cost prompt
    # tokens and buy precision on a big cast.
    "disambiguate": "on",
    # NARROWED, not retired. The DISAMBIGUATION block renders at every level
    # from 2026-08-31, his ruling, and the windows themselves are always
    # computed because that block reads them. What this still gates is the
    # ROSTER LINE's own "not yet in the story" label - `extract.build_prompt`
    # reads it, so a profile setting it off does change the prompt.
    "entity_windows": "on",
    # WHETHER THE SCAN ITSELF ASKS FOR IN-WORLD DATES. Off keeps v0.3.0's
    # arrangement - a dedicated timeline pass is the only thing that asks
    # about time. On collects the marker while the chapter is being read,
    # which is the only way a flashback is ever caught in its own scene.
    # PLACEHOLDER DEFAULT, his to set with the rest of the profile table.
    "event_dates": "off",
    # A REVISED chapter: re-read whole (off) or only where the text moved
    # (on). Accuracy first, so whole is the default and the saving is the
    # reduction. Requires the citations to be rebased first - see `scan`.
    "rescan_excerpt": "off",
    # How far the end-of-run mechanical cleanup goes:
    # `rels` | `route` | `aliases` | `full`. Each level is a superset of the
    # one before, none of them spends a call, and `rels` runs whatever the
    # value says - relationship consolidation is universal, his ruling.
    "cleanup": "rels",
    # `refuse` | `hold`. Whether three of the fact door's refusals - a claim
    # with no citation, a welded or over-long one, and one attributed outside
    # its entity's active life - become rows in the QUEUE instead. His ruling
    # of 2026-08-31 for Everything: "never denies any fact, but just keeps
    # 0.49 and below in the queue to be tested by a human eye". A waived row
    # carries its reason in `facts.waived` and can never promote itself.
    #
    # DEFAULT `refuse`, because holding is only honest on a profile whose
    # queue he actually works: on a hands-off profile it would fill the record
    # with rows nobody rules on.
    "weak_facts": "refuse",
    # HOW A THREAD GETS CLOSED: `off` | `chapter` | `pass` | `both`.
    #
    #   chapter  the scan's threads call lists the open threads WITH IDS and
    #            asks which this chapter pays off. Free - no extra call - and
    #            it catches a payoff while the chapter is in front of it
    #   pass     an end-of-run question per open thread, shown the LATER
    #            sentences Python found for it. One call per candidate thread,
    #            and the only half that can see a payoff chapters away
    #   both     his ruling for Everything
    #
    # Either way it PROPOSES. A wrong close says a plot point finished when it
    # did not, and unlike a wrong fact nothing downstream would question it.
    "thread_close": "off",
    # WHO RULES ON A THREAD FINDING: `queue` | `auto`. His ruling of
    # 2026-08-31 for Everything - *"thread marks auto accepted on max mode,
    # with the LLM making the judgement call"* - and ALL FOUR actions, the
    # close, the sharpen, the merge and the retirement.
    #
    # `auto` goes through `authority.resolve` exactly as a click does, so the
    # accepted proposal remains as the account of what the model decided
    # alone. Nothing is deleted by any of them: `invalid` and `merge` retire a
    # row to `obsolete`, which keeps the evidence.
    #
    # DEFAULT `queue`, because a thread is the one kind nothing downstream
    # ever questions - a wrong close says a plot point finished and no later
    # pass would notice.
    "thread_apply": "queue",
    # WHICH JOBS THE SECOND LOOK RUNS: `all`, or a comma-separated subset of
    # threads, facts, entities, links. His ruling: max does everything, Quick
    # does the entity junk only.
    "second_look_jobs": "entities",
    # WHAT IT MAY DO UNASKED: `queue` | `reversible` | `all`. His ruling in
    # one line - *"Max should apply the reversible and queue the destructive.
    # Quick should destroy everything."* `reversible` is retype, sharpen,
    # close, retire-to-obsolete, alias fold and duplicate hint: every one of
    # them keeps the row and can be put back. `all` adds deletion and entity
    # merges, which cannot.
    "second_look_apply": "queue",
    # WHAT IT RUNS OVER by default: `world` | `chapters` | `entities` |
    # `below_bar`. The launch screen overrides it; this is what the button
    # does when he presses it without choosing.
    "second_look_scope": "world",
    # WHAT A CITATION IS WORTH, by how it was established. Both are the
    # shipped `confidence.ANCHORED_BY` values, so a profile that says nothing
    # scores exactly as it did. See that table for why only these two.
    "anchor_lexical": 1.0,
    "anchor_model": 0.80,
    # WHETHER A LORE SUBJECT THE SHAPE TEST DOUBTS IS ASKED ABOUT OR DROPPED:
    # `strict` | `ask`.
    #
    # `lore_subject` reads the thing a general rule is ABOUT off the front of
    # a claim, and it is conservative on purpose - at most three words, no
    # pronoun, no article, nothing naming the manuscript itself. Everything it
    # turns down returns an empty subject, and a fact with no subject is
    # refused at the door as "no entity named", because `facts.entity_id` is
    # NOT NULL and there is nothing to hang it on.
    #
    # So a WORD COUNT was deleting facts the model had committed to, and on
    # `max` - whose card reads "No fact is turned away" - it was doing it
    # silently. `ask` sends the shape it doubted to the entity check as a
    # nomination with its reason, which is the shape everything else here
    # already has. `strict` keeps the drop, because admitting these unchecked
    # on a profile that does not buy the check would mint junk.
    "lore_reach": "strict",
    # WHETHER BOTH HALVES OF A COMPOUND THREAD ARE KEPT: `first` | `both`.
    # `split_question` cuts "...AND HOW WILL Hope react" at the join and
    # throws the second half away, on the reasoning that a real thread is
    # raised again next chapter. On a coverage profile that is the one thing
    # it must not assume. `both` proposes each half; the cap and the
    # cross-chapter dedup then rule on them exactly as on any other thread.
    "thread_split": "first",
    # HOW LONG A THREAD MAY BE, in words. A question is not a plot summary,
    # and 25 is right for an ordinary run - but it was a constant refusing
    # the model's work at every profile with nothing able to say otherwise.
    "thread_words": 25,
    # WHETHER A THREAD WITH NO MECHANICAL CANDIDATES IS STILL ASKED ABOUT:
    # `candidates` | `always`. `payoff_candidates` shortlists later chapters
    # by shared wording or by the entities the thread names; a payoff worded
    # differently, about no named entity, produces NOTHING and the thread is
    # declared still-open without a call. `always` falls back to the later
    # chapters' recorded events, which is where a payoff usually is.
    "payoff_reach": "candidates",
    # IS A CLOSE READ BEFORE IT LANDS: `on` | `off`. Measured on his eight
    # closes (five right, three wrong): the lexical overlap of answer and
    # line scored the WORST one 1.00, because the answer quoted the line
    # exactly - the line simply did not answer the question. So the check
    # has to be a reading: one small call per proposed close, given only the
    # line and the answer. Closes are rare - eight on a 48-chapter run - so
    # this is eight calls, and a profile that pays for accuracy pays them.
    "payoff_verify": "off",
    # HOW MANY CHAPTERS ON A READER USUALLY GETS THEIR ANSWER. A decay, not
    # a cutoff: evidence this far past the planting is worth half what a
    # chapter immediately after is, so a late chapter has to be twice as
    # relevant to displace an early one. Measured on his eight closes: the
    # five right ones were 0 to 6 chapters apart and two of the three wrong
    # ones were 14 and 31, so on that book distance goes with error. A book
    # of long arcs widens it; 0 turns the decay off.
    "payoff_soon": 6,
    # LOOK BEFORE THE QUESTION WHEN NOTHING AFTER IT ANSWERS: `on` | `off`.
    # The payoff reads only what comes after the planting, which is right -
    # a question cannot be answered before it is asked - and it means a
    # question the book had ALREADY settled, which the door's answered check
    # missed, stays open for ever. On, the earlier text is read as a second
    # question, and a close found there says so rather than claiming a
    # payoff. A second call per still-open thread, so it is bought.
    "payoff_before": "off",
    # WHAT A FACT THAT READS LIKE A MOMENT GETS: `off` | `hold` | `refile`.
    #
    # Mechanical cues (`nlp.durability_cues`, plus a claim echoing one of the
    # chapter's own events) NOMINATE; one small batched question rules
    # `lasting` or `momentary`. `hold` keeps a momentary claim in the queue
    # with its reason, the way `weak_facts` holds; `refile` files it as the
    # event it is, citation and all. With no verdict - dial off, or the model
    # unavailable - the claim enters exactly as it always did: a cue is never
    # a verdict, and an unavailable check is an absent check.
    #
    # DEFAULT `off` for the same reason `weak_facts` defaults `refuse`: the
    # check costs a call, and holding is only honest on a profile whose queue
    # he actually works.
    "fact_durability": "off",
    # WHAT THE DOOR DOES WITH A QUESTION SHAPED LIKE AN INTERPRETATION:
    # `refuse` | `ask`. The six-word test removed 170 of 204 junk questions
    # on his record and is kept; what a profile buys is whether the test is
    # the VERDICT or a nomination the model rules on - one small question a
    # chapter, only where the chapter produced such a candidate.
    "thread_shape": "refuse",
}


class UnassignedTask(Exception):
    """A call nobody assigned a strength to is a call nobody chose a model for.

    Raised rather than defaulted: the six-undeclared-tasks bug survived for as
    long as it did precisely because an unknown task quietly fell back to
    something. His ruling - refuse the call, name the task, and let the rest of
    the run carry on.
    """


class Resolution:
    """What one call resolved to, and which layer won each dial.

    IT CARRIES THE SCOPES IT WAS RESOLVED UNDER, so a caller holding one can
    ask for a SIBLING - the same scopes, a different task - without having to
    thread the profile and the run down beside it. That is what `sibling()`
    is for, and why `call.ask` can correct a resolution handed to it for the
    wrong task.
    """

    def __init__(self, task: str, tier: str, dials: dict, won: dict,
                 floor: str, blast: str, scopes: dict | None = None):
        self.task, self.tier, self.dials = task, tier, dials
        self.won, self.floor, self.blast = won, floor, blast
        self.scopes = dict(scopes or {})
        self._siblings: dict = {}

    def sibling(self, con: sqlite3.Connection, task: str) -> "Resolution":
        """This run's resolution for ANOTHER task, under the same scopes.

        CACHED, deliberately: a scan resolves once and reuses that answer for
        every chapter, so resolving a sibling per call would both cost a
        handful of queries 1,000 times over and change when a mid-run dial
        edit takes effect. One resolve per task per run keeps today's
        behaviour and fixes what was wrong with it.

        An unregistered sibling task returns THIS resolution rather than
        raising: correcting a trail must never be what kills a call.
        """
        if task == self.task:
            return self
        if task not in self._siblings:
            try:
                self._siblings[task] = resolve(con, task, **self.scopes)
            except UnassignedTask:
                self._siblings[task] = self
        return self._siblings[task]

    def __getitem__(self, name):
        return self.dials[name]

    def get(self, name, default=None):
        return self.dials.get(name, default)

    @property
    def profile(self) -> str:
        """The profile this call was resolved UNDER - a scope, not a dial.

        FOUND ON RUN 2 (2026-09-06): every fact of his first full Cydonia
        run says `profile: ''`, and so does every one of its 1,661
        `call_resolutions` rows, because the stamp sites read
        `res.get("profile")` - a DIAL named profile, which does not exist -
        while the name lives in the scopes the resolution was made under.
        It is not bookkeeping: `confidence` resolves its per-profile anchor
        weights from the row's own profile column, so a blank stamp scores
        every rescore under the default weights whatever he paid for.
        """
        return str(self.scopes.get("profile") or "")

    def explain(self) -> str:
        out = [f"  task {self.task}  ({self.blast})",
               f"  tier {self.tier}"
               + (f"   [floor {self.floor} from task]"
                  if self.floor and TIER_RANK[self.floor] >= TIER_RANK[self.tier]
                  else "")]
        for name in sorted(self.dials):
            src = self.won.get(name, "default")
            out.append(f"    {name:<14} {str(self.dials[name]):<12} <- {src}")
        return "\n".join(out)

    def as_json(self) -> str:
        return json.dumps({"tier": self.tier, "dials": self.dials,
                           "won": self.won}, sort_keys=True)


# --------------------------------------------------------------------------
# Reading the layers
# --------------------------------------------------------------------------
def set_dial(con: sqlite3.Connection, layer: str, scope, name: str,
             value) -> None:
    con.execute(
        "INSERT INTO dials (layer, scope, name, value) VALUES (?,?,?,?) "
        "ON CONFLICT(layer, scope, name) DO UPDATE SET value=excluded.value",
        (layer, str(scope), name, str(value)))
    con.commit()
    if name in ("anchor_lexical", "anchor_model"):
        # THE ONE DIAL WITH A CACHE BEHIND IT. `confidence` resolves these per
        # PROFILE and holds the answer, because `rescore` asks the same
        # question of thousands of rows - so an edit here has to say so, or
        # the number he just typed does not take until the next restart.
        from . import confidence
        confidence.forget_anchor_weights()


def clear_dial(con: sqlite3.Connection, layer: str, scope, name: str) -> None:
    """Remove one stored override, handing the dial back to the layer below.

    Clearing is not writing a default: a deleted row lets the profile's own
    file answer again, which is the distinction `dials.clean` documents and
    the first-run budget needs - "somewhere in between" must not pin the
    batch dials on a profile whose whole identity is batching.
    """
    con.execute("DELETE FROM dials WHERE layer=? AND scope=? AND name=?",
                (layer, str(scope), name))
    con.commit()
    if name in ("anchor_lexical", "anchor_model"):
        from . import confidence
        confidence.forget_anchor_weights()


def stored_dials(con: sqlite3.Connection, layer: str, scope) -> dict:
    """Every override stored at one layer and scope, as {name: value}.

    PUBLIC since 2026-09-05, because three callers were already reaching for
    `_stored` through the underscore - the calls screen, the dials screen and
    now the profile fork. A name with an underscore that three modules import
    is not private, it is undocumented.
    """
    if scope in (None, ""):
        return {}
    return {r["name"]: r["value"] for r in con.execute(
        "SELECT name, value FROM dials WHERE layer=? AND scope=?",
        (layer, str(scope)))}


# The old private name, kept so nothing in flight breaks on it.
_stored = stored_dials


def _coerce(name: str, value):
    if name in ("disambiguate", "entity_windows", "event_dates",
                "rescan_excerpt"):
        return "on" if str(value).lower() in ("1", "true", "on", "yes") else "off"
    if name == "granularity":
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    # THE TWO ANCHORING WEIGHTS ARE NUMBERS, and they arrive as text from the
    # `dials` table like everything else. A malformed one falls back to None
    # rather than to a number nobody chose - `confidence.anchor_weights` then
    # keeps the shipped value, which is the safe direction: a typo in a
    # setting must not silently rescore the record.
    if name in ("anchor_lexical", "anchor_model"):
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return None
    # ALL FIVE. `verify_batch` was missing here until 2026-09-05, so a stored
    # "0" resolved as the STRING "0" - truthy, and not a number anything
    # could compare. It survived only because `runner._profile_article_dials`
    # does its own int() on the way past.
    if name in ("citation_batch", "sweep_batch", "payoff_batch",
                "verify_batch", "durability_batch"):
        if str(value).strip().lower() == "all":
            return 0
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 1
    if name == "review_gate":
        return str(value).lower() in ("1", "true", "on", "yes")
    return value


def layered(con: sqlite3.Connection, name: str, *, run: dict | None = None,
            entity_id: int | None = None, model: str = "", backend: str = "",
            profile: str = "", task: str = ""):
    """The most specific stored value for one setting, and the layer that held
    it. `(None, None)` when no layer sets it.

    This is `resolve()`'s precedence walk, exposed on its own for settings that
    are a property of a RUN rather than of a call - oversight and its four
    dials, the review gate. They have no tier and no task strength, and making
    them borrow some call's task row just to be read would be a lie about where
    they come from. The ORDER still lives only here, which is the point.
    """
    sources = _sources(con, run, entity_id, model, backend, profile, task)
    for layer in LAYERS:
        if name in sources[layer]:
            return sources[layer][name], layer
    return None, None


def _sources(con, run, entity_id, model, backend, profile, task) -> dict:
    """One dict per layer, built once. The `profile_file` layer is loaded
    lazily so `matrix` does not import `profiles` at module scope - profiles
    reads no matrix, but the pair is one import cycle away from each other and
    a lazy call costs nothing at this size."""
    from . import profiles as _profiles
    return {
        "run": {k: v for k, v in (run or {}).items() if v is not None},
        "entity": _stored(con, "entity", entity_id),
        "model": _stored(con, "model", model),
        "task": _stored(con, "task", task),
        "backend": _stored(con, "backend", backend),
        "profile": _stored(con, "profile", profile),
        "profile_file": _profiles.dials_of(profile) if profile else {},
    }


def task_row(con: sqlite3.Connection, task: str):
    """This task's strength row, seeding it from `CALLS` if it is declared
    there and the table has not been seeded yet.

    THE REFUSAL IS ABOUT DECLARATION, NOT ABOUT A ROW (2026-09-05). A call
    nobody categorised is a call nobody chose a model for, and it must refuse
    - that is what makes the six-undeclared-tasks bug unrepresentable. But
    the categorisation lives in `CALLS`, in code; `task_strengths` is where
    it is MATERIALISED so phase 11 can tune the floors. A task that is
    declared and merely unseeded is not an uncategorised call, and refusing
    it answers a question nobody asked.

    IT MATTERED THE MOMENT EVERY CALL CAME THROUGH THIS DOOR. `app.py` seeds
    at startup inside a try/except so a failure logs rather than killing the
    boot - which used to cost the rebuild's six calls and now would cost
    every call in the app, article generation included. A library import,
    a test, or a boot whose seed failed all reached the same cliff.

    `seed_calls` is ON CONFLICT DO NOTHING, so this can never overwrite a
    floor somebody has tuned, and an UNDECLARED task still finds nothing and
    still refuses.
    """
    row = con.execute("SELECT * FROM task_strengths WHERE task=?",
                      (task,)).fetchone()
    if row is None and task in _DECLARED:
        try:
            seed_calls(con)
        except Exception:                                     # noqa: BLE001
            return None      # refuse as before rather than raise something else
        row = con.execute("SELECT * FROM task_strengths WHERE task=?",
                          (task,)).fetchone()
    return row


# --------------------------------------------------------------------------
# Resolving
# --------------------------------------------------------------------------
def resolve(con: sqlite3.Connection, task: str, *, run: dict | None = None,
            entity_id: int | None = None, model: str = "",
            backend: str = "", profile: str = "") -> Resolution:
    """What this call runs as. Raises UnassignedTask if nobody assigned it.

    The precedence walk is deliberately literal: layers in order, first one
    holding a value wins, and the layer that won is recorded beside the value.
    Six layers make "why did this happen" an inevitable question, and the only
    honest answer is a stored trail.
    """
    row = task_row(con, task)
    if row is None:
        raise UnassignedTask(
            f"task {task!r} has no strength assigned - register it in "
            "task_strengths (blast radius + tier floor) before it can run")

    sources = _sources(con, run, entity_id, model, backend, profile, task)

    def first(name):
        for layer in LAYERS:
            if name in sources[layer]:
                return _coerce(name, sources[layer][name]), layer
        return None, None

    won: dict[str, str] = {}
    dials: dict = {}

    # 1. TIER, through the matrix - then clamped up by the task's floor.
    tier, layer = first("tier")
    if tier not in TIERS:
        tier, layer = DEFAULTS["tier"], None
    floor = row["strength"]
    if TIER_RANK[floor] > TIER_RANK[tier]:
        # The task floor wins. A destructive call does not get loosened by a
        # mood; only a MORE specific layer than `task` may raise it further.
        tier, layer = floor, "task (floor)"
    dials["tier"] = tier
    won["tier"] = layer or "default"

    # 2. RULE dials come from the profile's table for that tier - but a more
    #    specific layer may still override an individual rule.
    for name, value in TIER_TABLE[tier].items():
        override, layer = first(name)
        if override is not None:
            dials[name], won[name] = _coerce(name, override), layer
        else:
            dials[name], won[name] = value, f"tier:{tier}"

    # 3. DIRECT settings - plain most-specific-wins, no tier involved.
    for name in DIRECT:
        value, layer = first(name)
        if value is None:
            dials[name], won[name] = DEFAULTS[name], "default"
        else:
            dials[name], won[name] = _coerce(name, value), layer

    # The model you are resolving FOR is the model in play, unless some layer
    # deliberately routed this task elsewhere. Without this, `model` names two
    # different things - the SCOPE whose dials were read, and the VALUE to call
    # with - and callers silently recorded an empty model on every row they
    # wrote.
    if model and won["model"] == "default":
        dials["model"], won["model"] = model, "resolving for"


    return Resolution(task, tier, dials, won, floor, row["blast"],
                      scopes={"run": run, "entity_id": entity_id,
                              "model": model, "backend": backend,
                              "profile": profile})


def preview(con: sqlite3.Connection, tasks, **kw) -> list[Resolution]:
    """What a whole run will resolve to, BEFORE a minute of GPU time is spent.

    This is the mitigation he chose in place of a fairness rule: most-specific
    wins, and nothing warns you, so the warning happens up front instead.
    An unassigned task surfaces here rather than an hour in.
    """
    out = []
    for task in tasks:
        try:
            out.append(resolve(con, task, **kw))
        except UnassignedTask as e:
            out.append(e)
    return out


def record(con: sqlite3.Connection, res: Resolution, *, run_id: int | None = None,
           model: str = "", profile: str = "", guards: str = "",
           log_name: str = "") -> None:
    """Store what a call resolved to. The second half of answering "why".

    The profile defaults to the RESOLUTION'S OWN scope: no caller ever
    passed the parameter, so run 2's whole trail said `profile: ''` while
    the run demonstrably resolved under Everything.
    """
    won = ",".join(f"{k}={v}" for k, v in sorted(res.won.items()))
    con.execute(
        "INSERT INTO call_resolutions (run_id, task, model, tier, profile, "
        "winning_layer, dials_json, guards_fired, log_name, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (run_id, res.task, model or res.get("model", ""), res.tier,
         profile or getattr(res, "profile", "") or "",
         won, res.as_json(), guards, log_name, db_next.now()))
    con.commit()


# --------------------------------------------------------------------------
# The per-call table
# --------------------------------------------------------------------------
# The 21 calls of the rebuild, by what they can corrupt.
#
# BLAST RADIUS IS A FACT about a call - verifiable by reading what it writes.
# THE TIER FLOOR IS A JUDGEMENT, and every one of them is TEMPORARY: phase 11
# measures them against Lab runs and he approves them there.
#
# A floor is a MINIMUM, not a setting. It only decides what happens when a
# looser profile is chosen; a Strict profile runs everything at strict anyway.
# And it does not gate the guarantees that matter most - the citations UNIQUE,
# quote verification and S/P/O matching are mechanical and run at EVERY tier -
# so a lower floor buys fewer, fatter calls rather than weaker protection.
#
# `thread-check` at medium is the weakest justification here: it writes nothing
# but proposals, so by blast radius it belongs at freeform. Left as medium
# because its job is catching bad threads and freeform hands it the whole table
# at once. Open, and cheap to change.
#
# A call absent from this table refuses to run - which is what makes the
# six-undeclared-tasks bug unrepresentable rather than merely fixed.
CALLS = [
    # task,                blast,        floor,     note
    # STRICT, his ruling 2026-08-29, "for now, subject to change". It writes
    # everything - entities, aliases, facts, events, relationships, threads -
    # so a bad extract does not merely produce bad rows, it poisons every
    # downstream call that reads them. The cost is real and known: strict means
    # one output kind per call, so 7 calls a chapter rather than 3.
    ("extract",            "writes",     "strict",  "7 output kinds; the whole record"),
    ("ownership",          "destroys",   "strict",  "moves facts between entities"),
    ("dedup-judge",        "destroys",   "strict",  "merges facts; loses work"),
    ("consolidate-rels",   "destroys",   "strict",  "rewrites relationships"),
    ("clarify-fact",       "destroys",   "strict",  "rewrites statements; changes meaning"),
    ("consolidate-spinoff", "writes",    "medium",  "proposes new entities"),
    # ONE SMALL QUESTION, and only about names the mechanics already doubt.
    # His shape: mechanical candidates -> one small question -> mechanical
    # check -> Queue. It reads a handful of names and answers yes or no; it
    # never writes, never invents a name, and cannot return one it was not
    # asked about.
    ("entity-check",       "reads",      "medium",  "is this doubtful name a real entity"),
    # WHICH SENTENCE STATES THIS. Offered five candidates the mechanics
    # narrowed to; answers with one of them or none. Reads only.
    ("citation-check",     "reads",      "medium",  "which sentence backs this claim"),
    # IS THIS A LASTING TRUTH OR A MOMENT. Asked only about claims the cues
    # nominate, shown the claim and its cited sentence, answered one word
    # wide. Same shape and floor as the two checks above.
    ("durability-check",   "reads",      "medium",  "lasting truth, or a moment"),
    # WHAT IS THIS NAME. Twenty at a time, from a count Python already did,
    # answered four labels wide. It writes no entity and no fact - only the
    # census's own ruling column, which the door then reads. Same shape and
    # same floor as `entity-check`, which asks the same question one name at
    # a time and later in the run.
    ("census",             "reads",      "medium",  "entity, alias, title or word"),
    ("type-sweep",         "writes",     "medium",  "proposes entity retypes"),
    ("date-events",        "writes",     "medium",  "the story clock"),
    ("thread-check",       "writes",     "medium",  "proposals only; no blast radius"),
    ("continuity",         "writes",     "freeform", "writes flags only"),
    ("summaries",          "shapes",     "freeform", "entity summaries"),
    ("fact-rank",          "shapes",     "freeform", "ordering only"),
    ("scene-digest",       "shapes",     "freeform", "compression"),
    ("fact-digest",        "shapes",     "freeform", "compression"),
    ("outline",            "shapes",     "medium",  "section plan; Python repairs it"),
    ("page",               "shapes",     "medium",  "article prose"),
    ("group-page",         "shapes",     "medium",  "group prose"),
    ("section-verify",     "reads",      "freeform", "checks a section; writes nothing"),
    ("reader-model",       "shapes",     "freeform", "its own row"),
    ("ask",                "reads",      "freeform", "writes nothing"),
    ("speed-test",         "reads",      "freeform", "writes nothing"),
    # THE SEARCH TIERS, registered 2026-09-05. All four reached a model
    # through the legacy door and none of them was in this table, so none
    # could go through `call.ask` at all - a call absent from here refuses to
    # run, which is exactly the property that made registering them the first
    # step of moving them. Every one READS: Deep's three pick what to look at
    # and judge what was found, and the headline names an answer that has
    # already been written. Not one writes a row, which is why they sit at
    # freeform beside `ask` rather than above it.
    ("pick-facts",         "reads",      "freeform", "which facts to read"),
    ("find-chapters",      "reads",      "freeform", "where to look"),
    ("judge-passages",     "reads",      "freeform", "does this passage answer it"),
    ("headline",           "shapes",     "freeform", "names an answer; writes nothing"),
]


# Declared in code, which is what `task_row` checks before it seeds. Built
# from CALLS so the two cannot drift.
_DECLARED = frozenset(task for task, _b, _f, _n in CALLS)


def seed_calls(con: sqlite3.Connection) -> int:
    """Register the known calls. Idempotent, and it does NOT overwrite a floor
    someone has already tuned - phase 11 changes these, and a reseed must not
    quietly undo that."""
    n = 0
    for task, blast, floor, note in CALLS:
        cur = con.execute(
            "INSERT INTO task_strengths (task, blast, strength, notes) "
            "VALUES (?,?,?,?) ON CONFLICT(task) DO NOTHING",
            (task, blast, floor, note))
        n += cur.rowcount or 0
    con.commit()
    return n


# A PER-PROCESS BACKEND PAYS A START-UP FLOOR ON EVERY CALL - measured 6.7 s
# on the Claude CLI - so it batches by default whatever the profile says; a
# run may still override, and ON CONFLICT DO NOTHING means his own edits to
# these rows survive a restart. His ruling 2026-09-02.
#
# ALL FIVE BATCH DIALS, since 2026-09-05. It seeded three and the argument -
# a fresh process per call, 6.7 s of start-up before a token is generated -
# is a property of the BACKEND and says nothing about which question is being
# batched. `payoff_batch` and `verify_batch` were left out because they were
# built later, not because they are different, so a `claude_cli` run paid the
# floor once per payoff question and once per article SECTION.
BACKEND_DIALS = (
    ("claude_cli", "citation_batch", "6"),
    ("claude_cli", "sweep_batch", "0"),
    ("claude_cli", "durability_batch", "0"),
    ("claude_cli", "payoff_batch", "0"),
    ("claude_cli", "verify_batch", "0"),
)


def seed_backend_dials(con: sqlite3.Connection) -> int:
    n = 0
    for scope, name, value in BACKEND_DIALS:
        cur = con.execute(
            "INSERT INTO dials (layer, scope, name, value) VALUES "
            "('backend', ?, ?, ?) ON CONFLICT(layer, scope, name) DO NOTHING",
            (scope, name, value))
        n += cur.rowcount or 0
    con.commit()
    return n
