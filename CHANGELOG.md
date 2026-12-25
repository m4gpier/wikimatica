# Changelog

## 1.0.0

The record and the reading pipeline are rebuilt: every claim cites the
sentence it came from, a confidence score decides what is filed without
asking, and named profiles set how carefully a scan works. Build wiki runs the
whole job in one press, and a world can be published as a website for its
readers. Updating from 0.3.0 starts a fresh record: the first launch offers
to carry manuscripts, notes and settings across, the wiki is rebuilt by
scanning, and the earlier database file is never changed.

### The record
- Facts, events, relationships and plot threads cite the numbered sentence
  they came from, not just the chapter. An edited or deleted source sentence
  is detected and the citation re-anchored or marked broken.
- Confidence is scored from measurable signals, shown in five plain bands,
  with the full breakdown on every card.
- Every model-made row records which model, profile, pass and run produced
  it, and what protects it from later machine edits.
- A rejected claim is remembered and does not return on the next scan.
- A mention is counted once. A name inside a longer recognised name counts
  for the longer one, and a name two entities claim equally is credited to
  neither.
- Merging keeps an alias's scope, never drops a written page, and can be
  undone. Several entities can be merged into one at once.
- Duplicates: likely duplicate entities found without a model, to merge or
  keep separate. A shared name can be ruled per chapter or for the whole
  world.
- Identity relationships (incarnation, counterpart, predecessor, fragment,
  alter ego) keep articles and counts separate.
- A fact can carry a property and value. Common ones (eye colour, age,
  occupation, birthplace) are read from the wording with no LLM call, and a
  world's own recurring properties can be discovered and switched on.
- Word counts are counted, not estimated from characters.

### Scanning
- A census counts every name in the whole book before any model runs; the
  cast list shows the result and takes rulings.
- Claims are checked against their cited sentence; on fuller profiles the
  model reads the citation rather than trusting word overlap.
- Voice and speaker are recorded on facts, read across the whole chapter,
  so a claim made in dialogue is attributed to who said it.
- Relationships use a sixteen-type vocabulary with typed ends. A world's own
  kinds are offered to the model by name, and species is an optional kind.
- A stopped scan resumes mid-chapter; a revised chapter is re-read only
  where the text moved; in-world dates can be collected while reading.
- Citation reads can run in parallel; a Detect button measures what the
  machine supports and recommends a number.

### Review
- One queue, two views: a list and one card at a time, with the same rulings
  everywhere (keep, remove, skip, edit, merge), plus undo, whole-chapter
  rulings and an exception list.
- Oversight levels decide what is filed without asking; per-kind bars, a
  protection bar and a sampled audit sit under each level.
- A second look judges what a scan produced (retyping, closing, cutting)
  without re-reading the whole manuscript.
- Plot threads are questions the story asks, closed with the answer and its
  citation. No shipped profile reads them during a scan; the dials switch
  that on.

### Build wiki
- Build wiki runs the whole job in one press: read the chapters that need
  it, give every entity a mechanical article, write articles above the
  cutoff, check them, and rebuild the website where one is switched on.
- One setting decides when it waits: Automatic, Exceptions (pauses when the
  Queue holds anything) or By stage.
- A rebuild rewrites only written articles whose facts have changed. A
  hand-written page is never rewritten.
- Verify counts unsupported sections, contradictions, broken citations and
  empty articles, with no LLM call. Preview builds the website beside the
  published folder.

### Articles
- Inline chapter references render as citation marks that open the source,
  and each chapter is cited by the number the book gives it.
- Article style, per world: whole-article writing, section by section, or
  every section in one call; optional fact-checked trivia; each kind's
  section order and headings. One article can have its own.
- Editing one section of a written article keeps that section through later
  rewrites; the rest still updates.
- Infobox views: an entity can have several, each with its own fields,
  portraits and up to three key relationships.
- Portraits can be placed in the article, beside a paragraph or in a gallery.
  An entity holds up to 40.
- A character's appearances say Present or Mentioned for each chapter.
- The writer is told whose claim a spoken fact is. A Last rewrite view shows
  what the latest regeneration changed.
- Writing stats are counted from the manuscript: chapter lengths, reading
  time, dialogue share, vocabulary, frequent words and phrases, and how the
  word count changed between revisions. No LLM calls.

### Website
- A world can be published as a website: a folder of plain HTML for any
  static host. Off for every world until switched on. It replaces the static
  export.
- The build is staged, checked and swapped in. A refused build leaves the
  last one untouched, and the previous build is kept beside it.
- Only the reviewed record is published. Unreviewed entries, author notes,
  note files, situational aliases and anything past the publication cutoff
  are left out.
