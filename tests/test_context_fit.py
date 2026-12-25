"""Fitting a prose prompt into the backend's context window.

The ladder degrades the cheapest thing first and the author's record last: fit
as-is (free, and what almost every entity does), else digest the scenes
(nothing lost, cached), else ask for less (a shorter page, still complete),
else summarise the fact appendix (content kept, ids and consolidation lost,
flagged as drift), and only then drop anything. A small window must always
produce a page. The window itself comes from the provider, so assembly knows
the number BEFORE it builds anything.
"""
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()
# CALL LOGS GO TO A TEMP DIR TOO (2026-09-06): a real provider class logs
# every complete(), and without this the suite wrote hundreds of test
# records into the developer's live call_logs/ - crowding out the evidence
# of his own runs at LOG_KEEP. Same discipline as DB_PATH, same reason.
from wikimatica.providers import base as _pbase_iso  # noqa: E402

_pbase_iso.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"

from wikimatica import ai, budget, pages
import _fakecall as fakecall  # noqa: E402
from wikimatica.providers import base
from wikimatica.providers.anthropic_api import AnthropicApiProvider
from wikimatica.providers.claude_cli import ClaudeCliProvider
from wikimatica.providers.gemini_api import GeminiApiProvider
from wikimatica.providers.openai_compat import OpenAICompatProvider

# --- the provider reports the window it will actually enforce ---------------
# The base class answers UNKNOWN, not None (item 6b). Those used to be the
# same value, which is exactly how the ladder below came to be dead code on
# four of five backends: "nobody implemented this" read as "no limit".
assert base.Provider({}).context_limit() is base.UNKNOWN,     "an unconsidered provider must be distinguishable from an unbounded one"
assert not base.UNKNOWN, "...while staying falsey, so callers still no-op"
ollama = OpenAICompatProvider({"base_url": "http://localhost:11434/v1"})
assert ollama.context_limit() == 16384, "Ollama's default num_ctx is the window"
assert OpenAICompatProvider({"base_url": "http://localhost:11434/v1",
                             "num_ctx": 24576}).context_limit() == 24576
# A remote OpenAI-compatible server manages its own window: say nothing unless
# the author configured a number.
remote = OpenAICompatProvider({"base_url": "https://openrouter.ai/api/v1"})
assert remote.context_limit() is None
assert OpenAICompatProvider({"base_url": "https://openrouter.ai/api/v1",
                             "num_ctx": 8000}).context_limit() == 8000

# The API and CLI backends answer PER MODEL. They used to answer None, which
# reads as "do not restructure the prompt" â€” so the whole ladder below, the
# scene digests and the small-window mandate were dead code on three of the
# four provider families and only Ollama ever exercised them.
anth = AnthropicApiProvider({})
assert anth.context_limit("claude-haiku-4-5") == 200_000, "Haiku is the small one"
assert anth.context_limit("claude-sonnet-5") == 1_000_000
assert anth.context_limit("claude-opus-5") == 1_000_000
cli = ClaudeCliProvider({})
assert cli.context_limit("haiku") == 200_000, "the CLI takes bare aliases"
assert cli.context_limit("opus") == 1_000_000
gem = GeminiApiProvider({})
assert gem.context_limit("gemini-3.7-flash") == 1_000_000
# Vendors version by suffix, so the table matches on prefix.
assert gem.context_limit("gemini-3.7-flash-preview-11-20") == 1_000_000
# An id from after this file was written gets a floor, never None and never a
# guess big enough to overflow: too small costs tokens, too large truncates the
# prompt silently and the model never sees its instructions.
assert anth.context_limit("claude-neptune-9") == 128_000
assert gem.context_limit("gemini-9.9-ultra") == 128_000
# The config override beats the table, so a new model needs no code change...
assert AnthropicApiProvider(
    {"context_limits": {"claude-haiku-4-5": 64000}}
).context_limit("claude-haiku-4-5") == 64000
# ...and a nonsense override falls back rather than raising mid-generation.
assert AnthropicApiProvider(
    {"context_limits": {"claude-haiku-4-5": "big"}}
).context_limit("claude-haiku-4-5") == 200_000
# agent_cli could be proxying to anything, so None is the honest answer there
# and it still switches the ladder off â€” DECLINED on purpose, which is not
# the same as never considered.
from wikimatica.providers.agent_cli import AgentCliProvider  # noqa: E402

assert AgentCliProvider({}).context_limit("whatever") is None
assert base.Provider({}).context_limit("whatever") is base.UNKNOWN
print("provider context_limit OK")

