"""SQLite layer. One database for the whole library."""
import json
import shutil
import sqlite3
import time
from pathlib import Path

# THE APP RUNS ON ONE DATABASE, and it is the rebuilt one (2026-08-30).
#
# His call: *"we don't want ANYTHING in the current app to point to the old
# app."* This module keeps its own schema and its own queries - the wiki, the
# queue, the entity pages and the settings all still speak it - but they now
# speak it to `wikimatica-next.db`. The two schemas overlap on 27 tables; the
# rebuilt one carries three legacy columns for the rest (db_next.LEGACY_COLUMNS)
# and `db.init()`'s own ALTER block supplies `authority` and `curated`.
#
# `wikimatica.db` IS DELIBERATELY LEFT ON DISK, untouched, so the OLD release
# still opens it. Nothing in this app reads it any more.
#
# Rehearsed before it was done: 47 of 47 routes answered on the merged file.
DB_PATH = Path(__file__).resolve().parent.parent / "wikimatica-next.db"
LEGACY_DB_PATH = Path(__file__).resolve().parent.parent / "wikimatica.db"
BACKUP_KEEP = 10


def adopt_legacy_db() -> bool:
    """One-time rename of a pre-rename autowiki.db to wikimatica.db.
    Guarded on DB_PATH's real filename so tests overriding DB_PATH with a
    temp path can never touch a real database."""
    if DB_PATH.name != "wikimatica.db" or DB_PATH.exists():
        return False
    legacy = DB_PATH.parent / "autowiki.db"
    if not legacy.is_file():
        return False
    legacy.rename(DB_PATH)
    for sidecar in ("-wal", "-shm"):
        old = legacy.parent / (legacy.name + sidecar)
        if old.exists():
            old.rename(DB_PATH.parent / (DB_PATH.name + sidecar))
    return True


def backup(label: str = "") -> Path | None:
    """Timestamped copy of the database; prunes to the newest BACKUP_KEEP.
    Called at every server start, before migrations run. The backup folder
    sits next to the database, so tests using a temp DB_PATH never touch
    (or prune!) the real backups."""
    adopt_legacy_db()
    if not DB_PATH.is_file():
        return None
    backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # A LABEL IS NOT DECORATION. Names are second-resolution, so two backups
    # in the same second collide — and the case where that happens is exactly
    # the dangerous one: restore takes a safety snapshot of the DAMAGED
    # database, which would overwrite the good snapshot it is restoring from
    # and then faithfully copy the damage back. The label keeps them apart,
    # and it also says in the filename why the copy exists.
    dest = backup_dir / f"wikimatica-{stamp}{'-' + label if label else ''}.db"
    n = 1
    while dest.exists():
        dest = backup_dir / f"wikimatica-{stamp}{'-' + label if label else ''}-{n}.db"
        n += 1
    # sqlite backup API copies safely even if another process holds the file.
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    # HOW MANY TO KEEP IS THE AUTHOR'S SETTING, not this function's opinion.
    # BACKUP_KEEP is only the fallback for the case this runs in most often:
    # server start, before migrations, when the settings table may not exist
    # yet. Without this read there would be two retention rules that disagree
    # — the cleanup page would offer to keep 30 and this would silently cut
    # back to 10 on the next start.
    keep = BACKUP_KEEP
    try:
        probe = sqlite3.connect(dest)
        row = probe.execute("SELECT value FROM settings WHERE key = ?",
                            ("prune_backups_keep",)).fetchone()
        probe.close()
        if row and str(row[0]).strip().lstrip("-").isdigit():
            keep = max(1, int(row[0]))     # never the copy just taken
    except sqlite3.Error:
        pass
    # BY MODIFICATION TIME, NOT BY NAME. Names carry a label after the
    # timestamp, and the timestamp is only second-resolution, so a name
    # sort puts "...-before-cleanup.db" ahead of "...-extra.db" taken in
    # the same second and deletes the safety copy as though it were the
    # oldest. mtime is the actual order things happened in.
    old = sorted(backup_dir.glob("wikimatica-*.db"),
                 key=lambda f: f.stat().st_mtime)[:-keep]
    for p in old:
        # The -wal and -shm go with it. Left behind they outlive every backup
        # they belonged to and the folder grows without limit.
        for f in [p] + [p.with_name(p.name + sc) for sc in ("-wal", "-shm")]:
            f.unlink(missing_ok=True)
    return dest

# THE NOTE KINDS, once. The list was written out in this schema's CHECK,
# twice in `notes.html` and again in `entity.html` — four copies, and a kind
# the schema accepts that a form does not offer is a note that cannot be
# filed by hand. `inbox` leads because it is what an unfiled note is.
# BUILT-IN KINDS A WORLD MAY SWITCH OFF. A new world starts with the five
# that fit any book; species is offered where the book has them. A world made
# before this existed has no stored choice and keeps all six.
OPTIONAL_KINDS = ("species",)


def kinds_off(con: sqlite3.Connection, world_id: int) -> set[str]:
    """Optional built-in kinds this world has switched off. A kind the world
    already holds an entity of is never off: no row is left without its kind."""
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (f"kinds_off:{world_id}",)).fetchone()
    if not row:
        return set()
    try:
        off = {k for k in json.loads(row["value"]) if k in OPTIONAL_KINDS}
    except (TypeError, ValueError):
        return set()
    if off:
        marks = ",".join("?" * len(off))
        off -= {r["type"] for r in con.execute(
            f"SELECT DISTINCT type FROM entities WHERE world_id=? "
            f"AND type IN ({marks})", (world_id, *off))}
    return off


def set_kind(con: sqlite3.Connection, world_id: int, kind: str,
             on: bool) -> None:
    if kind not in OPTIONAL_KINDS:
        return
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (f"kinds_off:{world_id}",)).fetchone()
    try:
        off = set(json.loads(row["value"])) if row else set()
    except (TypeError, ValueError):
        off = set()
    off = (off - {kind}) if on else (off | {kind})
    con.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (f"kinds_off:{world_id}", json.dumps(sorted(off))))


def new_world_defaults(con: sqlite3.Connection, world_id: int) -> None:
    """What a world made from now on starts with: the five default kinds."""
    for kind in OPTIONAL_KINDS:
        set_kind(con, world_id, kind, False)


# HOW ONE MANUSCRIPT STANDS TO ANOTHER IN STORY TIME. Reading order is the
# stories' and works' own `ord`; this is the other order, and both sort
# mechanically. '' and `independent` leave a manuscript where it is read.
WORK_RELATIONS = (
    ("", "No relationship"),
    ("continuation", "Continuation of"),
    ("prequel", "Prequel to"),
    ("parallel", "Parallel to"),
    ("independent", "Independent story"),
)


# What a chapter is for. Generation reads the first two; the story's order,
# first appearances and the timeline use only the first.
CHAPTER_ROLES = (("manuscript", "Manuscript"),
                 ("reference", "Reference material"),
                 ("excluded", "Excluded"))


def chapter_no(row) -> str:
    """A chapter's number as the manuscript gives it, else its position."""
    try:
        label = row["label"]
    except (KeyError, IndexError, TypeError):
        label = ""
    return str(label or row["ordinal"])


NOTE_TYPES = ("inbox", "intent", "misdirection", "planned", "retcon",
              "disambiguation")

