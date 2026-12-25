# Release checklist (the manual bits)

Everything the repo cannot do for itself. Work top to bottom.

1. **Screenshots** — CUT for the first release (Nate, 2026-08-28). When
   they come back: `docs/images/`, ~1400px wide, default theme.
2. **GitHub repo settings** (cannot be committed):
   - avatar: upload `assets/github-avatar.png`
   - social preview: upload `assets/social-preview.png`
   - description: "A wiki for the story you're still writing." + topics
     (worldbuilding, writing-tools, llm, fastapi, local-first)
3. **Smoke `install.bat` on a machine or VM without Python** — branch 3
   (the uv path) could not be fully exercised on the dev box (its network
   blocks uv's CPython download). Windows Sandbox is enough: it has no
   Python, and it is thrown away when closed. Copy the release zip in, unzip
   it, double-click `install.bat`, and go as far as one scanned chapter of the
   Alice demo. Then run `install.bat` a second time (it must say "Environment
   already set up"). Last, close the app, run
   `.venv\Scripts\python.exe -m pip uninstall -y spacy` in that folder and
   double-click `start.bat`: it must say "This version needs a few more
   packages", put spaCy back and start, without rebuilding the environment.
   That is the state an environment built for 0.3.0 is in. Uninstall it, do
   not delete the `spacy` folder: its install record stays behind, pip counts
   it as installed, and setup can then only say to delete `.venv`.

   A clean machine also has no Microsoft Visual C++ runtime, which spaCy's
   compiled parts load from Windows (`msvcp140.dll`) and nothing installed
   brings. The first `install.bat` must stop and say so, with Microsoft's
   link; install it and run `install.bat` again. The dev box has the runtime,
   so this is the only place that message is ever seen. Before the scan, run
   `.venv\Scripts\python.exe tests\run_all.py -j 2` there as well: that is
   what an update does on a user's PC, on the Python 3.12 this branch gives.
3a. **Run the previous release's updater against the new one** before
   publishing. An installed copy runs the NEW version's `tests/run_all.py`
   with the OLD version's updater, Python and packages, inside ten minutes
   (0.3.0) or thirty (1.0.0 on), and installs only on a pass. Nothing in the
   suite shows what that will do; only doing it does. 1.0.0 was the first
   release it was done for, and the first attempt refused the update: the new
   tests needed packages the old environment lacked, one test only passed in a
   git checkout, one only with older libraries, and the plain test run was
   five minutes long. In a scratch folder: `git archive` the previous tag and
   unzip it, run its `scripts\bootstrap.ps1`, build the new zip from the
   working tree, sign it with a THROWAWAY key, and call the installed
   `updater.cli_apply(transport=...)` with a mock transport that serves that
   zip and a patched `PUBKEY_HEX`. Then `python -m wikimatica.updater
   --finish` and start it.
4. **Publishing a version.** `public` is an orphan branch, so a plain merge
   refuses with "unrelated histories" — take main's tree instead. Run the
   whole sequence; the tag, the GitHub Release and the signed assets are all
   part of publishing, not an afterthought. Skipping (d) makes the version
   invisible to every installed copy; skipping (e) makes it un-installable
   by them.

   a. Bump `__version__` in `wikimatica/__init__.py` and move the CHANGELOG's
      Unreleased section under the new number. The tag must match that string
      exactly, with a `v` in front.

      **How the entry is written** (Nate, 2026-08-29, in two passes: first
      after the 0.3.0 draft came in at 4,230 characters, then after 0.3.0
      shipped as one flat list). The shape, from 0.4.0 on:

          ## 0.4.0

          Two or three sentences naming the headline changes.

          ### New features
          - One line each.

          ### LLM optimisation
          - ...

          ### Fixes
          - ...

      - **A brief opening paragraph**, then **categories**. Two or three
        sentences saying what the release is — not why it is good, and not a
        subtitle after the version number.
      - **Categories come from the release**, not from a fixed list. His
        examples: New features, Updates, LLM optimisation. Others that fit
        this project: Fixes, Appearance, Performance. A release with four
        things in it does not need four headings.
      - **Neutral third person.** "Snapshots of databases", not "snapshots of
        your database". "Never manuscripts", not "never your writing". "The
        check can be turned off", not "turn the check off".
      - **British spelling**, here as everywhere else in the project.
      - Short. A list of what changed. No closing flourish.

      The changelog entry is the Release body verbatim, so writing it twice
      is writing it wrong. 0.3.0 and earlier predate this shape; they are
      published and stay as they are, because the repo's entry and the
      uploaded Release body have to keep matching.
   b. Put main's tree on `public`, exactly, and push it. `public` is never
      checked out: the commit is made straight from main's tree, so the two
      cannot differ. (`git checkout main -- .` was the recipe until 1.0.0. It
      adds and replaces and never removes, so every file main had deleted
      since the last release stayed on `public`: four of them by 1.0.0.)

          git fetch origin
          git diff --stat public origin/public

      If that prints anything, it is an edit made on GitHub that main does
      not have. Bring it into main first, or publishing reverts it. Then, in
      PowerShell:

          git branch -f public origin/public
          $c = git commit-tree "main^{tree}" -p public -m "Wikimatica 1.0.0"
          git update-ref refs/heads/public $c
          git diff --stat main public
          git push origin public

      The second `git diff` must print nothing: that is the proof the trees
      match.
   c. Tag the commit you just published, annotated, and push the tag:
          git tag -a v0.2.0 <public-commit-sha> -m "Wikimatica 0.2.0"
          git push origin v0.2.0
      Annotated (`-a -m`), not a bare `git tag` — a lightweight tag carries no
      message, date or tagger. v0.1.0 was made lightweight; that is cosmetic,
      and not worth rewriting a published ref over.
   d. **Create the GitHub Release from that tag. A TAG IS NOT A RELEASE.**
      The in-app update check reads `/releases/latest`, which returns nothing
      for a tag with no Release object behind it — so a version published
      without this step is invisible to every installed copy.
          https://github.com/m4gpier/wikimatica/releases/new?tag=v0.2.0
      - Title `Wikimatica 0.2.0`, body = this version's CHANGELOG entries.
      - Press **Publish release**. A draft is not served by `/releases/latest`
        either, and neither is anything ticked as a pre-release.
      - The body's first line may be `Update-Priority: required|normal|quiet`
        to escalate or suppress the in-app banner. Omit it for `normal`.
      - `gh` is not installed on the dev box and curl to api.github.com needs
        `-k` there, so the web form above is the path of least resistance. The
        API alternative, with a PAT holding `contents: write`:
            curl -k -X POST -H "Authorization: Bearer $TOKEN" \
              -H "Accept: application/vnd.github+json" \
              https://api.github.com/repos/m4gpier/wikimatica/releases \
              -d '{"tag_name":"v0.2.0","name":"Wikimatica 0.2.0","body":"..."}'
   e. **Attach the signed zip and its signature as Release ASSETS.** From
      0.3.0 this is not optional: an install refuses to update to a release
      with no signature, so a Release without these two files is one nobody
      can auto-update to. Build them from the TAG, not the working tree:
          git archive --format=zip --prefix= v0.3.0 -o wikimatica-0.3.0.zip
          python scripts/sign_release.py wikimatica-0.3.0.zip
      Drag `wikimatica-0.3.0.zip` and `wikimatica-0.3.0.zip.sig` onto the
      Release. The names matter — the updater looks for exactly
      `wikimatica-<version>.zip` and `<that>.sig`, and will not guess.

      Sanity check before uploading, which costs a second and catches a
      mis-tagged archive before anyone downloads it:
          python -c "import sys;sys.path.insert(0,'.');from wikimatica import updater as u;print(len(u.inspect(open('wikimatica-0.3.0.zip','rb').read(),'0.3.0')),'files OK')"

      0.1.0 and 0.2.0 predate signing and carry no assets. Anyone on either
      updates by hand once; the CLI says so in those words.

   **Backfill:** v0.1.0 is a pushed tag with no Release behind it. Give it one
   the same way — `releases/new?tag=v0.1.0` — or accept that an install sitting
   on 0.1.0 has no earlier release to compare itself against.
5. **Fresh-history public branch** (first release only — already done) (so drafts of the private repo's history
   never publish):
       git checkout --orphan public
       git add -A && git commit -m "Wikimatica"
       git remote add origin <github-url>
       git push -u origin public
   Set `public` as the default branch on GitHub, then optionally rename it
   to main in the GitHub UI.
6. **Tagging and releasing** are steps 4c and 4d, not a separate chore.
   Every published version gets both, or the update check cannot see it.

## Signing a release (required from 0.3.0)

An install refuses to update to a release that has no signature, so this is
not optional once the updater ships. It is also the honest answer for anyone
sitting on 0.1.0 or 0.2.0: those predate signing and must be updated by hand,
once.

**First time only** — generate the key. Do it yourself; whoever generates it
has held it:

    python scripts/make_signing_key.py

It writes the private key to `~/.wikimatica/release-signing-key.hex`, refuses
to put it anywhere inside the repo, and prints the `PUBKEY_HEX = "..."` line
to paste into `wikimatica/updater.py`. Commit that line. Back the private key
up somewhere that is not this machine — losing it means you cannot sign
another release that existing installs will accept.

**Every release**, after tagging:

    git archive --format=zip --prefix= v0.3.0 -o wikimatica-0.3.0.zip
    python scripts/sign_release.py wikimatica-0.3.0.zip

Upload **both** `wikimatica-0.3.0.zip` and `wikimatica-0.3.0.zip.sig` as
release assets. The names matter: the updater looks for exactly
`wikimatica-<version>.zip` and `<that>.sig`.

`git archive` rather than GitHub's generated archive, deliberately. The zip
then holds exactly the tracked tree — which is exactly the file manifest the
updater needs, so the manifest costs nothing — and the bytes are ours and
stable. GitHub does not promise its generated tarballs stay byte-identical,
and a signature over bytes that can change is a liability.

### Marking a release important, or quiet

One line anywhere in the release body:

    Update-Priority: required

`required` shows the banner regardless of the version delta — for a security
fix or a data-corrupting bug. `quiet` suppresses the banner entirely. Absent,
the normal rule applies: MAJOR and MINOR bumps get a banner, PATCH releases
sit quietly in Settings. A malformed line falls through to normal rather than
breaking anything.

### Rotating the signing key

**Read this before you need it.** An install only trusts the key it shipped
with, so a new key has to arrive *inside a release signed by the old one*. If
the old key is already lost or compromised, there is no path that existing
installs will accept, and every user updates by hand once.

The order is therefore:

1. Generate the new key on the release machine:
   `python scripts/make_signing_key.py ~/.wikimatica/release-signing-key-new.hex`
2. Put the NEW public key into `updater.PUBKEY_HEX` and commit.
3. Tag and archive that release, and sign it with the **OLD** key:
   `python scripts/sign_release.py wikimatica-X.Y.Z.zip ~/.wikimatica/release-signing-key.hex --rotating`
   (`sign_release.py` refuses a key that does not match `PUBKEY_HEX`, because
   that is otherwise always a mistake. `--rotating` says this is the one time
   it is meant, and it signs with a warning.)
4. Installs verify with the old key they already trust, adopt the release, and
   from then on trust the new one.
5. Only now retire the old key file.
