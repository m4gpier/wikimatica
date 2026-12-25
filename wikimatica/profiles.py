"""Profiles: the mood a run is in, as an object a writer owns.

His framing, and it is the one that matters: *"the three types of people I'm
designing for (or in other words, the three moods I might be in when working on
something)."* A profile is not a persona system and not a permissions model - it
is a named bundle of defaults, chosen because picking eleven dials individually
is not something anyone should have to do to read their own book.

BUILT ON THE THEME MECHANISM, not beside it (§9.6). Bundled definitions ship in
`wikimatica/profiles/`; the user's own live in `profiles/` at the project root,
gitignored exactly like `themes/`, and a user profile with a bundled id shadows
it. Editing a bundled profile forks it. Everything about that shape is already
proven by themes, and a second parallel mechanism would be a second thing to
keep working.

THE FILE IS THE PROFILE'S OWN DEFAULT, and the `dials` table is HIS EDIT of it.
That is why the matrix walks the stored `profile` layer BEFORE the file: an
override he typed beats the shipped value, and clearing the override hands the
dial back to the profile rather than to nothing. Copying a profile's dials into
the table on selection would have merged the two and made "reset this"
impossible to express.

WHAT A PROFILE OWES, his criterion carried from item 16c: a NAME a writer
understands with no glossary, a plain-language EXPLANATION, and its TRADEOFFS
stated openly - what you gain and what you give up. The star ratings are that
last part made comparable at a glance; they are the author's own summary of the
profile, DECLARED rather than derived, because a user-authored profile has to be
able to say what it is for.

A PROFILE CARRIES NO COLOUR. It had `accent`, then `shade`, and both are
gone: everything a profile draws takes `--accent` and `--paper` from the theme,
so the marks belong to whatever theme is on rather than sitting outside it. His
rule - *"we don't want any non-theme elements sneaking in where we can help
it"* - and a declared field nothing reads is how one sneaks back in. The SHAPE
is what distinguishes one profile from another.

TWO VOCABULARIES ON PURPOSE, his ruling 2026-08-30. The key is `strict`, the
name on the card is "Exacting". The keys are already in the matrix, the tier
table and every stored dial; the names are what a novice reads. Renaming the
keys would have collided with the tier axis, which uses strict/medium/freeform
to mean something else entirely.
"""
import json
import sqlite3
from pathlib import Path

BUNDLED_DIR = Path(__file__).resolve().parent / "profiles"
USER_DIR = Path(__file__).resolve().parent.parent / "profiles"

DEFAULT_PROFILE = "medium"
DEFAULT_CATEGORY = "default"

# The card's symbol. Geometric on purpose: a profile is a shape of work, and an
# icon of a rabbit or a tortoise would be making a joke about the user.
SHAPES = ("circle", "triangle", "square", "diamond", "pentagon", "hexagon",
          "octagon", "star", "cross")

# THE CORE TRADE-OFFS, five stars each, his call. Four axes rather than three
# because "fast" and "leaves you alone" are genuinely different promises: a run
# can finish quickly and still stop to ask you about everything.
STAR_AXES = (
    ("speed", "Speed", "How quickly a run finishes."),
    ("accuracy", "Accuracy", "How hard the machine checks itself."),
    ("hands_off", "Hands off", "How little it asks of you."),
    ("detail", "Detail", "How much work goes into each article."),
)
STAR_KEYS = tuple(k for k, _l, _h in STAR_AXES)

