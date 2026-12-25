"""The rebuilt record: schema, connection, creation.

This is the database the LLM rebuild is built on
(the grounded-citation plan, section 5.5). It
lives BESIDE `db.py` rather than replacing it, because the wipe is the LAST
phase of that plan, not the first: the running app keeps its database and its
worlds until cutover, and everything here is developed against the Alice demo
on a separate file.

Nothing in the running application imports this module. At cutover it replaces
`db.py` and this name goes away.

WHAT IS ACTUALLY NEW, and why each thing earns its place:

  sentences    Citations point at a SENTENCE, not a chapter. Offsets and a
               hash, never the text - the prose already exists once in
               chapters.text, and copying it would cost megabytes for nothing.
  citations    Many per row, because a fact restated in three chapters is one
               fact with three sources. Its UNIQUE constraint is what stops a
               rewording becoming a duplicate.
  derivations  Summaries and article sections are built from FACTS, not from
               text, so their provenance is a list of fact ids. This is what
               makes a stale summary detectable.
  the shared   Every row a model can create carries the same lifecycle,
  block        protection, confidence and provenance columns. Written once
               below so that claim is structural rather than a habit.

WHAT IS DELIBERATELY GONE, so nobody restores it by reflex. Every other column
in the old schema survives, and `tests/test_db_next_schema.py` FAILS if one
disappears without being listed here:

  authority              -> split into status + protection + confidence. It
                            conflated "who made this" with "what may touch it",
                            which is why it was never set on a single row in a
                            real database.
  facts.chapter_id       -> citations, many per fact, earliest primary.
  facts.curated          -> origin = 'author'.
  aliases.approved       -> status = 'canon', the same word as everywhere else.
  entities.status        -> split: status is the record lifecycle everywhere,
                            entity_state keeps active/dormant.
  threads.status         -> thread_state. The record lifecycle took the name.
  entities.refined_model -> the shared block's `model`.
  dedup_ok               -> rejections, generalised from fact pairs to any kind
                            and keyed on the source hash, so a ruling lapses
                            when the author edits the sentence behind it.
  spinoff_proposals      -> proposals, action = 'spinoff'. One queue.
"""
import sqlite3
import time
from pathlib import Path

# Deliberately not `wikimatica.db`. Until cutover the two coexist, and a
# fat-fingered path must never land on the real library.
# ONE DATABASE, ONE PATH (2026-08-30).
#
# `db.DB_PATH` is where the app's database is; this module reads the same file
# through a different schema vocabulary. While the two records were separate
# files a second module-level path was correct. Now it is a trap: a caller that
# repointed only ONE module left the other reading the real record, which is
# exactly what happened to the library shelf and the scan preview before the
# sweep caught it.
#
# `None` means "follow `db.DB_PATH`". Setting this explicitly still wins, so
# the rebuild's own tests - which point only this module at a temp file and
# never touch the old schema - keep working unchanged.
DB_PATH: Path | None = None
_DEFAULT_DB = Path(__file__).resolve().parent.parent / "wikimatica-next.db"


def _target(path: Path | None = None) -> Path:
    if path is not None:
        return path
    if DB_PATH is not None:
        return DB_PATH
    from . import db as _db
    return getattr(_db, "DB_PATH", None) or _DEFAULT_DB

# The splitter's identity, stored per source. If the spaCy model changes,
# sentence boundaries can move, and every citation into that source has to be
# re-anchored rather than silently re-pointed at different prose. Bump only
# when the boundaries a version produces actually differ.
SPLITTER_VERSION = "spacy/en_core_web_sm/3.8"


# --------------------------------------------------------------------------
# The block every model-created row carries.
#
# One string, six tables. The claim is that facts, events, relationships,
# threads, entities and aliases answer the same four questions - has it been
# seen, what may touch it, how far to trust it, who made it - so one set of
# queries serves all six. Writing it once is what makes that true; writing it
# six times would make it a convention someone eventually breaks.
# --------------------------------------------------------------------------
SHARED = """
    -- lifecycle: has this been seen, and is it current.
    -- `provisional` is deliberately IN this column rather than a new one:
    -- every query that already filters status='canon' then excludes unruled
    -- rows for free, so approved-only generation falls out of the schema
    -- instead of depending on someone remembering a filter.
    --
    -- THE DEFAULT IS 'canon' FOR THE TRANSITION, and only the default.
    -- 2026-08-30: both schemas now write this one table. The OLD pipeline has
    -- no review step and never had one, so a row it writes IS canon - and it
    -- says so by saying nothing, in eighty places. The NEW pipeline states
    -- 'provisional' explicitly at all three of its insert sites in `intake`,
    -- which is the guarded door and the only thing that should ever create a
    -- model-made row.
    --
    -- So the promise - nothing is canon until it has been ruled on - lives
    -- where it always lived: in `intake` writing provisional and `oversight`
    -- being the only thing that promotes. It never lived in this default.
    --
    -- FLIP IT BACK when the old pipeline retires. Until then the schema test
    -- pins `intake`'s behaviour instead, which is the thing worth pinning.
    status            TEXT NOT NULL DEFAULT 'canon'
                      CHECK(status IN ('provisional','canon','obsolete','flagged')),

    -- protection: what may act on this.
    --   open        anything may
    --   no-destroy  may be ENRICHED, never destroyed. Granted by approval.
    --   locked      nothing machine-driven touches it
    -- frozen_fields pins individual columns regardless: an event whose
    -- in_world_date is frozen keeps its date while its description stays
    -- machine-editable. Comma-separated column names.
    protection        TEXT NOT NULL DEFAULT 'open'
                      CHECK(protection IN ('open','no-destroy','locked')),
    frozen_fields     TEXT NOT NULL DEFAULT '',

    -- confidence: always computed, at every profile. Only the THRESHOLD a
    -- profile applies to it moves. The regime is stored because scores from
    -- different regimes are not comparable, and because a python-derived score
    -- can be recomputed for free while a model-derived one cannot.
    --
    -- NOT `IN (NULL,...)`: a non-match against a list containing NULL
    -- evaluates to UNKNOWN, and a CHECK only rejects on FALSE - so that form
    -- silently accepts anything. Spell the nullability out instead.
    confidence        REAL,
    confidence_regime TEXT CHECK(confidence_regime IS NULL OR confidence_regime
                          IN ('python','python+selfreport','model')),
    confidence_at     REAL,
    model_self_report REAL,          -- recorded, NEVER scored

    -- provenance: who made this, with what, under which settings.
    origin            TEXT NOT NULL DEFAULT 'ai' CHECK(origin IN ('ai','author')),
    model             TEXT,
    tier              TEXT,
    profile           TEXT,
    run_id            INTEGER,
    -- WHICH PASS PROPOSED IT (2026-09-04, his ruling on data collection).
    -- model/tier/profile/run say the SETTINGS a row was made under; nothing
    -- said the PASS - a fact from the main read, the second pass, the sweep,
    -- the book pass and a refine were indistinguishable, so "does the second
    -- pass's material survive review at the first pass's rate" was
    -- unanswerable. Stamped at the one door (`intake`, and `new_entity` for
    -- entities); '' means unknown, which is what every pre-existing row is.
    via               TEXT NOT NULL DEFAULT '',
    created_at        REAL
"""


