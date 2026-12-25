# Contributing

Wikimatica is a local-first tool with an offline test suite — no LLM calls,
no network, no fixtures to download.

## Getting set up

Run `install.bat` (Windows), or with Python 3.11 or newer:

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt   # .venv\Scripts\pip on Windows
.venv/bin/python scripts/language_model.py  # spaCy's English model, once
.venv/bin/python run.py
```

The app serves on 127.0.0.1:8377.

## The rules that keep the codebase coherent

- **Run the suite from the repo root**: `python tests/run_all.py`. It
  auto-discovers `tests/test_*.py`, so a new test file needs no
  registration, and runs several scripts at a time (`--serial` for one at a
  time, `python tests/run_all.py test_ties` for one script).
- **The suite runs on other people's machines.** An installed copy runs it
  before it accepts an update, with whatever Python (3.11 or newer) and
  package versions that machine has, and no way to skip it. So a test never
  depends on the developer's checkout, a program being installed, the
  network, or a quiet machine. `tests/_offline.py` enforces the middle two
  for every script the runner starts; a test that would reach a backend when
  run on its own says `import _offline` at its top.
- **A test redirects real state before it imports the app**: `db.DB_PATH`
  first, then `web.PORTRAITS_DIR`, `MANUSCRIPTS_DIR`, `themes.USER_DIR`,
  `profiles.USER_DIR` and `providers.base.LOG_DIR` wherever a route under
  test can write there.
- **If your test needs an LLM, fake the call.** Every call goes through
  `call.ask`; `tests/_fakecall.py` hands it a canned reply.
- **Python changes need a server restart; template changes hot-reload.**
- **Shared components over copies.** Filter bars (`_filterbar.html`), the
  picker (`_picker.html`), run modals (`data-run-modal`), `cost_table`,
  `stat_tiles`, `wmMenu` drawers, `model_select`, `cite_mark` — if you're
  about to copy one, extract or reuse instead.
- **Judgment lands in the Queue.** Mechanical-and-free work may run
  automatically; anything requiring the author's call files a proposal.
- **A model proposes; `intake.py` decides.** Nothing a model returns is
  written to the record except through that door, and a rule that matters is
  enforced there in Python, not asked for in a prompt.
- **The wiki never edits the manuscript.** Files under `manuscripts/` are
  read, hashed, and re-read — never written (worldbuilding note files under
  `_notes/` and the local copy of a linked Google Doc are the deliberate
  exceptions, and the app owns those).
- **FastAPI registers routes in order**: literal paths (`/proposals/bulk`)
  before parameterized ones (`/proposals/{id}`).
- **Themes**: never hardcode a colour; use the CSS variables. New variables
  must be added to `themes.VAR_GROUPS`, every bundled theme, and
  `themes.BLANK`.
- **British spelling** in everything a user reads, and "LLM", never "AI".

## Where things live

Reading a manuscript:

- `wikimatica/ingest.py` — .docx/.txt/.md parsing, chapter split, hashing
- `wikimatica/nlp.py`, `anchors.py` — sentence boundaries, and the numbered
  sentences every claim cites
- `wikimatica/census.py` — every name in the book, counted before any LLM runs
- `wikimatica/extract.py` — builds the prompts for one chapter and asks
- `wikimatica/intake.py` — the one door a model's output goes through
- `wikimatica/scan.py` — the scan loop and the passes that follow it
- `wikimatica/extraction.py`, `consolidate.py` — the earlier pipeline, still
  used by the cleanups and the per-entity sort-out

Asking a model:

- `wikimatica/call.py` — one guarded call: routing, structured output, the
  repair ladder, the token ledger
- `wikimatica/matrix.py`, `profiles.py`, `dials.py` — what a call resolves
  to, the named profiles, and every setting declared once
- `wikimatica/providers/` — one module per backend behind a shared `Provider`
  interface; `wikimatica/budget.py` — token log, caps and estimates

The record and the author's rulings:

- `wikimatica/db_next.py`, `db.py` — the schema and the connection
- `wikimatica/confidence.py`, `oversight.py` — how far a row is trusted, and
  what is filed without asking
- `wikimatica/review.py`, `authority.py` — the Queue's rulings and undo
- `wikimatica/mentions.py` — where each name appears, merges and duplicates

Articles and the website:

- `wikimatica/pages.py`, `sectionwriter.py` — stub and prose articles
- `wikimatica/infobox.py`, `pictures.py`, `properties.py` — infobox views,
  portraits and what is read from a fact's wording
- `wikimatica/build.py` — Build wiki: the stages, and where it pauses
- `wikimatica/publish.py` — the published website, from `site_*.html`
- `wikimatica/linter.py` — deterministic house-style enforcement

The app:

- `wikimatica/runner.py` — background run execution
- `wikimatica/app.py` — FastAPI app assembly; `wikimatica/routers/` — one route
  module per section; `wikimatica/web.py` — shared render/DB plumbing;
  `templates/` — the screens
- `wikimatica/updater.py`, `scripts/apply_update.ps1` — updates from signed
  releases; `docs/RELEASE.md` is the publishing recipe
- `tests/` — offline checks. One-off debug scripts live in `tests/scratch/`

## Pull requests

Small and focused beats broad. Say what broke or what was missing, what the
change does, and how the suite proves it. Screenshots for anything visual.
