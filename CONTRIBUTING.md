# Contributing

Wikimatica is a local-first tool with an offline test suite — no LLM calls,
no network, no fixtures to download.

## Getting set up

Run `install.bat` (Windows) or `python -m venv .venv && pip install -r
requirements.txt`, then `python run.py`. The app serves on 127.0.0.1:8377.

## The rules that keep the codebase coherent

- **Run the suite from the repo root**: `python tests/run_all.py`. It
  auto-discovers `tests/test_*.py`, so a new test file needs no
  registration. Everything must stay offline — if your test needs an LLM,
  fake the provider.
- **Python changes need a server restart; template changes hot-reload.**
- **Shared components over copies.** Filter bars (`_filterbar.html`), the
  entity picker, run modals (`data-run-modal`), `cost_table`, `stat_tiles`,
  `wmMenu` drawers, `auth_badge` — if you're about to copy one, extract or
  reuse instead.
- **Judgment lands in the Queue.** Mechanical-and-free work may run
  automatically; anything requiring the author's call files a proposal.
- **The wiki never edits the manuscript.** Files under `manuscripts/` are
  read, hashed, and re-read — never written (worldbuilding note files under
  `_notes/` are the one deliberate exception, and the app owns those).
- **FastAPI registers routes in order**: literal paths (`/proposals/bulk`)
  before parameterized ones (`/proposals/{id}`).
- **Themes**: never hardcode a colour; use the CSS variables. New variables
  must be added to `themes.VAR_GROUPS`, every bundled theme, and
  `themes.BLANK`.

## Pull requests

Small and focused beats broad. Say what broke or what was missing, what the
change does, and how the suite proves it. Screenshots for anything visual.
