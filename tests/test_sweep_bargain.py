"""The oversight sweep judges every row under the profile that MADE it
(2026-09-09, his ruling, off runs 10/11: a Quick test scan's world-wide
sweep threw 36 of an Everything run's 38 facts at Quick's 0.50 floor —
while `THROW_FLOOR` itself says max "must not discard what it worked to
find").

What this pins:

  * a row stamped with another profile keeps that profile's bargain — its
    bars, its throw floor — however the sweeping run is configured
  * an unstamped (legacy) row takes the sweeping run's own dials, as before
  * the sweep says how many rows kept a different bargain
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import db_next as dn, nlp, oversight

import wikimatica.db as _db_iso  # noqa: E402
_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
dn.init()
con = dn.connect()

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (1,1,1,'Utarou carried a plain iron sword.')")
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")


def mkfact(fid, profile):
    statement = f"Utarou carried item number {fid}"
    subj, pred, obj = nlp.structure(statement)
    # UNCITED on purpose: it scores far below every floor and bar, so what
    # decides its fate is exactly the dial set it is judged under. `status`
    # is stated because SHARED's default is 'canon' for the transition
    # (§2.1) — only intake says 'provisional', and this bypasses intake.
    con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
                "origin, model, tier, profile, status) VALUES (?,1,?,?,?,?,"
                "'ai','m','strict',?,'provisional')",
                (fid, statement, subj, pred, obj, profile))


mkfact(1, "fast")   # the sweeping run's own row: Quick throws below 0.50
mkfact(2, "max")    # Everything's row: its floor is 0.0 — never thrown
mkfact(3, "")       # unstamped legacy row: the sweeping run's dials apply
con.commit()

assert oversight.THROW_FLOOR["fast"] == 0.50 and \
    oversight.THROW_FLOOR["max"] == 0.0, \
    "the fixture leans on the shipped floors; update it with them"

out = oversight.sweep(con, 1, kinds=("fact",), profile="fast")

status = {r["id"]: r["status"] for r in
          con.execute("SELECT id, status FROM facts")}
assert status[1] == "obsolete", \
    "the sweeping profile's own low row is thrown, as Quick promises"
assert status[3] == "obsolete", \
    "an unstamped row takes the sweeping run's dials, as before"
assert status[2] == "provisional", \
    "another profile's row keeps ITS bargain — max never throws"
assert out["by_kind"]["fact"]["thrown"] == 2, out["by_kind"]["fact"]
assert out["other_profile_rows"] == 1, out["other_profile_rows"]
print("a sweep judges each row under the profile that made it OK")

con.close()
print("all sweep-bargain tests passed")