SCHEMA = """
CREATE TABLE IF NOT EXISTS worlds (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    source_folder TEXT,
    tone TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    name TEXT NOT NULL,
    ord INTEGER NOT NULL DEFAULT 0,
    sub TEXT NOT NULL DEFAULT '',
    timeline TEXT NOT NULL DEFAULT 'main'
        CHECK(timeline IN ('main','side','supplemental')),
    time_base_chapter INTEGER REFERENCES chapters(id)
);
CREATE TABLE IF NOT EXISTS works (
    id INTEGER PRIMARY KEY,
    story_id INTEGER NOT NULL REFERENCES stories(id),
    title TEXT NOT NULL,
    source_path TEXT,
    ord INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    relation TEXT NOT NULL DEFAULT '',
    relation_to INTEGER,
    relation_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY,
    work_id INTEGER NOT NULL REFERENCES works(id),
    ordinal INTEGER NOT NULL,
    title TEXT,
    text TEXT NOT NULL DEFAULT '',
    content_hash TEXT,
    last_extracted_hash TEXT,
    story_day REAL,
    story_day_curated INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL DEFAULT 'manuscript',
    label TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval'
        CHECK(status IN ('active','dormant','pending_approval')),
    summary TEXT NOT NULL DEFAULT '',
    shared_across_worlds INTEGER NOT NULL DEFAULT 0,
    refined_model TEXT,
    narrative_status TEXT NOT NULL DEFAULT '',
    dup_hint_entity_id INTEGER,
    clarifier TEXT NOT NULL DEFAULT '',
    clarifier_curated INTEGER NOT NULL DEFAULT 0,
    created_at REAL,
    -- The entity's active life as a window. Nothing before debut_chapter or
    -- after retired_after_chapter attributes facts, aliases, relationships,
    -- or mentions here: a split-off does not exist before it splits off
    -- (Pinklia debuts at Ch 36), and the original stops owning the name after
    -- (Julia retires at Ch 25). Both are author rulings, and both are kept in
    -- sync with the ALTER migrations below — the custom-type CHECK rebuild
    -- recreates this table from THIS text.
    debut_chapter INTEGER REFERENCES chapters(id),
    retired_after_chapter INTEGER REFERENCES chapters(id),
    authority TEXT NOT NULL DEFAULT 'ai' CHECK(authority IN ('ai','semi','authorial'))
);
CREATE TABLE IF NOT EXISTS entity_types (
    id INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#888888',
    UNIQUE(world_id, key)
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    target_kind TEXT NOT NULL,     -- fact | relationship | thread | summary
    target_id INTEGER NOT NULL,
    action TEXT NOT NULL,          -- obsolete | update
    proposed TEXT NOT NULL DEFAULT '',  -- new text/JSON for update actions
    reason TEXT NOT NULL DEFAULT '',
    run_id INTEGER REFERENCES runs(id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','accepted','rejected')),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS aliases (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    alias TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    misspelling INTEGER NOT NULL DEFAULT 0,
    -- 'always': the name reliably means this entity. 'situational': it only
    -- applies sometimes ("Dad", "the misses") — it steers extraction through
    -- disambiguation but never counts raw mentions.
    scope TEXT NOT NULL DEFAULT 'always' CHECK(scope IN ('always','situational')),
    UNIQUE(entity_id, alias)
);
CREATE TABLE IF NOT EXISTS mentions (
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    chapter_id INTEGER NOT NULL REFERENCES chapters(id),
    count INTEGER NOT NULL,
    PRIMARY KEY (entity_id, chapter_id)
);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    chapter_id INTEGER REFERENCES chapters(id),
    statement TEXT NOT NULL,
    property TEXT NOT NULL DEFAULT '',
    value TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'canon' CHECK(status IN ('canon','obsolete','flagged')),
    model TEXT,
    created_at REAL,
    curated INTEGER NOT NULL DEFAULT 0,
    authority TEXT NOT NULL DEFAULT 'ai' CHECK(authority IN ('ai','semi','authorial'))
);
CREATE TABLE IF NOT EXISTS relationships (
    id INTEGER PRIMARY KEY,
    entity_a INTEGER NOT NULL REFERENCES entities(id),
    entity_b INTEGER NOT NULL REFERENCES entities(id),
    type TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    overview TEXT NOT NULL DEFAULT '',
    as_of_chapter INTEGER,
    directed_from INTEGER REFERENCES entities(id),
    first_seen_chapter INTEGER REFERENCES chapters(id),
    authority TEXT NOT NULL DEFAULT 'ai' CHECK(authority IN ('ai','semi','authorial')),
    UNIQUE(entity_a, entity_b, type)
);
CREATE TABLE IF NOT EXISTS threads (
    id INTEGER PRIMARY KEY,
    story_id INTEGER NOT NULL REFERENCES stories(id),
    description TEXT NOT NULL,
    planted_chapter INTEGER REFERENCES chapters(id),
    resolved_chapter INTEGER REFERENCES chapters(id),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','paid_off','abandoned')),
    authority TEXT NOT NULL DEFAULT 'ai' CHECK(authority IN ('ai','semi','authorial'))
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    story_id INTEGER NOT NULL REFERENCES stories(id),
    chapter_id INTEGER REFERENCES chapters(id),
    description TEXT NOT NULL,
    in_world_date TEXT,
    story_day REAL,
    story_day_curated INTEGER NOT NULL DEFAULT 0,
    authority TEXT NOT NULL DEFAULT 'ai' CHECK(authority IN ('ai','semi','authorial'))
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    world_id INTEGER REFERENCES worlds(id),
    type TEXT NOT NULL CHECK(type IN ('intent','misdirection','planned','retcon',
                                      'inbox','disambiguation')),
    body TEXT NOT NULL,
    target_kind TEXT,
    target_id INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
    entity_id INTEGER PRIMARY KEY REFERENCES entities(id),
    html TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'stub' CHECK(kind IN ('stub','prose','manual')),
    model TEXT,
    generated_at REAL,
    prior_html TEXT
);
-- One scene's manuscript text, digested down to the narrative it supports, so
-- an entity with too much material to fit the context window can be written
-- from digests instead of verbatim source. source_hash covers the scene text
-- AND the fact statements it backs, so editing either simply misses the cache
-- and a fresh digest is made; the writer keeps one digest per entity+chapter.
CREATE TABLE IF NOT EXISTS scene_digests (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    chapter_id INTEGER NOT NULL REFERENCES chapters(id),
    scene_ix INTEGER NOT NULL,
    source_hash TEXT NOT NULL,
    digest TEXT NOT NULL,
    model TEXT,
    created_at REAL,
    UNIQUE(entity_id, chapter_id, scene_ix)
);
-- The same trick applied to the fact appendix, for windows too small to hold
-- it. Keyed on a hash of the exact statements in the batch, so any edit simply
-- misses and a fresh digest is written. Lossier than the scene digests by
-- nature: the compressed facts lose their ids, so consolidation can no longer
-- rule on them, and the page is flagged saying so.
CREATE TABLE IF NOT EXISTS fact_digests (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    source_hash TEXT NOT NULL,
    digest TEXT NOT NULL,
    model TEXT,
    created_at REAL,
    UNIQUE(entity_id, source_hash)
);
CREATE TABLE IF NOT EXISTS flags (
    id INTEGER PRIMARY KEY,
    world_id INTEGER REFERENCES worlds(id),
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    entity_id INTEGER REFERENCES entities(id),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK(status IN ('open','dismissed','suppressed_by_note'))
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('scan','refine','generate','rebuild')),
    model TEXT NOT NULL,
    world_id INTEGER REFERENCES worlds(id),
    target_entities TEXT,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK(status IN ('running','done','failed','blocked','stopped')),
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    -- When the run stopped being 'running'. NULL while it still is. The
    -- persistent indicator needs it to know a run finished RECENTLY rather
    -- than at some point in the past: without it, a completion notice would
    -- either be missed (if the browser was not watching) or shown forever.
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS token_log (
    id INTEGER PRIMARY KEY,
    run_id INTEGER REFERENCES runs(id),
    task TEXT NOT NULL,
    model TEXT NOT NULL,
    world_id INTEGER REFERENCES worlds(id),
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    overridden_cap INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    label TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ok','failed','skipped')),
    seconds REAL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    log_file TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('affiliation','cluster','variant','family','manual')),
    auto_key TEXT,
    summary TEXT NOT NULL DEFAULT '',
    description_html TEXT NOT NULL DEFAULT '',
    page_kind TEXT NOT NULL DEFAULT 'stub' CHECK(page_kind IN ('stub','prose','manual')),
    model TEXT,
    generated_at REAL,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','dismissed')),
    manual_members INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_groups_auto ON groups(world_id, auto_key)
    WHERE auto_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS group_members (
    group_id INTEGER NOT NULL REFERENCES groups(id),
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    PRIMARY KEY (group_id, entity_id)
);
CREATE TABLE IF NOT EXISTS reader_model (
    story_id INTEGER PRIMARY KEY REFERENCES stories(id),
    knows TEXT NOT NULL DEFAULT '[]',
    believes TEXT NOT NULL DEFAULT '[]',
    wonders TEXT NOT NULL DEFAULT '[]',
    as_of_chapter INTEGER,
    model TEXT,
    generated_at REAL
);
CREATE TABLE IF NOT EXISTS spinoff_proposals (
    entity_id INTEGER PRIMARY KEY REFERENCES entities(id),
    source_entity_id INTEGER NOT NULL REFERENCES entities(id),
    reason TEXT NOT NULL DEFAULT '',
    fact_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS tombstones (
    id INTEGER PRIMARY KEY,
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    kind TEXT NOT NULL CHECK(kind IN ('entity','alias')),
    entity_id INTEGER,
    value TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(world_id, kind, entity_id, value)
);
-- Fact pairs the author has ruled can coexist: either they rejected the
-- duplicate proposal outright, or they accepted it while keeping both. The
-- duplicate sweep never groups a remembered pair again, so a ruling sticks
-- instead of the same cards returning after every cleanup.
CREATE TABLE IF NOT EXISTS dedup_ok (
    fact_a INTEGER NOT NULL REFERENCES facts(id),
    fact_b INTEGER NOT NULL REFERENCES facts(id),
    PRIMARY KEY (fact_a, fact_b)
);
-- Spelling clusters the author ruled "never flag again": every member
-- spelling, lowercased. A cluster is only exempt while ALL its members are
-- here, so a NEW drifted spelling joining an ignored cluster still flags.
CREATE TABLE IF NOT EXISTS term_ignores (
    world_id INTEGER NOT NULL REFERENCES worlds(id),
    term TEXT NOT NULL,
    PRIMARY KEY (world_id, term)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mentions_chapter ON mentions(chapter_id);
CREATE INDEX IF NOT EXISTS idx_token_log_time ON token_log(created_at);
"""

