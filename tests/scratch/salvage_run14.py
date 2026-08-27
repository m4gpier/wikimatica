"""One-shot: apply run 14's second (complete) Julia response from the call log,
exactly as generate_prose would have — lint, refinement, page save — no Claude."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db
from wikimatica import linter, pages
from wikimatica.ai import _extract_json

root = Path(__file__).resolve().parent.parent
raw = json.loads((root / "call_logs" / "20260822-110709-766-sonnet.json")
                 .read_text(encoding="utf-8"))
data = _extract_json(json.loads(raw["stdout"])["result"])
assert isinstance(data, dict) and data.get("article_html")

con = db.connect()
e = con.execute("SELECT * FROM entities WHERE name='Julia' AND status='active'").fetchone()
assert e, "Julia not found"
article = data["article_html"]
violations = linter.lint(con, article)
print("lint violations:", violations or "none")
ctx = pages._entity_context(con, e["id"])
pages._apply_refinement(con, e, ctx, data)
pages.save_page(con, e["id"], article, "prose", "sonnet")
print("article saved:", len(article), "chars")
rels = con.execute("SELECT COUNT(*) n FROM relationships WHERE entity_a=? OR entity_b=?",
                   (e["id"], e["id"])).fetchone()["n"]
print("consolidated relationships:", rels)
spin = [dict(r) for r in con.execute(
    "SELECT en.name, sp.reason FROM spinoff_proposals sp "
    "JOIN entities en ON sp.entity_id=en.id").fetchall()]
print("spin-off proposals queued:", spin)
con.close()
