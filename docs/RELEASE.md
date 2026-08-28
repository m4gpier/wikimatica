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
   whole sequence; the tag and the GitHub Release are part of publishing, not
   an afterthought.

   a. Bump `__version__` in `wikimatica/__init__.py` and move the CHANGELOG's
      Unreleased section under the new number. The tag must match that string
      exactly, with a `v` in front.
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
   e. From U2 of the self-update work onward, attach the signed
      `git archive --prefix=` zip and its signature as Release ASSETS here.
      Until then the Release carries no attachments, and GitHub's own
      auto-generated source archives are what people download.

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