DEFAULT_SETTINGS = {
    # '' = not yet decided; 'carried' | 'fresh' once the carry-over screen
    # (the 0.3 -> 0.4 database handover) has been answered. See scan.carry_pending.
    "carry_choice": "",
    # {world_id: [source paths]} of manuscripts DELETED from the wiki whose
    # files stay on disk - the folder sync skips them. ingest.work_ignores.
    "work_ignores": "{}",
    "window_hours": "5",
    "window_capacity_tokens": "2000000",
    "cap_percent": "20",
    # Legacy pre-provider keys, kept so old settings posts and tests never
    # KeyError; live code reads the provider_* blobs below.
    # Cost of a call relative to Sonnet, for the subscription backend where
    # there are no dollars to meter. Sonnet 5 is $2/$10 per Mtok, Haiku 4.5
    # $1/$5 and Opus 5 $5/$25, so the ratios are 0.5 / 1.0 / 2.5. The
    # numbers this shipped with (0.25 / 1.0 / 5.0) charged Haiku half what
    # it costs and Opus double. Legacy key: only read to seed the blob
    # below on an install that predates providers.
    "model_weights": json.dumps({"haiku": 0.5, "sonnet": 1.0, "opus": 2.5}),
    "default_scan_model": "haiku",
    "default_prose_model": "sonnet",
    "stub_mention_threshold": "5",
    # Off: a small context window shortens the article to fit, which always
    # produces a complete page. On: the requested length is kept and the WINDOW
    # gives way instead, so the answer can be cut off mid-article and the model
    # writes long from thin grounding. The prompt itself is still never allowed
    # to overflow, because Ollama truncates an oversized prompt silently and
    # the model then never sees its instructions at all.
    "length_ignores_window": "0",
    "llm_concurrency": "2",
    "max_thinking_tokens": "2048",
    "banned_phrases": json.dumps([
        "it's worth noting", "it is worth noting", "serves as", "plays a pivotal role",
        "plays a crucial role", "little did", "masterfully", "poignant", "shocking twist",
        "in the end,", "ultimately,", "arguably", "perhaps most",
    ]),
    # ---- AI backends. One JSON blob per provider so switching the active
    # provider never wipes another's config. budget_mode: weighted_window
    # (subscription meter) | dollars (per-model $/Mtok pricing) | none
    # (plain token counts, no cap). pricing values are $ per 1M tokens;
    # dollar_cap 0 = meter only, no gate.
    "setup_done": "0",
    "theme": "parchment",
    # When set, the Library's "start the local server" button runs THIS
    # command instead of auto-starting Ollama/LM Studio — point it at your
    # own script to fire a different stack.
    "local_server_command": "",
    # Off by default: starting a local server loads a model into VRAM, so it
    # happens only when the author has asked for it (this, or a Start click).
    "local_autostart": "0",
    # Housekeeping policy (item 7). Visible and adjustable rather than
    # a chore anyone has to remember; a cleanup prunes MACHINERY only.
    "prune_runs_days": "90",
    "prune_runs_min": "25",
    "prune_tokens_days": "180",
    "prune_call_logs_days": "30",
    # Successful call logs kept on disk. Failed ones are never pruned by
    # either rule — see providers.base.LOG_KEEP for why the old flat 300 lost
    # the evidence of every real run.
    "prune_call_logs_keep": "2000",
    "prune_backups_keep": "10",

    # Updates (item 8). The check is ON by default with no setup prompt: the
    # userbase is non-technical writers, and a question about GitHub polling
    # during setup asks them to decide something they have no basis to
    # decide. The price is paid in disclosure instead -- a README sentence
    # and a one-click toggle -- and the request carries no identifiers.
    "update_check_enabled": "1",
    "update_channel": "notable",
    "update_state": "",

    # The story-clock prefilter (item 9). DEFAULT OFF ON PURPOSE: it is the
    # only setting in the app that changes what the model is shown, and the
    # plan says to verify the dates still land before trusting it. Measured
    # saving when switched on: 40% of clock tokens at "full", 78% at "cheap".
    # Verify with scripts/verify_clock_filter.py, then choose.
    "clock_prefilter": "off",

    # Cost preflight (item 10). A run asks first if ANY of these trips.
    # Defaults chosen from his own token_log -- 711 real calls, mean 8,268 in
    # / 1,659 out -- so 20 calls is 13c on flash-lite and $1.66 on opus, and
    # 25c is 38 flash-lite calls but only 3 on opus. That spread is the whole
    # reason both exist rather than one of them.
    "preflight_calls": "20",
    "preflight_dollars": "0.25",
    # His ruling 2026-08-29: a quarter of what is left. On a $5 budget that is
    # $1.25, roughly a quarter of what his entire 90-chapter world cost.
    "preflight_budget_pct": "25",
    # {"provider:model": {"calls": 5, "dollars": 0.10}} -- global values with
    # a per-model override, keyed like model_speeds and pricing.
    "preflight_overrides": "{}",
    # The Library's demo-world offer: "1" once the author dismissed it.
    "demo_dismissed": "0",
    # Measured generation speeds per model selector: {"pid:model": {"tps": N,
    # "at": ts}} — filled by the Settings speed test, used for run ETAs.
    "model_speeds": "{}",
    # {"<provider>:<model>:<credential fingerprint>": {ok, detail, fix}} —
    # whether a task model actually ANSWERS a call. A backend can list a
    # model id it then refuses to serve, so setup probes each task model
    # once with a tiny generation and caches the verdict here; rotating the
    # key changes the fingerprint and re-probes.
    "model_probe_cache": "{}",
    # What the author's own edits become: authorial (locked) | semi (AI must
    # propose changes) | ai (freely updatable).
    "default_author_authority": "authorial",
    # THE LOCAL SERVER (his ruling 2026-12-26: "The default should be local
    # backend"). It was `claude_cli`, so a fresh copy on a PC with Claude Code
    # installed and signed in read a manuscript through it unasked. A local
    # server with no model set runs nothing until Setup is done, and says so.
    # `ai.DEFAULT_PROVIDER` is the same word for an unreadable setting.
    "ai_provider": "openai_compat",
    "task_providers": json.dumps({"scan": "", "prose": "", "utility": ""}),
    "provider_claude_cli": json.dumps({
        # Written true when somebody picks this backend (`ai.mark_chosen`).
        # Until then its models are in no list: see `ai.is_configured`. A blob
        # from before 1.0.0 has no such key and reads as chosen.
        "enabled": False,
        # Per-model window overrides, {model id: tokens}.
        # Empty by default: the provider's own table answers. Here so
        # the escape hatch is VISIBLE in Settings rather than being a
        # thing you can only find by reading the source.
        "context_limits": {},
        "models": ["haiku", "sonnet", "opus",
                   "claude-sonnet-4-6", "claude-opus-4-6"],
        # Older generations ship configured but hidden — unhide with the
        # models textarea ("-" prefix) when wanted.
        "hidden_models": ["claude-sonnet-4-6", "claude-opus-4-6"],
        "nicknames": {"claude-sonnet-4-6": "Sonnet 4.6",
                      "claude-opus-4-6": "Opus 4.6"},
        "scan_model": "haiku", "prose_model": "sonnet", "utility_model": "haiku",
        # Relative to Sonnet 5, from the published $/Mtok — see model_weights
        # above. The older generation is listed explicitly because the
        # matcher falls back to a SUBSTRING match, and "sonnet" would
        # otherwise charge Sonnet 4.6 ($3/$15) at Sonnet 5's rate.
        "budget_mode": "weighted_window",
        "weights": {"haiku": 0.5, "sonnet": 1.0, "opus": 2.5,
                    "claude-sonnet-4-6": 1.5, "claude-opus-4-6": 2.5},
    }),
    "provider_agent_cli": json.dumps({
        "preset": "codex",
        "argv": ["codex", "exec", "--sandbox", "read-only",
                 "--skip-git-repo-check", "--model", "{model}", "-"],
        "prompt_via": "stdin",
        "models": [], "scan_model": "", "prose_model": "", "utility_model": "",
        "budget_mode": "none", "weights": {},
    }),
    "provider_openai_compat": json.dumps({
        # Per-model window overrides, {model id: tokens}.
        # Empty by default: the provider's own table answers. Here so
        # the escape hatch is VISIBLE in Settings rather than being a
        # thing you can only find by reading the source.
        "context_limits": {},
        "base_url": "http://localhost:11434/v1", "api_key": "",
        "json_mode": False, "max_tokens_param": "max_tokens",
        "max_output_tokens": 8192,
        # Ollama loads models with this context size (native API); its
        # default 4096 silently truncates real scan/article prompts.
        "num_ctx": 16384,
        "models": [], "scan_model": "", "prose_model": "", "utility_model": "",
        "budget_mode": "none", "weights": {}, "pricing": {}, "dollar_cap": 0,
    }),
    "provider_anthropic_api": json.dumps({
        # Per-model window overrides, {model id: tokens}.
        # Empty by default: the provider's own table answers. Here so
        # the escape hatch is VISIBLE in Settings rather than being a
        # thing you can only find by reading the source.
        "context_limits": {},
        "base_url": "https://api.anthropic.com", "api_key": "",
        "max_output_tokens": 16000,
        "models": ["claude-haiku-4-5", "claude-sonnet-5", "claude-opus-5",
                   "claude-sonnet-4-6", "claude-opus-4-6"],
        "hidden_models": ["claude-sonnet-4-6", "claude-opus-4-6"],
        "nicknames": {"claude-sonnet-4-6": "Sonnet 4.6",
                      "claude-opus-4-6": "Opus 4.6"},
        "scan_model": "claude-haiku-4-5", "prose_model": "claude-sonnet-5",
        "utility_model": "claude-haiku-4-5",
        # $/Mtok, first-party API rates. The hidden older generation is priced
        # too: the pricing_configured health check reads the whole models list,
        # so leaving them out failed that check on a default install for two
        # models the user never chose.
        "budget_mode": "dollars", "weights": {},
        "pricing": {"claude-haiku-4-5": {"in": 1.0, "out": 5.0},
                    "claude-sonnet-5": {"in": 2.0, "out": 10.0},
                    "claude-opus-5": {"in": 5.0, "out": 25.0},
                    "claude-sonnet-4-6": {"in": 3.0, "out": 15.0},
                    "claude-opus-4-6": {"in": 5.0, "out": 25.0}},
        "dollar_cap": 5.0,
    }),
    # Google retires model ids on its own schedule, and a retired id 404s on
    # every call for a key that never used it ("no longer available to new
    # users") — while STILL being listed by ListModels, so the served list
    # can't detect it. Setup probes each task model with one real generation
    # and flags what doesn't answer; Settings has "Fetch from server" and the
    # models textarea for the repair.
    "provider_gemini_api": json.dumps({
        # Per-model window overrides, {model id: tokens}.
        # Empty by default: the provider's own table answers. Here so
        # the escape hatch is VISIBLE in Settings rather than being a
        # thing you can only find by reading the source.
        "context_limits": {},
        "base_url": "https://generativelanguage.googleapis.com", "api_key": "",
        "max_output_tokens": 16000, "json_mode": True,
        "models": ["gemini-3.5-flash-lite", "gemini-3.7-flash"],
        "nicknames": {"gemini-3.5-flash-lite": "Flash-Lite",
                      "gemini-3.7-flash": "Flash"},
        "scan_model": "gemini-3.5-flash-lite",
        "prose_model": "gemini-3.7-flash",
        "utility_model": "gemini-3.5-flash-lite",
        # No Pro tier on purpose: gemini-3.1-pro-preview is the only Gemini 3
        # pro id Google serves and it is paid-tier only, so it would fail on a
        # free key exactly where it hurts most — the article writing.
        # $/Mtok on the paid tier. Free-tier keys are never charged either way.
        # gemini-3.7-flash is on a PROMOTIONAL rate that ends on 2026-12-31, so
        # it carries its own successor: "then" switches the meter over on the
        # date rather than leaving it quoting half the real price into January
        # until a human notices. Any pricing entry may do this.
        "budget_mode": "dollars", "weights": {},
        "pricing": {"gemini-3.5-flash-lite": {"in": 0.30, "out": 2.50},
                    "gemini-3.7-flash": {
                        "in": 0.75, "out": 3.75,
                        "then": {"from": "2027-01-01",
                                 "in": 1.50, "out": 7.50}}},
        # $5, the same wall anthropic_api has always had. A metered backend
        # with a 0 cap counts the spend and stops nothing, which is the worst
        # of both: it looks protected and is not.
        "dollar_cap": 5.0,
    }),
}


