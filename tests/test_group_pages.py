"""Group pages: sync persistence, editor, dismissal, manual groups, prose pass."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import grouping, pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name, tone) VALUES ('W', 'comedic')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
for n, t in [("Julia", "character"), ("Pinklia", "character"), ("Henrek", "character"),
             ("Utarou", "character")]:
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES (1, ?, ?, 'active')",
                (t, n))
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (2, 'Julia')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (1, 3, 'family')")
con.commit()

# Sync materializes groups.
grouping.sync_groups(con, 1)
gs = grouping.list_groups(con, 1)
names = {g["name"] for g in gs}
assert "Julia variants" in names, names
variants = next(g for g in gs if g["name"] == "Julia variants")
gid = variants["id"]
assert {m["name"] for m in variants["members"]} == {"Julia", "Pinklia"}

# Wiki page renders group cards linking to group pages.
r = c.get("/world/1/wiki")
assert f"/world/1/group/{gid}" in r.text

# Group page + member editing (curation sticks through re-sync).
assert c.get(f"/world/1/group/{gid}").status_code == 200
c.post(f"/world/1/group/{gid}/members/add", data={"entity_id": "4"})
grouping.sync_groups(con, 1)  # must NOT wipe the manual addition
variants = next(g for g in grouping.list_groups(con, 1) if g["id"] == gid)
assert {m["name"] for m in variants["members"]} == {"Julia", "Pinklia", "Utarou"}
c.post(f"/world/1/group/{gid}/members/2/remove")
variants = next(g for g in grouping.list_groups(con, 1) if g["id"] == gid)
assert "Pinklia" not in {m["name"] for m in variants["members"]}
print("group editor + curation persistence OK")

# Dismissal survives sync; restore works.
fam = next(g for g in grouping.list_groups(con, 1) if g["kind"] == "family")
c.post(f"/world/1/group/{fam['id']}/dismiss")
grouping.sync_groups(con, 1)
active_ids = {g["id"] for g in grouping.list_groups(con, 1)}
assert fam["id"] not in active_ids
assert fam["id"] in {g["id"] for g in grouping.list_groups(con, 1, "dismissed")}
c.post(f"/world/1/group/{fam['id']}/restore")
assert fam["id"] in {g["id"] for g in grouping.list_groups(con, 1)}
print("dismiss/restore OK")

# Manual group create + permanent delete.
r = c.post("/world/1/groups/new", data={"name": "Dryholm Defenders", "summary": "The wall crew."},
           follow_redirects=False)
mgid = int(r.headers["location"].rsplit("/", 1)[1])
c.post(f"/world/1/group/{mgid}/members/add", data={"entity_id": "1"})
c.post(f"/world/1/group/{mgid}/dismiss")  # manual -> hard delete
assert con.execute("SELECT COUNT(*) n FROM groups WHERE id=?", (mgid,)).fetchone()["n"] == 0
print("manual group create/delete OK")

# Group prose pass: article + summary land, entity page footer links group.
fake = {"article_html": "<h2>Overview</h2><p>Two Julias, one identity crisis.</p>",
        "summary": "The Julia identity cluster."}
with fakecall.patched(
           return_value=(fake, {"input_tokens": 900, "output_tokens": 400})):
    pages.generate_group_prose(con, None, gid, "sonnet")
g = con.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
assert g["page_kind"] == "prose" and "identity crisis" in g["description_html"]
assert g["summary"] == "The Julia identity cluster."
r = c.get(f"/world/1/group/{gid}")
assert "identity crisis" in r.text
r = c.get("/world/1/entity/1")
assert f"/world/1/group/{gid}" in r.text, "categories footer must link the group page"
print("group prose pass OK")

# Author Tools must stay in step between groups and entities: both build the
# zone from the shared macro (banner, pill tabs, toolTab) and both show the
# generation weights preview. If a future improvement lands on one page only,
# this fails.
group_page = c.get(f"/world/1/group/{gid}").text
entity_page = c.get("/world/1/entity/1").text
for markup in ('id="tools"', 'class="tools-head"', 'class="tool-tab"',
               'class="gen-split"', 'class="gen-weights"', 'id="gen-form"',
               'data-run-modal=',   # both launch through the shared run modal
               'What it weighs', 'notes/capture'):
    assert markup in group_page, f"group tools missing {markup}"
    assert markup in entity_page, f"entity tools missing {markup}"
assert 'data-tabkey="wm-group-tab"' in group_page   # ...but remember separately
assert 'data-tabkey="wm-tool-tab"' in entity_page

# The group preview is priced from its members' facts, and its generate gate
# uses the same estimate (a preview must not promise a blocked run).
from wikimatica import budget
before = budget.group_estimate(con, gid)
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, ?)",
            ("Julia hoards teacups. " * 300,))
con.commit()
after = budget.group_estimate(con, gid)
assert after > before, (before, after)
assert f"{after:,}" in c.get(f"/world/1/group/{gid}").text, "preview tokens off"
print("group/entity author tools stay in sync OK")

# Model nicknames everywhere: the group header pill shows nick(model) — for
# an unconfigured path-style id that means the last path segment — with the
# full id kept on the tooltip, never raw in the visible text.
con.execute("UPDATE groups SET model=? WHERE id=?",
            ("openai_compat:hf.co/bartowski/Huge-Model-24B:Q4", gid))
con.commit()
page = c.get(f"/world/1/group/{gid}").text
assert "article · Huge-Model-24B:Q4</span>" in page, "pill must show the short name"
assert 'title="openai_compat:hf.co/bartowski/Huge-Model-24B:Q4"' in page
assert "article · openai_compat:hf.co" not in page
print("group model pill uses nick OK")
print("all group-page tests passed")
