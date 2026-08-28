# Plan — in-app updates from GitHub releases

Status: spec, not built. Written 2026-08-28 against v0.1.0.

Goal: an installed Wikimatica notices when a **notable** new release exists,
can prove the new code passes its own suite before adopting it, applies it
without touching the user's worlds, and puts itself back if the new version
won't start.

Non-goal: a general package manager. One app, one repo, one tagged branch.

---

## 1. What the install actually looks like

Five facts constrain every decision below. All were verified in the repo, not
assumed.

1. **An install is not necessarily a git clone.** The README says "download
   the repo and double-click `install.bat`", and `scripts/bootstrap.ps1` never
   invokes git. A ZIP download is the expected path, so the updater **cannot
   depend on git being present** — and must not assume `.git` exists.
2. **User data is already separated from shipped code, by `.gitignore`.**
   `wikimatica.db*`, `backups/`, `call_logs/`, `wiki_export/`, `portraits/`,
   `/themes/`, `.venv/`, `tools/`, and `manuscripts/*` are all ignored; the
   tracked tree is exactly the set an update may replace. This is what makes a
   safe in-place update possible at all.
3. **`manuscripts/` is mixed.** Two entries ship (`_READ ME FIRST.txt` and
   `_TEMPLATE - copy me and rename/`); everything else in that folder is the
   user's worlds. Updates must therefore work **file by file, never
   directory by directory** — one `rmtree` of `manuscripts/` destroys the
   user's writing.
4. **The DB backs itself up on every start** (`db.init()` → `backups/`), and
   schema migration is forward-only. Rolling code back after a migration
   needs the pre-update database, so the updater takes its own named copy.
5. **`db.DB_PATH` is derived from the repo root**
   (`Path(__file__).parent.parent / "wikimatica.db"`). Running the suite with
   its cwd inside a *staging* tree therefore points every test at a database
   that does not exist yet — the staged suite cannot reach the live one. This
   is the whole reason pre-adoption testing is safe here.

Local version lives in `wikimatica/__init__.py` (`__version__ = "0.1.0"`).
Releases are tags on the **`public`** orphan branch of
`github.com/m4gpier/wikimatica` (`v0.1.0` → `44d94f8`, confirmed reachable
from `public` only — no private history is exposed by the tag).

---

## 2. The "majorish" rule

Semver on the tag, compared against `__version__`:

| Change | Surfaced as |
|---|---|
| MAJOR up (`1.x` → `2.0`) | Banner on the Library page + Settings card |
| MINOR up (`0.1` → `0.2`) | Banner + Settings card |
| PATCH up (`0.1.0` → `0.1.1`) | Settings card only — no banner, no nag |
| Same or older | Nothing |

Pre-1.0 the MINOR slot is where breaking changes live, so flagging on MINOR is
the same promise as flagging on MAJOR later. No special-casing for `0.x`.

**Release-side override.** A patch that must not be ignored (a security fix, a
data-corrupting bug) needs an escape hatch. The GitHub release body may carry a
single line:

    Update-Priority: required | normal | quiet

`required` forces the banner regardless of the version delta; `quiet` suppresses
it. Absent line → the table above. Parsing is a regex over the release body, so
a malformed line simply falls through to the default rather than erroring.

An `update_channel` setting picks what counts: `notable` (default, the table
above) or `all` (banner on every release).

---

## 3. Pipeline

Five phases. Each is separately testable, and the first two are the only ones
that touch the network.

### A. Check — cheap, read-only

`GET https://api.github.com/repos/m4gpier/wikimatica/releases` (fall back to
`/tags` if the repo has tags but no releases). Unauthenticated: 60 requests per
hour per IP, which is far more than a once-daily check needs.

- Runs at most **once per 24h**, on app start, in a background thread. Never
  blocks startup, never blocks a page render.
- Result cached in settings: `update_state` =
  `{checked_at, latest, notes, priority, url, error}`.
- A failed check is **silent in the banner and visible in Settings**. Being
  offline is not an error worth interrupting anyone over.

**TLS is not optional.** This network intercepts SSL, which is why `curl` to
api.github.com needs `-k` here. The updater must **never** disable certificate
verification to work around that — it downloads code that then executes. On a
verification failure it says so plainly and points at manual update. That is a
deliberate refusal to be convenient.