_WORDS: dict[tuple[int, int], int] = {}


def word_count(text) -> int:
    """Words in a text, counted. Registered on every connection as the SQL
    function `WM_WORDS`, so a screen totals real words in the query it
    already runs. Every screen but the scan divided characters by six,
    which read 4.4% low on a real book. Remembered by length and hash, so a
    library of unchanged chapters is counted once per process."""
    if not text:
        return 0
    key = (len(text), hash(text))
    n = _WORDS.get(key)
    if n is None:
        if len(_WORDS) > 20000:
            _WORDS.clear()
        n = _WORDS[key] = len(text.split())
    return n


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.create_function("WM_WORDS", 1, word_count, deterministic=True)
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 10000")
    # WAL lets the UI read while a worker thread writes; sticky per database,
    # but setting it on every connection keeps fresh test databases covered.
    con.execute("PRAGMA journal_mode = WAL")
    return con


def dedupe_aliases(con) -> int:
    """Mechanical alias uniqueness, retroactively: deletes self-aliases (an
    alias equal to its entity's own name — Greylia carried 'Greylia'),
    collapses case/whitespace duplicates within an entity (the ruled-on row
    wins: approved first, then oldest), and trims the survivors. Returns rows
    removed. init() runs this BEFORE creating the case-insensitive unique
    index that enforces it from then on."""
    removed = 0
    groups: dict[tuple[int, str], list] = {}
    for r in con.execute(
        "SELECT a.id, a.entity_id, a.alias, a.approved, e.name "
        "FROM aliases a JOIN entities e ON a.entity_id=e.id").fetchall():
        key = r["alias"].strip().lower()
        if not key or key == r["name"].strip().lower():
            con.execute("DELETE FROM aliases WHERE id=?", (r["id"],))
            removed += 1
            continue
        groups.setdefault((r["entity_id"], key), []).append(r)
    for rows in groups.values():
        rows.sort(key=lambda r: (-r["approved"], r["id"]))
        for loser in rows[1:]:
            con.execute("DELETE FROM aliases WHERE id=?", (loser["id"],))
            removed += 1
        keeper = rows[0]
        if keeper["alias"] != keeper["alias"].strip():
            con.execute("UPDATE aliases SET alias=? WHERE id=?",
                        (keeper["alias"].strip(), keeper["id"]))
    con.commit()
    return removed


