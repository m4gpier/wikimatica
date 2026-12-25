<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/lockup-light.svg">
    <img src="assets/lockup-ink.svg" alt="Wikimatica" width="340">
  </picture>
</p>

<p align="center">
  <strong>An automatic wiki generator for forgetful writers</strong><br>
  Wikimatica reads your manuscripts, remembers everything you wrote, and tells
  you what you've forgotten — all on your own machine.
</p>

<p align="center">
  <img alt="Local-first" src="https://img.shields.io/badge/local--first-no%20cloud%20required-2f6f4e">
  <img alt="Backends" src="https://img.shields.io/badge/LLM-Ollama%20%C2%B7%20OpenAI%20%C2%B7%20Gemini%20%C2%B7%20Claude-4b6bdf">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-3776ab">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-555">
</p>

---

## What it does for you

You have a long story. Somewhere in chapter 12 you named a minor guard, gave
him a hometown, and never mentioned him again. In chapter 40 you need him back
and you cannot remember any of it. That is the problem this solves.

Point Wikimatica at your drafts and it reads them, chapter by chapter, and
builds a wiki of your own world:

- **It finds who and what is in your story.** Characters, places,
  organisations, objects, species, concepts, events. You approve each one
  before it becomes an article, so a throwaway noun never turns into a
  character with a page.
- **It writes an article about each one**, out of what your manuscript actually
  says. Every claim cites the sentence it came from, and carries a confidence
  score so you can see how far to trust it.
- **It tracks your open plot threads.** Questions the story raises are
  recorded, and the chapter that answers one is found and cited — including
  the ones you forgot you opened.
- **It tells you what you've forgotten.** A table of the people and places you
  have not mentioned in the longest, most-forgotten first.
- **It never spoils.** Set the wiki to "as of chapter 12" and the whole thing
  becomes what a reader knows at chapter 12. Useful for handing pages to a beta
  reader, and for checking what you had actually established by then.
- **It answers questions about your own world**, with the chapter cited, over
  full-text search of your facts, events and manuscript text.
- **It builds the whole wiki in one press.** Build wiki reads the chapters
  that need it, writes the articles, checks them and rebuilds the website. It
  waits for you only where you told it to.
- **It publishes a website for your readers.** A folder of plain HTML you can
  put on any static host. It holds only what you approved, and nothing past
  the chapter you choose.

Everything lives on your computer. There is no account and nothing is uploaded,
except the text you choose to send to the LLM backend you configured. It is
designed to use weaker models running on your own GPU, and in that case
nothing leaves the machine at all.

## What it costs, and what you need

**You need:** a Windows, Mac or Linux machine, and an LLM to do the
reading. That is a model you run yourself, a paid API key, or a Claude
subscription you already have. A fresh install starts on the local server and
uses nothing else until you choose it in Setup.

**What it costs** depends entirely on which of those you pick. Here is a real
measurement rather than an estimate. One complete 90-chapter novel, scanned
from nothing to a finished wiki, 711 calls in total:

| What you use | Cost for that whole book |
| --- | --- |
| A model on your own PC (Ollama, LM Studio) | **Free.** Electricity. |
| Google Gemini, free tier | **Free**, with daily rate limits |
| A Claude Code subscription you already pay for | **No extra charge**, it uses your plan |
| Google Gemini Flash-Lite, paid | **$4.71** |
| Claude Haiku 4.5 | **$11.78** |
| Claude Sonnet 5 | **$23.55** |
| Claude Opus 5 | **$58.87** |

