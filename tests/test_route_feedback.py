"""Every action says whether it happened (item 4b).

Twenty-one entity-page routes acted and then redirected in silence, so a
refusal was indistinguishable from a success and `INSERT OR IGNORE` made that
worse: adding an alias that already existed did nothing and said nothing.

The interesting cases are the near-misses, not the happy paths. An alias that
collides on the nocase index, a relationship that already exists either way
round, a fact moved to an entity in another world: each is a silent no-op in
the database and has to become a sentence on the screen.
"""
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import wikimatica.web as web  # noqa: E402

# REDIRECT EVERY REAL-STATE PATH, not just the database. portraits/ is a plain
# folder beside the repo holding the author's own uploaded images, and
# /portrait/delete unlinks from it — so a test posting to that route against
# the live folder DELETES A REAL PORTRAIT. It did exactly that once.
# Same discipline as db.DB_PATH: point it somewhere disposable BEFORE the app
# is imported, and never assume a route is read-only because its test is.
_TMP = Path(tempfile.mkdtemp())
web.PORTRAITS_DIR = _TMP / "portraits"
web.PORTRAITS_DIR.mkdir()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Other')")
for eid, wid, name in ((1, 1, "Kaeli"), (2, 1, "Rell"), (3, 2, "Elsewhere")):
    con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
                "VALUES (?, ?, ?, 'character', 'active', ?)",
                (eid, wid, name, time.time()))
con.commit()

c = TestClient(app, follow_redirects=False)
BASE = "/world/1/entity/1"


def act(path, **data):
    """(severity, message) carried by the redirect."""
    loc = c.post(path, data=data).headers.get("location", "")
    assert "msg=" in loc, f"{path} redirected in silence: {loc}"
    msg = unquote_plus(loc.split("msg=")[1].split("&")[0])
    sev = loc.split("sev=")[1] if "sev=" in loc else "success"
    return sev, msg


# --- aliases: four outcomes that used to look identical -------------------
sev, msg = act(f"{BASE}/alias", alias="Kae")
assert sev == "success" and "added" in msg, (sev, msg)
sev, msg = act(f"{BASE}/alias", alias="Kae")
assert sev == "info" and "already an alias" in msg, "a duplicate must say so"
sev, msg = act(f"{BASE}/alias", alias="KAE")
assert sev == "info", "the nocase index swallows this one, so it must speak"
sev, msg = act(f"{BASE}/alias", alias="   ")
assert sev == "warning", "an empty box is the author's slip, not a refusal"
sev, msg = act(f"{BASE}/alias", alias="Kaeli")
assert sev == "blocked" and "main name" in msg, "a self-alias is refused"
print("alias add: add, duplicate, case-duplicate, empty, self all speak OK")

aid = con.execute("SELECT id FROM aliases WHERE alias='Kae'").fetchone()["id"]
assert act(f"{BASE}/alias/{aid}/misspelling")[0] == "success"
assert act(f"{BASE}/alias/{aid}/scope")[0] == "success"
c.post(f"{BASE}/alias", data={"alias": "Grey Hand"})
sev, msg = act(f"{BASE}/alias/{aid}/rename", alias="Grey Hand")
assert sev == "blocked", "UPDATE OR IGNORE swallowed it, so it must be said"
assert act(f"{BASE}/alias/{aid}/delete")[0] == "success"
assert act(f"{BASE}/alias/{aid}/delete")[0] == "info", "already gone"
print("alias toggles, rename collision and double-delete speak OK")

# --- relationships --------------------------------------------------------
sev, msg = act(f"{BASE}/rel/add", other_entity=1)
assert sev == "blocked" and "itself" in msg
sev, msg = act(f"{BASE}/rel/add", other_entity=3)
assert sev == "blocked" and "not in this world" in msg
assert act(f"{BASE}/rel/add", other_entity=2)[0] == "success"
sev, msg = act(f"{BASE}/rel/add", other_entity=2)
assert sev == "info" and "already a relationship" in msg
print("relationship self-link, cross-world and duplicate speak OK")

# --- facts ----------------------------------------------------------------
assert act(f"{BASE}/fact/add", statement="  ")[0] == "warning"
assert act(f"{BASE}/fact/add", statement="Kaeli guards the gate.")[0] == "success"
sev, msg = act(f"{BASE}/fact/add", statement="Later.", chapter_ordinal="99")
assert sev == "warning" and "no chapter 99" in msg, \
    "a fact saved without its chapter stamp is invisible to spoiler-safe mode"
fid = con.execute("SELECT id FROM facts ORDER BY id LIMIT 1").fetchone()["id"]
assert act(f"/world/1/fact/{fid}/status", status="obsolete")[0] == "success"
sev, msg = act(f"/world/1/fact/{fid}/status", status="nonsense")
assert sev == "blocked"
sev, msg = act(f"/world/1/fact/{fid}/move", target_entity=3)
assert sev == "blocked" and "not in this world" in msg
assert act(f"/world/1/fact/{fid}/move", target_entity=2)[0] == "success"
print("fact add, status and cross-world move speak OK")

# --- entity-level ---------------------------------------------------------
assert act(f"{BASE}/status", entity_state="dormant")[0] == "success"
assert act(f"{BASE}/status", entity_state="banana")[0] == "blocked"
assert act(f"{BASE}/narrative_status", narrative_status="missing")[0] == "success"
assert act(f"{BASE}/portrait/delete")[0] == "info", "no portrait to remove"
assert act(f"{BASE}/claim")[0] == "warning", "nothing ticked"
assert act(f"{BASE}/clarifier")[0] == "success"
print("entity status, portrait, claim and clarifier speak OK")

# --- no entity-page action is silent any more -----------------------------
import re  # noqa: E402

src = (Path(__file__).resolve().parent.parent
       / "wikimatica" / "routers" / "entities.py").read_text(encoding="utf-8")
lines = src.splitlines()
silent = []
for name in ("entity_merge", "fact_move", "rel_add", "rel_update", "rel_delete",
             "alias_add", "alias_delete", "alias_rename", "alias_make_main",
             "alias_scope", "alias_misspelling", "fact_add", "fact_status",
             "clarifier_save", "entity_status", "entity_narrative_status",
             "claim_apply", "portrait_delete", "entity_edit", "section_edit",
             "queue_action"):
    i = next((n for n, ln in enumerate(lines) if ln.startswith(f"def {name}(")), None)
    assert i is not None, f"{name} has vanished from entities.py"
    body = []
    for ln in lines[i + 1:]:
        if ln and not ln[0].isspace() and not ln.startswith(")"):
            break
        body.append(ln)
    if "web.flash(" not in "\n".join(body):
        silent.append(name)
assert not silent, "these went back to redirecting in silence: " + ", ".join(silent)
print("all 21 entity-page actions still speak OK")

print("test_route_feedback OK")
