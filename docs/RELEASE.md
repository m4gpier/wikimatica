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
   blocks uv's CPython download).
4. **Publishing a version.** `public` is an orphan branch, so a plain merge
   refuses with "unrelated histories" — take main's tree instead. Run the
   whole sequence; the tag, the GitHub Release and the signed assets are all
   part of publishing, not an afterthought. Skipping (d) makes the version
   invisible to every installed copy; skipping (e) makes it un-installable
   by them.

   a. Bump `__version__` in `wikimatica/__init__.py` and move the CHANGELOG's
      Unreleased section under the new number. The tag must match that string
      exactly, with a `v` in front.

      **How the entry is written** (Nate, 2026-08-29, after the 0.3.0 draft
      came in at 4,230 characters): short, and a list of what changed rather
      than an argument for why it matters. **Neutral third person** —
      "Snapshots of databases", not "snapshots of your database". No
      subtitle, no scene-setting paragraph, no closing flourish. The
      changelog entry is the Release body verbatim, so writing it twice is
      writing it wrong. 0.2.0 and earlier predate this rule and stay as they
      are.
   b. Copy main's tree onto `public` and push it:
          git checkout public
          git checkout main -- .
          git commit -m "<release note>"
          git push origin public
          git checkout main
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
   `python scripts/sign_release.py wikimatica-X.Y.Z.zip ~/.wikimatica/release-signing-key.hex`
   (`sign_release.py` will warn that the key does not match `PUBKEY_HEX` —
   here that is expected and correct, and the only time it is.)
4. Installs verify with the old key they already trust, adopt the release, and
   from then on trust the new one.
5. Only now retire the old key file.
