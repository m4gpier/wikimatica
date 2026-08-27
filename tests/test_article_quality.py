"""Fact editor + curation, clarifiers, relationship overviews, referenced entries."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import pages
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

# --- authority protection: refinement flags authorial facts, proposes for
# guarded ones, obsoletes plain AI facts ---
assert con.execute("SELECT authority FROM facts WHERE id=?", (fid,)).fetchone()[
    "authority"] == "authorial", "author edit must apply the author default"
e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
ctx = pages._entity_context(con, 1)
pages._apply_refinement(con, e, ctx, {"obsolete_fact_ids": [fid]})
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "canon", "authorial fact must survive"
flag = con.execute("SELECT detail FROM flags WHERE kind='curated-fact'").fetchone()
assert flag and "authorial fact" in flag["detail"]

con.execute("UPDATE facts SET authority='semi' WHERE id=?", (fid,))
con.commit()
ctx = pages._entity_context(con, 1)
pages._apply_refinement(con, e, ctx, {"obsolete_fact_ids": [fid]})
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "canon", "guarded fact must survive untouched"
prop = con.execute("SELECT * FROM proposals WHERE target_kind='fact' AND target_id=? "
                   "AND status='pending'", (fid,)).fetchone()
assert prop and prop["action"] == "obsolete", "guarded fact should yield a proposal"

con.execute("UPDATE facts SET authority='ai' WHERE id=?", (fid,))
con.commit()
ctx = pages._entity_context(con, 1)
pages._apply_refinement(con, e, ctx, {"obsolete_fact_ids": [fid]})
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "obsolete", "plain AI fact obsoletes as before"
con.execute("UPDATE facts SET status='canon' WHERE id=?", (fid,))
con.commit()
print("fact editor + authority routing OK")

# --- clarifier: refinement writes when unlocked, skips when locked ---
pages._apply_refinement(con, e, ctx, {"clarifier": "Henrek is the loyal-brother anchor."})
assert con.execute("SELECT clarifier FROM entities WHERE id=1").fetchone()[
    "clarifier"] == "Henrek is the loyal-brother anchor."
c.post("/world/1/entity/1/clarifier", data={"clarifier": "My own words."})
pages._apply_refinement(con, e, ctx, {"clarifier": "Should not overwrite."})
assert con.execute("SELECT clarifier FROM entities WHERE id=1").fetchone()[
    "clarifier"] == "My own words."
c.post("/world/1/entity/1/clarifier", data={"release": "1"})
assert con.execute("SELECT clarifier_curated FROM entities WHERE id=1").fetchone()[
    "clarifier_curated"] == 0
print("clarifier lock/unlock OK")

# --- relationship overview + as_of via refinement ---
pages._apply_refinement(con, e, ctx, {"relationships": [
    {"with": "Dryholm", "type": "other", "overview":
     "Dryholm is the village where Henrek is from and still guards."}]})
r = con.execute("SELECT overview, as_of_chapter FROM relationships").fetchone()
assert "village where Henrek" in r["overview"] and r["as_of_chapter"] == 40, dict(r)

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
with patch("wikimatica.ai.call_json", side_effect=fake_call):
    pages.generate_prose(con, None, 1, "sonnet")
p = captured["prompt"]
assert "REFERENCED ENTRIES" in p
assert "born" in p and "never selectable" in p, "Legacy Skills clarifier must inject"
assert "never expand a non-key fact" in p
assert "village where Henrek" in p, "relationship overview must be in context"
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
with patch("wikimatica.ai.call_json", side_effect=fake_lint_flow):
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
