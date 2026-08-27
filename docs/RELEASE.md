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
4. **Publishing later versions** (public is an orphan branch, so plain
   merge refuses with "unrelated histories" — take main's tree instead):
       git checkout public
       git checkout main -- .
       git commit -m "<release note>"
       git push origin public
       git checkout main
5. **Fresh-history public branch** (first release only — already done) (so drafts of the private repo's history
   never publish):
       git checkout --orphan public
       git add -A && git commit -m "Wikimatica"
       git remote add origin <github-url>
       git push -u origin public
   Set `public` as the default branch on GitHub, then optionally rename it
   to main in the GitHub UI.
6. **Tag it**: `git tag v0.1.0 && git push --tags`.