- Reader template: a category bar, search, an all-articles index, a homepage
  spotlight and world guide, stub notices, appearances by work, and a
  first-appearance warning a reader can switch off. Embedded pages and
  external links can be added to the bar.
- Article addresses are kept across rebuilds and renames.
- Forty category symbols. Factions and Items read Organisations and Objects.
- Reader view is the built website. It opens in a new tab, served by the app
  from the build folder, and asks to build first where publishing is off or
  nothing is built. The in-app reader mode is gone.

### Manuscripts
- Manuscripts have their own page: rename, reorder, move between stories,
  and delete with a way back. Files on disk are never touched.
- A chapter or a whole manuscript is classified Manuscript, Reference
  material or Excluded.
- A chapter keeps the number its heading gives it, so Chapter 7.5 stays 7.5.
- A manuscript can be a continuation of, prequel to or parallel to another.
  The Timeline follows story-time order; reading order is unchanged.
- Google Docs linking: read-only, refreshed when a document changes, read
  whole or one tab to a chapter. It needs a Google OAuth client of the
  author's own.
- Project folders: a world can be saved as a self-contained folder, opened
  on restart, and imported back into the Library. A saved copy carries no
  backend keys.

### Interface
- The app always opens on the Library, as cards or a list. The setup wizard
  is a button on it.
- A world's first page is the Overview: a notice board of what is waiting,
  each manuscript as a bar of chapters, the categories, the website's last
  build, and an activity calendar.
- The sidebar is Workspace (Overview, Manuscripts, Wiki, Queue, Website,
  Build wiki) and Tools, and lists the articles last opened.
- The author interface has a neutral light or dark frame. On a wide window
  the Author Tools open as a panel beside the article.

### Profiles and settings
- Nine named profiles, from Quick to Everything. Two first-run questions
  pick one; any single run can override it.
- Every setting is on screen: the dials page shows each one with where its
  value came from, the everyday ones first.
- Backend settings are rows, not syntax: models with nicknames and
  visibility, prices per model, model weights and banned phrases.
- One press in the sidebar moves scan, prose and utility to one model.
- A fresh install starts on the local server and runs nothing until Setup is
  done. The Claude Code CLI was the default; it is used, and its models
  listed, only once chosen. An existing install keeps the backend it has.

### Model Lab
- Each model's recorded work on a world, side by side: speed, re-asks, time
  per chapter and for the whole book, and what became of what it made.
- An answer key built from approved rows scores coverage and accuracy
  separately. Sample runs test a model on the opening chapters in a sandbox
  world.
- The Drowned Coast: a six-chapter challenge manuscript with an answer key.

### LLM optimisation
- Prompts share one prefix per chapter, so a local server's cache holds
  between the calls of a chapter.
- Batching dials trade calls for tokens; the Minimal Calls profile runs
  every check of Exacting in a handful of calls per chapter, for metered
  backends.
- Structured output is used on every backend that supports it, with a
  repair-then-narrow ladder instead of blind retries when a reply is
  malformed.
- A hosted backend that answers busy (503, 429) is asked again, twice,
  before a run ends.
- Usage is charged to the backend that answered the call.

### Runs
- The run page says what a run was for and what it did, with links to what
  it made. The log reads newest first.
- Failures are named: a backend that is not running, or whose sign-in has
  lapsed, ends the log with one sentence and the fix, not a stack trace. A
  stopped run is recorded as stopped.
- Force stop, offered while a run is stopping, abandons it immediately.
- A run that will cost more than the set thresholds stops and asks first.

### Installing and updating
- Setup and hosted backends work behind an antivirus that inspects HTTPS:
  the operating system's certificate store is trusted as well as the
  bundled list. Checking stays on.
- An update installs the packages the new version needs before it runs that
  version's tests, and runs the tests several at a time.
- A copy updated by unzipping over the old folder sets up what the new
  version needs on its next start.
- Setup and updates name a missing Microsoft Visual C++ runtime and give
  Microsoft's link for it.
- Coming from 0.3.0, notes carry across unfiled and portraits are set aside
  in `portraits/earlier`: the entries they belonged to are rebuilt by
  scanning.

## 0.3.0

- Wikimatica can update itself. It checks GitHub once a day, verifies the
  download's signature, runs the new version's tests locally, and only then
  installs it. If the new version won't start, the old one comes back.
  Worlds are never touched. The check can be turned off in System settings,
  Updates.
