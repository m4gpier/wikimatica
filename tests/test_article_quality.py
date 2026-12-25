"""Fact editor + curation, clarifiers, relationship overviews, referenced entries."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import pages
import _fakecall as fakecall  # noqa: E402
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 40, 'C40', 'x')")
for n, t in (("Henrek", "character"), ("Dryholm", "location"), ("Legacy Skills", "concept")):
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES (1, ?, ?, 'active')",
                (t, n))
con.execute("UPDATE entities SET clarifier='Legacy Skills are the skill someone is born "
            "with; never selectable.' WHERE name='Legacy Skills'")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1, 1, 'Henrek uses his Legacy Skills daily.', ?)", (time.time(),))
con.commit()

# --- fact editor: edit marks curated; add creates curated with chapter ---
fid = con.execute("SELECT id FROM facts").fetchone()["id"]
c.post(f"/world/1/fact/{fid}/edit", data={"statement": "Henrek uses his Legacy Skill daily."})
f = con.execute("SELECT statement, curated FROM facts WHERE id=?", (fid,)).fetchone()
assert f["curated"] == 1 and "Skill daily" in f["statement"]
c.post("/world/1/entity/1/fact/add",
       data={"statement": "Henrek hates boats.", "chapter_ordinal": "40"})
added = con.execute("SELECT * FROM facts WHERE statement='Henrek hates boats.'").fetchone()
assert added["curated"] == 1 and added["chapter_id"] is not None

# --- authority protection: no pass may retire a fact on its own any more ---
# The writing pass has no obsolete contract at all, and the consolidate pass
# rules only through the Queue. So the guarantee is stronger than the old
# per-authority routing it replaces: at NO authority does a fact leave canon
# without the author, and an authorial fact is never even a candidate.
assert con.execute("SELECT authority FROM facts WHERE id=?", (fid,)).fetchone()[
    "authority"] == "authorial", "author edit must apply the author default"
e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
ctx = pages._entity_context(con, 1)
for auth in ("authorial", "semi", "ai"):
    con.execute("UPDATE facts SET authority=? WHERE id=?", (auth, fid))
    con.commit()
    # Even handed the old destructive contract verbatim, the writing pass
    # ignores it: those keys are not part of its job any more.
    pages._apply_page_meta(con, e, pages._entity_context(con, 1),
                           {"obsolete_fact_ids": [fid], "relationships": [],
                            "spinoff_articles": [{"name": "Nope"}]})
    assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
        "status"] == "canon", f"a {auth} fact must survive the writing pass"
assert con.execute("SELECT COUNT(*) n FROM entities WHERE name='Nope'").fetchone()["n"] == 0
# Mechanical candidate-finding excludes authorial facts outright, so the
# consolidate pass cannot even ask about one.
con.execute("UPDATE facts SET authority='authorial' WHERE id=?", (fid,))
con.commit()
from wikimatica import extraction as _ex
for g in _ex.find_duplicate_facts(con, [1]):
    assert fid not in g["members"], "an authorial fact must never be a dedup candidate"
con.execute("UPDATE facts SET authority='ai' WHERE id=?", (fid,))
con.commit()
print("fact editor + authority routing OK")

# --- clarifier: the writing pass writes it when unlocked, skips when locked ---
pages._apply_page_meta(con, e, ctx, {"clarifier": "Henrek is the loyal-brother anchor."})
assert con.execute("SELECT clarifier FROM entities WHERE id=1").fetchone()[
    "clarifier"] == "Henrek is the loyal-brother anchor."
c.post("/world/1/entity/1/clarifier", data={"clarifier": "My own words."})
pages._apply_page_meta(con, e, ctx, {"clarifier": "Should not overwrite."})
assert con.execute("SELECT clarifier FROM entities WHERE id=1").fetchone()[
    "clarifier"] == "My own words."
c.post("/world/1/entity/1/clarifier", data={"release": "1"})
assert con.execute("SELECT clarifier_curated FROM entities WHERE id=1").fetchone()[
    "clarifier_curated"] == 0
print("clarifier lock/unlock OK")

# --- relationship overview + as_of, now from the consolidate pass ---
# A relationship joins two entities of the SAME type, so the counterpart is a
# character. Relating Henrek to Dryholm (a location) is refused outright now:
# what a character does with a place is a fact about him, not a relationship.
from wikimatica import consolidate as _cons
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Mira', 'active')")
con.commit()
with fakecall.patched(side_effect=lambda *a, **k: (
        {"relationships": [
            {"with": "Mira", "type": "ally", "overview":
             "Mira is the village friend Henrek still guards."},
            {"with": "Dryholm", "type": "other", "overview":
             "Dryholm is the village he is from."}]},   # cross-type: refused
        {"input_tokens": 1, "output_tokens": 1, "log_name": None})):
    _cons.rebuild_relationships(con, None, e, "m", False)
rows = con.execute("SELECT overview, as_of_chapter FROM relationships").fetchall()
assert len(rows) == 1, f"the location relationship must be refused: {[dict(x) for x in rows]}"
r = rows[0]
assert "village friend Henrek" in r["overview"] and r["as_of_chapter"] == 40, dict(r)

# --- referenced entries reach the article prompt ---
# Enough facts to cross the >10 ranking threshold: the ranking-note path
# once crashed calling ai.utility_model() without con.
_ch = con.execute("SELECT id FROM chapters LIMIT 1").fetchone()["id"]
for i in range(11):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
                "VALUES (1, ?, ?, 1.0)", (_ch, f"Henrek filler fact number {i}."))
con.commit()
captured = {}
def fake_call(prompt, model, timeout=600, **kwargs):
    captured["prompt"] = prompt
    return ({"article_html": "<p>Henrek.</p>", "summary": "s", "relationships": [],
             "obsolete_fact_ids": []},
            {"input_tokens": 10, "output_tokens": 10, "log_name": None})
with fakecall.patched(fake_call):
    pages.generate_prose(con, None, 1, "sonnet")
p = captured["prompt"]
assert "REFERENCED ENTRIES" in p
assert "born" in p and "never selectable" in p, "Legacy Skills clarifier must inject"
assert "never expand a non-key fact" in p
assert "village friend Henrek" in p, "relationship overview must be in context"
print("referenced entries + weighting OK")

# --- lint retry is a minimal in-place fix, not a regeneration: the fix call
# gets the DRAFT (and no source material, so regenerating is impossible) and
# only the fixed article merges back over the first pass's data.
page_calls = []
def fake_lint_flow(prompt, model, timeout=600, **kwargs):
    usage = {"input_tokens": 5, "output_tokens": 5, "log_name": None}
    if "choose the" in prompt[:200]:            # fact-rank pre-call
        return ([], usage)
    page_calls.append(prompt)
    if prompt.startswith("You wrote this wiki-article JSON"):
        return ({"article_html": "<p>He is the anchor.</p>"}, usage)
    return ({"article_html": "<p>He serves as the anchor.</p>",
             "summary": "s", "relationships": [], "obsolete_fact_ids": []},
            usage)
with fakecall.patched(fake_lint_flow):
    pages.generate_prose(con, None, 1, "sonnet")
assert len(page_calls) == 2, f"draft + one fix call expected, got {len(page_calls)}"
assert "serves as the anchor" in page_calls[1], "fix call must contain the draft"
assert "REFERENCED ENTRIES" not in page_calls[1], \
    "fix call must NOT carry the source material"
saved = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "He is the anchor." in saved and "serves as" not in saved, saved
print("lint retry = minimal fix OK")

# --- heading-scale normalization: a lone h2 title over h3 sections shifts so
# sections sit at h2 (title to h1, h4 to h3); well-scaled articles untouched.
shifted = ("<h2>Adam</h2><p>lead</p><h3>Overview</h3><p>a</p>"
           "<h3>History</h3><h4>First Encounter</h4><p>b</p>")
norm = pages.normalize_article_headings(shifted)
assert "<h1>Adam</h1>" in norm and "<h2>Overview</h2>" in norm \
    and "<h3>First Encounter</h3>" in norm, norm
assert len(pages.split_sections(norm)) == 3, pages.split_sections(norm)
# With the page title known, a leading h1 that just repeats it is deleted;
# a leading h1 saying something MORE than the title survives.
named = pages.normalize_article_headings(shifted, "adam")
assert "<h1>" not in named and named.startswith("<p>lead</p>"), named
kept = pages.normalize_article_headings(
    "<h2>Templar Adam</h2><h3>Overview</h3><p>a</p><h3>History</h3>", "Adam")
assert "<h1>Templar Adam</h1>" in kept, kept
ok_article = "<h2>Overview</h2><p>x</p><h2>History</h2><p>y</p>"
assert pages.normalize_article_headings(ok_article) == ok_article
assert pages.normalize_article_headings("<p>plain</p>") == "<p>plain</p>"
assert "<h2>A</h2>" in pages.normalize_article_headings(
    "<h3>A</h3><p>1</p><h3>B</h3>"), "titleless h3 sections must rise to h2"
print("heading-scale normalization OK")
print("all article-quality tests passed")