# WHAT A PROFILE IS ALLOWED TO SAY. Anything else in a file is ignored rather
# than trusted: a profile is a bundle of DEFAULTS, not an escape hatch into
# arbitrary settings. This whitelist is the real boundary of
# the control a profile has, so what is missing matters as much as what is
# here: `quote_gate` and `repair` are deliberately NOT settable. They are the
# guarantees the task floor exists to hold - a profile that could turn the
# citation gate off could put an unbacked claim in the record, which is the
# one thing this rebuild is for. Tier moves them together or not at all.
#
# `confidence_regime` WAS IN THAT LIST AND IS NOT ANY MORE (plan 6.2). It was
# swept in with the two gates and does not belong with them: a gate decides
# what ENTERS the record, and the regime only decides how the number attached
# to it is computed. Nothing about it can admit an unbacked claim.
#
# The reason it had to move: `extract` floors at tier strict, so a
# tier-carried regime is the SAME on every profile and cannot express a
# trade - which is the argument that made every other extraction dial
# DIRECT. Everything is the profile that pays to have every citation READ,
# and it was the one profile that could not say the reading is the score.
# The guarantee runs the other way here: on that profile the reading is
# better evidence than the vocabulary overlap it replaces.
#
# The three extraction dials below ARE settable (his ruling, 2026-08-30):
# how many output kinds ride in one call, and whether the prompt carries the
# disambiguation block and the debut/retirement windows. Those are shape and
# cost, not guarantees.
SETTABLE = ("tier", "confidence_regime", "thread_answered",
            "groups_pass", "model",
            "length",
            "call_depth", "oversight",
            "review_gate", "block_scope", "oversight_bar",
            "oversight_protect", "oversight_audit",
            "granularity", "disambiguate", "entity_windows",
            "fact_wording", "facts_alone", "entity_check",
            "citation_check", "merge_check",
            # PER-KIND BARS, so a profile can promote at one number across
            # every kind instead of inheriting the level's per-kind deltas.
            # `Everything` needs exactly this: his ruling was "auto approving
            # 65% and above", one figure, not five that drift apart.
            "oversight_bar_fact", "oversight_bar_event",
            "oversight_bar_relationship", "oversight_bar_thread",
            "oversight_bar_entity", "oversight_bar_alias",
            # The two coverage passes. Shape and cost, not guarantees - they
            # only ever ADD proposals, and every one goes through the same
            # door with the same gates as a first-pass claim.
            "second_pass", "entity_sweep", "citation_cap",
            "thread_cap", "sweep_cap", "thread_check", "type_check",
            "book_pass",
            # Old-scan parity, 2026-08-31. All three are shape and cost:
            # whether the scan collects in-world dates, whether a revised
            # chapter is re-read whole, and how far the free mechanical
            # cleanup goes at the end of a run.
            "event_dates", "rescan_excerpt", "cleanup", "weak_facts",
            "thread_close", "thread_apply",
            # The second look: which jobs, what it may do, what over.
            "second_look_jobs", "second_look_apply", "second_look_scope",
            # HOW FAR THE MODEL REACHES, 2026-09-01. Shape and cost like the
            # rest of this list, and NOT guarantees: `anchor_lexical` and
            # `anchor_model` cannot score a `rarity` or `unverified` citation
            # above zero however they are set, so no profile can turn an
            # unconfirmed guess into evidence. `lore_reach`, `thread_split`,
            # `thread_words` and `payoff_reach` only ever ADD a nomination -
            # every one still goes through the same door with the same gates.
            "anchor_lexical", "anchor_model", "lore_reach", "thread_split",
            "thread_words", "payoff_reach",
            # THE THREAD HANDOVER, 2026-09-04. All four are reach: a read
            # before a close lands, the evidence's lean towards the planting,
            # a look before the question, and whether a shape the door would
            # refuse is put to the model. None can admit an unbacked claim.
            "payoff_verify", "payoff_soon", "payoff_before", "thread_shape",
            # THE CENSUS (P2b, 2026-09-02). The COUNT is not a dial: it is
            # free, it writes no row anything reads as evidence, and his
            # ruling was that it runs on every profile. What a profile buys
            # is the model's ruling on the names the count would not call,
            # and where the mechanics draw their two lines.
            "census_rule", "census_uses", "census_cap",
            "census_floor", "census_batch",
            # P2c: who a bare nickname means. It writes `alias_uses`
            # only - no entity is created, renamed or merged by it -
            # so it is shape and cost like the rest of this list.
            "alias_owner", "fact_voice",
            # THE COST AXIS, 2026-09-04, his ruling. These six were in
            # `matrix.DIRECT` and `dials.TABLE` and NOT here - so a profile
            # stating one was silently ignored by `_load_file`, the
            # every-profile-states-every-dial test could not see the
            # omission (it is scoped to this list), and "few calls, full
            # checks" was unstateable as a profile at all. All six are pure
            # cost and shape: batching shares calls, thinking spends output
            # tokens, the re-ask spends a retry, and `words_per_thread`
            # scales a cap. None can admit an unbacked claim.
            "citation_width",
            "citation_batch", "sweep_batch", "payoff_batch", "think",
            "empty_reask", "words_per_thread",
            # WHAT THE RECORD ALREADY SAYS, 2026-09-04. Carried by the
            # tier, and `extract` floors at strict — so `full` was
            # unreachable from every profile and the facts call never once
            # saw the record whole. A profile states it now, which is the
            # override `matrix.resolve` step 2 always allowed.
            "known_facts",
            # ...and the seventh, 2026-09-04, his item 3: how many article
            # SECTIONS a `checked` verification reads in one call. The same
            # axis and the same trap - a dial declared in two places and not
            # in this one is a dial every profile states and none can set.
            "verify_batch",
            # THE DURABILITY CHECK, 2026-09-04, his ruling: a fact that
            # reads like a moment is nominated mechanically and ruled by the
            # model. `refile` on Everything - max does as much as it can by
            # itself - `hold` where the queue is worked, `off` where the
            # profile buys no checks. Shape and cost like the rest: nothing
            # here can admit an unbacked claim, and a `momentary` verdict
            # moves a claim to the events shelf rather than losing it.
            "fact_durability", "durability_batch")

