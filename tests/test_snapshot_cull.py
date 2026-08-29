"""Culling snapshots: all of them, or the ones you picked.

**Nate, 2026-08-29: "Add a force clean option, that just culls all snapshots,
or specific snapshots."**

Every other operation in housekeeping removes things the app can rebuild.
This one removes the only copies of things it cannot, so what is pinned here
is mostly what it must NOT do: it must not reach a file outside the snapshot
folder, it must not touch the live database, and it must not quietly leave the
author with no way back without saying so.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

from wikimatica import housekeeping as hk, snapshots

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.commit()

for i in range(6):
    db.backup(f"n{i}")
assert len(snapshots.listing()) == 6

# --- a name is matched, never joined onto a path -------------------------
evil = ["../../wikimatica.db", "../t.db", "/etc/passwd", "wikimatica-nope.db",
        "", "."]
r = snapshots.delete(evil)
assert not r["deleted"], f"a crafted name addressed something: {r['deleted']}"
assert db.DB_PATH.is_file(), "the live database survived"
assert len(snapshots.listing()) == 6, "and no snapshot was taken as collateral"
print("a name from a request cannot address anything but a real snapshot OK")

# --- specific snapshots ---------------------------------------------------
rows = snapshots.listing()
picked = [rows[1]["name"], rows[3]["name"]]
r = snapshots.delete(picked)
assert sorted(r["deleted"]) == sorted(picked)
left = {x["name"] for x in snapshots.listing()}
assert not (set(picked) & left), "the picked ones are gone"
assert len(left) == 4, "and only those"
print("deleting specific snapshots removes exactly those OK")

# --- deleting one that is already gone is not an error --------------------
r = snapshots.delete(picked)
assert not r["deleted"] and len(r["missing"]) == 2
print("deleting an already-gone snapshot reports rather than raises OK")

# --- the retention policy is applied, not merely declared -----------------
# It was a dead setting until now: present in POLICY, read by nothing.
db.set_setting(con, "prune_backups_keep", "5")
con.commit()
for i in range(8):
    db.backup(f"extra{i}")
# backup() honours the same setting, so the two retention rules agree. Before
# this it capped at a hardcoded 10 and any policy above that silently did
# nothing on the next server start.
n = len(snapshots.listing())
assert n == 5, f"backup() should honour prune_backups_keep too, kept {n}"
result = hk.prune(con)
n = len(snapshots.listing())
assert n == 5, f"the cleanup should honour prune_backups_keep, left {n}"
newest = snapshots.listing()[0]["name"]
assert newest == result["safety"], \
    "the safety copy taken by this very cleanup must survive it"
print("routine cleanup honours the policy, keeping its own snapshot OK")

# Lowering the policy takes effect at the next snapshot, which a cleanup
# always takes. Asserted as an OUTCOME rather than by who did it, because
# the enforcement deliberately lives in one place: db.backup().
db.set_setting(con, "prune_backups_keep", "2")
con.commit()
result = hk.prune(con)
why = "a lowered policy must take effect at the next cleanup"
assert len(snapshots.listing()) == 2, why
why = "a cleanup still keeps the safety copy it just took"
assert snapshots.listing()[0]["name"] == result["safety"], why
print("lowering the policy takes effect at the next cleanup OK")

# --- force clean: all of them --------------------------------------------
had = len(snapshots.listing())
r = snapshots.trim(0)
assert len(r["deleted"]) == had, "trim(0) takes every one of them"
assert not snapshots.listing(), "and the folder is empty afterwards"
assert db.DB_PATH.is_file(), "culling every snapshot leaves the live database"
assert con.execute("SELECT COUNT(*) c FROM worlds").fetchone()["c"] == 1, \
    "and the record inside it"
print("culling all snapshots empties the folder and nothing else OK")

# --- and the app still works with none ------------------------------------
name = db.backup("after")
assert name and len(snapshots.listing()) == 1, \
    "a fresh snapshot is taken normally after a full cull"
print("the app recovers a snapshot on its own afterwards OK")

# --- the two things that made a real folder reach 78 MB -------------------
# Both were invisible: nothing listed them, nothing counted them, and nothing
# offered to remove them.

# 1. Sidecars. SQLite leaves a -wal and a -shm beside every database it opens.
#    They were never pruned, so they outlived every backup they belonged to.
db.backup("sidecars")
snap = Path(snapshots.listing()[0]["path"])
for sc in ("-wal", "-shm"):
    snap.with_name(snap.name + sc).write_bytes(b"x" * 1000)
r = snapshots.delete([snap.name])
assert r["deleted"] == [snap.name]
for sc in ("-wal", "-shm"):
    leftover = snap.with_name(snap.name + sc)
    assert not leftover.exists(), f"{sc} outlived the snapshot it belonged to"
assert r["freed_mb"] >= 0
print("a snapshot's -wal and -shm are removed with it OK")

# 2. Snapshots taken under the app's former name. They are real snapshots of
#    real worlds; only the glob had moved on.
legacy = snapshots.folder() / "autowiki-20260824-203303.db"
legacy.write_bytes(b"not a real database, but it is on the disk")
names = [x["name"] for x in snapshots.listing()]
assert legacy.name in names, "a pre-rename snapshot must still be listed"
assert snapshots.delete([legacy.name])["deleted"] == [legacy.name]
assert not legacy.exists()
print("snapshots under the former name are listed and cullable OK")

# So "delete all" means the folder is actually empty, not merely the part of
# it this module used to be able to see.
db.backup("last")
(snapshots.folder() / "autowiki-20260101-000000.db").write_bytes(b"old")
snapshots.trim(0)
assert not snapshots.listing()
assert not list(snapshots.folder().glob("*.db")),     "force clean leaves no database file behind, whatever it is called"
print("force clean truly empties the folder OK")

print("test_snapshot_cull OK")
