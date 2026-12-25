"""Typing an entity: the LLM rules, Python hands it the evidence.

His report, 2026-08-31, from a real 16-chapter run: categorisation had
regressed against v0.3.0. The record showed why — 18 of 65 entities were
`concept`, and the wrong ones:

    Hope                  a woman who speaks in the text
    Perfect Immortality   a skill, in a world that HAS a `skills` type
    Wyvern cave           a place the party enters
    Wyverns, Wyrms        creatures
    Cooking Magic         a skill

`judge_types` was being sent **a bare list of names** - no sentence, no
context, nothing the text actually did with them - and asked what kind of
thing each was. "Hope" on its own genuinely IS an abstract noun; the model was
not being weak, it was being asked to read a word through a wall.

His ruling: *"max should be able to make plenty of LLM judgements but be well
supported mechanically"*. So Python does not decide the type - it says what
the chapter DOES with the name, and the model rules on that.

Two mechanical supports, both free:

  * `type_evidence` - the sentences the name appears in, and cues drawn from
    how the text uses it (speaks, is entered, is learned, is carried...)
  * the shortlist for a re-check - a `concept` this chapter says something
    about, so a row mistyped in chapter 2 is not stuck that way for the rest
    of the book
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "next.db"
_db_iso.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()

from wikimatica import extract, matrix  # noqa: E402

con = dn.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'Monster Girls')")
con.execute("INSERT INTO entity_types (world_id, key, label) "
            "VALUES (1,'skills','Skills')")
con.commit()

TEXT = ('Hope watched him from the ridge. "You cannot be serious," Hope said. '
        'Utarou learned Perfect Immortality in the Wyvern cave. '
        'The party entered the Wyvern cave at dusk. '
        'The Wyverns were circling above the ridge. '
        'Timothy carried the Core in his pack all the way to Starton. '
        'Captain Gareth drew his sword. '
        'Adam joined the Avoisan Templars two winters ago.')


# --------------------------- THE CUES FIRE ON THE ONES THAT WERE WRONG
# Every name here was mistyped on his real run. None of these is a verdict -
# they are what the model is shown before it decides.
EXPECT = {
    "Hope": "speaks",
    "Perfect Immortality": "learned",
    "Wyvern cave": "somewhere you go",
    "Wyverns": "KIND of thing",
    "Core": "held, carried",
    "Gareth": "title",
    "Avoisan Templars": "joined",
}
for name, wanted in EXPECT.items():
    cues, examples = extract.type_evidence(TEXT, name)
    assert any(wanted in c for c in cues), (name, cues)
    assert examples, f"{name}: the model must SEE a sentence, not just a cue"
    for line in examples:
        assert name.split()[0] in line, (name, line)
print(f"mechanical cues fire on all {len(EXPECT)} names that his run "
      f"mistyped OK")

# A name the chapter never uses earns nothing - no cue, no sentence, no call
# spent pretending otherwise.
assert extract.type_evidence(TEXT, "Nugenesis") == ([], [])
print("a name this chapter says nothing about produces no evidence OK")

# THE REGEXES ARE REAL REGEXES. They were written through a shell heredoc once
# and every `\\b` in them arrived as a BACKSPACE character - the patterns still
# compiled, still matched nothing, and the cue list came back silently empty.
for label, pattern in extract.TYPE_CUES:
    assert chr(8) not in pattern, label
    assert chr(92) + "b" in pattern or "{n}" in pattern, label
    re.compile(pattern.format(n="X"))
print(f"all {len(extract.TYPE_CUES)} cue patterns compile and carry real "
      f"word boundaries OK")


# ------------------------------------ WHAT THE MODEL IS ACTUALLY SENT
seen = {}


class Fake:
    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        seen["prompt"] = prompt
        return {"text": '{"types": {"Hope": "character"}}', "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


res = matrix.resolve(con, "extract", model="m", profile="max")
extract.judge_types(con, 1, ["Hope", "Wyvern cave"], model="m",
                    provider=Fake(), res=res, text=TEXT)
p = seen["prompt"]
assert "seen: " in p and "Python noticed:" in p, p
assert '"You cannot be serious," Hope said.' in p, "the sentence itself"
assert "evidence, not" in p, "and it must be told these are cues, not answers"
# THE WORLD'S OWN KINDS, phrased so a plural label does not read as a typo.
assert "`skills` (he calls these: Skills)" in p, p
print("the type check now carries sentences, cues and the world's own kinds "
      "OK")

# WITHOUT TEXT IT DEGRADES TO WHAT IT WAS, rather than raising: the book pass
# and any future caller that has no single chapter still get an answer.
extract.judge_types(con, 1, ["Hope"], model="m", provider=Fake(), res=res)
assert "Python noticed:" not in seen["prompt"]
print("with no text in hand it still asks, just without the evidence OK")


# ------------------------- AND A CONCEPT IS NOT STUCK BEING A CONCEPT
# The check only ever looked at names created in THIS chapter, so a row that
# landed as `concept` in chapter 2 stayed one however plainly chapter 30
# showed what it was. The shortlist is mechanical: filed `concept`, and this
# chapter's own text gives a cue about it.
assert extract.RETYPE_CAP >= 1
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "extract.py").read_text(encoding="utf-8")
assert "type='concept' AND status != 'obsolete'" in src, \
    "the re-check shortlist must be drawn from the concepts, mechanically"
assert "ask_about = fresh + stale[:RETYPE_CAP]" in src
print("existing concepts this chapter says something about are re-checked "
      "too OK")

print("all categorisation tests passed")


# ----------------------------------- SPECIES IS A CATEGORY OF ITS OWN
# His ruling, 2026-08-31, off the same run: Elves and Dracons had been filed as
# FACTIONS and Wyverns, Wyrms and Hydras as CONCEPTS. A kind of creature is
# neither, and no amount of evidence in a prompt fixes a category that does
# not exist. Sixth BUILT-IN, every world - not a per-world custom type.
from wikimatica import themes, web  # noqa: E402

assert "species" in web.TYPE_ORDER, web.TYPE_ORDER
assert "species" in extract.BUILT_IN_TYPES
assert "species" in extract.allowed_types(con, 1)
# THE SAME LIST IN NINE PLACES was the hazard here: a type the extractor
# offers but a route refuses is a row that cannot be saved by hand.
for path in ("wikimatica/extraction.py", "wikimatica/consolidate.py",
             "wikimatica/routers/entities.py", "wikimatica/routers/library.py",
             "wikimatica/templates/admin.html"):
    body = (Path(__file__).resolve().parent.parent / path).read_text(
        encoding="utf-8")
    assert "species" in body, path
# AND THE BEST ANSWER IS TO NAME NONE OF THEM. `dashboard.html` used to list
# the six literally, which passed the check above and was still wrong: a
# world's OWN kinds were missing, so his `skill` — 38 entities under it —
# could not be chosen from the workbench at all. It renders from
# `kind_options()` now, which is `extract.allowed_types`, so it cannot fall
# behind the extractor in either direction.
_dash = (Path(__file__).resolve().parent.parent
         / "wikimatica/templates/dashboard.html").read_text(encoding="utf-8")
assert "kind_options(" in _dash, "the workbench must render the shared list"
assert "'character','species'" not in _dash, \
    "and must not carry a second copy of it"
print(f"species is a built-in kind everywhere: {web.TYPE_ORDER} OK")

# It needs a colour in BOTH modes or the graph and the pills fall back to
# nothing - and every bundled theme names every var, by `test_themes`.
assert "type-species" in themes.BLANK["vars"]
assert "type-species" in themes.BLANK["dark"]
print("and it has a graph colour in both modes OK")

# The ask explains the distinction the run actually got wrong.
_p, _schema = extract.build_prompt(con, "chapter", 1, 1, ("entities",),
                                   res=res) if con.execute(
    "SELECT 1 FROM chapters LIMIT 1").fetchone() else (None, None)
if _p:
    assert "KIND of creature is a species" in _p, _p
    assert "species" in _schema["properties"]["entities"]["items"][
        "properties"]["type"]["enum"]
    print("the entities ask tells a species from a faction and a character OK")