**Privacy.** An update check is an outbound request that reveals an IP and a
version, from an app whose pitch is "everything stays on your machine". It is
nonetheless **on by default, with no prompt** (decided 2026-08-28): the users
are non-technical writers, and a setup question about GitHub polling is a
decision they have no basis to make and no reason to want. The obligations that
come with that choice:

- A visible toggle in the Settings updates card, off in one click.
- One plain sentence in the README, under Install, saying the app asks GitHub
  once a day whether there is a newer version, and nothing else leaves the
  machine.
- The request carries **no identifiers** — no install id, no telemetry, no
  query string. A bare unauthenticated GET whose only signal is an IP and the
  User-Agent. Do not add a version parameter "for stats"; the comparison
  happens locally.

### B. Stage — download, verify the signature, sanity-check

The updater downloads a **signed release asset**, never GitHub's
auto-generated tag archive. Signing is in scope from U2 (decided 2026-08-28 —
cheaper to establish while there is one release than to retrofit across many).

**Release side** — a new step in `docs/RELEASE.md`, landing with U2:

    git archive --format=zip --prefix= v0.2.0 -o wikimatica-0.2.0.zip
    python scripts/sign_release.py wikimatica-0.2.0.zip     # writes .zip.sig

Both files upload to the GitHub release. Two things fall out of using
`git archive` rather than the auto-generated archive:

- The zip contains **exactly the tracked tree** — which is exactly the manifest
  §3.D needs, so the manifest comes free rather than being maintained by hand.
- The bytes are ours and stable. GitHub does not guarantee its generated
  tarballs are byte-stable over time, which would make a signature over one of
  them a liability.

**Verification, in this order** — each step's failure aborts with a distinct
message, because "the download broke" and "the signature is wrong" call for
very different reactions from the user:

1. The release JSON names both `wikimatica-<version>.zip` and its `.sig`. A
   release with no signed asset is **not installable** by the updater; it says
   so and links the release page. (This is also the honest answer for anyone
   sitting on v0.1.0, which predates the mechanism: they update by hand once.)
2. Ed25519 signature verifies against the public key **compiled into the app**.
3. No entry in the zip escapes the staging root (`..`, absolute paths, drive
   letters). Zip-slip is a real archive attack and `zipfile` will not stop it
   for you — and note this check runs even after a good signature, because a
   signature proves origin, not sanity.
4. The tree contains `wikimatica/__init__.py`, `tests/run_all.py`,
   `requirements.txt`, and `run.py`.
5. `wikimatica/__init__.py` declares **exactly** the version we asked for,
   catching a mis-tagged release before it can be installed.

Extract to `.update-staging/<version>/`.

**Crypto without a dependency.** `cryptography` and `PyNaCl` are compiled
wheels and this project's `requirements.txt` is six pure lines; neither earns
its weight for one verify per update. Vendor the public-domain reference
Ed25519 implementation at `wikimatica/vendor/ed25519.py` instead — a few
hundred lines, no build step, and `scripts/sign_release.py` uses the same file
to sign, so the release box needs nothing installed either. It is slow
(milliseconds) and not side-channel hardened, which is irrelevant for verifying
one signature and for signing on a trusted machine. Say that in the file's
docstring so nobody later reuses it for something where it matters.

**Key handling.** The private key never enters the repo — not even ignored;
it lives outside the tree and `docs/RELEASE.md` says where. The public key is a
constant in the app. **Rotation is the trap**: an install only trusts the key
it shipped with, so a new key must arrive inside a release signed by the *old*
one. Ship the pubkey as data the updater can replace on a verified update, and
write the rotation recipe into `RELEASE.md` at the same time as the signing
step — not the first time it is needed, which is the day the old key is
already compromised or lost.

### C. Prove — run the new version's own suite, in the new version

The step that makes this feature worth building rather than "download and hope".

    <the venv's python> tests/run_all.py      # cwd = .update-staging/<version>

Why this is safe: `DB_PATH` resolves relative to the tree the code lives in, so
a staged suite reads and writes a staging database that does not exist yet. It
physically cannot touch the live one. (Belt and braces: also set an env var the
tests can assert on — see §6.)

- Timeout 10 minutes; the suite is ~76s today.
- Progress streams into the existing `#run-modal` / `wmProgress` UI. This is a
  long synchronous action and the app already has a component for exactly that.