def _purge_citation_orphans(con) -> None:
    """A deleted fact must not leave its evidence for the next one to inherit.
    See anchors.purge_orphans - id reuse makes this a correctness matter."""
    try:
        from . import anchors
        n = anchors.purge_orphans(con)
    except Exception:                                         # noqa: BLE001
        return                # a young database may not have the tables yet
    if n:
        import logging
        logging.getLogger("wikimatica").info(
            "cleared %d citation(s) whose row no longer exists", n)


def init() -> None:
    # ONE DATABASE, ONE init, AND THE REBUILT SCHEMA GOES FIRST (2026-08-30).
    #
    # Both schemas live in this file now, and the order is not a preference.
    # The rebuilt `facts` carries `pred`, `obj`, `status`, `protection`; the
    # old one does not, and `CREATE TABLE IF NOT EXISTS` will not add them to
    # a table that already exists. Run the old schema first and the rebuilt
    # one's own indexes fail on columns that were never created.
    #
    # This way round, the rebuilt tables are made in full, the old schema
    # skips the 27 they share and creates its own 17, and its ALTER block
    # supplies the legacy columns the old surfaces still read.
    from . import db_next as _dn
    _dn.init(DB_PATH)

    con = connect()
    con.executescript(SCHEMA)
    # Migrations for databases created before these columns existed.
    wcols = {r["name"] for r in con.execute("PRAGMA table_info(worlds)").fetchall()}
    if "tone" not in wcols:
        con.execute("ALTER TABLE worlds ADD COLUMN tone TEXT NOT NULL DEFAULT ''")
    ecols = {r["name"] for r in con.execute("PRAGMA table_info(entities)").fetchall()}
    if "narrative_status" not in ecols:
        con.execute("ALTER TABLE entities ADD COLUMN narrative_status TEXT NOT NULL DEFAULT ''")
    if "dup_hint_entity_id" not in ecols:
        con.execute("ALTER TABLE entities ADD COLUMN dup_hint_entity_id INTEGER")
    if "clarifier" not in ecols:
        con.execute("ALTER TABLE entities ADD COLUMN clarifier TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE entities ADD COLUMN clarifier_curated INTEGER NOT NULL DEFAULT 0")
    if "created_at" not in ecols:
        # Pre-existing entities keep NULL (unknown creation time).
        con.execute("ALTER TABLE entities ADD COLUMN created_at REAL")
    if "debut_chapter" not in ecols:
        # The other end of the active window: nothing before this chapter is
        # theirs (a split-off does not exist before it splits off).
        con.execute("ALTER TABLE entities ADD COLUMN debut_chapter "
                    "INTEGER REFERENCES chapters(id)")
    if "retired_after_chapter" not in ecols:
        # The entity's active life ends after this chapter (Julia splits at
        # Ch 25): later chapters never attribute new facts, aliases, or
        # mentions to it — the name belongs to its successors from there on.
        con.execute("ALTER TABLE entities ADD COLUMN retired_after_chapter "
                    "INTEGER REFERENCES chapters(id)")
    evcols = {r["name"] for r in con.execute("PRAGMA table_info(run_events)").fetchall()}
    if "target_kind" not in evcols:
        # What the event wrote: ('entity'|'chapter'|'group', id) — stamped by
        # the runner so run rows can link straight to their output.
        con.execute("ALTER TABLE run_events ADD COLUMN target_kind TEXT")
        con.execute("ALTER TABLE run_events ADD COLUMN target_id INTEGER")
    if evcols and "log_file" not in evcols:
        con.execute("ALTER TABLE run_events ADD COLUMN log_file TEXT")
    fcols = {r["name"] for r in con.execute("PRAGMA table_info(facts)").fetchall()}
    if "created_at" not in fcols:
        con.execute("ALTER TABLE facts ADD COLUMN created_at REAL")
    if "curated" not in fcols:
        con.execute("ALTER TABLE facts ADD COLUMN curated INTEGER NOT NULL DEFAULT 0")
    if "property" not in fcols:
        # HYBRID FACTS (2026-12-19): an optional property and value typed on
        # a fact. Blank means "read it from the wording"; see properties.py.
        con.execute("ALTER TABLE facts ADD COLUMN property TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE facts ADD COLUMN value TEXT NOT NULL DEFAULT ''")
    rcols = {r["name"] for r in con.execute("PRAGMA table_info(relationships)").fetchall()}
    if "note" not in rcols:
        con.execute("ALTER TABLE relationships ADD COLUMN note TEXT NOT NULL DEFAULT ''")
    if "directed_from" not in rcols:
        con.execute("ALTER TABLE relationships ADD COLUMN directed_from INTEGER "
                    "REFERENCES entities(id)")
    if "overview" not in rcols:
        con.execute("ALTER TABLE relationships ADD COLUMN overview TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE relationships ADD COLUMN as_of_chapter INTEGER")
    acols = {r["name"] for r in con.execute("PRAGMA table_info(aliases)").fetchall()}
    if "misspelling" not in acols:
        con.execute("ALTER TABLE aliases ADD COLUMN misspelling INTEGER NOT NULL DEFAULT 0")
    if "scope" not in acols:
        con.execute("ALTER TABLE aliases ADD COLUMN scope TEXT NOT NULL DEFAULT 'always' "
                    "CHECK(scope IN ('always','situational'))")
    # Alias uniqueness is case- and whitespace-insensitive, enforced by the
    # DATABASE so no code path can slip a duplicate in ('The Hero'/'the hero',
    # in the field). Existing duplicates must go first or the index refuses.
    dedupe_aliases(con)
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_aliases_nocase "
                "ON aliases(entity_id, alias COLLATE NOCASE)")
    cols = {r["name"] for r in con.execute("PRAGMA table_info(stories)").fetchall()}
    if "sub" not in cols:
        con.execute("ALTER TABLE stories ADD COLUMN sub TEXT NOT NULL DEFAULT ''")
    if "timeline" not in cols:
        con.execute("ALTER TABLE stories ADD COLUMN timeline TEXT NOT NULL DEFAULT 'main'")
    if "time_base_chapter" not in cols:
        # The chapter whose "present" anchors relative time markers
        # ("N months earlier"); NULL falls back to the story's first chapter.
        con.execute("ALTER TABLE stories ADD COLUMN time_base_chapter INTEGER "
                    "REFERENCES chapters(id)")
    ccols = {r["name"] for r in con.execute("PRAGMA table_info(chapters)").fetchall()}
    if "story_day" not in ccols:
        # Story clock: this chapter's present, in days since the story's time
        # base (day 0). Filled by the date-events run; time only moves forward.
        con.execute("ALTER TABLE chapters ADD COLUMN story_day REAL")
    if "story_day_curated" not in ccols:
        # Author-pinned clock values: the clock run never touches them and
        # a re-clock wipe leaves them standing.
        con.execute("ALTER TABLE chapters ADD COLUMN story_day_curated "
                    "INTEGER NOT NULL DEFAULT 0")
    wkcols = {r["name"] for r in con.execute("PRAGMA table_info(works)")}
    if "relation" not in wkcols:
        con.execute("ALTER TABLE works ADD COLUMN relation TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE works ADD COLUMN relation_to INTEGER")
        con.execute("ALTER TABLE works ADD COLUMN relation_at TEXT NOT NULL DEFAULT ''")
    if "role" not in ccols:
        # What a chapter is FOR (2026-12-19): `manuscript` is read and is
        # part of the story's order; `reference` is read and is not;
        # `excluded` is neither. See CHAPTER_ROLES.
        con.execute("ALTER TABLE chapters ADD COLUMN role TEXT NOT NULL "
                    "DEFAULT 'manuscript'")
    if "label" not in ccols:
        # The chapter's own designation as the manuscript writes it ("7.5"),
        # kept apart from `ordinal`, which is only its position.
        con.execute("ALTER TABLE chapters ADD COLUMN label TEXT NOT NULL "
                    "DEFAULT ''")
    excols = {r["name"] for r in con.execute("PRAGMA table_info(events)").fetchall()}
    if "story_day" not in excols:
        # Set only for events NOT at their chapter's present (flashbacks);
        # everything else inherits chapters.story_day.
        con.execute("ALTER TABLE events ADD COLUMN story_day REAL")
    if "story_day_curated" not in excols:
        con.execute("ALTER TABLE events ADD COLUMN story_day_curated "
                    "INTEGER NOT NULL DEFAULT 0")
    # Older runs tables lack 'stopped' in the status CHECK; rebuild in place.
    # Correct SQLite recipe: FK enforcement off, create-copy-drop-rename. A bare
    # RENAME rewrites other tables' FK clauses to follow it, which is exactly
    # the breakage the token_log repair below undoes.
    runs_sql = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='runs'").fetchone()
    if runs_sql and "'stopped'" not in runs_sql["sql"]:
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript("""
            CREATE TABLE runs_new (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL CHECK(kind IN ('scan','refine','generate','rebuild')),
                model TEXT NOT NULL,
                world_id INTEGER REFERENCES worlds(id),
                target_entities TEXT,
                status TEXT NOT NULL DEFAULT 'running'
                    CHECK(status IN ('running','done','failed','blocked','stopped')),
                detail TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            INSERT INTO runs_new SELECT * FROM runs;
            DROP TABLE runs;
            ALTER TABLE runs_new RENAME TO runs;
        """)
        con.execute("PRAGMA foreign_keys = ON")
    # Older notes tables lack the 'disambiguation' type; rebuild with the same
    # safe recipe (FK off, create-copy-drop-rename).
    notes_sql = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='notes'").fetchone()
    if notes_sql and "'disambiguation'" not in notes_sql["sql"]:
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript("""
            CREATE TABLE notes_new (
                id INTEGER PRIMARY KEY,
                world_id INTEGER REFERENCES worlds(id),
                type TEXT NOT NULL CHECK(type IN ('intent','misdirection','planned',
                                                  'retcon','inbox','disambiguation')),
                body TEXT NOT NULL,
                target_kind TEXT,
                target_id INTEGER,
                created_at REAL NOT NULL
            );
            INSERT INTO notes_new (id, type, body, target_kind, target_id, created_at)
                SELECT id, type, body, target_kind, target_id, created_at FROM notes;
            DROP TABLE notes;
            ALTER TABLE notes_new RENAME TO notes;
        """)
        con.execute("PRAGMA foreign_keys = ON")
    # Repair token_log left pointing at the dropped runs_old by the old migration.
    tl_sql = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='token_log'").fetchone()
    if tl_sql and "runs_old" in tl_sql["sql"]:
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript("""
            CREATE TABLE token_log_new (
                id INTEGER PRIMARY KEY,
                run_id INTEGER REFERENCES runs(id),
                task TEXT NOT NULL,
                model TEXT NOT NULL,
                world_id INTEGER REFERENCES worlds(id),
                input_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL,
                overridden_cap INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            INSERT INTO token_log_new SELECT * FROM token_log;
            DROP TABLE token_log;
            ALTER TABLE token_log_new RENAME TO token_log;
            CREATE INDEX IF NOT EXISTS idx_token_log_time ON token_log(created_at);
        """)
        con.execute("PRAGMA foreign_keys = ON")
    # World isolation: notes and flags are stamped with their world so nothing
    # from one world ever surfaces in another. Runs after the table rebuilds
    # above so the added column is never lost to a rebuild.
    ncols = {r["name"] for r in con.execute("PRAGMA table_info(notes)").fetchall()}
    flcols = {r["name"] for r in con.execute("PRAGMA table_info(flags)").fetchall()}
    if "world_id" not in ncols:
        con.execute("ALTER TABLE notes ADD COLUMN world_id INTEGER REFERENCES worlds(id)")
    if "world_id" not in flcols:
        con.execute("ALTER TABLE flags ADD COLUMN world_id INTEGER REFERENCES worlds(id)")
    if "world_id" not in ncols or "world_id" not in flcols:
        # Backfill from the targeted entity where there is one.
        con.execute(
            "UPDATE notes SET world_id = (SELECT world_id FROM entities e "
            "WHERE e.id = notes.target_id) "
            "WHERE world_id IS NULL AND target_kind='entity' AND target_id IS NOT NULL")
        con.execute(
            "UPDATE flags SET world_id = (SELECT world_id FROM entities e "
            "WHERE e.id = flags.entity_id) "
            "WHERE world_id IS NULL AND entity_id IS NOT NULL")
        # Untargeted rows (inbox notes, terminology flags) predate stamping.
        # If exactly one world has manuscript content, they belong to it.
        owners = [r["world_id"] for r in con.execute(
            "SELECT DISTINCT s.world_id FROM chapters c "
            "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id").fetchall()]
        if len(owners) == 1:
            con.execute("UPDATE notes SET world_id=? WHERE world_id IS NULL", (owners[0],))
            con.execute("UPDATE flags SET world_id=? WHERE world_id IS NULL", (owners[0],))
    # ---- authority states (ai | semi | authorial) on every wiki datum.
    for table in ("facts", "relationships", "threads", "events", "entities"):
        cols = {r["name"] for r in con.execute(
            f"PRAGMA table_info({table})").fetchall()}
        if cols and "authority" not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN authority TEXT NOT NULL "
                        f"DEFAULT 'ai' CHECK(authority IN ('ai','semi','authorial'))")
    # Facts an author had already hand-edited keep their protection.
    con.execute("UPDATE facts SET authority='authorial' "
                "WHERE curated=1 AND authority='ai'")
    # Custom entity types: the original enum CHECK must go. SQLite can't drop
    # a CHECK, so rebuild the table once with the safe recipe (FK off,
    # create-copy-drop-rename, like the runs/notes rebuilds above). Never
    # RENAME a referenced table aside first: SQLite rewrites every other
    # table's REFERENCES clause to follow the rename, and dropping the copy
    # then leaves them dangling — the repair right below undoes exactly that.
    esql = con.execute("SELECT sql FROM sqlite_master WHERE name='entities' "
                       "AND type='table'").fetchone()
    if esql and "CHECK(type IN" in (esql["sql"] or ""):
        import re as _re
        create = _re.search(r"CREATE TABLE IF NOT EXISTS entities \(.*?\n\);",
                            SCHEMA, _re.S).group(0)
        con.commit()
        con.execute("PRAGMA foreign_keys = OFF")
        con.execute(create.replace("IF NOT EXISTS entities", "entities_new"))
        # THE INTERSECTION, not the live table's columns. This used to copy
        # every column `entities` had into a table built from THIS schema -
        # fine while that was the only schema. The rebuilt one now contributes
        # a dozen more to the same table, and copying them into a table that
        # does not declare them fails outright.
        fresh = {r["name"] for r in con.execute(
            "PRAGMA table_info(entities_new)").fetchall()}
        keep = [r["name"] for r in con.execute(
            "PRAGMA table_info(entities)").fetchall() if r["name"] in fresh]
        collist = ", ".join(keep)
        con.execute(f"INSERT INTO entities_new ({collist}) "
                    f"SELECT {collist} FROM entities")
        con.execute("DROP TABLE entities")
        con.execute("ALTER TABLE entities_new RENAME TO entities")
        # The rebuild dropped whatever the other schema had added, so put it
        # back before anything reads the table again.
        from . import db_next as _dn
        _dn._reconcile_columns(con)
        con.commit()
        con.execute("PRAGMA foreign_keys = ON")
    # Repair databases the old rename-first rebuild damaged: renaming
    # entities dragged every child table's REFERENCES clause along to
    # "entities_old", then dropping the copy left them dangling, so the
    # first INSERT into facts/aliases/... failed FK resolution with
    # "no such table: main.entities_old". Rebuild each damaged table from
    # its own DDL with the reference pointed back, copying rows and named
    # indexes/triggers verbatim.
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                       "AND name='entities_old'").fetchone():
        damaged = con.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND instr(sql, 'entities_old') > 0").fetchall()
        if damaged:
            con.commit()
            con.execute("PRAGMA foreign_keys = OFF")
            for row in damaged:
                name = row["name"]
                extras = [r["sql"] for r in con.execute(
                    "SELECT sql FROM sqlite_master WHERE tbl_name=? AND "
                    "type IN ('index','trigger') AND sql IS NOT NULL",
                    (name,)).fetchall()]
                fixed = (row["sql"]
                         .replace('"entities_old"', "entities")
                         .replace("entities_old", "entities")
                         .replace(f"CREATE TABLE {name}",
                                  f"CREATE TABLE {name}_fix", 1))
                con.execute(fixed)
                con.execute(f"INSERT INTO {name}_fix SELECT * FROM {name}")
                con.execute(f"DROP TABLE {name}")
                con.execute(f"ALTER TABLE {name}_fix RENAME TO {name}")
                for ddl in extras:
                    con.execute(ddl)
            con.commit()
            con.execute("PRAGMA foreign_keys = ON")
    # The very first rename-first casualty: some databases still carry an
    # orphaned runs_old copy (its DROP once failed under FK enforcement).
    # Nothing references it, so sweep it.
    if (con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='runs_old'").fetchone()
            and not con.execute(
                "SELECT 1 FROM sqlite_master WHERE name != 'runs_old' "
                "AND instr(sql, 'runs_old') > 0").fetchone()):
        con.execute("DROP TABLE runs_old")
    rcols = {r["name"] for r in con.execute("PRAGMA table_info(runs)").fetchall()}
    if rcols and "finished_at" not in rcols:
        # Left NULL for historical runs: "when did this finish" is not
        # recoverable after the fact, and guessing it would make the
        # indicator announce ancient runs as though they had just ended.
        con.execute("ALTER TABLE runs ADD COLUMN finished_at REAL")
    tcols = {r["name"] for r in con.execute("PRAGMA table_info(token_log)").fetchall()}
    if tcols and "provider" not in tcols:
        # All pre-provider history was served by the Claude CLI, so the
        # default backfills it correctly and the meter never mixes ledgers.
        con.execute("ALTER TABLE token_log ADD COLUMN provider TEXT NOT NULL "
                    "DEFAULT 'claude_cli'")
    # One-time seed: a user who tuned the legacy model settings gets those
    # values copied into the claude_cli provider blob, so day-one behaviour
    # is identical. Runs before the INSERT OR IGNORE below can plant defaults.
    has_legacy = con.execute(
        "SELECT 1 FROM settings WHERE key='model_weights'").fetchone()
    has_blob = con.execute(
        "SELECT 1 FROM settings WHERE key='provider_claude_cli'").fetchone()
    if has_legacy and not has_blob:
        def _val(key):
            row = con.execute("SELECT value FROM settings WHERE key=?",
                              (key,)).fetchone()
            return row["value"] if row else DEFAULT_SETTINGS[key]
        try:
            weights = json.loads(_val("model_weights"))
        except ValueError:
            weights = json.loads(DEFAULT_SETTINGS["model_weights"])
        blob = json.loads(DEFAULT_SETTINGS["provider_claude_cli"])
        canon = [m for m in ("haiku", "sonnet", "opus") if m in weights]
        extra = [str(k) for k in weights if str(k) not in canon]
        blob.update(weights={str(k): v for k, v in weights.items()},
                    models=(canon + extra) or blob["models"],
                    scan_model=_val("default_scan_model"),
                    prose_model=_val("default_prose_model"),
                    # An install this old has only ever used the Claude CLI.
                    # It stays chosen, and stays the active backend below:
                    # the default planted further down is the local server.
                    enabled=True)
        con.execute("INSERT INTO settings (key, value) VALUES (?, ?)",
                    ("provider_claude_cli", json.dumps(blob)))
        con.execute("INSERT OR IGNORE INTO settings (key, value) "
                    "VALUES ('ai_provider', 'claude_cli')")
    for k, v in DEFAULT_SETTINGS.items():
        con.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    _repair_relocated_paths(con)
    _merge_new_provider_keys(con)
    adopt_chosen_backends(con)
    _repair_claude_cli_weights(con)
    _repair_ungated_gemini_cap(con)
    # Re-assert the alias uniqueness index last: the table rebuilds above can
    # recreate tables, and an index must survive every path through init.
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_aliases_nocase "
                "ON aliases(entity_id, alias COLLATE NOCASE)")
    _purge_citation_orphans(con)
    con.commit()
    con.close()


