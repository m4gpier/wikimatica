"""The picker (plan 9.4) and the entity controls (plan 4.5), P2a.

One endpoint per kind feeds every chooser; the inline create goes through
the same door as a typed-in entity and refuses a tombstoned name; and the
five controls - rename, retype, delete, move ticked facts, alias speakers -
are pure Python. The last check is the parity rule: no hand-rolled select or
datalist over a record kind on a screen this phase converted, and no NEW one
anywhere else.
"""
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'Main', 0)")
con.execute("INSERT INTO works (id, story_id, title, source_path, ord) "
            "VALUES (1, 1, 'Novel', 'x.docx', 0)")
for cid, ordinal, text in ((1, 1, "Rhiney flew. Barney Junior laughed at Junior. Dryholm slept."),
                           (2, 2, "May called Junior in from Dryholm. Rhiney followed.")):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
                "VALUES (?, 1, ?, ?, ?, ?)", (cid, ordinal, f"Chapter {ordinal}", text, str(cid)))
now = time.time()
for eid, name, etype in ((1, "Rhiney", "character"), (2, "Barney Junior", "character"),
                         (3, "Dryholm", "location"), (4, "May", "character"),
                         (5, "Utarou", "character")):
    con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
                "VALUES (?, 1, ?, ?, 'canon', ?)", (eid, name, etype, now))
con.execute("INSERT INTO aliases (id, entity_id, alias, scope, approved) "
            "VALUES (10, 2, 'Junior', 'situational', 1)")
for fid, eid, text in ((100, 1, "Rhiney is a baby wyvern."), (101, 1, "Rhiney is pink."),
                       (102, 1, "Rhiney eats leftovers.")):
    con.execute("INSERT INTO facts (id, entity_id, statement, status, created_at) "
                "VALUES (?, ?, ?, 'canon', ?)", (fid, eid, text, now))
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note, created_at) "
            "VALUES (200, 1, 2, 'ally', '', ?)", (now,))
con.commit()
from wikimatica import mentions  # noqa: E402
mentions.reindex_world(con, 1)


def j(path, **params):
    r = c.get(path, params=params)
    assert r.status_code == 200, (path, r.status_code, r.text[:200])
    return r.json()


# ---- the endpoint, per kind
got = j("/world/1/pick/entity.json")
labels = [o["label"] for o in got["options"]]
assert set(labels) == {"Rhiney", "Barney Junior", "Dryholm", "May", "Utarou"}, labels
assert {t["key"] for t in got["types"]} == {"character", "location"}, got["types"]
assert all("mentions" in o["sub"] for o in got["options"])
print("entities come with kind, mention count and the kinds present OK")

got = j("/world/1/pick/entity.json", q="junior")
assert [o["label"] for o in got["options"]] == ["Barney Junior"], got
print("search matches an alias as well as a name OK")

got = j("/world/1/pick/entity.json", type="location")
assert [o["label"] for o in got["options"]] == ["Dryholm"], got
got = j("/world/1/pick/chapter.json")
assert [o["label"] for o in got["options"]] == ["Ch 1 · Chapter 1", "Ch 2 · Chapter 2"], got
assert c.get("/world/1/pick/nonsense.json").status_code == 404
print("kind filter, chapters in reading order, unknown kind refused OK")

# ---- inline create: the same door as a typed-in entity
r = c.post("/world/1/pick/entity/create.json", data={"name": "  Pinklia ", "etype": "character"})
assert r.status_code == 200 and r.json()["label"] == "Pinklia" and not r.json()["existing"], r.text
new_id = r.json()["id"]
r = c.post("/world/1/pick/entity/create.json", data={"name": "pinklia", "etype": "location"})
assert r.json()["id"] == new_id and r.json()["existing"], r.text
con.execute("INSERT INTO tombstones (world_id, kind, entity_id, value, created_at) "
            "VALUES (1, 'entity', 99, 'Ghost', ?)", (now,))
con.commit()
r = c.post("/world/1/pick/entity/create.json", data={"name": "Ghost", "etype": "species"})
assert r.status_code == 409 and "never recreate" in r.json()["error"], r.text
print("create returns the existing row rather than a duplicate and refuses a tombstone OK")

# ---- the five controls
r = c.post("/world/1/entity/1/rename", data={"name": "Rhinoplasty", "keep_alias": "true"})
assert r.status_code == 303, r.text
row = con.execute("SELECT name FROM entities WHERE id=1").fetchone()
assert row["name"] == "Rhinoplasty", dict(row)
assert con.execute("SELECT 1 FROM aliases WHERE entity_id=1 AND alias='Rhiney'").fetchone()
r = c.post("/world/1/entity/1/rename", data={"name": "May"})
assert "blocked" in (r.headers.get("location") or "") or r.status_code == 303
assert con.execute("SELECT name FROM entities WHERE id=1").fetchone()["name"] == "Rhinoplasty"
print("rename keeps the old name as an alias and refuses another entity's name OK")