_CACHE: dict = {}


def _int(value, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _load_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    key = str(data.get("key") or path.stem).strip().lower()
    if not key:
        return None
    stars = {}
    for k in STAR_KEYS:
        try:
            stars[k] = max(0, min(5, int((data.get("stars") or {}).get(k, 0))))
        except (TypeError, ValueError):
            stars[k] = 0
    shape = str(data.get("shape") or "circle")
    return {
        "key": key,
        "name": str(data.get("name") or key.title())[:60],
        "category": str(data.get("category") or DEFAULT_CATEGORY)[:40].lower(),
        "shape": shape if shape in SHAPES else "circle",
        "promise": str(data.get("promise") or "")[:300],
        "gain": str(data.get("gain") or "")[:300],
        "give_up": str(data.get("give_up") or "")[:300],
        "stars": stars,
        # Within a category the grid reads left to right as a SPECTRUM, so the
        # order is declared rather than alphabetical - which would have put
        # Quick, Balanced and Exacting in the order fast, medium, strict.
        "order": _int(data.get("order"), 50),
        "dials": {k: v for k, v in (data.get("dials") or {}).items()
                  if k in SETTABLE},
        # WHAT WAS THROWN AWAY, and it used to be thrown away in SILENCE.
        # A profile naming a dial this build does not have - a typo, a dial
        # since retired, one from a newer version - simply lost it, so an
        # imported profile could quietly not do the thing it was written to
        # do. Carried rather than raised: a profile with one bad key must
        # still load, because refusing it loses the other seventy.
        "dropped": sorted(k for k in (data.get("dials") or {})
                          if k not in SETTABLE),
    }


def all_profiles(refresh: bool = False) -> list[dict]:
    """Bundled first, then the user's; a user profile with a bundled key
    shadows it. Each carries `source`: bundled | user."""
    if not refresh and "list" in _CACHE:
        return _CACHE["list"]
    out: dict[str, dict] = {}
    for source, folder in (("bundled", BUNDLED_DIR), ("user", USER_DIR)):
        if not folder.is_dir():
            continue
        for p in sorted(folder.glob("*.json")):
            prof = _load_file(p)
            if prof:
                out[prof["key"]] = {**prof, "source": source, "path": str(p)}
    _CACHE["list"] = list(out.values())
    return _CACHE["list"]


def get(key: str) -> dict | None:
    for prof in all_profiles():
        if prof["key"] == (key or "").lower():
            return prof
    return None


def categories() -> list[dict]:
    """Profiles grouped for the card grid.

    ONE CATEGORY FOR NOW - `default`, holding the basic three - and the shape
    is here already because his note says otherwise: *"eventually when more
    profiles land we'll have strict free form, strict guided, etc etc."* A grid
    that has to grow categories later is a rewrite; one that starts with them
    is a data change.
    """
    groups: dict[str, list] = {}
    for prof in all_profiles():
        groups.setdefault(prof["category"], []).append(prof)
    ordered = ([DEFAULT_CATEGORY] if DEFAULT_CATEGORY in groups else []) + \
        sorted(k for k in groups if k != DEFAULT_CATEGORY)
    return [{"name": name,
             "profiles": sorted(groups[name],
                                key=lambda x: (x["order"], x["name"]))}
            for name in ordered]


def dials_of(key: str) -> dict:
    """A profile's own dial defaults. `{}` for an unknown profile, so a stale
    stored key degrades to shipped behaviour rather than raising in the middle
    of a run."""
    prof = get(key)
    return dict(prof["dials"]) if prof else {}


# --------------------------------------------------------------------------
# Which profile is in play
# --------------------------------------------------------------------------
# PER WORLD, WITH AN APP-WIDE DEFAULT, his ruling 2026-08-30: a finished
# manuscript can sit on Exacting while a new one runs Quick, and a new world
# inherits whatever he last chose rather than asking again.
#
# Both live in `settings` rather than a column on `worlds`, because `db_next`
# has no migration step - `init()` is CREATE TABLE IF NOT EXISTS - so a new
# column would exist only in databases created after today.
APP_KEY = "active_profile"


def _world_key(world_id: int) -> str:
    return f"active_profile:world:{int(world_id)}"


def _setting(con: sqlite3.Connection, key: str) -> str:
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (key,)).fetchone()
    return (row["value"] if row else "") or ""