def _merge_new_provider_keys(con) -> None:
    """Give an EXISTING install the provider-config keys a later version added.

    `DEFAULT_SETTINGS` reaches the database through INSERT OR IGNORE, which by
    design never touches a row that already exists. That is right for values
    the author may have tuned — and wrong for a key that did not exist when
    they installed, because it means every new provider setting lands on fresh
    installs only and is invisible on every machine already running.

    `context_limits` was the case that exposed it: added in 0.2.1, present in
    the defaults, absent from every real database including his own.

    ONLY MISSING KEYS ARE ADDED. A key already present keeps its value
    whatever it is, so a tuned setting is never reverted by an upgrade — the
    same rule as _repair_claude_cli_weights below, for the same reason."""
    for key, default_json in DEFAULT_SETTINGS.items():
        if not key.startswith("provider_"):
            continue
        row = con.execute("SELECT value FROM settings WHERE key=?",
                          (key,)).fetchone()
        if not row:
            continue                       # INSERT OR IGNORE will seed it
        try:
            have = json.loads(row["value"])
            want = json.loads(default_json)
        except (ValueError, TypeError):
            continue                       # unreadable: leave it alone
        if not isinstance(have, dict) or not isinstance(want, dict):
            continue
        # `enabled` is not a setting with a default to hand out: it records
        # whether somebody picked the backend, and `adopt_chosen_backends`
        # reads that off what the install has done.
        added = {k: v for k, v in want.items()
                 if k not in have and k != "enabled"}
        if added:
            have.update(added)
            con.execute("UPDATE settings SET value=? WHERE key=?",
                        (json.dumps(have), key))


