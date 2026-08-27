<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/lockup-light.svg">
    <img src="assets/lockup-ink.svg" alt="Wikimatica" width="340">
  </picture>
</p>

<p align="center">
  <strong>A wiki for the story you're still writing.</strong><br>
  Wikimatica reads your manuscripts, remembers everything you wrote, and tells
  you what you've forgotten — all on your own machine.
</p>

<p align="center">
  <img alt="Local-first" src="https://img.shields.io/badge/local--first-no%20cloud%20required-2f6f4e">
  <img alt="Backends" src="https://img.shields.io/badge/LLM-Claude%20%C2%B7%20Ollama%20%C2%B7%20OpenAI%20%C2%B7%20Gemini-4b6bdf">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-3776ab">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-555">
</p>

---

Point it at a folder of drafts. It extracts the characters, places, factions and
events, writes spoiler-safe articles about them, tracks which ones have gone
stale, and answers questions about your own world with citations back to the
chapter they came from. Your manuscripts never leave your computer except as the
text you choose to send to the LLM backend you configured — and that can be a
model running on your own GPU.

## Install

**Windows, the easy way:** download the repo and double-click
**`install.bat`**. It finds or fetches everything it needs — an existing
Python 3.11+, or a portable one via [uv](https://github.com/astral-sh/uv)
if the machine has none — builds a private `.venv`, offers a Desktop
shortcut, and starts the app. No admin rights. Next time, `start.bat` (or
the shortcut) is enough.

**Anywhere else:**

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt   # or .venv\Scripts\pip on Windows
.venv/bin/python run.py
```

Open http://127.0.0.1:8377 — it binds to localhost only. The first-run
wizard walks through choosing an LLM backend: the Claude Code CLI on your
subscription, a local server (Ollama, LM Studio, llama.cpp), or an API key
for Anthropic, OpenAI-compatible services, or Gemini. There is a
public-domain demo world (Alice in Wonderland) to scan before you trust it
with your own drafts.

## A tour

## Workflow

1. **Library**: create a world; the app makes `manuscripts/<World Name>/` for it.
   Drop manuscripts there using the layout in `manuscripts/_READ ME FIRST.txt`
   (numbered story subfolders, numbered `.docx` works). The scanner registers
   stories and works from the folder layout automatically; manual registration
   in the Library page still works for files living elsewhere.
2. **Scan**: preview shows exactly which chapters changed, the token estimate per
   model, and what your budget allows. Nothing is sent to Claude until you
   confirm. Uncheck chapters to trim.
3. **Queue**: approve, merge, or reject the new entities Claude found. This is
   the misidentification firewall.
4. **Dashboard**: the staleness table. Most-forgotten entities first, with
   last-mentioned chapter and mention counts.
5. **Refine**: pick entities, re-read only their chapters with a stronger model.
6. **Notes**: quick-capture inbox plus typed authorial notes (intent,
   misdirection, planned, retcon). Notes feed Claude's context and are never
   overwritten by generation.
7. **Entity pages**: minor entities get free template stubs; generate Claude
   prose per entity when you want it. Manual edits are protected.
8. **Search / Timeline / Chapters**: full-text search over facts, events,
   and manuscript text; a chronological timeline — thread arcs, chapter
   pacing, a lane-stacked event chart with automatic axis units, cast
   lifelines, and a full story-time editor; and a shelf of your books,
   each chapter readable in-app with every known name marked in place.
9. **As-of mode (spoiler-safe)**: pick a chapter on the wiki page and the whole
   wiki filters to what a reader knows at that point — later facts, entities,
   threads, and chapters are hidden. Facts and relationships with no chapter
   stamp are hidden too (their spoiler status is unknowable). Exports honor it.
10. **Portraits**: upload an image per entity (entity page → Page tools); it
   shows in the infobox, hover previews, and the featured-article card.
11. **Export**: static HTML wiki per world in `wiki_export/`, styled like the
   live pages, spoiler-safe when an as-of cap is set.

## Token budget

Settings → calibrate `window_capacity_tokens` to your plan's 5-hour window and
the per-model weights (defaults: haiku 0.25x, sonnet 1x, opus 5x). The cap
defaults to 20% of the window; over-cap runs are blocked with a per-run,
logged override available. All real usage lands in the token log (Runs page).

## Layout

- `wikimatica/ingest.py` — .docx parsing, chapter split, hashing, paragraph diff
- `wikimatica/mentions.py` — alias scan, mention index, staleness (pure Python)
- `wikimatica/candidates.py` — new-entity detection, type guessing (pure Python)
- `wikimatica/extraction.py` — prompt assembly and reconciliation
- `wikimatica/ai.py` — the only file that talks to `claude -p`
- `wikimatica/budget.py` — token log, rolling-window cap, per-model estimates
- `wikimatica/linter.py` — deterministic house-style enforcement
- `wikimatica/pages.py` — stub and prose page generation
- `wikimatica/runner.py` — background run execution
- `wikimatica/app.py` — FastAPI app assembly; `wikimatica/routers/` — one route
  module per GUI section; `wikimatica/web.py` — shared render/DB plumbing;
  `templates/` — the GUI
- `tests/` — offline checks, no Claude calls. Run everything with
  `python tests/run_all.py`; one-off debug scripts live in `tests/scratch/`