r = c.post("/world/1/entity/1/retype", data={"etype": "species"})
assert con.execute("SELECT type FROM entities WHERE id=1").fetchone()["type"] == "species"
r = c.post("/world/1/entity/1/retype", data={"etype": "spaceship"})
assert con.execute("SELECT type FROM entities WHERE id=1").fetchone()["type"] == "species"
print("retype accepts a known kind and refuses an unknown one OK")

r = c.post("/world/1/entity/1/facts/move", data={"target_entity": "2", "fact_ids": ["100", "101"]})
assert r.status_code == 303, r.text
owners = {r_["id"]: r_["entity_id"] for r_ in con.execute("SELECT id, entity_id FROM facts")}
assert owners == {100: 2, 101: 2, 102: 1}, owners
r = c.post("/world/1/entity/1/facts/move", data={"target_entity": "2"})
assert r.status_code == 303
print("ticked facts move together and nothing ticked moves nothing OK")

r = c.post("/world/1/entity/2/alias/10/speakers", data={"speaker_ids": ["4", "5", "4"]})
assert r.status_code == 303, r.text
rows = con.execute("SELECT speaker_id, sentence_id FROM alias_uses WHERE alias_id=10 "
                   "ORDER BY speaker_id").fetchall()
assert [(x["speaker_id"], x["sentence_id"]) for x in rows] == [(4, None), (5, None)], rows
r = c.post("/world/1/entity/2/alias/10/speakers", data={"speaker_ids": ["5"]})
assert [x["speaker_id"] for x in con.execute("SELECT speaker_id FROM alias_uses WHERE alias_id=10")] == [5]
page = c.get("/world/1/entity/2").text
assert "Who says it" in page and "Utarou" in page
print("alias speakers are a list, replaced as a whole, and shown on the page OK")

con.execute("INSERT INTO sentences (id, source_kind, source_id, idx, start_char, end_char, hash) "
            "VALUES (1, 'chapter', 1, 1, 0, 12, 'h')")
con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, source_kind, source_id, created_at) "
            "VALUES ('fact', 102, 1, 'chapter', 1, ?)", (now,))
con.commit()
r = c.post("/world/1/entity/1/delete", data={"banish": "true"})
assert r.status_code == 303 and "/world/1/wiki" in r.headers["location"], r.headers
assert not con.execute("SELECT 1 FROM entities WHERE id=1").fetchone()
assert not con.execute("SELECT 1 FROM facts WHERE id=102").fetchone()
assert not con.execute("SELECT 1 FROM citations WHERE target_kind='fact' AND target_id=102").fetchone()
assert not con.execute("SELECT 1 FROM relationships WHERE id=200").fetchone()
assert not con.execute("SELECT 1 FROM aliases WHERE entity_id=1").fetchone()
assert con.execute("SELECT 1 FROM tombstones WHERE kind='entity' AND value='Rhinoplasty'").fetchone()
r = c.post("/world/1/pick/entity/create.json", data={"name": "Rhinoplasty", "etype": "species"})
assert r.status_code == 409, r.text
print("delete takes everything filed under the entity and, banished, stays deleted OK")

# ---- the entity page renders with every picker on it
page = c.get("/world/1/entity/2").text
assert page.count('class="pk"') >= 6, page.count('class="pk"')
assert 'name="target_entity"' in page
for gone in ("target_entity", "other_entity", "merge_into", "chapter_id", "direction", "type"):
    assert f'<select name="{gone}"' not in page, f"a hand-rolled select for {gone} survived"
assert 'list="rel-types"' not in page and 'list="ns-options"' not in page
print("the entity page carries the picker and no hand-rolled chooser OK")

# ---- parity: converted screens are clean, and nothing new appears elsewhere
TPL = Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
KNOWN = {  # hand-rolled choosers still standing on 2026-09-02, each named so a NEW one fails;
    # every phase that touches a screen converts its entries and removes the line (plan 9.4)
    'appearance.html': {'font-suggestions'},
    'chapter.html': {'mode', 'unit'},
    # `length` and `depth` are the two article dials, and both are the
    # UI-ONLY case plan 9.4 exempts by name: a setting for this run,
    # not a record kind or a vocabulary. A modal to choose between four
    # words is more friction, not less.
    'entity.html': {'length', 'depth'},
    'notes.html': {'note-cats'},
    'refine_next.html': {'authority'},
    'run_detail.html': {'level'},
    'scan.html': {'empty_reask', 'oversight', 'think'},
    # `model_hidden` (2026-09-09) is the row editor's Shown/Hidden — the
    # two-word UI-ONLY case plan 9.4 exempts, and a select rather than a
    # checkbox so every row posts all three aligned fields.
    'settings.html': {'ai_provider', 'budget_mode', 'max_tokens_param', 'model_hidden', 'models-list', 'preset', 'prompt_via', 'update_channel'},
    'settings_calls.html': {'empty_reask', 'think'},
    'setup.html': {'model'},
    'timeline.html': {'op'},
    # Embed or Link: the two-word UI-only case, and a select so every row of
    # the page editor posts all three aligned fields.
    'website.html': {'nav_kind'},
}
found: dict = {}
for f in sorted(TPL.glob("*.html")):
    text = f.read_text(encoding="utf-8")
    names = set(re.findall(r'<select name="([a-z_]+)"', text))
    names |= {m.split("{{")[0].rstrip("-0123456789. ") for m in re.findall(r'<datalist id="([^"]+)"', text)}
    if names:
        found[f.name] = names