con = db.connect()

# End to end: the facade must carry the MODEL down, not just the provider. It
# resolved the provider and then asked it for a window with no model at all,
# which is fine for Ollama (num_ctx is server-wide) and wrong everywhere else.
assert ai.context_limit(con, "anthropic_api:claude-haiku-4-5", "page") == 200_000
assert ai.context_limit(con, "anthropic_api:claude-sonnet-5", "page") == 1_000_000
assert ai.context_limit(con, "gemini_api:gemini-3.7-flash", "page") == 1_000_000
assert ai.context_limit(con, "anthropic_api:", "page") is None, "no model, no answer"
print("ai.context_limit carries the model through OK")

con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
SCENE_A = ("Kaeli forced the archive door and took the sealed letter. " * 40)
SCENE_B = ("Kaeli burned the letter on the rampart at dawn. " * 40)
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 7, 'C7', ?)", (SCENE_A + "\n...\n" + SCENE_B,))
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Kaeli', 'active')")
for i in range(14):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
                "VALUES (1, 1, ?, ?)",
                (f"Kaeli {'forced the archive door' if i % 2 else 'burned the letter'} "
                 f"in incident {i}.", time.time()))
con.commit()

# --- gather_scenes now says which facts each scene backs -------------------
e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
facts = con.execute("SELECT id, chapter_id, statement, NULL AS ordinal FROM facts").fetchall()
picked = pages.gather_scenes(con, e, facts, [])
assert picked, picked
for s in picked:
    assert s["chapter_id"] == 1 and isinstance(s["scene_ix"], int), s
    assert s["facts"] and all("id" in f and "statement" in f for f in s["facts"]), s
# One scene backs several facts: that is why digests are per SCENE, not per fact.
assert sum(len(s["facts"]) for s in picked) >= len(picked), picked
print("gather_scenes carries scene identity and its facts OK")

# --- the digest is cached on its source ------------------------------------
digest_calls = []
fact_digest_calls = []
def fake(prompt, model, timeout=600, **kwargs):
    usage = {"input_tokens": 5, "output_tokens": 5, "log_name": None}
    if prompt.startswith("You are compressing ONE scene"):
        digest_calls.append(prompt)
        return ({"digest": f"Digest {len(digest_calls)}: Kaeli took the letter."}, usage)
    if prompt.startswith("You are compressing part of a wiki"):
        fact_digest_calls.append(prompt)
        return ({"digest": "Kaeli's earlier deeds, summarised."}, usage)
    if prompt.startswith("Plan the section headings"):
        return ({"sections": [{"from": 7, "to": 7, "title": "The Archive"}]}, usage)
    if "choose the" in prompt[:200]:
        return ([f["id"] for f in facts][:10], usage)
    return ({"article_html": "<p>Kaeli.</p>", "summary": "s",
             "relationships": [], "obsolete_fact_ids": []}, usage)

scene = dict(picked[0])
with fakecall.patched(fake):
    first, cached = pages.scene_digest(con, None, e, scene, "m")
    assert not cached and len(digest_calls) == 1
    again, cached2 = pages.scene_digest(con, None, e, scene, "m")
assert cached2 and again == first, (again, first)
assert len(digest_calls) == 1, "a cache hit must not call the model"
# A DIFFERENT FACT SELECTION REUSES THE DIGEST. His ruling of 2026-09-01, and
# the whole reason generation was unusable on a local backend: `rank_facts` is
# a model call, so it picks a different set every run, and while the facts were
# part of the key that meant a different key, a miss, and â€” because the table
# is UNIQUE per (entity, chapter, scene) â€” an OVERWRITE of the row the previous
# attempt had just paid for. Measured on a 184-fact entity: 10 hits in 31
# scenes, against a cache written twenty minutes earlier. Thirty-one silent
# local calls per attempt, for ever.
scene["facts"] = [{"id": scene["facts"][0]["id"], "statement": "Kaeli did something else."}]
with fakecall.patched(fake):
    reused, cached3 = pages.scene_digest(con, None, e, scene, "m")
assert cached3 and len(digest_calls) == 1, \
    "a re-ranked fact set must REUSE the digest, not pay for it again"
assert reused == first, (reused, first)
# The manuscript still invalidates it: that is what the digest compresses.
scene["text"] = scene["text"] + " And then the archive burned."
with fakecall.patched(fake):
    remade, cached4 = pages.scene_digest(con, None, e, scene, "m")