def _set(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT INTO settings (key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))


def active(con: sqlite3.Connection, world_id: int | None = None) -> str:
    """This world's profile, else the app-wide default, else the shipped one.

    Falls back if the stored key names a profile that no longer exists - a
    deleted user profile must not take the app down with it.
    """
    for key in ([_world_key(world_id)] if world_id else []) + [APP_KEY]:
        value = _setting(con, key)
        if value and get(value):
            return value
    return DEFAULT_PROFILE if get(DEFAULT_PROFILE) else (
        all_profiles()[0]["key"] if all_profiles() else "")


def choose(con: sqlite3.Connection, key: str,
           world_id: int | None = None) -> dict:
    """Pick a profile. Also updates the app-wide default, so the NEXT world
    starts where he left off rather than back at the shipped one."""
    prof = get(key)
    if prof is None:
        raise ValueError(f"no profile {key!r}")
    if world_id:
        _set(con, _world_key(world_id), prof["key"])
    _set(con, APP_KEY, prof["key"])
    con.commit()
    return prof


# --------------------------------------------------------------------------
# The two first-run questions
# --------------------------------------------------------------------------
# §9.5: asked once before the first scan, changeable any time, and a run can
# override both. THE QUESTIONS DESCRIBE THE PERSON, not the setting - his
# framing, and the reason the answers read as sentences rather than as a list
# of profile names. Someone who does not yet know what "Exacting" means can
# still say which of these three they are.
FIRST_RUN_KEY = "profile_first_run_done"

# ORDERED AS THE CARDS ARE, his call: Quick, Balanced, Exacting. The question
# and the grid are the same spectrum, so they must not disagree about which end
# is which - a reader who answers the second option and then sees the FIRST
# card highlighted has been told the list means nothing.
# DESCRIPTIONS ARE BLUNT AND FACTUAL (his sweep, 2026-09-09): say what the
# option does, no flourishes. The quoted ANSWERS stay his framing.
INTENTS = (
    {"key": "fast", "answer": "I want to see results as soon as possible",
     "detail": "The fastest pass. Errors are left for later cleanup."},
    {"key": "medium", "answer": "I want it to just work",
     "detail": "Good results on default settings. Nothing to configure."},
    {"key": "strict",
     "answer": "I need it exactly right",
     "detail": "Every claim is checked, and nothing is filed without "
               "your approval."},
    # THE QUESTION AND THE GRID ARE ONE SPECTRUM, and a test holds them to it.
    # `Everything` had to join here rather than hide in a category of its own:
    # it IS the far end of the same axis, and a reader who wants it should be
    # able to say so in the words they would use, on their first run.
    {"key": "max",
     "answer": "I want everything, and I will wait",
     "detail": "Every chapter read twice, every name asked about. "
               "Takes hours on a local model."},
)

BUDGETS = (
    # TWO ANSWERS SINCE 2026-09-09, his ruling. Deleting `token` (§2.0a) left
    # the old middle answer and this one doing the same thing — three answers,
    # two outcomes — and the only honest lever here is the batch pin, so the
    # middle answer went rather than the fullest one being handed an invented
    # spend. `answer_first_run` still accepts "medium" from an old form.
    {"key": "low", "answer": "Keep it cheap",
     "detail": "As few LLM calls as possible. Questions share calls; "
               "the checks still run."},
    {"key": "high", "answer": "Spend what it takes",
     "detail": "Each question gets its own call. More accurate, and "
               "slower on a local model."},
)


def first_run_answered(con: sqlite3.Connection) -> bool:
    return _setting(con, FIRST_RUN_KEY) == "1"