- Snapshots of databases, and restoring a single world from one.
- Cleanup on a schedule: logs, run history and caches. Never manuscripts.
- A diagnostics file for bug reports, with three levels of anonymity.
- Messages have a severity, and stay on screen across a page change.
- 27 dead ends and 21 silent actions fixed.
- A theme now says whether it is light or dark instead of the app guessing.
- Appearance fixes: shadows, exported theme names, and a warning when a font
  name isn't recognised.

0.1.0 and 0.2.0 have no updater in them, so this is the last version that
installs by hand.

## 0.2.0 — every backend gets the window, the prices get honest

The first update after the public release. It closes the two things an
outside user hit immediately (Gemini's shipped models refusing to answer
on a new key; article generation that ignored the context window on every
backend but a local one), splits writing an article from judging the
record so a small model can no longer delete your work while writing about
it, and gives the Queue the delete button it was missing.

- **New: Delete, beside Accept and Reject in the Queue.** Rejecting a proposed
  fact change keeps the original, which is the wrong answer when the original
  is what is wrong: the only way out was to leave the Queue and hunt the fact
  down on the entity page. There is now a third button on fact cards that
  throws the fact away instead, singly or over a selection. It does not appear
  on duplicate groups, which are already ruled by choosing which one survives.
  It cannot be undone, so it asks first, and a database backup is the only way
  back until Restore is built.
- **Fixed: article generation ignored the context window on every backend
  except a local one.** Fitting a page to a small window, digesting scenes to
  make room, asking for a shorter article rather than failing: all of it was
  switched off unless you were running Ollama, because only that backend
  reported the size of its own window. The Anthropic API, the Claude CLI and
  the Gemini API now report a window per model, so a long-lived character
  writes a real page instead of overflowing. An unfamiliar model gets a safe
  floor rather than nothing, and a model with an unusual window can be given
  its real size in the provider's settings without waiting for an update.
- Fixed: the Claude subscription cost meter charged Haiku half of what it
  costs and Opus double. Weights are a proxy for a plan with no dollar figure,
  so they should at least track the real price ratios against Sonnet: 0.5, 1.0
  and 2.5. If you had tuned yours, they are left exactly as you set them, and
  only the shipped defaults are corrected.
- Fixed: run time estimates put every Gemini model and every local model in
  Sonnet's speed tier, and did the same for any Claude model written out in
  full rather than as a short name. The estimate had no idea it was guessing.
- The Gemini Flash price is promotional and doubles on 1 January 2027. Rather
  than quietly under-reporting spend from that day, the rate now carries its
  own end date, the meter switches over on the day, and the settings card says
  the change is coming.
- The two agent CLI presets are now labelled "unverified" where you pick them.
  They are written from each tool's documented flags but have never been run
  against the real command, and it is better to say so than to have one fail
  looking official.

