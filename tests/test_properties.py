"""Hybrid facts: a fact is its statement, with a property where one applies.

Python reads common properties out of the wording, for free. The author may
type one instead. The infobox shows a property only where the facts agree.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles                 # noqa: E402
from wikimatica import properties as props                   # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402

N = ["Elias", "Dryholm", "The sword"]
READS = {
    "Elias has green eyes.": [("eye_colour", "Green")],
    "Elias has long white hair and pale yellow eyes.":
        [("eye_colour", "Pale yellow"), ("hair_colour", "Long white")],
    "Elias is 17 years old.": [("age", "17")],
    "Elias was born in Dryholm.": [("birthplace", "Dryholm")],
    "Elias was born in 1204.": [("birth_date", "1204")],
    "Elias works as a blacksmith in the lower town.":
        [("occupation", "Blacksmith")],
    "Dryholm has a cold, wet climate.": [("climate", "Cold, wet")],
    "The sword was forged by Maren.": [("creator", "Maren")],
    "He is dead.": [("status", "Deceased")],
    # No property, and none contrived.
    "Elias dislikes discussing his initiation.": [],
    "Elias is a knight.": [],
    "Elias has a sword and a shield.": [],
    # A hedge or a negation states no value.
    "Elias may have green eyes.": [],
    "Elias is not dead.": [],
    "Elias claims he was born in Dryholm.": [],
}
for statement, want in READS.items():
    got = props.read_all(statement, N)
    assert got == want, (statement, got)
print("common properties are read from the wording, and hedges are not OK")

# One property however it is typed.
assert props.key_of("Eye color") == props.key_of("eye colour") == "eye_colour"
assert props.key_of("Affinity") == props.key_of("affinity ") == "affinity"
assert props.label_of("affinity") == "Affinity"

c = TestClient(app)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO entities (id, world_id, type, name, status) "
            "VALUES (1, 1, 'character', 'Elias', 'canon')")
con.execute("INSERT INTO entities (id, world_id, type, name, status) "
            "VALUES (2, 1, 'character', 'Maren', 'canon')")


def fact(fid, eid, statement, status="canon"):
    con.execute("INSERT INTO facts (id, entity_id, statement, status) "
                "VALUES (?,?,?,?)", (fid, eid, statement, status))


fact(1, 1, "Elias has green eyes.")
fact(2, 1, "Elias is 17 years old.")
fact(3, 1, "Elias is 18 years old.")           # two ages: ambiguous
fact(4, 1, "Elias works as a blacksmith.")
fact(5, 1, "Elias possesses a seventh-circle affinity.")
fact(6, 1, "Elias has brown eyes.", "obsolete")  # retired: not a second value
con.commit()

box = {p["key"]: p["value"] for p in props.infobox(con, 1)}
assert box == {"eye_colour": "Green", "occupation": "Blacksmith"}, box
print("the infobox omits a property stated two ways, and ignores retired "
      "facts OK")

# The author types a property the vocabulary does not have, and settles the
# age. What is typed beats what is read.
c.post("/world/1/fact/5/property", data={"property": "Affinity",
                                         "value": "Seventh circle"})
c.post("/world/1/fact/3/property", data={"property": "Age", "value": "18"})
con = db.connect()
box = props.infobox(con, 1)
got = {p["label"]: p["value"] for p in box}
assert got == {"Age": "18", "Eye colour": "Green", "Occupation": "Blacksmith",
               "Affinity": "Seventh circle"}, got
assert [p["label"] for p in box][-1] == "Affinity", "the world's own go last"
assert "Affinity" in [o["label"] for o in props.world_properties(con, 1)]

# `-` says a fact states no property; blank hands it back to the wording.
c.post("/world/1/fact/1/property", data={"property": "-"})
con = db.connect()
assert "eye_colour" not in {p["key"] for p in props.infobox(con, 1)}
c.post("/world/1/fact/1/property", data={"property": ""})
con = db.connect()
assert "eye_colour" in {p["key"] for p in props.infobox(con, 1)}
# A property with no value is refused, and another world's fact is a 404.
c.post("/world/1/fact/4/property", data={"property": "Rank"})
con = db.connect()
assert con.execute("SELECT property FROM facts WHERE id=4").fetchone()[0] == ""
assert c.post("/world/2/fact/4/property",
              data={"property": "Rank", "value": "x"}).status_code == 404
print("a typed property beats the wording, and a world gains its own OK")

page = c.get("/world/1/entity/1").text
for said in ("Eye colour", "Green", "Affinity", "Seventh circle",
             'name="property"'):
    assert said in page, said
print("and the entity page shows them OK")

# World-specific property discovery: recurring properties across >= 2 entities
# are discovered with no LLM call, enabled on World settings, and read into
# infoboxes automatically.
con = db.connect()
fact(7, 1, "Elias has a bounty of 500 gold.")
fact(8, 2, "Maren has a bounty of 1200 gold.")
fact(9, 1, "Elias's bloodline is Silverleaf.")
fact(10, 2, "Maren's bloodline is Ironheart.")
fact(11, 1, "Elias's scarf is red.")                 # only 1 entity: not discovered
con.commit()

found = {d["key"]: d for d in props.discover(con, 1)}
assert "bounty" in found and found["bounty"]["entities"] == 2, found
assert "bloodline" in found and found["bloodline"]["entities"] == 2, found
assert "scarf" not in found, "a one-off noun on one entity is not a world property"

# Before enabling, neither Bounty nor Bloodline appears in Maren's infobox.
assert "bounty" not in {p["key"] for p in props.infobox(con, 2)}

# Enable Bounty and dismiss Bloodline via the World settings routes.
assert c.post("/world/1/properties/enable",
              data={"name": "bounty"}, follow_redirects=False).status_code == 303
assert c.post("/world/1/properties/dismiss",
              data={"key": "bloodline"}, follow_redirects=False).status_code == 303

con = db.connect()
box2 = {p["key"]: p["value"] for p in props.infobox(con, 2)}
assert box2.get("bounty") == "1200 gold", box2
assert "bloodline" not in box2, box2
assert not props.discover(con, 1), "enabled and dismissed leave the suggestions"
assert "Bounty" in [o["label"] for o in props.world_properties(con, 1)]

admin = c.get("/world/1/admin").text
assert "World properties" in admin and "Bounty" in admin
print("world-specific properties are discovered, enabled, dismissed and read OK")
# WHERE THE WORDING FITS AND THE MEANING DOES NOT. Every one of these reached
# an infobox on a real book.
for said, want in (("Rumuna has six eyes.", {}), ("Hans has doe eyes.", {}),
                   ("Barney has thinning hair.", {}), ("Rough is exceptionally tall.", {}),
                   ("Numars is missing his left arm, which is now a stump.", {}),
                   ("Utarou died before his reincarnation in a drinking accident.", {}),
                   ("Rolfcons is ruled by a Duke.", {}),
                   ("Dracons is ruled by a duke named Utarou.", {"leadership": "Utarou"}),
                   ("Hitop is an Imp who is 2 feet tall.", {"height": "2 feet"}),
                   ("Fennix lies near a river.", {"location": "Near a river"}),
                   ("Quill is missing.", {"status": "Missing"}),
                   ("Autumn has long grey hair.", {"hair_colour": "Long grey"})):
    got = dict(props.read_all(said, [said.split()[0]]))
    assert got == want, (said, got)
con = db.connect()
fact(40, 1, "Elias sits on a tall throne.")
con.commit()
assert "location" not in {p["key"] for p in props.infobox(con, 1)}, \
    "where a person was sitting is not where they are"
print("a value that makes no sense for its property is not read OK")
print("all property tests passed")