def answer_first_run(con: sqlite3.Connection, intent: str, budget: str,
                     world_id: int | None = None) -> dict:
    """Record the two answers. Intent picks the profile; budget pins batching.

    THE BUDGET IS WRITTEN TO EVERY PROFILE, not only the chosen one. Intent is
    a mood and changes often; budget is a fact about the machine and the corpus
    and does not. Writing it once on the chosen profile would have meant that
    switching from Balanced to Exacting silently threw the answer away.

    IT USED TO WRITE `token` AS WELL, AND `token` WAS READ BY NOTHING
    (2026-09-05). The dial is gone, so what the answer buys is exactly the
    batch pin below and nothing else.

    TWO ANSWERS SINCE 2026-09-09, his ruling. With `token` gone, "somewhere
    in between" and "spend what it takes" both cleared the pin - three
    answers, two outcomes - and there was no honest third pin: writing 1 on
    the fullest answer would undo Minimal Calls, the one profile whose
    identity is batching. The middle answer went. "medium" is still accepted
    below as a clear, because an old bookmark or a stale form can post it.
    """
    from . import matrix
    chosen = intent if get(intent) else DEFAULT_PROFILE
    if budget == "medium" or budget in {b["key"] for b in BUDGETS}:
        for prof in all_profiles():
            # THE BATCH DIALS RIDE ON THE CHEAP ANSWER (his ruling,
            # 2026-09-04). "Keep it cheap" pins every profile to shared
            # calls; the other two answers CLEAR the pin rather than write
            # a number, so each profile's own batching - Minimal Calls at
            # 0, everything else at 1 - answers again. Writing 1 here
            # instead would quietly undo the one profile whose identity is
            # batching, every time he re-answered the question.
            for name in ("citation_batch", "sweep_batch", "payoff_batch",
                         "verify_batch", "durability_batch"):
                if budget == "low":
                    matrix.set_dial(con, "profile", prof["key"], name, "0")
                else:
                    matrix.clear_dial(con, "profile", prof["key"], name)
    prof = choose(con, chosen, world_id)
    _set(con, FIRST_RUN_KEY, "1")
    con.commit()
    return {"profile": prof, "budget": budget}


# --------------------------------------------------------------------------
# Carrying a profile between machines
# --------------------------------------------------------------------------
def export_json(key: str) -> str | None:
    """A profile as the file it would be. Bundled ones export too - that is
    how you take a shipped profile somewhere and edit it there."""
    prof = get(key)
    if prof is None:
        return None
    out = {k: prof[k] for k in ("key", "name", "category", "shape",
                                "promise", "gain", "give_up", "stars", "order",
                                "dials")}
    return json.dumps(out, indent=1)


def import_json(text: str) -> dict:
    """Take a profile from a file. Always lands in the USER directory, so an
    import can never overwrite a bundled definition - it shadows it, and
    deleting the import uncovers the original again."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("a profile file must be a JSON object")
    key = str(data.get("key") or "").strip().lower()
    if not key:
        raise ValueError("the file names no profile (`key` is missing)")
    unknown = sorted(k for k in (data.get("dials") or {}) if k not in SETTABLE)
    save_user(key, data)
    out = get(key) or {}
    # The caller flashes this. A silent drop is how an imported profile comes
    # out doing less than the file said, with nothing anywhere saying so.
    return {**out, "dropped": unknown}


def save_user(key: str, data: dict) -> Path:
    """Write a sanitised user profile. Editing a bundled one FORKS it: same
    key, written to the user directory, where it shadows the bundled file."""
    from . import ingest
    safe = ingest.safe_filename(key, "custom").lower().replace(" ", "-")
    USER_DIR.mkdir(parents=True, exist_ok=True)
    cleaned = _load_file_from_dict({**data, "key": safe})
    path = USER_DIR / f"{safe}.json"
    path.write_text(json.dumps(cleaned, indent=1), encoding="utf-8")
    _CACHE.clear()
    return path


def _load_file_from_dict(data: dict) -> dict:
    """The same sanitising `_load_file` does, without a file. Kept beside it so
    the two cannot drift: what is written is exactly what would be read."""
    import tempfile
    tmp = Path(tempfile.mkdtemp()) / f"{data.get('key', 'p')}.json"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    out = _load_file(tmp) or {}
    tmp.unlink(missing_ok=True)
    for key in ("source", "path", "dropped"):
        out.pop(key, None)
    return out


def delete_user(key: str) -> bool:
    path = USER_DIR / f"{key}.json"
    if path.is_file():
        path.unlink()
        _CACHE.clear()
        return True
    return False
