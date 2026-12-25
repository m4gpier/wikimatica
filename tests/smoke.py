"""Offline smoke test: exercises every Python-side mechanism without Claude."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

# Isolated database for the test run.
db.DB_PATH = Path(tempfile.mkdtemp()) / "test.db"
db.init()

from docx import Document
from fastapi.testclient import TestClient

from wikimatica import budget, candidates, ingest, linter, mentions, pages
from wikimatica.app import app
from wikimatica.extraction import apply_extraction, build_prompt

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok: {name}")
    else:
        failures.append(name)
        print(f"FAIL: {name} {detail}")


# --- build a sample manuscript ---
tmp = Path(tempfile.mkdtemp())
docx_path = tmp / "novel.docx"
doc = Document()
doc.add_heading("Chapter 1", level=1)
doc.add_paragraph("Kaeli walked into the Thornwood at dusk. The trees whispered her name.")
doc.add_paragraph('"You should not have come," said Maren. Kaeli ignored her.')
doc.add_heading("Chapter 2", level=1)
doc.add_paragraph("Maren sealed the letter and hid it beneath the floorboards of the Grey Hall.")
doc.add_paragraph("Kaeli dreamed of the Thornwood again. Kaeli always dreamed of it. Kaeli woke.")
doc.save(str(docx_path))

# --- ingestion ---
chapters = ingest.parse_docx(docx_path)
check("parse_docx splits chapters", len(chapters) == 2, f"got {len(chapters)}")
check("chapter has paragraphs", len(chapters[0].paragraphs) == 2)

# --- library setup + sync ---
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('Testworld')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'Main', 0)")
con.execute("INSERT INTO works (story_id, title, source_path, ord) VALUES (1, 'Novel', ?, 0)",
            (str(docx_path),))
con.commit()
deltas = ingest.sync_work(con, 1, docx_path)
check("sync marks all new", all(d["delta"].kind == "new" for d in deltas), deltas)

deltas2 = ingest.sync_work(con, 1, docx_path)
check("re-sync marks unchanged", all(d["delta"].kind == "unchanged" for d in deltas2))

# --- paragraph diff ---
paras = [f"Paragraph number {i} with some steady text." for i in range(12)]
new_paras = list(paras)
new_paras[5] = "Paragraph five was CHANGED substantially in this revision."
d = ingest.diff_chapter("\n\n".join(paras), "\n\n".join(new_paras))
check("paragraph diff excerpt", d.kind == "changed" and "CHANGED" in d.excerpt, d.kind)
d2 = ingest.diff_chapter("Hello there, world.", "Hello there world")
check("cosmetic edit detected", d2.kind == "cosmetic", d2.kind)

# --- candidates ---
text = con.execute("SELECT text FROM chapters WHERE id=2").fetchone()["text"]
full = " ".join(r["text"] for r in con.execute("SELECT text FROM chapters").fetchall())
cands = candidates.new_entity_candidates(full, set(), min_count=2)
check("candidate detection finds Kaeli", "Kaeli" in cands, cands)

# --- fake extraction apply (no Claude) ---
data = {
    "new_entities": [
        {"name": "Kaeli", "type": "character", "aliases": [], "summary": "A dreamer."},
        {"name": "Maren", "type": "character", "aliases": [], "summary": "Keeps secrets."},
        {"name": "Thornwood", "type": "location", "aliases": [], "summary": "Whispering forest."},
    ],
    "facts": [],
    "threads_opened": ["Maren's sealed letter is hidden and unopened."],
}
apply_extraction(con, 1, 1, 1, data, "haiku")
pending = con.execute("SELECT COUNT(*) n FROM entities WHERE status='provisional'").fetchone()["n"]
check("new entities queued", pending == 3, pending)
data2 = {"facts": [{"entity": "Kaeli", "statement": "Kaeli dreams of the Thornwood."}]}
# Approve the lot: real and onstage. The split made that two columns.
con.execute("UPDATE entities SET status='canon', entity_state='active'")
con.commit()
apply_extraction(con, 1, 1, 2, data2, "haiku")
check("fact recorded", con.execute("SELECT COUNT(*) n FROM facts").fetchone()["n"] == 1)
# The OLD pipeline's facts are canon on arrival - it has no review step and
# never had one. The new one writes `provisional` and lets oversight promote.
check("the old pipeline's fact is canon",
      con.execute("SELECT status FROM facts").fetchone()["status"] == "canon")

# --- mention index + staleness ---
mentions.reindex_world(con, 1)
stale = mentions.staleness(con, 1)
check("staleness computed", len(stale) == 3)
kaeli = next(s for s in stale if s["name"] == "Kaeli")
check("Kaeli mentioned recently", kaeli["chapters_ago"] == 0, kaeli)
check("mention counts", kaeli["total_mentions"] >= 4, kaeli["total_mentions"])
spark = mentions.sparkline(con, kaeli["entity_id"], 1)
check("sparkline has 2 chapters", len(spark) == 2 and spark[1] >= 3, spark)

# --- prompt building stays compact ---
prompt = build_prompt(con, 1, "Chapter 2", text, False)
check("roster in prompt", "Maren" in prompt)
check("prompt is compact", len(prompt) < 4000, len(prompt))

# --- stub pages (zero tokens) ---
n = pages.refresh_stubs(con, 1)
check("stubs generated", n == 3, n)
body = pages.ensure_page(con, kaeli["entity_id"])
# Facts left the stored stub body for the live appendix, so an approval reaches
# the page without waiting for the next refresh_stubs.
check("stub body carries no fact list", "Recorded facts" not in body, body[:200])
appendix = pages.fact_appendix(con, kaeli["entity_id"], 1)
check("stub includes fact",
      # Thornwood is an entity, so the appendix LINKS it where the old flat
      # list printed it as plain text. That link is the point of the move.
      any("dreams of the" in f["html"] and ">Thornwood<" in f["html"]
          for g in appendix for f in g["facts"]), appendix)

# --- linter ---
v = linter.lint(con, "It was not a battle, but a slaughter — and it's worth noting the drama.")
check("linter catches em-dash", any("em-dash" in x for x in v), v)
check("linter catches not-but", any("not A, but B" in x for x in v))
check("linter catches banned phrase", any("banned phrase" in x for x in v))
check("clean text passes", linter.lint(con, "Kaeli kills the warden in Ch 12.") == [])

# --- budget ---
# A fresh record starts on the local server, with the Claude CLI's models in
# no list (2026-12-26). The weighted meter below is that backend's, so it is
# picked first, the way Setup picks it.
from wikimatica import ai  # noqa: E402

est = budget.estimate_run(con, ["x" * 4000])
check("a fresh record prices no Claude CLI model",
      not any(k.startswith("claude_cli:") for k in est["per_model"]),
      list(est["per_model"]))
check("the Claude CLI can be picked", ai.activate(con, "claude_cli"))
est = budget.estimate_run(con, ["x" * 4000])
check("estimate per model",
      est["per_model"]["claude_cli:opus"]["weighted"]
      > est["per_model"]["claude_cli:haiku"]["weighted"])
check("estimate grouped by provider",
      any(g["provider"] == "claude_cli" and g["options"] for g in est["groups"]))
budget.record(con, None, "test", "sonnet", 1, 100000, 20000)
state = budget.window_state(con)
check("spend recorded", state["spent_weighted"] == 120000, state)
check("meter mode", state["mode"] == "weighted_window", state)
allowed, _ = budget.check(con, 10**9, "opus")
check("over-cap blocked", not allowed)
allowed, reason = budget.check(con, 10**9, "opus", override=True)
check("override allows", allowed, reason)
allowed, reason = budget.check(con, 10**9, "claude_cli:opus")
check("selector over-cap blocked", not allowed, reason)

# --- GUI routes render ---
client = TestClient(app)
import wikimatica.app as appmod
for route in ["/", "/world/1", "/world/1/scan", "/world/1/refine",
              "/world/1/refine?entity_ids=1", "/world/1/queue/classic", "/world/1/notes",
              "/world/1/runs", "/settings", f"/world/1/entity/{kaeli['entity_id']}"]:
    r = client.get(route)
    check(f"GET {route}", r.status_code == 200, r.status_code)

r = client.post("/world/1/notes", data={"type": "misdirection",
    "body": "The letter is implied to be from her father. It is not.",
    "target_entity": str(kaeli["entity_id"])})
check("note created", r.status_code in (200, 303))
prompt = build_prompt(con, 1, "Chapter 2", text, False)
check("note reaches prompt", "implied to be from her father" in prompt)

r = client.post("/world/1/export")
check("static export", r.status_code in (200, 303))

con.close()
print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("All smoke checks passed.")