That measurement is one broad read per chapter. How much a scan spends is a
setting: a named profile sets it, from Quick (a handful of calls per chapter)
to Everything (dozens, each claim's citation read back). You do not have to
guess, either: every run shows its estimated cost **before** it starts, and
you can set a spending cap that blocks anything over it.

You do not need to know how to program. You do need to be willing to paste an
API key into a settings box once, or install a local model yourself.

## From download to your first scan

1. **Get it running.**
   On Windows, download `wikimatica-<version>.zip` from the
   [latest release](https://github.com/m4gpier/wikimatica/releases/latest),
   unzip it wherever you like and double-click **`install.bat`**. It finds or
   fetches everything it needs, sets itself up in its own folder, offers you a
   Desktop shortcut, and starts the app. No admin rights required. The first
   run fetches its packages, which take about 220 MB on disk, and needs a few
   minutes. After that, `start.bat` or the shortcut is enough.

   A PC that has never had Microsoft's Visual C++ runtime installed needs it
   first. Most already have it. Where it is missing, setup stops, says so and
   gives Microsoft's link; that one installer does ask for admin rights.

   Anywhere else, with Python 3.11 or newer:

   ```
   python -m venv .venv
   .venv/bin/pip install -r requirements.txt   # .venv\Scripts\pip on Windows
   .venv/bin/python scripts/language_model.py  # the English model, once
   .venv/bin/python run.py
   ```

   Then open **http://127.0.0.1:8377**. It listens on your machine only.

2. **Set it up.** The app opens on the Library. Press **Setup** and the wizard
   takes five short steps. Two questions pick your profile: how carefully it
   works and how many LLM calls it spends. Then you pick a backend: a local
   server (Ollama, LM Studio, llama.cpp), or an API key for Anthropic, Google
   Gemini, or anything OpenAI-compatible. It makes one tiny test call to each
   model to prove it actually answers, and tells you what to fix if one
   doesn't. Everything else has a default.

3. **Try it on a book that isn't yours.** There is a public-domain demo world
   built in, *Alice's Adventures in Wonderland*, to test the tool and learn
   the workflow before you point it at your own drafts.

4. **Add your own.** Create a world; the app makes a `manuscripts/<Your World>/`
   folder for it. Drop your chapters in, as `.docx`, `.txt` or `.md`, using the
   layout described in `manuscripts/_READ ME FIRST.txt`. It picks up the
   structure from the folders.

5. **Scan.** You get a preview first: exactly which chapters changed, what it
   will cost, and how long it will take. Nothing is sent anywhere until you
   press the button. Uncheck anything you don't want read.

6. **Rule on what it found.** New people and places land in the Queue for you
   to keep, merge, or remove. Nothing becomes an article without your say-so.

7. **Or let Build wiki do the lot.** One press reads what needs reading,
   writes the articles and checks them. One setting decides when it stops to
   ask you.

**What talks to the internet on its own:** once a day, Wikimatica asks GitHub
whether a newer version exists. That request carries no account, no
identifier and nothing about your worlds -- the version comparison happens on
your machine. Turn it off in one click under System settings -> Updates. If
you link a Google Doc as a manuscript, it also asks Google whether that
document has changed, at most once an hour. Nothing else is sent without you
pressing a button.

## Updating

Close Wikimatica, open its folder, type `cmd` in the folder window's address
bar and press Enter, then run:

```
install.bat --update
```

It downloads the new version, checks its signature, runs the new version's
own tests on your machine, and only then installs it. Your manuscripts,
portraits and databases are not touched, and if the new version will not
start, the old one is put back. Settings -> Updates says when a new version
is out and can download and test it without installing.

You can also update by hand: unzip the new release over the old folder and
start the app as usual. It notices what the new version needs and sets it up.

**Coming from 0.3.0?** This version keeps its records in a new database, and
the first start offers to carry your library across. Manuscripts, notes and
settings come with you. The wiki itself (entries, facts, articles) is rebuilt
by scanning, and portraits are set aside in `portraits/earlier` to be added
again. The old database file is left exactly as it was.

## What it does not do

Worth knowing before you start:

- **It does not write your story, and it will not suggest plot.** It only
  describes what you already wrote.
- **It never edits your manuscripts.** Wikimatica reads your files and never
  writes to them. Your drafts are safe from it.
- **It is not a cloud service.** No account, no sync, no collaborators, no
  phone app. One machine, one person, your own files.
- **It cannot tell whether the model got it right.** It cites the sentence
  for every claim and scores its confidence so you can check, and anything
  requiring judgement is put to you rather than decided. But the reading is
  done by an LLM, and a cheap model reads worse than an expensive one.
- **It is not finished.** No guided tutorial yet, so the first hour involves
  some clicking around. See the [CHANGELOG](CHANGELOG.md) for where it is.

## The rest of it

Beyond scanning and articles:

- **The Queue**: everything waiting on your ruling, as a list or one card at
  a time — keep, remove, skip, edit, merge — with undo and whole-chapter
  rulings. How much files itself without asking is a setting.
- **Profiles**: nine named ways of working, from Quick to Everything, with
  every dial they set visible and overridable per run.
- **The cast list**: every name the book uses, counted before any LLM runs —
  how often, where it first appears, and what the machine ruled it to be.
- **Second look**: judge what a scan produced — retype, close, cut — for a
  fraction of a scan's cost.
- **Refine**: re-read one character's chapters with a stronger model when the
  cheap pass missed something.
- **Notes**: an inbox for the things you know about your world that are not
  written down anywhere yet. These feed into the articles and are never
  overwritten.
- **Timeline**: a chronological view of your story: thread arcs, chapter
  pacing, an event chart, and cast lifelines showing who is present when.
- **Chapters**: a shelf of your books, each chapter readable in the app with
  every known name marked in place.
- **Portraits**: pictures for an entry, in the infobox or placed beside a
  paragraph of the article. An infobox can have several views, each with its
  own portraits.
- **Website**: the reader's edition of the wiki. Its own theme, a category
  bar, search, a spotlight on the homepage, and pages of your own alongside.
  Off until you switch it on.
- **Model Lab**: each model's recorded work on a world, side by side: speed,
  tokens, and what became of what it made. Build an answer key from the rows
  you approved to score a model, or try one on *The Drowned Coast*, a short
  manuscript written to be misread.
- **Manuscripts**: link Google Docs, mark a chapter as reference material or
  leave it out, and say how one book follows another.
- **Duplicates**: likely duplicate entries, found without an LLM, to merge or
  keep apart.
- **Project folders**: a world saved as a folder of its own, to move or back
  up.
- **Snapshots**: the database is snapshotted at every start, and a single
  world can be restored from one.
- **Themes**: the whole app is themeable, light and dark, and you can build
  your own from scratch in the app.

## Keeping the cost down

Settings has a cost meter, and how it works depends on your backend. On an API
key it counts real dollars against a cap you set. On a Claude subscription
there are no dollars to count, so it meters a rolling window instead, weighting
each model by what it really costs relative to Sonnet (Haiku 0.5, Sonnet 1,
Opus 2.5). Either way, going over the cap blocks the run and tells you, with a
one-off override if you meant it.

Every call that has ever been made is in the token log on the Runs page.

## Licence and contributing

MIT. See [LICENSE](LICENSE). Bug reports and pull requests are welcome —
[CONTRIBUTING.md](CONTRIBUTING.md) has the house rules and the layout of the
codebase.