SCHEMA = f"""
-- ==========================================================================
-- SOURCES
-- ==========================================================================
CREATE TABLE IF NOT EXISTS worlds (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    source_folder TEXT,
    tone          TEXT NOT NULL DEFAULT '',
    created_at    REAL
);

CREATE TABLE IF NOT EXISTS stories (
    id                INTEGER PRIMARY KEY,
    world_id          INTEGER NOT NULL REFERENCES worlds(id),
    name              TEXT NOT NULL,
    ord               INTEGER NOT NULL DEFAULT 0,
    sub               TEXT NOT NULL DEFAULT '',
    timeline          TEXT NOT NULL DEFAULT 'main'
                      CHECK(timeline IN ('main','side','supplemental')),
    time_base_chapter INTEGER REFERENCES chapters(id)
);

-- A work belongs to a STORY, not to a world directly. That chain --
-- chapter -> work -> story -- is how an event or a thread finds its timeline,
-- and losing it breaks the story clock entirely.
CREATE TABLE IF NOT EXISTS works (
    id           INTEGER PRIMARY KEY,
    story_id     INTEGER NOT NULL REFERENCES stories(id),
    title        TEXT NOT NULL,
    source_path  TEXT,
    ord          INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    relation     TEXT NOT NULL DEFAULT '',
    relation_to  INTEGER,
    relation_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS chapters (
    id                  INTEGER PRIMARY KEY,
    work_id             INTEGER NOT NULL REFERENCES works(id),
    ordinal             INTEGER NOT NULL,
    title               TEXT,
    text                TEXT NOT NULL DEFAULT '',
    content_hash        TEXT,
    last_extracted_hash TEXT,
    -- Sentence numbering is versioned. A splitter change moves boundaries,
    -- which would silently re-point every citation into this chapter, so a
    -- mismatch forces a re-anchor pass instead.
    splitter_version    TEXT,
    sentences_built_at  REAL,
    story_day           REAL,
    story_day_curated   INTEGER NOT NULL DEFAULT 0,
    -- manuscript | reference | excluded. Reference is read for the record
    -- and left out of the story's order; excluded is not read at all.
    role                TEXT NOT NULL DEFAULT 'manuscript',
    -- The manuscript's own designation ("7.5"); `ordinal` is position only.
    label               TEXT NOT NULL DEFAULT ''
);

-- Notes are a SOURCE the way a chapter is: they get sentence-numbered, and a
-- fact can cite one. Support counting shows "20 notes and 1 chapter" as
-- exactly that rather than flattening it to 21.
CREATE TABLE IF NOT EXISTS notes (
    id                 INTEGER PRIMARY KEY,
    world_id           INTEGER REFERENCES worlds(id),
    type               TEXT NOT NULL CHECK(type IN ('intent','misdirection',
                           'planned','retcon','inbox','disambiguation')),
    body               TEXT NOT NULL,
    target_kind        TEXT,
    target_id          INTEGER,
    content_hash       TEXT,
    splitter_version   TEXT,
    sentences_built_at REAL,
    created_at         REAL NOT NULL
);

-- ==========================================================================
-- THE CITATION ANCHOR
-- ==========================================================================

-- Offsets and a hash. NEVER the sentence text: the prose already exists once
-- in chapters.text / notes.body, and a sentence is an index into it. At a
-- 500-chapter corpus this is ~150k rows of small integers.
CREATE TABLE IF NOT EXISTS sentences (
    id          INTEGER PRIMARY KEY,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('chapter','note')),
    source_id   INTEGER NOT NULL,
    idx         INTEGER NOT NULL,        -- 1-based; THIS is what a model cites
    start_char  INTEGER NOT NULL,        -- `end` is a SQL keyword; hence _char
    end_char    INTEGER NOT NULL,
    hash        TEXT NOT NULL,           -- normalised text, for re-anchoring
    -- A bottom-k MinHash of the content words. The hash recognises a sentence
    -- that MOVED; this recognises one that was REWRITTEN, which the hash
    -- cannot, because after an edit the original words are gone.
    sketch      TEXT NOT NULL DEFAULT '',
    UNIQUE(source_kind, source_id, idx)
);
CREATE INDEX IF NOT EXISTS sentences_source ON sentences(source_kind, source_id);
CREATE INDEX IF NOT EXISTS sentences_hash ON sentences(hash);

-- THE UNIQUE CONSTRAINT BELOW IS THE ANTI-DUPLICATION MECHANISM.
--
-- The same target cannot record the same sentence twice, enforced by the
-- database rather than by a similarity threshold. Wording is not part of the
-- check, so a model that rewrites a fact into different words from the same
-- sentence collides on insert and attaches as a source instead. Rewording
-- cannot defeat it, and neither can a model restating itself inside one reply.
CREATE TABLE IF NOT EXISTS citations (
    id           INTEGER PRIMARY KEY,
    target_kind  TEXT NOT NULL
                 CHECK(target_kind IN ('fact','event','relationship','thread')),
    target_id    INTEGER NOT NULL,
    sentence_id  INTEGER NOT NULL REFERENCES sentences(id),
    source_kind  TEXT NOT NULL CHECK(source_kind IN ('chapter','note')),
    -- WHAT IT PROVES (plan 12.2): the claim's source, a thread's payoff,
    -- or the other side of a contradiction.
    role         TEXT NOT NULL DEFAULT 'source'
                 CHECK(role IN ('source','payoff','contradiction')),
    source_id    INTEGER NOT NULL,
    is_primary   INTEGER NOT NULL DEFAULT 0,     -- the earliest source
    -- ok       recorded and untouched since
    -- rebased  same text, new position: a move or a reformat, no loss
    -- drifted  the sentence was EDITED but is still recognisably itself.
    --          The evidence survives, so the row keeps its ruling - but its
    --          confidence is stale, because a source that changed underneath
    --          a fact is genuinely less certain than one that did not.
    -- broken   gone. Nothing supports the citation any more.
    anchor_state TEXT NOT NULL DEFAULT 'ok'
                 CHECK(anchor_state IN ('ok','rebased','drifted','broken')),
    -- HOW THIS CITATION WAS ESTABLISHED, which is not the same question as
    -- whether the sentence still exists (`anchor_state`).
    --   lexical  the claim and the sentence share enough words to be sure
    --   model    something READ both and said this sentence states the claim
    --   rarity   a mechanical guess: the sentence sharing the most uncommon
    --            words. Plausible, unconfirmed, and never counted as backing.
    -- `confidence` reads this. Without it, it re-derived support by rerunning
    -- the lexical test - so a citation the model had confirmed still scored
    -- as unanchored, and a correctly-cited fact sat at 0.10 in the queue.
    --   unverified  the model named this sentence and the words do NOT
    --               agree. Kept, because a pointer to check beats none, and
    --               counted as backing by nothing.
    --
    -- `unverified` arrived 2026-08-31, off a 48-chapter run: eleven primary
    -- citations shared ZERO content words with their claim and were all filed
    -- `lexical`, because `intake` passed `item.get("cited_by", "lexical")` and
    -- the DEFAULT decided what the record said about how a citation was
    -- established. `confidence` was unharmed - it re-verifies rather than
    -- trusting the label - but the instrument, the Lab and any reader were
    -- being told something untrue.
    cited_by     TEXT NOT NULL DEFAULT 'lexical'
                 CHECK(cited_by IN ('lexical','model','rarity','unverified')),
    -- HOW SURE THE MODEL SAID IT WAS, 0-1, and NULL where nothing was asked.
    -- Only ever written beside `cited_by='model'`: it is the model's own
    -- answer to "how certain are you", not a number anything here derived.
    --
    -- It exists because the alternative was a flat weight for every citation
    -- something read, which spends the model's judgement and then throws away
    -- the half of it that says how much to trust the rest. `confidence`
    -- multiplies the profile's model weight by this, so a reading the model
    -- hedged on scores below one it was sure of - and a profile that wants
    -- the flat number back simply never turns the check on.
    certainty    REAL,
    created_at   REAL,
    UNIQUE(target_kind, target_id, sentence_id)
);
CREATE INDEX IF NOT EXISTS citations_target ON citations(target_kind, target_id);
CREATE INDEX IF NOT EXISTS citations_source ON citations(source_kind, source_id);
CREATE INDEX IF NOT EXISTS citations_sentence ON citations(sentence_id);
-- The re-anchor pass and "what did my edit break?" both filter on this.
CREATE INDEX IF NOT EXISTS citations_anchor ON citations(anchor_state);

-- Summaries and article sections are derived from FACTS, not read from text,
-- so their provenance is a list of fact ids. That is what makes a stale
-- summary or section mechanically detectable: its facts moved and it did not.
CREATE TABLE IF NOT EXISTS derivations (
    target_kind TEXT NOT NULL CHECK(target_kind IN ('summary','section')),
    target_id   INTEGER NOT NULL,
    fact_id     INTEGER NOT NULL REFERENCES facts(id),
    UNIQUE(target_kind, target_id, fact_id)
);
CREATE INDEX IF NOT EXISTS derivations_fact ON derivations(fact_id);

-- ==========================================================================
-- ENTITIES
-- ==========================================================================
-- Two state columns, same reasoning as threads below: the old `status` mixed
-- "has anyone approved this" (pending_approval) with "is it still alive in the
-- story" (active/dormant). The first is the record lifecycle every table now
-- shares; the second is its own question and keeps its own column.
CREATE TABLE IF NOT EXISTS entities (
    id                    INTEGER PRIMARY KEY,
    world_id              INTEGER NOT NULL REFERENCES worlds(id),
    type                  TEXT NOT NULL DEFAULT 'concept',
    name                  TEXT NOT NULL,
    summary               TEXT NOT NULL DEFAULT '',
    entity_state          TEXT NOT NULL DEFAULT 'active'
                          CHECK(entity_state IN ('active','dormant')),
    shared_across_worlds  INTEGER NOT NULL DEFAULT 0,
    narrative_status      TEXT NOT NULL DEFAULT '',
    dup_hint_entity_id    INTEGER,
    clarifier             TEXT NOT NULL DEFAULT '',
    clarifier_curated     INTEGER NOT NULL DEFAULT 0,
    -- The entity's active life as a window. Nothing before debut_chapter or
    -- after retired_after_chapter attributes facts, aliases, relationships or
    -- mentions here: a split-off does not exist before it splits off, and the
    -- original stops owning the name after. Both are author rulings.
    debut_chapter         INTEGER REFERENCES chapters(id),
    retired_after_chapter INTEGER REFERENCES chapters(id),
    -- The per-entity care layer. A protagonist and a one-scene walk-on are not
    -- the same job, and this is the layer that says so - it outranks task,
    -- backend and profile in the precedence order.
    important             INTEGER NOT NULL DEFAULT 0,
    {SHARED}
);
CREATE INDEX IF NOT EXISTS entities_world ON entities(world_id);

CREATE TABLE IF NOT EXISTS entity_types (
    id       INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    key      TEXT NOT NULL,
    label    TEXT NOT NULL,
    color    TEXT NOT NULL DEFAULT '#888888',
    UNIQUE(world_id, key)
);

-- Aliases carry the shared block too. Deciding that "Ann" means this entity is
-- exactly the kind of call a weak model gets wrong, and the ruling was that
-- EVERYTHING an LLM decides can be approved or denied. `approved` is gone
-- because status='canon' says the same thing in the same words as everywhere
-- else in the record.
CREATE TABLE IF NOT EXISTS aliases (
    id          INTEGER PRIMARY KEY,
    entity_id   INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    alias       TEXT NOT NULL,
    misspelling INTEGER NOT NULL DEFAULT 0,
    -- 'always': the name reliably means this entity. 'situational': it only
    -- applies sometimes ("Dad", "the misses") - it steers extraction through
    -- disambiguation but never counts raw mentions.
    scope       TEXT NOT NULL DEFAULT 'always'
                CHECK(scope IN ('always','situational')),
    {SHARED},
    UNIQUE(entity_id, alias)
);

CREATE TABLE IF NOT EXISTS mentions (
    entity_id  INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    chapter_id INTEGER NOT NULL REFERENCES chapters(id),
    count      INTEGER NOT NULL,
    PRIMARY KEY (entity_id, chapter_id)
);
CREATE INDEX IF NOT EXISTS idx_mentions_chapter ON mentions(chapter_id);

-- ==========================================================================
-- WHAT A MODEL CREATES
-- ==========================================================================

-- No chapter_id. A fact has MANY sources and the earliest is only one of them,
-- so provenance lives in citations and "facts from chapter 7" is a join.
--
-- subj/pred/obj are derived by Python from the statement. They exist so
-- duplicate detection compares like with like: same subject and predicate with
-- a different OBJECT is twenty separate facts sharing a frame, not one fact
-- restated twenty times. A derived `subj` that does NOT match the entity this
-- fact is filed against is also a free misfiling signal.
CREATE TABLE IF NOT EXISTS facts (
    id              INTEGER PRIMARY KEY,
    entity_id       INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    statement       TEXT NOT NULL,
    -- HYBRID FACTS: an optional property and value the AUTHOR typed. Blank
    -- means Python reads them from the wording (properties.py); '-' in
    -- `property` means this fact states none.
    property        TEXT NOT NULL DEFAULT '',
    value           TEXT NOT NULL DEFAULT '',
    subj            TEXT,
    pred            TEXT,
    obj             TEXT,
    -- SPOKEN CONTEXT (plan 6.1): the narrator's voice, a character's speech,
    -- or a thought. `voice` is computed by Python from the cited span;
    -- `speaker_id` is nominated by Python and ruled by the model where the
    -- profile pays for it. NULL speaker with voice 'spoken' = unattributed.
    voice           TEXT NOT NULL DEFAULT 'narrator'
                    CHECK(voice IN ('narrator','spoken','thought')),
    speaker_id      INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    stated          INTEGER NOT NULL DEFAULT 1,  -- 1 stated in text, 0 inferred
    trigger_mention TEXT,   -- the alias the extractor was looking at
    -- WHICH GUARD LET THIS THROUGH, empty for the overwhelming majority.
    -- A profile may ask the door to HOLD a fact it would otherwise refuse
    -- (`weak_facts`, his ruling 2026-08-31: "never denies any fact, but keeps
    -- 0.49 and below in the queue"). A row that entered that way is a real
    -- claim with a real problem, so it must reach the queue - and it must
    -- never promote itself there, because two of the three waivable guards
    -- (a quotation, a misattribution) leave a row that ANCHORS PERFECTLY and
    -- would score its way to canon without anyone reading it.
    --
    -- A COLUMN, not a status: `flagged` would have been invisible, because
    -- every surface in `review` selects `status='provisional'`. That is the
    -- `pending_approval` mistake, and it is not being made twice.
    waived          TEXT NOT NULL DEFAULT '',
    {SHARED}
);
CREATE INDEX IF NOT EXISTS facts_entity ON facts(entity_id);
CREATE INDEX IF NOT EXISTS facts_dedup ON facts(entity_id, pred, obj);
CREATE INDEX IF NOT EXISTS facts_status ON facts(status);

CREATE TABLE IF NOT EXISTS events (
    id                INTEGER PRIMARY KEY,
    story_id          INTEGER NOT NULL REFERENCES stories(id),
    chapter_id        INTEGER REFERENCES chapters(id),
    description       TEXT NOT NULL,
    -- SPOKEN CONTEXT, as on facts (plan 6.1).
    voice             TEXT NOT NULL DEFAULT 'narrator'
                      CHECK(voice IN ('narrator','spoken','thought')),
    speaker_id        INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    -- The canonical frozen_fields entries: a corrected date stays put while
    -- the description remains machine-editable.
    in_world_date     TEXT,
    story_day         REAL,
    story_day_curated INTEGER NOT NULL DEFAULT 0,
    {SHARED}
);
CREATE INDEX IF NOT EXISTS events_story ON events(story_id);

CREATE TABLE IF NOT EXISTS relationships (
    id                 INTEGER PRIMARY KEY,
    entity_a           INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    entity_b           INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    type               TEXT NOT NULL DEFAULT '',
    note               TEXT NOT NULL DEFAULT '',
    overview           TEXT NOT NULL DEFAULT '',
    as_of_chapter      INTEGER,
    directed_from      INTEGER REFERENCES entities(id),
    first_seen_chapter INTEGER REFERENCES chapters(id),
    {SHARED},
    UNIQUE(entity_a, entity_b, type)
);
CREATE INDEX IF NOT EXISTS relationships_a ON relationships(entity_a);
CREATE INDEX IF NOT EXISTS relationships_b ON relationships(entity_b);

-- TWO state columns, and the split is deliberate.
--   status       the RECORD lifecycle every other table uses
--   thread_state the NARRATIVE state - open, paid off, abandoned
-- These are genuinely different questions ("has anyone reviewed this?" versus
-- "did the story answer it?") and the old schema used one word for both.
CREATE TABLE IF NOT EXISTS threads (
    id               INTEGER PRIMARY KEY,
    story_id         INTEGER NOT NULL REFERENCES stories(id),
    description      TEXT NOT NULL,
    planted_chapter  INTEGER REFERENCES chapters(id),
    resolved_chapter INTEGER REFERENCES chapters(id),
    thread_state     TEXT NOT NULL DEFAULT 'open'
                     CHECK(thread_state IN ('open','paid_off','abandoned')),
    -- WHAT THE BOOK ANSWERED, in a sentence, beside the citation that proves
    -- it (his ruling 2026-09-01). A thread that closes with only a state flag
    -- says a question was settled and not what it was settled WITH, so
    -- nothing downstream can ever question the closing - and on his record
    -- the payoff had been computing this and discarding it.
    answer           TEXT,
    {SHARED}
);
CREATE INDEX IF NOT EXISTS threads_story ON threads(story_id);

-- ==========================================================================
-- ARTICLES
-- ==========================================================================
-- SECTIONS AS ROWS: DESIGNED, NOT BUILT (corrected 2026-09-03).
--
-- This block used to state the guarantee as fact -- "`pages` is assembled only
-- when a plan finishes, so it can never hold a half-written article --
-- structural, rather than a guard someone has to remember". THAT IS NOT TRUE
-- AND NEVER WAS: `pages.save_page` writes the whole body in one statement and
-- nothing has ever inserted a row here. A comment asserting a property the
-- code does not have is worse than dead code, because it will be believed.
--
-- The intent stands and is worth building: sections as rows would make a
-- half-written article unrepresentable rather than merely unlikely, and would
-- make section-scoped repair cheap -- a two-word house-style breach costing
-- one section rather than a 17,000-token article. `verify_sections` already
-- repairs one section at a time, but by splicing HTML, not by row.
CREATE TABLE IF NOT EXISTS page_sections (
    id         INTEGER PRIMARY KEY,
    entity_id  INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    heading    TEXT NOT NULL,
    html       TEXT NOT NULL DEFAULT '',
    ch_from    INTEGER,
    ch_to      INTEGER,
    model      TEXT,
    tier       TEXT,
    profile    TEXT,
    run_id     INTEGER,
    written_at REAL,
    UNIQUE(entity_id, idx)
);

CREATE TABLE IF NOT EXISTS pages (
    entity_id    INTEGER PRIMARY KEY REFERENCES entities(id) ON DELETE CASCADE,
    html         TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL DEFAULT 'stub'
                 CHECK(kind IN ('stub','prose','manual')),
    model        TEXT,
    profile      TEXT,
    generated_at REAL,
    -- WHICH RUN WROTE IT. Every other model-made row carries this and an
    -- article did not, so a generate run could not say what it had produced:
    -- `runner.achieved` reads every kind back off `run_id`, and the Created
    -- box on a generate was therefore empty (his report, 2026-09-03). The
    -- same defect `cast_candidates` had.
    run_id       INTEGER REFERENCES runs(id),
    prior_html   TEXT      -- one step of undo on a regenerated article
);

CREATE TABLE IF NOT EXISTS groups (
    id               INTEGER PRIMARY KEY,
    world_id         INTEGER NOT NULL REFERENCES worlds(id),
    name             TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK(kind IN ('affiliation','cluster',
                         'variant','family','manual')),
    auto_key         TEXT,
    summary          TEXT NOT NULL DEFAULT '',
    description_html TEXT NOT NULL DEFAULT '',
    page_kind        TEXT NOT NULL DEFAULT 'stub'
                     CHECK(page_kind IN ('stub','prose','manual')),
    model            TEXT,
    generated_at     REAL,
    status           TEXT NOT NULL DEFAULT 'active'
                     CHECK(status IN ('active','dismissed')),
    manual_members   INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_groups_auto
    ON groups(world_id, auto_key) WHERE auto_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS group_members (
    group_id  INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (group_id, entity_id)
);

CREATE TABLE IF NOT EXISTS scene_digests (
    id          INTEGER PRIMARY KEY,
    entity_id   INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    chapter_id  INTEGER NOT NULL REFERENCES chapters(id),
    scene_ix    INTEGER NOT NULL,
    source_hash TEXT NOT NULL,
    digest      TEXT NOT NULL,
    model       TEXT,
    created_at  REAL,
    UNIQUE(entity_id, chapter_id, scene_ix)
);

CREATE TABLE IF NOT EXISTS fact_digests (
    id          INTEGER PRIMARY KEY,
    entity_id   INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    source_hash TEXT NOT NULL,
    digest      TEXT NOT NULL,
    model       TEXT,
    created_at  REAL,
    UNIQUE(entity_id, source_hash)
);

CREATE TABLE IF NOT EXISTS reader_model (
    story_id      INTEGER PRIMARY KEY REFERENCES stories(id),
    knows         TEXT NOT NULL DEFAULT '[]',
    believes      TEXT NOT NULL DEFAULT '[]',
    wonders       TEXT NOT NULL DEFAULT '[]',
    as_of_chapter INTEGER,
    model         TEXT,
    generated_at  REAL
);

-- ==========================================================================
-- RULINGS, AND RULINGS THAT MUST OUTLIVE A RESCAN
-- ==========================================================================
-- spinoff_proposals folded in here as action='spinoff': there are going to be
-- more approval types showing up, and one queue beats five tables.
CREATE TABLE IF NOT EXISTS proposals (
    id          INTEGER PRIMARY KEY,
    world_id    INTEGER NOT NULL REFERENCES worlds(id),
    target_kind TEXT NOT NULL,
    target_id   INTEGER NOT NULL,
    action      TEXT NOT NULL,
    proposed    TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    run_id      INTEGER REFERENCES runs(id),
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','accepted','rejected')),
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS proposals_pending ON proposals(world_id, status);

-- source_hash is the whole point: a rejection holds while that sentence hashes
-- the same, and LAPSES the moment the author edits it. Without it, every
-- rescan re-asks the same few thousand questions.
CREATE TABLE IF NOT EXISTS rejections (
    id          INTEGER PRIMARY KEY,
    world_id    INTEGER NOT NULL REFERENCES worlds(id),
    target_kind TEXT NOT NULL,
    fingerprint TEXT NOT NULL,        -- entity + pred + obj, normalised
    sentence_id INTEGER,
    source_hash TEXT,                 -- the hash AT THE TIME of the ruling
    ruled_at    REAL,
    UNIQUE(world_id, target_kind, fingerprint, sentence_id)
);

-- Rapid-fire review needs two things the record itself cannot carry.
--
-- UNDO, because a queue worked at one card a second WILL take a wrong swipe,
-- and a review surface without a rewind is a trap rather than a tool. Each
-- action stores what the row looked like BEFORE it, so undo is a restore
-- rather than a guess at the inverse.
CREATE TABLE IF NOT EXISTS review_actions (
    id          INTEGER PRIMARY KEY,
    world_id    INTEGER NOT NULL REFERENCES worlds(id),
    target_kind TEXT NOT NULL,
    target_id   INTEGER NOT NULL,
    action      TEXT NOT NULL,      -- approve | reject | skip | edit
    before_json TEXT NOT NULL DEFAULT '{{}}',
    propagated  TEXT NOT NULL DEFAULT '',   -- ids this ruling also reached
    undone      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL
);
CREATE INDEX IF NOT EXISTS review_actions_world
    ON review_actions(world_id, undone, id);

-- SKIP, which is deliberately not a ruling. "I cannot judge this without
-- opening the manuscript" is a real answer at 2,900 items, and forcing it into
-- yes or no produces a bad ruling rather than a postponed one. A skipped row
-- keeps its provisional status, writes no rejection memory, and sorts to the
-- back of the queue rather than out of it.
CREATE TABLE IF NOT EXISTS review_skips (
    target_kind TEXT NOT NULL,
    target_id   INTEGER NOT NULL,
    skipped_at  REAL,
    PRIMARY KEY (target_kind, target_id)
);

CREATE TABLE IF NOT EXISTS flags (
    id         INTEGER PRIMARY KEY,
    world_id   INTEGER REFERENCES worlds(id),
    kind       TEXT NOT NULL,
    detail     TEXT NOT NULL,
    entity_id  INTEGER REFERENCES entities(id) ON DELETE CASCADE,
    status     TEXT NOT NULL DEFAULT 'open'
               CHECK(status IN ('open','dismissed','suppressed_by_note')),
    created_at REAL
);

CREATE TABLE IF NOT EXISTS tombstones (
    id         INTEGER PRIMARY KEY,
    world_id   INTEGER NOT NULL REFERENCES worlds(id),
    kind       TEXT NOT NULL CHECK(kind IN ('entity','alias')),
    entity_id  INTEGER,
    value      TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(world_id, kind, entity_id, value)
);

-- Spelling clusters the author ruled "never flag again": every member
-- spelling, lowercased. A cluster is only exempt while ALL its members are
-- here, so a NEW drifted spelling joining an ignored cluster still flags.
CREATE TABLE IF NOT EXISTS term_ignores (
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    term     TEXT NOT NULL,
    PRIMARY KEY (world_id, term)
);

-- ==========================================================================
-- THE MACHINERY
-- ==========================================================================

-- A task absent from this table REFUSES TO RUN. That is what makes the
-- six-undeclared-tasks class of bug unrepresentable rather than merely fixed:
-- a call nobody assigned a strength to is a call nobody chose a model for.
CREATE TABLE IF NOT EXISTS task_strengths (
    task     TEXT PRIMARY KEY,
    blast    TEXT NOT NULL,     -- destroys | writes | shapes | reads
    -- A tier FLOOR, not a default: the profile cannot go below it. A
    -- destructive call declares `strict` and stays strict even under a Fast
    -- profile, so a mood cannot loosen the calls that can lose work. A run or
    -- an entity sits above `task` in the precedence order and can still raise
    -- it; nothing below task can lower it.
    strength TEXT NOT NULL CHECK(strength IN ('freeform','medium','strict')),
    notes    TEXT NOT NULL DEFAULT ''
);

-- Where each LAYER of the matrix keeps its settings.
--
-- Five layers are stored; the sixth (`run`) is passed in at call time and
-- never persisted, because a run is a single act rather than a configuration.
-- One table rather than five, so adding a layer or a dial needs no migration
-- and the resolver reads one shape.
CREATE TABLE IF NOT EXISTS dials (
    layer TEXT NOT NULL CHECK(layer IN ('entity','model','task','backend','profile')),
    scope TEXT NOT NULL,     -- entity id, model id, task name, backend id, profile name
    name  TEXT NOT NULL,     -- the dial
    value TEXT NOT NULL,
    PRIMARY KEY (layer, scope, name)
);

-- Every call records what it resolved to and WHICH LAYER won each dial, so
-- "why did this call behave that way" is a lookup rather than an
-- investigation. Six precedence layers make that question inevitable.
CREATE TABLE IF NOT EXISTS call_resolutions (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER REFERENCES runs(id),
    task          TEXT NOT NULL,
    model         TEXT,
    tier          TEXT,
    profile       TEXT,
    winning_layer TEXT,
    dials_json    TEXT NOT NULL DEFAULT '{{}}',
    guards_fired  TEXT NOT NULL DEFAULT '',
    log_name      TEXT,
    created_at    REAL
);
CREATE INDEX IF NOT EXISTS call_resolutions_run ON call_resolutions(run_id);

-- MAXIMUM INFORMATION RECORDED, his instruction: an EVENT log rather than a
-- counter table, because a count answers only the question someone thought to
-- ask in advance. Aggregations are queries over this; the Lab's scorecard,
-- phase 11's tuning numbers and "which guard fired, on what, and what did it
-- cost" are all views of the same rows.
--
-- `kind` is deliberately unconstrained. A CHECK here would mean a migration
-- every time a new thing becomes worth counting, and the whole point is to
-- record things nobody has thought of needing yet.
CREATE TABLE IF NOT EXISTS instrument_events (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER REFERENCES runs(id) ON DELETE CASCADE,
    lab_run_id  INTEGER REFERENCES lab_runs(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,   -- collision | cap_exceeded | destroyed |
                                 -- misfiled | guard_fired | repaired |
                                 -- retry | rejected | skipped
    task        TEXT,
    target_kind TEXT,
    target_id   INTEGER,
    detail      TEXT NOT NULL DEFAULT '',
    value       REAL,            -- seconds, tokens, a count - whatever `kind` means
    created_at  REAL
);
CREATE INDEX IF NOT EXISTS instrument_run ON instrument_events(run_id);
CREATE INDEX IF NOT EXISTS instrument_lab ON instrument_events(lab_run_id);
CREATE INDEX IF NOT EXISTS instrument_kind ON instrument_events(kind);

-- No CHECK on `kind`: this plan adds thread-check, lab and do-everything runs,
-- and a hardcoded list would mean a migration every time a run type appears.
CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL,
    model           TEXT NOT NULL,
    world_id        INTEGER REFERENCES worlds(id),
    target_entities TEXT,
    status          TEXT NOT NULL DEFAULT 'running'
                    CHECK(status IN ('running','done','failed','blocked','stopped')),
    detail          TEXT NOT NULL DEFAULT '',
    -- An interrupted run's rows survive, MARKED, so a half-scanned chapter is
    -- never mistaken for a finished one.
    complete        INTEGER NOT NULL DEFAULT 0,
    created_at      REAL NOT NULL,
    finished_at     REAL
);

CREATE TABLE IF NOT EXISTS run_events (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    label         TEXT NOT NULL,
    status        TEXT NOT NULL CHECK(status IN ('ok','failed','skipped')),
    target_kind   TEXT,
    target_id     INTEGER,
    seconds       REAL,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    stats         TEXT NOT NULL DEFAULT '{{}}',
    error         TEXT,
    log_file      TEXT,
    created_at    REAL NOT NULL
);

-- ==========================================================================
-- P1 OF THE MANUSCRIPT-TO-WIKI PLAN (2026-09-02): the record the rest of the
-- plan writes to. Each table is read by a later phase; creating them first
-- lets every phase ship against a schema that already exists.
-- ==========================================================================

-- Who uses a situational alias, and where. Several speakers may call two
-- different people "Junior"; the alias row belongs to its owner, and this
-- says who says it. NULL speaker = the narrator.
CREATE TABLE IF NOT EXISTS alias_uses (
    id          INTEGER PRIMARY KEY,
    alias_id    INTEGER NOT NULL REFERENCES aliases(id) ON DELETE CASCADE,
    speaker_id  INTEGER REFERENCES entities(id) ON DELETE CASCADE,
    sentence_id INTEGER REFERENCES sentences(id),   -- NULL: attributed by hand
    UNIQUE(alias_id, speaker_id, sentence_id)
);
CREATE INDEX IF NOT EXISTS idx_alias_uses_alias ON alias_uses(alias_id);

-- The census (plan 4.1): every capitalised name the manuscript uses, counted
-- before any model runs, with the ruling on what it is and who ruled.
CREATE TABLE IF NOT EXISTS cast_candidates (
    id            INTEGER PRIMARY KEY,
    world_id      INTEGER NOT NULL,
    name          TEXT NOT NULL,          -- as the manuscript writes it most often
    uses          INTEGER NOT NULL DEFAULT 0,
    cap_ratio     REAL NOT NULL DEFAULT 0,
    first_chapter INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    -- ...AND WHERE IT LAST APPEARS (2026-09-04, his ruling). The census
    -- reads every chapter of the book - before any scan - and was throwing
    -- the far end of the distribution away, while window nomination waits
    -- on a mentions index that only exists for SCANNED chapters. Collected
    -- in the same walk for nothing; the cast list reads it.
    last_chapter  INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    kind_cue      TEXT,                   -- mechanical guess, may be NULL
    ruling        TEXT NOT NULL DEFAULT 'pending'
                  CHECK(ruling IN ('pending','entity','alias','word','title','banished')),
    ruled_kind    TEXT,                   -- when ruling = entity
    ruled_owner   INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    ruled_by      TEXT NOT NULL DEFAULT 'none'
                  CHECK(ruled_by IN ('none','mechanical','model','author')),
    ruled_at      REAL,
    -- WHICH RUN RULED IT. Every other model-made row carries this and the
    -- census did not, so a census run could not say what it had achieved
    -- except by inferring it from a time window. His note 2026-09-03: a run
    -- must state what it actually DID, and that has to be exact.
    run_id        INTEGER REFERENCES runs(id),
    UNIQUE(world_id, name)
);

-- A delete that stays deleted is the EXISTING `tombstones` table (kind
-- 'entity'), which extract.tombstoned() already reads; no second table.

-- What a stopped chapter finished (plan 5.3), so a rescan resumes at the
-- next kind rather than reading the chapter again.
CREATE TABLE IF NOT EXISTS chapter_progress (
    chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    run_id     INTEGER NOT NULL,
    kinds_done TEXT NOT NULL DEFAULT '',  -- comma list: entities,events,...
    state      TEXT NOT NULL DEFAULT 'partial' CHECK(state IN ('partial','done')),
    -- THE CHAPTER'S TEXT WHEN THIS WAS WRITTEN. Resuming is keyed on it
    -- rather than on the run: a chapter he edited since the stop is a
    -- different chapter, and skipping a kind "already answered" would file
    -- the rest of the answers against prose that has moved.
    text_hash  TEXT NOT NULL DEFAULT '',
    updated_at REAL,
    PRIMARY KEY (chapter_id, run_id)
);

-- Search synonyms (plan 12.1): a concept and the words it expands to,
-- '|' separated. world_id 0 is a shipped default; a world's own row wins.
CREATE TABLE IF NOT EXISTS search_terms (
    id       INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL DEFAULT 0,
    concept  TEXT NOT NULL,
    words    TEXT NOT NULL,
    UNIQUE(world_id, concept)
);

CREATE TABLE IF NOT EXISTS token_log (
    id             INTEGER PRIMARY KEY,
    run_id         INTEGER REFERENCES runs(id),
    task           TEXT NOT NULL,
    model          TEXT NOT NULL,
    provider       TEXT,
    world_id       INTEGER REFERENCES worlds(id),
    chapter_id     INTEGER,
    call_kind      TEXT,
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    -- WHICH TRY THIS WAS. The reject ladder narrows and re-asks, and a run
    -- that went badly is exactly the one that paid twice for a chapter -
    -- which a ledger counting only accepted answers understates.
    attempt        INTEGER NOT NULL DEFAULT 1,
    -- WHAT IT COST IN TIME, not only in tokens. On a local model time is the
    -- currency (his rule 1), and "which call kind is slow" was unanswerable
    -- without this: run 4's chapters took 240 to 605 seconds over 6 to 9
    -- calls and nothing said which of them.
    seconds        REAL,
    -- Where the backend reports it. A reasoning model spending 1,100 to
    -- 3,900 output tokens thinking is invisible in `output_tokens` alone,
    -- and that invisibility is what made the `think` dial guesswork.
    thinking_tokens INTEGER,
    overridden_cap INTEGER NOT NULL DEFAULT 0,
    created_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_token_log_time ON token_log(created_at);

-- ==========================================================================
-- THE LAB  --  DESIGNED, NOT BUILT (marked 2026-09-03)
-- ==========================================================================
-- NOTHING IN THE APPLICATION TOUCHES THESE THREE TABLES. They are kept
-- because the design is worth keeping, not because they are live, and this
-- header is here so nobody reads them as machinery that exists.
--
-- The intent: two live worlds by default -- the shipped Opus benchmark and
-- the run under test. What survives every run forever is Alice's page, its
-- facts and the scorecard; whole worlds are kept only if the author asks.
--
-- `test_schema_wired` lists them as knowingly unbuilt and FAILS if anything
-- starts writing them without this note coming off.
CREATE TABLE IF NOT EXISTS lab_runs (
    id           INTEGER PRIMARY KEY,
    label        TEXT NOT NULL,
    model        TEXT,
    profile      TEXT,
    depth        TEXT,
    is_benchmark INTEGER NOT NULL DEFAULT 0,
    started_at   REAL,
    finished_at  REAL
);

CREATE TABLE IF NOT EXISTS lab_scores (
    lab_run_id INTEGER NOT NULL REFERENCES lab_runs(id) ON DELETE CASCADE,
    metric     TEXT NOT NULL,
    grouping   TEXT NOT NULL DEFAULT '',
    value      REAL,
    UNIQUE(lab_run_id, metric, grouping)
);

CREATE TABLE IF NOT EXISTS lab_keep (
    id         INTEGER PRIMARY KEY,
    lab_run_id INTEGER NOT NULL REFERENCES lab_runs(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL
               CHECK(kind IN ('alice_article','alice_facts','scorecard')),
    payload    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(_target(path))
    con.row_factory = sqlite3.Row
    from . import db as _db
    con.create_function("WM_WORDS", 1, _db.word_count, deterministic=True)
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 10000")
    con.execute("PRAGMA journal_mode = WAL")
    return con


# COLUMNS THE OLD APP STILL NEEDS, added during the transition (2026-08-30).
#
# The rebuilt schema dropped both on purpose. They are back because the OLD
# surfaces - the wiki, the timeline, the entity pages, the alias queue - now
# read this database, and porting twelve query sites in the middle of a
# cutover is the wrong trade against two columns.
#
#   facts.chapter_id   A CACHE of the primary citation's chapter, nothing more.
#                      `citations` is still the truth: a fact can rest on
#                      sentences in several chapters and this names only the
#                      first. `intake` fills it when it files the citation, so
#                      it cannot drift from what it caches.
#   aliases.approved   The old alias queue's flag. `db.init()` reads it before
#                      it would create it, so without this the OLD schema's own
#                      migration cannot run at all.
#   entities.refined_model
#                      Which model last refined an entity - a display field on
#                      the wiki index. The rebuilt record keeps provenance per
#                      ROW rather than per entity, so nothing fills this yet
#                      and the wiki simply shows nothing there.
#
# BOTH SHOULD GO when their surfaces are properly ported. Recorded here rather
# than in a migration file so the next reader finds the reason beside the code.
# THE TWO LIFECYCLE VOCABULARIES, and the one place they meet.
#
# The rebuilt record says a row is `provisional | canon | obsolete | flagged`.
# The old app says an entity is `active | dormant | pending_approval`. Both are
# now writing to the same table, and a CHECK that admits only one of them stops
# the old surfaces dead - `pending_approval` is what the old entity queue
# writes on every approval.
#
# So the constraint admits both FOR NOW. It is a widening, not a removal: junk
# is still rejected, and the rebuilt pipeline never writes an old value. When
# the entity surfaces cross over, this narrows again and the old three go.
#
# SQLite cannot alter a CHECK, so this rebuilds the table - and REFUSES to if
# it is not empty, because a rebuild that silently drops rows during a cutover
# is the worst thing in this file.
def _status_vocabularies() -> dict:
    """`{table: (allowed, ...)}` - the UNION of what both schemas permit.

    Read from the two schema constants rather than written down, so it cannot
    drift when either changes. Only two tables actually clash today - the old
    `entities` says active/dormant/pending_approval and the old `threads` says
    open/paid_off/abandoned - but computing it means the third will be handled
    the day someone adds it.
    """
    import re

    from . import db as _db
    out: dict = {}
    for schema in (_db.SCHEMA, SCHEMA):
        for m in re.finditer(
                r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);",
                schema, re.S):
            table, body = m.group(1), m.group(2)
            c = re.search(
                r"status\s+TEXT[^,]*?CHECK\(status IN \(([^)]*)\)\)",
                body, re.S)
            if c:
                out.setdefault(table, [])
                for v in re.findall(r"'([^']+)'", c.group(1)):
                    if v not in out[table]:
                        out[table].append(v)
    return {k: tuple(v) for k, v in out.items()}


def _reference(schema: str) -> dict:
    """`{table: {column: (type, notnull, default)}}` for a schema, by building
    it in memory and asking sqlite rather than parsing the SQL.

    A hardcoded list of "columns the other schema lacks" would be right on the
    day it was written and wrong by the next edit. This cannot drift: it reads
    whatever the schema constant actually says.
    """
    mem = sqlite3.connect(":memory:")
    try:
        mem.executescript(schema)
        out: dict = {}
        for (t,) in mem.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"):
            out[t] = {r[1]: (r[2], r[3], r[4]) for r in
                      mem.execute(f"PRAGMA table_info({t})")}
        return out
    finally:
        mem.close()


def _reconcile_columns(con) -> list:
    """Add any column this schema defines that a live table is missing.

    Only ADDS, never alters or drops. Every column the rebuilt schema
    contributes to a shared table carries a default, so this is safe on
    populated rows as well as empty ones.
    """
    added = []
    for table, cols in _reference(SCHEMA).items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if not have:
            continue                      # no such table yet; the script makes it
        for name, (typ, notnull, default) in cols.items():
            if name in have:
                continue
            decl = typ or "TEXT"
            if notnull:
                decl += " NOT NULL DEFAULT " + (
                    str(default) if default is not None else "''")
            elif default is not None:
                decl += " DEFAULT " + str(default)
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            added.append(f"{table}.{name}")
    return added


def _old_status_defaults() -> dict:
    """`{table: default}` from the OLD schema, read rather than written down.

    THE DEFAULT MUST SERVE THE OLDER WRITER, per table. `threads` is the worst
    case and the reason this exists: both schemas have a `threads.status`, and
    they mean DIFFERENT AXES - the old one is open/paid_off/abandoned, the new
    one is the record lifecycle, which is why the rebuilt schema also carries
    `thread_state`. Old code writes nothing and means "open"; `intake` writes
    'provisional' out loud. So the default is the old one's, and the new
    pipeline is unaffected because it never relies on it.

    ENTITIES ARE THE EXCEPTION, since 2026-08-30. Every entity query has been
    ported off the old vocabulary, so `pending_approval` is now a word nothing
    reads: a row defaulted to it would be invisible on every surface, which is
    precisely the bug the port was done to fix. The old writers still mean
    "awaiting approval" by saying nothing - they just say it in the new word
    now. TRANSLATED, not abandoned.
    """
    import re

    # {table: {old default: what the ported readers call it}}
    TRANSLATED = {"entities": {"pending_approval": "provisional"}}

    from . import db as _db
    out = {}
    for m in re.finditer(
            r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);",
            _db.SCHEMA, re.S):
        d = re.search(r"status\s+TEXT[^,]*?DEFAULT '([^']+)'", m.group(2), re.S)
        if d:
            table, value = m.group(1), d.group(1)
            out[table] = TRANSLATED.get(table, {}).get(value, value)
    return out


def _widen_status(con) -> None:
    for table, allowed in _status_vocabularies().items():
        row = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        # THE STATUS CLAUSE, not the whole table SQL. Searching the whole
        # definition said `threads` was already fine: every value happened to
        # appear somewhere in it, because the rebuilt table also has a
        # `thread_state` column whose own CHECK lists open/paid_off/abandoned.
        import re as _re
        clause = _re.search(r"CHECK\(status IN \(([^)]*)\)\)",
                            row["sql"] or "") if row else None
        if not row or not clause:
            continue
        if all(f"'{v}'" in clause.group(1) for v in allowed):
            continue
        n = con.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
        if n:
            # Loud, and not fatal: the app still runs, the old surfaces are
            # the ones that break, and that is a far better failure than
            # quietly rebuilding a table with rows in it.
            import logging
            logging.getLogger("wikimatica").warning(
                "%s has %d rows and a narrow status constraint; the old "
                "surfaces will fail to write to it until it is rebuilt "
                "empty", table, n)
            continue
        import re as _re
        sql = _re.sub(
            r"CHECK\(status IN \([^)]*\)\)",
            "CHECK(status IN (" + ",".join(f"'{v}'" for v in allowed) + "))",
            row["sql"] or "", count=1)
        old_default = _old_status_defaults().get(table)
        if old_default:
            # A lambda, not a `` template: the replacement carries a
            # quoted literal, and a backreference beside one is an
            # escaping accident waiting to happen. It already happened
            # once, and produced a CREATE TABLE with the column name
            # eaten - "unrecognized token".
            # `(?m)^\s*status` - anchored to the start of a column line.
            # Without the anchor this matched `narrative_status`, which is the
            # FIRST "status" in the entities table, and quietly rewrote that
            # column's default instead. A regex over DDL needs to know what a
            # column boundary is.
            sql = _re.sub(r"(?m)^(\s*status\s+TEXT NOT NULL DEFAULT )'[^']*'",
                          lambda m: m.group(1) + "'" + old_default + "'",
                          sql, count=1)
        if sql == row["sql"]:
            continue
        con.execute(f"DROP TABLE {table}")
        con.execute(sql)


LEGACY_COLUMNS = (
    ("facts", "chapter_id", "INTEGER REFERENCES chapters(id)"),
    # ADDITIVE AND NULLABLE, so no rebuild: `_widen_cited_by` had to rename,
    # rebuild and copy because it grew a CHECK constraint, and rebuilding a
    # table with rows in it is where migrations go wrong. A new nullable
    # column needs none of that, and NULL is the honest value for every
    # citation made before anything was asked how sure it was.
    ("citations", "certainty", "REAL"),
    ("aliases", "approved", "INTEGER NOT NULL DEFAULT 0"),
    # An article written before a run could claim it keeps NULL, which is the
    # honest value: nothing knows which run wrote it.
    ("pages", "run_id", "INTEGER"),
    ("entities", "refined_model", "TEXT NOT NULL DEFAULT ''"),
)


def init(path: Path | None = None) -> None:
    """Create the database. The schema is DESIGNED rather than evolved - the
    one thing the wipe buys, and worth spending - so the only thing resembling
    a migration here is `LEGACY_COLUMNS`, which exists solely to keep the old
    app's surfaces running until they cross over."""
    target = _target(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    con = connect(target)
    try:
        # BOTH SCHEMAS BUILD THE SAME FILE NOW, and either may get there
        # first: the app runs this one first, but a test that constructs the
        # old schema by hand and then calls `db.init()` arrives the other way
        # round. When the old one won, `facts` already existed without `pred`
        # and this script died on an index over a column that was never made.
        #
        # So: try, and if the tables are there but thinner than this schema
        # expects, widen them and try again. Only ever ADDING columns, every
        # one of which carries a default.
        try:
            con.executescript(SCHEMA)
        except sqlite3.OperationalError:
            _reconcile_columns(con)
            con.executescript(SCHEMA)
        _reconcile_columns(con)
        # NOT seeding `task_strengths` here, and the schema test is right to
        # forbid it: an EMPTY strengths table is the intended starting state,
        # because `UnassignedTask` exists so an unassigned call REFUSES rather
        # than quietly defaulting. Seeding is something the APPLICATION does
        # on startup - a deliberate act - not a property of the schema.
        _widen_status(con)
        _widen_cited_by(con)
        for table, column, decl in LEGACY_COLUMNS:
            have = {r["name"] for r in con.execute(
                f"PRAGMA table_info({table})")}
            if column not in have:
                con.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        con.commit()
    finally:
        con.close()


def _widen_cited_by(con) -> None:
    """Let an existing `citations` table accept `unverified`.

    THE ONE PLACE A CHECK HAD TO GROW WITH ROWS IN IT. `_widen_status` can
    rebuild only an EMPTY table, deliberately - rebuilding one with rows is
    where migrations go wrong, and this schema is designed rather than
    migrated. But a citation vocabulary that cannot say "the model pointed
    here and the words disagree" is a record that lies by omission, and the
    file already holds thousands of rows.

    Rename, let `SCHEMA` build the new table and its indexes, copy, drop. The
    copy names every column, so a future column added to this table does not
    silently shift the mapping.
    """
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                      "AND name='citations'").fetchone()
    if not row or "'unverified'" in (row["sql"] or ""):
        return
    cols = [r["name"] for r in con.execute("PRAGMA table_info(citations)")]
    names = ", ".join(cols)
    con.execute("ALTER TABLE citations RENAME TO citations_old")
    con.executescript(SCHEMA)          # rebuilds the table
    con.execute(f"INSERT INTO citations ({names}) SELECT {names} "
                "FROM citations_old")
    con.execute("DROP TABLE citations_old")
    # AND AGAIN, FOR THE INDEXES. An index FOLLOWS its table through a rename
    # while KEEPING its name, so the first pass's
    # `CREATE INDEX IF NOT EXISTS citations_target` found the name already
    # taken - by the index now sitting on `citations_old` - and skipped it.
    # Dropping the old table then took the index with it, and the rebuild
    # finished with a correct table and NO INDEXES: rehearsed on a copy of his
    # live file, which is the only reason this was caught. Four scans of
    # 1,840 citations on every queue page is not something anyone would
    # notice until the record was much bigger.
    con.executescript(SCHEMA)
    con.commit()


def frozen(row, field: str) -> bool:
    """Is this column pinned against machine edits on this row?

    Protection answers "what may act on this row"; frozen_fields answers it per
    COLUMN, which is what lets a corrected in_world_date stay put while the
    event's description stays machine-editable.
    """
    if row is None:
        return False
    try:
        raw = row["frozen_fields"]
    except (KeyError, IndexError, TypeError):
        return False
    return field in {f.strip() for f in (raw or "").split(",") if f.strip()}


def may_destroy(row) -> bool:
    """May a machine merge, move, obsolete or overwrite this row?

    Enrichment is a different question and is always allowed on `no-destroy` --
    that distinction is the whole reason protection replaced the old three-state
    `authority` column, which could not express it and was consequently never
    set on a single row in a real database.
    """
    if row is None:
        return False
    try:
        return row["protection"] == "open"
    except (KeyError, IndexError, TypeError):
        return False


def now() -> float:
    return time.time()