- **Any failure aborts the update**, keeps the staging tree, and shows the
  failing test names. A release that fails its own suite on this machine is a
  release this machine should not install.

**Dependency changes are the honest gap.** If the staged `requirements.txt`
differs from the installed one, the staged suite runs against the *current*
environment and may fail for reasons that have nothing to do with the release.
Handling: diff first; if it changed, record `pip freeze` (for rollback), install
the new requirements into the existing venv, then run the suite. Deps are
additive in practice, but say plainly in the UI that a dependency-changing
release was tested after its dependencies were already installed.

### D. Apply — swap and restart

The app cannot replace itself while serving, so it hands off:

1. Write `.update-pending.json` — `{version, staging_path, manifest}`.
2. Spawn `scripts/apply_update.ps1` **detached**, then shut down.
3. The script waits for port 8377 to free (with a hard timeout).
4. Snapshot: the currently-installed tracked files → `backups/code-<old>-<ts>.zip`,
   and `wikimatica.db` → `backups/pre-update-<old>.db`.
5. Copy staged files over the install, file by file.
6. Delete files present in the **old manifest** but absent from the new one —
   see below.
7. Write the new manifest. Start `start.bat`.

**The manifest is what makes deletion safe.** After each update (and on first
run) the install records `.wikimatica-manifest.json`: the list of files that
shipped in the current version. An update deletes only files that are in the
old manifest and not in the new one — never anything absent from both, which is
precisely the user's worlds, themes, exports, and database. An install with no
manifest yet (everyone before this feature ships) is **copy-only, delete
nothing**, and says so.

### E. Verify — or put it back

After `start.bat`, poll `http://127.0.0.1:8377/` for 90 seconds.

- Answers → done. Remove the staging tree; keep the code zip and DB copy for
  one release; write `update_state.last_applied`.
- Doesn't answer → restore `backups/code-<old>-<ts>.zip` **and**
  `backups/pre-update-<old>.db` (the new version may have migrated the schema
  forward, and old code cannot read a newer schema), restart, and leave a
  message on the Library page explaining what happened and where the failed
  staging tree is.

Rollback is deliberately narrow: it fires within ~90s of a failed start, so the
data it discards is at most whatever the new version wrote during a boot it did
not survive. It is not an "undo the update tomorrow" button. If someone wants
that, it is a separate feature with a different design.

---

## 4. Refusals, and the command-line path

### Two refusals

The updater declines to run, loudly, in two cases:

1. **`.git` exists and the working tree is dirty.** That is a developer's
   checkout — the dev box is exactly this, with uncommitted work in it.
   Clobbering it would be unforgivable. Message: update with git.
2. **`.git` exists and the tree is clean.** Still refuse the archive path, but
   offer the git equivalent (`git fetch --tags && git checkout <tag>`) as a
   copyable command rather than running it. A clone and an archive install
   diverge the moment you mix them.

So: the archive mechanism serves ZIP installs, which is who it is for.

### The command-line path

`install.bat --update` runs the same pipeline without a working app to click
in — decided 2026-08-28, and it matters more for this audience than it looks:
when a writer's install won't start, the in-app button is exactly what they
cannot reach, and the alternative is talking a non-technical user through a
manual file swap over chat.

- `install.bat --update` → `bootstrap.ps1` ensures Python and the venv exactly
  as it does today → `python -m wikimatica.updater --apply-latest`.
- The updater's entry point is a module with a `__main__`, so the CLI and the
  Settings buttons run **the same code**, not a parallel implementation that
  drifts. The CLI is a thin argument parser over the phase functions.
- It performs every check the UI path does — signature, structure, staged
  suite, the `.git` refusals — and prints plain sentences, not tracebacks. It
  is the fallback for someone already having a bad day.
- `--check` (report only) and `--apply-latest` are the two verbs. No
  `--force`, no `--skip-tests`: a flag that skips verification is a flag that
  gets pasted into a support conversation and defeats the feature.

This lands with U3, since it needs the apply machinery. Ship the `--check`
half with U1 — it costs nothing extra once the check exists, and it makes
"what version are they on?" answerable over chat in one line.

---

## 5. UI surface

- **Settings → an Updates card**: current version, latest seen, release notes,
  last checked, `[Check now]`, `[Download and test]`, `[Apply]` — three
  separate buttons, because §3.B, §3.C, and §3.D are three separate decisions
  and collapsing them into one "Update" button hides the interesting one.