- **Fixed: the Gemini models Wikimatica shipped with did not work on a new
  API key.** Google retires model ids on its own schedule, and a retired id is
  refused for any key that never called it ("no longer available to new
  users") while continuing to work for keys that did. So `gemini-2.5-flash`
  worked here and failed for the first person who tried it, and no amount of
  checking config against Google's own model list would have caught it:
  ListModels still lists ids the key cannot call. The defaults are now
  `gemini-3.5-flash-lite` for scanning and utility work and `gemini-3.7-flash`
  for prose, both free-tier safe, both priced so the meter works. There is
  deliberately no Pro option: the one Gemini 3 pro id Google serves is
  paid-tier only and would fail on a free key exactly where it hurts most,
  writing the articles. If your database was already set up with the old ids,
  run `python fix_gemini_models.py` once from the Wikimatica folder; new
  installs need nothing.
- **New: setup checks that each model actually answers, not just that it is
  listed.** A backend can advertise a model id and then refuse to serve it, so
  a configuration that looks perfectly valid can still fail on your first real
  run. The check step now makes one tiny generation against each of your three
  task models and tells you which ones replied, with the fix beside anything
  that didn't. It costs a few tokens once per model per install; the answer is
  remembered, and it re-checks by itself when you change your key. "Re-check"
  spends it again on purpose.
- Fixed: a default Anthropic setup reported missing pricing for two models you
  never chose. The pricing check reads the whole model list, and the older
  generation kept for compatibility had no rates against it.

- **New: 🔁 Complete Recheck**, the big button at the bottom of an entity's
  Audit tab. One click for a record that has been knocked about, by a split, a
  merge, an approved spin-off, or by the manuscript moving underneath it. It
  re-reads EVERY chapter the entity appears in, deliberately uncapped where
  Refine settles for the densest fifteen, because a chapter left unread is
  exactly where that damage hides. Each re-read is seeded with what is already
  recorded from that chapter, so it corrects and completes rather than
  re-deriving. The record is then sorted out in the same run.
- **New: "Sort out this entity"** on the entity's Audit tab. One click that
  repairs a record damaged by database manipulation (splits, merges, deletes,
  approved spin-offs) or by the manuscript changing underneath it. In one pass:
  duplicate facts found mechanically and judged one small question at a time;
  clearer wording proposed for facts that read badly (pronoun-led and never
  naming the entity, very short, or hedged); the relationship list rebuilt
  against the entities its facts actually name; chapters that mention the
  entity heavily but recorded almost nothing flagged for a re-scan; chapters
  rewritten since they were last read flagged as stale sources; and orphaned
  rows from past manipulation cleared. Everything that needs a judgement lands
  in the Queue. Nothing is applied on its own.
  Health's world cleanup runs the same routine over every entity with the
  judged steps switched off, so a world sweep stays mechanical and free rather
  than making one call per duplicate candidate across a hundred entities.
- A refine pass is now seeded with the facts already recorded from the chapter
  it is re-reading, so it corrects and completes instead of re-deriving the
  same ground and handing the Queue a pile of restatements to rule on.
- Fixed: consolidating relationships DELETED every AI-authored row and
  re-inserted only what came back, so a relationship the model simply failed to
  mention was destroyed. That silently removed the most important connection in
  a protagonist's story while sixteen of his facts still described it. An
  omission can now only remove a row when nothing in the record supports it,
  and the model is handed the entities the facts name rather than asked to
  recall them.
- Article history: paragraphs must run forward within a section too. A Ch 45
  paragraph after a Ch 46 one reads as a sequence and misleads; judged on each
  paragraph's first citation, so a callback mid-paragraph stays legal.

- Article structure is now planned in its own small call, from the story clock
  you already recorded, and checked in Python before a word of prose exists.
  Chapter days and titles go in; a list of sections comes back; whatever is
  wrong with it is repaired mechanically rather than argued with (sorted,
  clamped to real chapters, overlaps pushed apart, gaps closed, and a title
  that names nothing replaced by your own chapter title). If the call fails
  entirely the sections are derived from the day jumps alone, so an article
  always has a valid structure to fill.
  History headings now NAME their stretch as well as bounding it: "A Woman
  Called Hope (Ch 3-6)" instead of "Ch 11-20". A bare range, a heading that
  names no chapters, headings that go backwards or overlap, an event cited from
  a later chapter than its heading covers, and a section that cites nothing at
  all are all lint violations. That last one matters: given chapter headings a
  model drops the inline citations as redundant, and then nothing can prove the
  paragraph under "Ch 1-5" is not describing Ch 40.
- Fixed: with "let length ignore the context window" on, the fit ladder kept
  stripping facts trying to make room for an answer that could never fit. It
  now stops as soon as the PROMPT fits, which was always the real invariant.

- Articles must now be chronological, and it is checked rather than requested.
  The prompt asked for chronological history and a model simply emitted
  free-form topic headings and no History section, so the rule never bound: one
  real article put a chapter 40 event beside a chapter 12 one and implied they
  happened together. History is now divided BY CHAPTER, which is the author's
  own unit and the only division that can be checked exactly: every subheading
  reads "Ch 12" or "Ch 1-5", headings run forward without overlapping, and an
  event cited from a later chapter may not sit under an earlier heading.
  Referring back to something already covered stays normal prose. The h2
  vocabulary is a fixed list too, and a section that restarts the story more
  than eight chapters behind the previous one is flagged. Because these can
  only be fixed by moving things, the lint retry drops its usual "change
  nothing but the wording" rule for them and is told to rebuild History by
  chapter without adding or dropping content.

- **Writing an article and judging the record are now separate passes.** They
  used to be one call, and a 24B model asked to write prose AND rewrite the
  relationship list AND decide which facts were redundant AND propose spin-offs
  did the destructive job worst: one real run retired 90 of a 101-fact
  protagonist, keeping almost nothing past chapter 5. Generation now writes the
  page, its summary and its clarifier, and touches nothing else; it cannot
  retire a fact even if the model volunteers one.
  Judging moved to a new Consolidate pass on the entity's Audit tab, built the
  other way round. Candidates come from the mechanical comparer first, so no
  model is ever handed "here are 101 facts, pick the redundant ones". Each
  candidate group gets its own small call asking one question about a handful
  of statements. Nothing is applied: confident duplicates and unsure ones alike
  become Queue proposals, groups ruled genuinely distinct are remembered so the
  sweep stops re-asking, and a judge that fails or answers off-contract counts
  as unsure. There is no path from that pass to a retired fact without your
  ruling. Relationships and spin-off proposals moved there too, each as its own
  focused call.
- Article history is now explicitly chronological. Topic headings that gather
  events from across the story ("Monster Girl Experiments") are forbidden,
  because putting a chapter 40 event beside a chapter 12 one silently tells the
  reader they happened together. h3 headings inside History mark spans of time,
  and a real gap has to be said out loud.

- Generation now works on any context window, however small, and says what it
  gave up. The ladder degrades the cheapest thing first and your record last:
  fit as-is (free, and what almost every entity does), else digest the
  manuscript scenes, else ask for less (a shorter page, still complete), else
  summarise the fact appendix in as many batches as the window needs, and only
  then drop anything. On a 124-fact protagonist across 44 chapters, a 4,096
  window now produces a real 273-word page with every fact still accounted for
  and two warnings, where it previously failed outright. Key facts always keep
  their full text and their ids, so consolidation still rules on the ones that
  matter. Summarised facts carry compression drift and cannot be marked
  obsolete, so pages that needed it are flagged as well as warned. Fact digests
  are cached against the exact statements they cover.
- New setting, off by default: **let article length ignore the context window**.
  On, the length you asked for is kept and the window gives way, so the answer
  can be cut off mid-article and a model writing long from thin grounding will
  invent detail. The prompt itself is still never allowed to overflow, because
  an oversized prompt is truncated silently and the model then never sees its
  instructions at all.

- Key facts now scale with the material and spread across the arc, and the
  Generation tab has a Length control (Brief / Standard / Full / Exhaustive)
  that moves the word target and the grounding together. The old fixed ten key
  facts, chosen by handing a model every fact as one chapter-ordered list,
  collapsed onto the opening: a 124-fact protagonist got every scene from
  chapters 1-5, 15, 26 and 32, nothing from the eleven chapters where his arc
  turns, and the article then narrated the wrong character into the turning
  point while the consolidation pass retired the unnarrated half of the record
  as redundant. Selection is now stratified in Python over the ranker's output:
  each phase of the arc gets slots proportional to the facts it holds, the
  densest chapter of each phase is never squeezed out, and slots go to distinct
  chapters before doubling up. The ranker's reply order is also preserved
  rather than being re-sorted by chapter and truncated to the earliest k. The
  scene cap scales with the count, so asking for more scenes no longer just
  slices each one thinner.

- Prose generation now fits itself to the backend's context window instead of
  failing at send time. Providers report a `context_limit()`, so assembly knows
  the number before it builds anything. A prompt that fits is untouched (all
  but one entity in a 103-entity world). One that doesn't gets its manuscript
  scenes digested first: each scene is compressed, once, to the narrative it
  supports, and the article is written from the digests while every recorded
  fact stays visible so consolidation still works. Digests are cached against
  their source text and facts, so regenerating a page reuses them and costs
  nothing; editing a fact or re-ingesting a chapter invalidates them on its
  own. Only if a page still doesn't fit after that do non-key facts get
  dropped, oldest first, and that case is warned in the run log and flagged on
  the entity.

- Em-dashes are now fixed, not flagged. A dash needs no judgement to remove,
  so it no longer buys a second full-article LLM call and can no longer leave
  a page standing with a "failed lint after retry" flag. The punctuation is
  chosen by what the dash was doing: a range becomes a hyphen, an aside
  becomes a comma pair, a joint between two full clauses becomes a semicolon,
  anything else becomes a comma, and a dash at the edge of a paragraph is
  dropped. It runs on every string a model returns, so summaries, clarifiers,
  fact statements and relationship notes are covered too, not just article
  HTML. Health's cleanup applies it to a world's existing entries and clears
  the flags the old retry left behind. Text you wrote or took authority over
  is never rewritten.

## 0.1.0 — first public release

Everything. Highlights of what shipped in the box:

- Scan manuscripts (.docx/.txt/.md) into a private wiki: entities, facts,
  events, relationships, threads — every judgment approved by you in the
  Queue before it becomes canon.
- Works with the Claude CLI, local servers (Ollama, LM Studio, llama.cpp),
  or API keys (Anthropic, OpenAI-compatible, Gemini); per-task routing and
  a token budget with a hard cap.
- Spoiler-safe as-of mode, static HTML export, reader view.
- The chronological timeline: thread arcs, chapter pacing, a lane-stacked
  event chart with automatic axis units, cast lifelines, and a full
  story-time editor.
- Chapters as a shelf of books with an annotated read-through view.
- Notes (worldbuilding + authorial), Health (staleness, flags, drift),
  themes with a live editor and specimen page, and a self-bootstrapping
  Windows installer.