def adopt_chosen_backends(con) -> None:
    """Decide `enabled` for a Claude CLI blob saved before the flag existed.

    From 1.0.0 that backend is in the model lists only once somebody has
    picked it (`ai.is_configured`). An install from before has no record of
    picking, so it is read off what the install has DONE: the backend is the
    active one, a task is routed to it, or the ledger holds a call it served.
    Any of those and it stays listed exactly as it was. None, and it leaves
    the lists until it is picked.

    Once per blob: a key that is there is never touched again. Called by
    `init`, and by the 0.3.0 carry, which writes an earlier blob over this
    one after `init` has run."""
    row = con.execute(
        "SELECT value FROM settings WHERE key='provider_claude_cli'").fetchone()
    if not row:
        return
    try:
        blob = json.loads(row["value"])
    except (ValueError, TypeError):
        return
    if not isinstance(blob, dict) or "enabled" in blob:
        return

    def _setting(key):
        r = con.execute("SELECT value FROM settings WHERE key=?",
                        (key,)).fetchone()
        return r["value"] if r else ""

    used = _setting("ai_provider") == "claude_cli"
    if not used:
        try:
            routing = json.loads(_setting("task_providers") or "{}")
        except (ValueError, TypeError):
            routing = {}
        used = isinstance(routing, dict) and "claude_cli" in routing.values()
    if not used:
        try:
            used = con.execute("SELECT 1 FROM token_log WHERE "
                               "provider='claude_cli' LIMIT 1").fetchone() \
                is not None
        except sqlite3.OperationalError:
            used = False       # no ledger to read is no call served
    blob["enabled"] = bool(used)
    con.execute("UPDATE settings SET value=? WHERE key='provider_claude_cli'",
                (json.dumps(blob),))


