"""Where an unruled claim may appear, and where it may not.

HIS RULING, 2026-08-31: *articles gated, views show marked*. A claim a scan
recorded is `provisional` until somebody rules on it, and the two halves of
that ruling pull in opposite directions:

  * a VIEW shows it, with a visible mark. Looking is not building, and a
    surface that silently withholds 107 of 141 facts is lying about the
    record by omission -- which is what `/search`, `/changes` and the pacing
    strip were doing after the rebuild.
  * ARTICLE GENERATION does not see it at all. Prose built from unruled model
    output is exactly the contamination the rebuild exists to prevent, and no
    marker can undo it once the sentence is written.

Both halves are pinned here because each is one `status=` away from the other,
and the failure is silent in both directions.
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

_tmp = tempfile.mkdtemp()
from wikimatica import db as _db, db_next as _dn          # noqa: E402
_db.DB_PATH = Path(_tmp) / "t.db"
_dn.DB_PATH = Path(_tmp) / "t.db"

from fastapi.testclient import TestClient                  # noqa: E402

from wikimatica import anchors, app, nlp, pages            # noqa: E402

_dn.init()
con = _dn.connect()
con.execute("INSERT INTO worlds (name, created_at) VALUES ('W', 0)")
con.execute("INSERT INTO stories (world_id, name) VALUES (1, 'S')")
con.execute("INSERT INTO works (story_id, title) VALUES (1, 'K')")
BODY = ("Utarou carried a plain iron sword. "
        "The innkeeper eyed the blade warily. "
        "Beatrice guarded the northern gate.")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1,1,'The Gate',?,?)", (BODY, nlp.sentence_hash(BODY)))
con.commit()
anchors.build(con, "chapter", 1)
con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
            "VALUES (1,'Utarou','character','canon','ai')")

APPROVED = "Utarou carries a plain iron sword."
WAITING = "Utarou frightened the innkeeper badly."
con.execute("INSERT INTO facts (entity_id, statement, chapter_id, status, origin, "
            "created_at) VALUES (1,?,1,'canon','ai',100)", (APPROVED,))
con.execute("INSERT INTO facts (entity_id, statement, chapter_id, status, origin, "
            "created_at) VALUES (1,?,1,'provisional','ai',100)", (WAITING,))
con.commit()

c = TestClient(app.app)


def flat(s: str) -> str:
    """Tags out, whitespace collapsed: linkification must not hide a match."""
    import html as H
    return re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", s))).strip().lower()


def shows(url: str) -> tuple[bool, bool, str]:
    r = c.get(url)
    assert r.status_code == 200, (url, r.status_code)
    body = flat(r.text)
    return WAITING.lower()[:34] in body, "waiting" in body, r.text


# ---- the VIEWS: every one shows it, and every one marks it ----------------
for label, url in [
    ("entity page", "/world/1/entity/1"),
    ("chapter view", "/world/1/chapter/1"),
    ("facts browser", "/world/1/search?facts=1"),
    ("search results", "/world/1/search?q=innkeeper"),
    ("recent changes", "/world/1/changes?days=36500"),
]:
    seen, marked, _ = shows(url)
    assert seen, f"{label} hides a provisional fact ({url})"
    assert marked, f"{label} shows a provisional fact with no mark ({url})"
print("views show unruled claims and mark them OK: "
      "entity, chapter, facts browser, search, changes")

# The approved one is shown WITHOUT being called waiting: the mark has to
# separate the two, not decorate everything.
body = c.get("/world/1/entity/1").text
appendix = pages.entity_view(con, 1, 1)["fact_appendix"]
# the appendix stores linkified HTML under "html", not the raw statement
def texts(groups):
    return flat(" ".join(f["html"] for g in groups for f in g["facts"]))

assert APPROVED.lower()[:30] in texts(appendix), "canon fact left the appendix"
assert WAITING.lower()[:30] not in texts(appendix),     "a provisional fact reached the CANON appendix"
prov = pages.entity_view(con, 1, 1)["provisional_facts"]
assert WAITING.lower()[:30] in texts(prov), "provisional appendix is empty"
print("the two appendices stay separate OK")

# ---- ARTICLE GENERATION: it must not see the unruled one ------------------
ctx = pages._entity_context(con, 1)
statements = [r["statement"] for r in ctx["facts"]]
assert APPROVED in statements, ("prose context lost its canon fact", statements)
assert WAITING not in statements,     ("PROSE CONTEXT CARRIES AN UNRULED CLAIM - articles are approved-only",
     statements)
print("article generation sees approved facts only OK")

# ---- the counts the tiles show match the browser they link to -------------
tile = c.get("/world/1").text
n_all = con.execute("SELECT COUNT(*) n FROM facts WHERE status != 'obsolete'").fetchone()["n"]
assert re.search(rf">\s*{n_all}\s*<", tile), \
    f"dashboard fact tile disagrees with the browser it links to ({n_all})"
print(f"dashboard tile counts what the browser lists ({n_all}) OK")

print("all provisional-view tests passed")