- **Library banner**, only when the majorish rule says so, dismissible per
  version.
- The `update_channel` setting and the update-check toggle live in the same
  card.

Reuse, don't rebuild: `#run-modal` + `data-run-modal` for the staged test run,
`wmProgress` for the swap, the `.page-head` card frame for the settings block.

---

## 6. How this gets tested

The updater is the one component where a bug eats someone's install, so it
gets the same treatment the providers got:

- **A transport seam.** `_transport` on the update client, exactly like
  `providers/base.http_request`, so `tests/test_updater.py` drives the whole
  check/stage flow against `httpx.MockTransport` with a fabricated release
  JSON and an in-memory zip. No network in the suite, ever.
- **Fixture archives built in-process** covering: a good release; a
  version-mismatched `__init__.py`; a zip-slip entry; a missing
  `tests/run_all.py`; a release whose manifest drops a file that must be
  deleted and keeps a user file that must not be.
- **A manifest test that puts a fake world in `manuscripts/`** and asserts it
  survives an update that changes the two tracked entries in that folder. This
  is the test that would have caught the `rmtree` mistake.
- **Signature tests, both directions.** A fixture keypair generated in the
  test itself: a correctly signed archive verifies; a tampered byte in the zip
  fails; a signature from the wrong key fails; a release whose JSON lists the
  zip but no `.sig` is refused before anything is downloaded. Verification
  failing *closed* is the property under test — a verifier that accepts
  everything passes every happy-path test ever written, so at least one case
  must prove rejection actually happens.
- **A guard env var** (`WIKIMATICA_STAGED_TEST=1`) set when running a staged
  suite; `tests/run_all.py` asserts `db.DB_PATH` is inside its own tree when it
  sees it. Cheap insurance on top of the structural argument in §3.C.
- Per the existing test discipline: every one of these sets `db.DB_PATH` to a
  temp dir **before** importing the app.

---

## 7. Decisions made (2026-08-28)

All three open questions were answered, and the answers are folded into the
sections above rather than left here. Recorded with their reasoning, because a
plan that only carries conclusions gets re-litigated:

1. **The update check is on by default, with no setup prompt** (§3.A). The
   userbase is non-technical writers; a question about GitHub polling during
   setup asks them to decide something they have no basis to decide. The price
   is paid in disclosure instead — a README sentence, a one-click Settings
   toggle, and a request that carries no identifiers.
2. **Signed release assets, from U2** (§3.B). Establishing a signing key while
   there is one release is far cheaper than retrofitting it across many, and
   the same choice removes a second problem: signing our own `git archive`
   output makes the shipped-file manifest fall out for free. Vendored
   Ed25519, so `requirements.txt` gains nothing.
3. **`install.bat --update`, landing with U3** (§4). When the app won't start,
   the in-app button is precisely the thing the user cannot reach — and this
   audience should not be talked through a manual file swap. `--check` ships
   earlier, with U1.

Genuinely still open, and small: whether the Settings card shows full release
notes or the first paragraph with a link. Decide it when the card is built and
there is real note text to look at.

---

## 8. Suggested passes

Each ships alone and is useful alone.

- **U1 — Know.** `__version__` plumbing, the check, the cache, the majorish
  rule, the Settings card (read-only), the banner, the Settings toggle, the
  README sentence, and `--check` on the CLI. No downloading. Ships the entire
  value of "you are three versions behind" for a fraction of the work, and is
  the pass that would have told the first outside user something was wrong.
- **U2 — Prove.** The signing key and `scripts/sign_release.py`, the vendored
  Ed25519, the `RELEASE.md` steps (build asset, sign, upload, and the rotation
  recipe), then staging, signature verification, the structural checks, the
  staged suite, and results in the UI. Still never modifies the install. At the
  end of U2 a user can answer "would the new version work on my machine?"
  without risking anything — and every release from here carries a signature,
  which is the part that must not arrive late.
- **U3 — Apply.** The manifest, `apply_update.ps1`, the swap, restart, verify,
  rollback, and `install.bat --update`. The only pass that writes to the
  install, and it arrives after the machinery that proves the payload is sound.

Adjacent, and deliberately not folded in: a database-side migration for stale
provider model ids (the `gemini-2.5-flash` retirement). It belongs to U3's
"after an update, reconcile settings" step, not before it.