def _repair_ungated_gemini_cap(con) -> None:
    """Give gemini_api the $5 cap it should always have shipped with.

    It ships in `dollars` mode with `dollar_cap` 0, and 0 means METER ONLY,
    NO GATE -- it counted the spend and stopped nothing. anthropic_api has
    had $5 since it was added; this is the same wall for anyone on a Gemini
    key (his ruling, 2026-08-29).

    ONLY the exact shipped 0 is replaced, on the same principle as
    _repair_claude_cli_weights: an author who deliberately set 0 to turn the
    gate off keeps it off, because silently re-gating a choice someone made
    is worse than the wrong default. A 0 that was never touched is the
    mistake; a 0 that was chosen is a decision.
    """
    row = con.execute("SELECT value FROM settings WHERE key='provider_gemini_api'"
                      ).fetchone()
    if not row:
        return
    try:
        cfg = json.loads(row["value"])
    except (ValueError, TypeError):
        return
    if not isinstance(cfg, dict):
        return
    if (cfg.get("budget_mode") == "dollars"
            and float(cfg.get("dollar_cap") or 0) == 0
            and not cfg.get("dollar_cap_chosen")):
        cfg["dollar_cap"] = 5.0
        con.execute("UPDATE settings SET value=? WHERE key='provider_gemini_api'",
                    (json.dumps(cfg),))


def _repair_claude_cli_weights(con) -> None:
    """Correct the mispriced Claude CLI weights on a database seeded before
    they were fixed. Haiku was charged 0.25 against Sonnet when it really costs
    0.5, and Opus 5.0 when it costs 2.5, so the subscription meter read low on
    cheap work and doubled the expensive kind.

    ONLY the exact old defaults are replaced. Weighted-window is a proxy the
    author is meant to tune, and silently overwriting a tuned number would be
    worse than the wrong default: anything that is not the shipped mistake is
    left exactly as it is."""
    WRONG = {"haiku": 0.25, "sonnet": 1.0, "opus": 5.0}
    row = con.execute("SELECT value FROM settings WHERE key='provider_claude_cli'"
                      ).fetchone()
    if not row:
        return
    try:
        blob = json.loads(row["value"])
    except (ValueError, TypeError):
        return
    if not isinstance(blob, dict) or blob.get("weights") != WRONG:
        return
    blob["weights"] = json.loads(DEFAULT_SETTINGS["provider_claude_cli"])["weights"]
    con.execute("UPDATE settings SET value=? WHERE key='provider_claude_cli'",
                (json.dumps(blob),))


def _repair_relocated_paths(con: sqlite3.Connection) -> None:
    """Stored manuscript paths are absolute, so renaming or moving the app
    folder strands them. Any dead path with a manuscripts/ segment is
    re-anchored to THIS install's manuscripts folder when the file or folder
    actually exists there."""
    root = DB_PATH.parent / "manuscripts"
    for table, col in (("worlds", "source_folder"), ("works", "source_path")):
        for r in con.execute(
                f"SELECT id, {col} AS p FROM {table} WHERE {col} IS NOT NULL").fetchall():
            p = Path(r["p"])
            if p.exists():
                continue
            lowered = [part.lower() for part in p.parts]
            if "manuscripts" not in lowered:
                continue
            idx = len(lowered) - 1 - lowered[::-1].index("manuscripts")
            candidate = root.joinpath(*p.parts[idx + 1:])
            if candidate.exists():
                con.execute(f"UPDATE {table} SET {col}=? WHERE id=?",
                            (str(candidate), r["id"]))


def get_setting(con: sqlite3.Connection, key: str) -> str:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else DEFAULT_SETTINGS[key]


def set_setting(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    con.commit()


def now() -> float:
    return time.time()


def story_time_base(con: sqlite3.Connection, story_id: int) -> dict | None:
    """The chapter anchoring this story's relative time markers ("N months
    earlier" counts back from ITS present): the explicit time_base_chapter when
    set, else the story's first chapter. None only for a chapterless story."""
    s = con.execute("SELECT time_base_chapter FROM stories WHERE id=?",
                    (story_id,)).fetchone()
    row = None
    if s and s["time_base_chapter"]:
        row = con.execute("SELECT id, ordinal, title FROM chapters WHERE id=?",
                          (s["time_base_chapter"],)).fetchone()
    if row is None:
        row = con.execute(
            "SELECT c.id, c.ordinal, c.title FROM chapters c "
            "JOIN works w ON c.work_id=w.id WHERE w.story_id=? "
            "ORDER BY w.ord, c.ordinal LIMIT 1", (story_id,)).fetchone()
    if row is None:
        return None
    return {"chapter_id": row["id"], "ordinal": row["ordinal"],
            "title": row["title"],
            "label": f"Ch {row['ordinal']}"
                     + (f" ({row['title']})" if row["title"] else ""),
            "explicit": bool(s and s["time_base_chapter"])}