for name, names in found.items():
    extra = names - KNOWN.get(name, set())
    assert not extra, f"{name}: new hand-rolled chooser(s) {extra}; use the picker (plan 9.4)"
print("parity: no new hand-rolled chooser anywhere, converted screens clean OK")

# ---------------------------------------------- A MACRO MUST NOT OPEN A TAG
# ITS CALLER ALREADY OPENED. `picker_js` shipped its own <script> and
# base.html calls it INSIDE the shared script block, so the picker's closing
# tag ended the OUTER one: every function defined after that point stopped
# existing - the citation popup, wmMenu, wmProgress, the Author Tools tabs -
# and their source rendered on the page as visible text. `picker_css` had the
# same shape inside the style block.
#
# It was on EVERY page, not only the new one, which is why this is a rendered
# check rather than a grep of one template: `filter_bar_js` and `notice_css`
# take the same contract and the next macro added there will too.
for path in ("/world/1/cast", "/world/1/wiki", "/world/1/queue", "/world/1"):
    page = c.get(path)
    assert page.status_code == 200, (path, page.status_code)
    depth, nested = 0, []
    for m in re.finditer(r"<(/?)(script|style)\b[^>]*>", page.text, re.I):
        if m.group(1):
            depth -= 1
        else:
            depth += 1
            if depth > 1:
                nested.append(page.text[:m.start()].count("\n") + 1)
    assert not nested, (f"{path}: a <script> or <style> opens at line(s) "
                        f"{nested} while one is already open — a macro is "
                        "emitting its own tag inside a caller's block")
    assert depth == 0, f"{path}: unbalanced script/style tags"
print("no macro opens a script or style tag inside a caller's block OK")

# And the two picker macros carry no tag of their own, which is the rule that
# keeps the check above true rather than merely currently passing.
_pk = (TPL / "_picker.html").read_text(encoding="utf-8")
for tag in ("<script", "</script", "<style", "</style"):
    assert tag not in _pk, f"_picker.html emits {tag}; base.html calls both " \
                           "macros inside its own block"
print("the picker macros emit bare CSS and bare JS OK")

con.close()
print("all picker tests passed")


# ------------------------------------ EVERY RECORD KIND AND VOCABULARY, DONE
# Plan 9.4's list is entity, chapter, story or work, group, alias speaker,
# profile, model, and the record VOCABULARIES — entity kind, relationship
# type, alias scope, narrative status, thread state, note kind. A UI-only
# choice (a sort order, an article length, a log level, a bulk operation)
# stays a plain `<select>`: his philosophy is low friction for a naive user,
# and a modal to pick between two words is more friction, not less.
RECORD_CHOOSERS = {"entity_id", "chapter_id", "story_id", "group_id",
                   "etype", "type", "profile", "planted_chapter",
                   "resolved_chapter", "belongs_to", "move_to", "merge_into",
                   "scope", "narrative_status", "thread_state"}
for name, names in found.items():
    left = names & RECORD_CHOOSERS
    assert not left, \
        f"{name}: {left} is a choice among things that exist; use the picker"
print(f"no record kind or vocabulary is a hand-rolled select, across "
      f"{len(found)} templates OK")

# AND A MODEL DROPDOWN IS THE SHARED MACRO, never rebuilt. `model_options` is
# a MAPPING, so a hand-rolled `{% for m in model_options %}` iterates its KEYS
# and the first option's value is the literal string "groups" — which reached
# Ollama as a model name on his machine, from a screen that rendered
# perfectly.
# `setup.html` IS THE ONE EXEMPTION, and it is one by nature rather than by
# oversight: the wizard lists what a LOCAL SERVER reports it has, live, before
# any provider is configured — so `model_options` is empty there and the macro
# would render "no models configured" on the screen whose whole job is to
# configure them.
MODEL_EXEMPT = {"setup.html"}
for f in sorted(TPL.glob("*.html")):
    body = f.read_text(encoding="utf-8")
    if '<select name="model"' in body and f.name not in MODEL_EXEMPT:
        assert "macro model_select" in body, \
            f"{f.name} builds its own model dropdown; use model_select()"
print("every model dropdown is the one macro OK")