assert not cached4 and len(digest_calls) == 2, "edited manuscript must invalidate"
assert con.execute("SELECT COUNT(*) n FROM scene_digests WHERE entity_id=1 "
                   "AND chapter_id=1 AND scene_ix=?",
                   (scene["scene_ix"],)).fetchone()["n"] == 1, \
    "the stale digest is replaced, not accumulated"
con.execute("DELETE FROM scene_digests")
con.commit()
print("scene digest keys on its source text, survives a re-rank OK")

# --- a window that fits changes nothing ------------------------------------
digest_calls.clear()
with patch("wikimatica.ai.context_limit", return_value=200_000), \
     fakecall.patched(fake):
    pages.generate_prose(con, None, 1, "m")
assert not digest_calls, "a prompt that fits must never pay for a digest"
assert not con.execute("SELECT 1 FROM flags WHERE kind='context'").fetchone()
# An unknown window is treated the same way: do not restructure what we cannot measure.
digest_calls.clear()
with patch("wikimatica.ai.context_limit", return_value=None), \
     fakecall.patched(fake):
    pages.generate_prose(con, None, 1, "m")
assert not digest_calls, "an unknown window must not trigger digesting"
print("fits, or unmeasurable: no digest calls OK")

# --- too big: scenes are digested, every fact survives ---------------------
digest_calls.clear()
page_prompts = []
def fake_capture(prompt, model, timeout=600, **kwargs):
    out = fake(prompt, model, timeout, **kwargs)
    if not prompt.startswith("You are compressing ONE scene") \
            and "choose the" not in prompt[:200]:
        page_prompts.append(prompt)
    return out

with patch("wikimatica.ai.context_limit", return_value=2400), \
     fakecall.patched(fake_capture):
    pages.generate_prose(con, None, 1, "m")
assert digest_calls, "an oversized prompt must digest the scenes"
final = page_prompts[-1]
assert "Digest 1:" in final, "the digest must reach the article prompt"
assert SCENE_A[:80] not in final, "verbatim scene text must NOT be sent once digested"
assert ", digested ---" in final, "digested scenes are labelled as such"
# Nothing was lost: all 14 facts are still in the prompt, so consolidation can
# still mark any of them obsolete.
for f in facts:
    assert f"[id {f['id']}]" in final, f"fact {f['id']} must survive digesting"
assert not con.execute("SELECT 1 FROM flags WHERE kind='context'").fetchone(), \
    "digesting loses nothing, so it must not raise the context flag"
print("oversized: scenes digested, all facts kept, no flag OK")

# --- the digest loop narrates, and can be stopped --------------------------
# Both were absent, and together they are what "generation hangs" meant: the
# loop is one sequential call per scene, said nothing between them, and the
# run's stop flag was checked only BETWEEN entities. On a 24B that is ten
# minutes of blank screen with no way out but killing the in-flight process,
# which reported the page as FAILED rather than stopped.
con.execute("DELETE FROM scene_digests")
con.commit()
digest_calls.clear()
notes = []
with patch("wikimatica.ai.context_limit", return_value=2400), \
     fakecall.patched(fake_capture):
    pages.generate_prose(con, None, 1, "m", progress=notes.append)
headline = [n for n in notes if "to write, one model call each" in n]
assert headline, f"the loop must say what it is about to spend: {notes}"
per_scene = [n for n in notes if n.startswith("Digesting scene ")]
assert len(per_scene) == len(digest_calls), \
    f"one progress line per cold digest: {len(per_scene)} vs {len(digest_calls)}"
assert per_scene[0].startswith("Digesting scene 1 of "), per_scene[0]

# A warm cache says so, and costs nothing.
digest_calls.clear()
notes.clear()
with patch("wikimatica.ai.context_limit", return_value=2400), \
     fakecall.patched(fake_capture):
    pages.generate_prose(con, None, 1, "m", progress=notes.append)
assert not digest_calls, "a warm cache must not call the model"
assert any("all already cached" in n for n in notes), notes

# Stop drops out of the loop rather than running to the end of the scenes.
con.execute("DELETE FROM scene_digests")
con.commit()
digest_calls.clear()
stop = threading.Event()
def fake_stopping(prompt, model, timeout=600, **kwargs):
    out = fake_capture(prompt, model, timeout, **kwargs)
    if prompt.startswith("You are compressing ONE scene"):
        stop.set()          # the author presses STOP during the first digest
    return out
