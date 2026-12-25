"""Section-by-section writing: Python sorts the facts and builds the page,
the model writes one section a call from that section's facts alone."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
from wikimatica import db_next as dn

_ROOT = Path(tempfile.mkdtemp())
db.DB_PATH = _ROOT / "t.db"
dn.DB_PATH = db.DB_PATH
db.init()
dn.init()

from wikimatica import web  # noqa: E402
import wikimatica.routers.library as lib_routes  # noqa: E402
from wikimatica import themes, profiles  # noqa: E402
from wikimatica.providers import base as _base  # noqa: E402

web.PORTRAITS_DIR = _ROOT / "portraits"
web.EXPORT_DIR = _ROOT / "export"
lib_routes.MANUSCRIPTS_DIR = _ROOT / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = _ROOT / "themes"
profiles.USER_DIR = _ROOT / "profiles"
_base.LOG_DIR = _ROOT / "call_logs"

from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import matrix, pages, sectionwriter  # noqa: E402
import _fakecall as fakecall  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name, tone) VALUES (1, 'W', 'dry')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
for n in (1, 2, 3):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?, 1, ?, 'C', 'Eleanor and Alice.', ?)",
                (n, n, str(n)))
now = time.time()
con.execute("INSERT INTO entities (id, world_id, type, name, status, created_at, "
            "summary) VALUES (1, 1, 'character', 'Eleanor', 'canon', ?, "
            "'A duchess.')", (now,))
con.execute("INSERT INTO entities (id, world_id, type, name, status, created_at) "
            "VALUES (2, 1, 'character', 'Alice', 'canon', ?)", (now,))
FACTS = [
    (1, 1, "Eleanor has long black hair."),
    (2, 1, "Eleanor has green eyes."),
    (3, 2, "Eleanor has a scar across her cheek and is tall."),
    (4, 1, "Eleanor was born in Westmere."),
    (5, 2, "Eleanor grew up as the heir to the duchy."),
    (6, 3, "Eleanor can cast fire magic."),          # alone in its grouping
]
for fid, ch, text in FACTS:
    con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status) "
                "VALUES (?, 1, ?, ?, 'canon')", (fid, ch, text))
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note) "
            "VALUES (1, 1, 2, 'family', 'sisters')")
con.commit()
e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()

# --- the default is the whole-article writer ---
assert sectionwriter.style(con, 1) == {"mode": "whole", "trivia": False,
                                       "templates": {}, "articles": {}}

# --- Python sorts the facts; a lone fact joins Other ---
ctx = pages._entity_context(con, 1)
secs = sectionwriter.sort_facts(con, e, list(ctx["facts"]))
by = {s["heading"]: [f["id"] for f in s["facts"]] for s in secs}
assert by["Appearance"] == [1, 2, 3], by
assert by["Background"] == [4, 5], by
assert by[sectionwriter.OTHER] == [6], by
assert sum(len(v) for v in by.values()) == len(FACTS), "no fact is dropped"
print("facts are sorted into the kind's sections mechanically OK")

# --- one call a section, each shown only its own facts ---
sectionwriter.save_style(con, 1, mode="sections")
prompts = []


def writer(prompt, model, **kw):
    prompts.append(prompt)
    if "Section: Appearance" in prompt:
        return {"paragraphs": ["She has <b>black hair</b> and green eyes (Ch 1).",
                               "", 7]}
    if "Section: Background" in prompt:
        raise _base.ProviderRefused("the backend fell over")
    return {"paragraphs": ["Eleanor is a duchess (Ch 1)."]}


with fakecall.patched(writer):
    article, violations = pages.generate_prose(con, None, 1, "m")
assert len(prompts) == 4, len(prompts)        # lead, Appearance, Background, Other
app_prompt = next(p for p in prompts if "Section: Appearance" in p)
assert "black hair" in app_prompt and "Westmere" not in app_prompt \
    and "fire magic" not in app_prompt, "a section sees only its own facts"
assert "article_html" not in app_prompt and "No headings" in app_prompt
page = con.execute("SELECT html, kind FROM pages WHERE entity_id=1").fetchone()
assert page["kind"] == "prose"
h = page["html"]
assert h.index("<h2>Background") < h.index("<h2>Appearance") < h.index("<h2>Relationships")
assert "&lt;b&gt;" not in h and "<b>" not in h, "a tag the model wrote is removed"
assert "She has black hair and green eyes (Ch 1)." in h
# The failed section is its facts as a list, not a lost article.
assert "<li>Eleanor was born in Westmere. (Ch 1)</li>" in h
# Relationships cost no call.
assert "<h2>Relationships</h2>" in h and "Alice (sisters)" in h
assert not any("Relationships" in p.split("FACTS:")[0] for p in prompts)
assert "Trivia" not in h
assert con.execute("SELECT COUNT(*) n FROM derivations WHERE page_entity_id=1"
                   ).fetchone()["n"] == len(FACTS) if con.execute(
    "SELECT 1 FROM pragma_table_info('derivations') WHERE name='page_entity_id'"
    ).fetchone() else True
print("one call a section, the page assembled in Python OK")

# --- a section he owns is not written ---
idx = next(i for i, part in enumerate(pages.split_sections(h))
           if "Appearance" in part[:60])
pages.splice_section(con, 1, idx, "<h2>Appearance</h2><p>Mine.</p>")
prompts.clear()
with fakecall.patched(lambda prompt, model, **kw: prompts.append(prompt)
                      or {"paragraphs": ["Text (Ch 1)."]}):
    pages.generate_prose(con, None, 1, "m")
assert not any("Section: Appearance" in p for p in prompts), "no call for his section"
h = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "<p>Mine.</p>" in h
print("an owned section is left alone and costs nothing OK")

# --- trivia: off by default, and every line must name a shown fact ---
assert sectionwriter.trivia_items(
    {"trivia": [{"text": "Born in Westmere.", "facts": [4]},
                {"text": "Loves chess.", "facts": []},
                {"text": "Has a cat.", "facts": [99]},
                {"text": "True thing.", "facts": [True]},
                "nonsense"]}, 6) == ["Born in Westmere."]
sectionwriter.save_style(con, 1, trivia=True)
pages.release_section(con, 1, "appearance")
for n, extra in enumerate(("Eleanor owns a grey mare.", "Eleanor fears deep water.")):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) "
                "VALUES (1, 3, ?, 'canon')", (extra,))
con.commit()


def with_trivia(prompt, model, **kw):
    if "small, specific details" in prompt:
        return {"trivia": [{"text": "She was born in Westmere.", "facts": [4]},
                           {"text": "She invented the wheel.", "facts": [40]}]}
    return {"paragraphs": ["Text (Ch 1)."]}


with fakecall.patched(with_trivia):
    pages.generate_prose(con, None, 1, "m")
h = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "<h2>Trivia</h2>" in h and "born in Westmere" in h
assert "wheel" not in h, "a trivia line resting on no shown fact is dropped"
print("trivia is optional and held to the facts OK")

# --- a world's own template: order and headings, never a lost grouping ---
r = c.get("/world/1/articles/style")
assert r.status_code == 200 and "Section by section" in r.text
built_in = pages.section_template("character")
data = {"mode": "sections"}
for key in web.type_order(1):
    rows = pages.section_template(key)
    data[f"g_{key}"] = [g for g, _ in rows]
    data[f"h_{key}"] = [hh for _, hh in rows]
    data[f"o_{key}"] = [str(i + 1) for i in range(len(rows))]
# Characters: Appearance first, and renamed.
ci = [g for g, _ in built_in]
data["o_character"][ci.index("Appearance & physiology")] = "0.5"
data["h_character"][ci.index("Appearance & physiology")] = "Looks"
r = c.post("/world/1/articles/style", data=data)
assert r.status_code == 303
st = sectionwriter.style(con, 1)
assert list(st["templates"]) == ["character"], "only the changed kind is stored"
assert st["trivia"] is False and st["mode"] == "sections"
tmpl = sectionwriter.template_for(con, 1, "character")
assert {g for g, _ in tmpl} == {g for g, _ in built_in}, "every grouping kept"
assert dict(tmpl)["Appearance & physiology"] == "Looks"
assert tmpl[0] == ("Appearance & physiology", "Looks")
# The mechanical article follows it too.
groups = pages.fact_appendix(con, 1, 1)
assert [g["heading"] for g in groups][:2] == ["Looks", "Background"], \
    [g["heading"] for g in groups]
assert sectionwriter.clean_templates(
    {"character": [["Invented grouping", "X"], ["Deeds & events", ""]]}) == {}
data["reset_character"] = "1"
c.post("/world/1/articles/style", data=data)
assert sectionwriter.style(con, 1)["templates"] == {}
print("a world's own section template reorders and renames OK")

# --- one article's own sections beat the kind's, for that article only ---
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) "
            "VALUES (2, 1, 'Alice has red hair.', 'canon')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) "
            "VALUES (2, 1, 'Alice was born in Westmere.', 'canon')")
con.commit()
r = c.get("/world/1/entity/1/sections")
assert r.status_code == 200 and "Characters default" in r.text
kind_rows = sectionwriter.template_for(con, 1, "character")
post = {"g_a": [g for g, _ in kind_rows], "h_a": [hh for _, hh in kind_rows],
        "o_a": [str(i + 1) for i in range(len(kind_rows))]}
gi = [g for g, _ in kind_rows]
post["o_a"][gi.index("Background & identity")] = "0"
post["h_a"][gi.index("Background & identity")] = "Early life"
assert c.post("/world/1/entity/1/sections", data=post).status_code == 303
mine = sectionwriter.template_for(con, 1, "character", 1)
assert mine[0] == ("Background & identity", "Early life")
assert {g for g, _ in mine} == {g for g, _ in kind_rows}
assert sectionwriter.template_for(con, 1, "character", 2) == kind_rows, \
    "another article of the kind is untouched"
assert pages.fact_appendix(con, 1, 1)[0]["heading"] == "Early life"
assert pages.fact_appendix(con, 2, 1)[0]["heading"] != "Early life"
assert "Own" in c.get("/world/1/entity/1/sections").text
# Saving what the kind already gives stores nothing; so does the reset.
c.post("/world/1/entity/1/sections", data={"reset": "1"})
assert sectionwriter.style(con, 1)["articles"] == {}
post["o_a"] = [str(i + 1) for i in range(len(kind_rows))]
post["h_a"] = [hh for _, hh in kind_rows]
c.post("/world/1/entity/1/sections", data=post)
assert sectionwriter.style(con, 1)["articles"] == {}
assert c.get("/world/1/entity/999/sections").status_code == 404
print("an article's own sections override its kind's OK")

# --- a thin article is its lead: no section repeating it, no trivia ---
sectionwriter.save_style(con, 1, mode="sections", trivia=True)
thin = []
with fakecall.patched(lambda prompt, model, **kw: thin.append(prompt)
                      or {"paragraphs": ["Alice has red hair (Ch 1)."]}):
    pages.generate_prose(con, None, 2, "m")
assert len(thin) == 1 and "This is the lead" in thin[0], len(thin)
assert "red hair" in thin[0] and "born in Westmere" in thin[0], \
    "the thin article's one call is given every fact"
h2 = con.execute("SELECT html FROM pages WHERE entity_id=2").fetchone()["html"]
assert h2.count("Alice has red hair (Ch 1).") == 1 and "Trivia" not in h2
assert "<h2>Relationships</h2>" in h2
print("a thin article is written once OK")

# ...AND WHEN THAT ONE CALL FAILS, THE PAGE IS NOT LEFT EMPTY. A section whose
# call fails becomes its fact list. The thin lead had no such net: a bad
# reply saved an empty article over the one above.
from wikimatica.providers import base as _pb  # noqa: E402

with fakecall.patched(_pb.BadReply("the model answered with nothing")):
    pages.generate_prose(con, None, 2, "m")
h2 = con.execute("SELECT html FROM pages WHERE entity_id=2").fetchone()["html"]
assert "red hair" in h2 and "born in Westmere" in h2, \
    f"a thin article whose one call failed must still say what is known: {h2!r}"
assert "<li>" in h2, "as the list of its facts, like any failed section"
print("a thin article whose call fails falls back to its facts OK")

# --- sections in one call: one ask, answers checked by number ---
sectionwriter.save_style(con, 1, mode="batched", trivia=False)
asked = []


def batch(prompt, model, **kw):
    asked.append(prompt)
    return {"sections": [
        {"section": 1, "paragraphs": ["Eleanor is a duchess (Ch 1)."]},
        {"section": 2, "paragraphs": ["She has black hair (Ch 1)."]},
        {"section": 9, "paragraphs": ["Invented section."]},
        {"section": True, "paragraphs": ["Nonsense."]},
        {"section": 2, "paragraphs": ["A second answer for the same one."]}]}


with fakecall.patched(batch):
    pages.generate_prose(con, None, 1, "m")
assert len(asked) == 1 and "--- SECTION 1: Overview ---" in asked[0]
assert "--- SECTION 2: Looks ---" in asked[0] or "--- SECTION 2:" in asked[0]
h = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "Eleanor is a duchess (Ch 1)." in h and "She has black hair (Ch 1)." in h
assert "Invented section" not in h and "Nonsense" not in h \
    and "second answer" not in h
# A section the reply left out is its facts as a list, not a blank.
assert "<li>" in h and "<h2>Relationships</h2>" in h
print("sections in one call are checked by number OK")

# --- whole-article mode is untouched by all of this ---
sectionwriter.save_style(con, 1, mode="whole")
seen = []


def whole(prompt, model, **kw):
    seen.append(prompt)
    return {"article_html": "<h2>Overview</h2><p>Eleanor is a duchess (Ch 1).</p>",
            "summary": "A duchess.", "clarifier": ""}


with fakecall.patched(whole):
    pages.generate_prose(con, None, 1, "m", call_depth_name="quick")
assert any("article_html" in p for p in seen)
# --- the lead is verified like any section, and keeps its shape ---
LEAD = "<p>" + "Eleanor is the duchess of Westmere and rules it alone. " * 2 + "</p>\n"
BODY = "<h2>Background</h2>\n<p>" + "Eleanor was born in Westmere (Ch 1). " * 3 + "</p>\n"
read = []


def verifier(prompt, model, **kw):
    read.append(prompt)
    return ["rules it alone is not in the facts"] if "rules it alone" in prompt \
        and "Background" not in prompt else []


def rewrite(prompt, model, **kw):
    return "<p>Eleanor is the duchess of Westmere (Ch 1).</p>"


with fakecall.patched(verifier, raw_fake=rewrite):
    fixed, unresolved = pages.verify_sections(con, None, e, LEAD + BODY,
                                              list(ctx["facts"]), "m")
assert len(read) == 2, "the lead and the one section are both read"
assert fixed.startswith("<p>Eleanor is the duchess of Westmere (Ch 1).</p>")
assert "rules it alone" not in fixed and "<h2>Background</h2>" in fixed
assert unresolved == []
# A lead rewrite that comes back under a heading is refused and flagged.
with fakecall.patched(verifier, raw_fake=lambda p, m, **kw: "<h2>Lead</h2><p>x</p>"):
    kept, unresolved = pages.verify_sections(con, None, e, LEAD + BODY,
                                             list(ctx["facts"]), "m")
assert kept == LEAD + BODY and unresolved[0]["section"] == "Lead"
print("the lead is verified too OK")
print("all section-writer tests passed")