with patch("wikimatica.ai.context_limit", return_value=2400), \
     fakecall.patched(fake_stopping):
    try:
        pages.generate_prose(con, None, 1, "m", stop=stop)
        raise AssertionError("a stopped run must not finish the page")
    except ai.ClaudeError as exc:
        assert "run stopped" in str(exc), exc
assert len(digest_calls) == 1, \
    f"stop must be seen between calls, not after all of them: {len(digest_calls)}"
con.execute("DELETE FROM scene_digests")
con.commit()
print("the digest loop narrates per scene and stops on request OK")

# --- a tiny window still produces a page: the ask bends, the record does not -
digest_calls.clear()
page_prompts.clear()
notes = []
with patch("wikimatica.ai.context_limit", return_value=1750), \
     fakecall.patched(fake_capture):
    pages.generate_prose(con, None, 1, "m", progress=notes.append)
final = page_prompts[-1]
assert "Kaeli" in con.execute(
    "SELECT html FROM pages WHERE entity_id=1").fetchone()["html"], \
    "a tiny window must still write a page, not raise"
# The ranked key facts keep their ids and their full text whatever else went.
assert sum(1 for f in facts if f"[id {f['id']}][key]" in final) == 10, final[-2000:]
assert any("WARNING" in n for n in notes), "degradation must be warned about"
print("a tiny window still writes a page, with a warning OK")

# --- the appendix is summarised, not thrown away ---------------------------
assert fact_digest_calls, "1,750 tokens must force the fact appendix to summarise"
assert "SUMMARISED" in final, "the summarised record must be labelled as such"
assert "never list them under obsolete_fact_ids" in final, \
    "the model must be told the summarised facts have no ids to retire"
flag = con.execute("SELECT detail FROM flags WHERE kind='context' AND entity_id=1"
                   ).fetchone()
assert flag and "drift" in flag["detail"], flag
assert any("information drift" in n for n in notes), notes
print("appendix summarised instead of dropped, drift flagged OK")

# --- length_ignores_window: the window gives way instead of the length -----
import re

LIMIT = 2200


def asked(p):
    return int(re.search(r"LENGTH: roughly \d+-(\d+) words", p).group(1))


db.set_setting(con, "length_ignores_window", "1")
page_prompts.clear()
notes = []
with patch("wikimatica.ai.context_limit", return_value=LIMIT), \
     fakecall.patched(fake_capture):
    pages.generate_prose(con, None, 1, "m", progress=notes.append)
forced = page_prompts[-1]

db.set_setting(con, "length_ignores_window", "0")
page_prompts.clear()
with patch("wikimatica.ai.context_limit", return_value=LIMIT), \
     fakecall.patched(fake_capture):
    pages.generate_prose(con, None, 1, "m")
normal = page_prompts[-1]

assert asked(forced) > asked(normal), \
    f"forcing must keep the full ask: {asked(forced)} vs {asked(normal)}"
assert any("length forced past the window" in n for n in notes), notes
assert any("cut off mid-sentence" in n for n in notes), \
    "the truncation risk must be stated plainly, not implied"
# The PROMPT is still never allowed to overflow, whatever the setting says.
# Ollama truncates an oversized prompt SILENTLY, so the model loses its
# instructions entirely: unrecoverable, rather than merely degraded output.
from wikimatica import budget as _b
assert _b.estimate_tokens(forced) * 1.15 < LIMIT, \
    "forcing length must never push the prompt itself over the window"
print("length_ignores_window keeps the ask, warns, prompt still bounded OK")

# --- the flag describes the CURRENT page, so a clean regeneration clears it -
digest_calls.clear()
with patch("wikimatica.ai.context_limit", return_value=200_000), \
     fakecall.patched(fake):
    pages.generate_prose(con, None, 1, "m")
assert not con.execute("SELECT 1 FROM flags WHERE kind='context'").fetchone(), \
    "regenerating with room must clear the standing context flag"
print("context flag clears on a regeneration that fits OK")

# --- merging an entity takes its digests with it ---------------------------
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Kaeli the Younger', 'active')")
con.execute("INSERT INTO scene_digests (entity_id, chapter_id, scene_ix, "
            "source_hash, digest, created_at) VALUES (2, 1, 0, 'h', 'd', 0)")
con.commit()
from wikimatica import mentions
mentions.merge_entities(con, 1, 2, 1)
assert not con.execute("SELECT 1 FROM scene_digests WHERE entity_id=2").fetchone(), \
    "a merged-away entity must not leave digests behind"
print("merge cleans up digests OK")

print("all context-fit tests passed")
