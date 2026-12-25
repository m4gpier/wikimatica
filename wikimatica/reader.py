"""Audience understanding: what an attentive reader knows, falsely believes,
and wonders, as of the story's latest chapter. Recency-biased, misdirection-aware.
One Claude call per story, on demand."""
import json
import sqlite3
import time

from . import budget, ai, call as call_mod, db, profiles

PROMPT = """You model the state of an attentive READER of this story, as of the
latest chapter listed. Not the author's knowledge: only what the text has given.

RECENCY BIAS: readers forget. Treat recent chapters as vivid; details from early
chapters decay toward "was told once, long ago" unless the story kept them alive.

The work's tone/genre: {tone}

Respond with ONLY this JSON (5-12 blunt one-sentence bullets per list):
{{"knows": ["<facts the reader was told outright and likely retains>"],
  "believes": ["<impressions the text created, INCLUDING false beliefs the
misdirection notes below deliberately induce; the reader does NOT know the truth>"],
  "wonders": ["<open questions a reader would currently be tracking>"]}}

STORY EVENTS in order (Ch numbers shown):
{events}

OPEN THREADS the text has raised:
{threads}

AUTHOR'S MISDIRECTION NOTES (the hidden truth; the reader must NOT be assumed
to know any of this — it shapes what they falsely believe):
{misdirection}"""


def generate(con: sqlite3.Connection, story_id: int, model: str,
             overridden: bool = False) -> dict:
    story = con.execute(
        "SELECT s.*, w.tone, w.id AS wid FROM stories s JOIN worlds w ON s.world_id=w.id "
        "WHERE s.id=?", (story_id,)).fetchone()
    events = con.execute(
        "SELECT ev.description, c.ordinal FROM events ev "
        "JOIN chapters c ON ev.chapter_id=c.id JOIN works wk ON c.work_id=wk.id "
        "WHERE ev.story_id=? ORDER BY wk.ord, c.ordinal", (story_id,)).fetchall()
    # Recency bias starts with the input: early events compress, recent stay full.
    if len(events) > 80:
        early, recent = events[:-60], events[-60:]
        event_lines = [f"(Chapters up to {early[-1]['ordinal']}: "
                       f"{len(early)} earlier events, summarized sparsely)"]
        event_lines += [f"- (Ch {e['ordinal']}) {e['description']}" for e in early[::4]]
        event_lines += ["--- recent chapters, full detail ---"]
        event_lines += [f"- (Ch {e['ordinal']}) {e['description']}" for e in recent]
    else:
        event_lines = [f"- (Ch {e['ordinal']}) {e['description']}" for e in events]
    # WHAT A READER WONDERS IS THE OPEN THREADS, and this asked for
    # `status='open'` - a value that column never holds. So the one input the
    # "wonders" half of the reader model is built on has been an empty list
    # for as long as the feature has existed.
    threads = con.execute(
        "SELECT description FROM threads WHERE story_id=? AND "
        "thread_state='open' AND status != 'obsolete' "
        "ORDER BY id DESC LIMIT 30", (story_id,)).fetchall()
    misdirection = con.execute(
        "SELECT body FROM notes WHERE type='misdirection' AND world_id=?",
        (story["wid"],)).fetchall()
    latest = con.execute(
        "SELECT MAX(c.ordinal) o FROM chapters c JOIN works wk ON c.work_id=wk.id "
        "WHERE wk.story_id=?", (story_id,)).fetchone()["o"]

    prompt = PROMPT.format(
        tone=story["tone"] or "not specified",
        events="\n".join(event_lines) or "- none recorded",
        threads="\n".join(f"- {t['description']}" for t in threads) or "- none",
        misdirection="\n".join(f"- {m['body']}" for m in misdirection) or "- none",
    )
    data, _res, _usage = call_mod.ask(
        con, "reader-model", prompt, model=model,
        profile=profiles.active(con, story["world_id"]))
    if not isinstance(data, dict):
        raise ai.ClaudeError("reader model returned a non-object")
    con.execute(
        "INSERT INTO reader_model (story_id, knows, believes, wonders, as_of_chapter, "
        "model, generated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(story_id) DO UPDATE SET knows=excluded.knows, "
        "believes=excluded.believes, wonders=excluded.wonders, "
        "as_of_chapter=excluded.as_of_chapter, model=excluded.model, "
        "generated_at=excluded.generated_at",
        (story_id, json.dumps(data.get("knows", [])), json.dumps(data.get("believes", [])),
         json.dumps(data.get("wonders", [])), latest, model, time.time()))
    con.commit()
    return data


def get(con: sqlite3.Connection, story_id: int) -> dict | None:
    r = con.execute("SELECT * FROM reader_model WHERE story_id=?", (story_id,)).fetchone()
    if not r:
        return None
    return {"knows": json.loads(r["knows"]), "believes": json.loads(r["believes"]),
            "wonders": json.loads(r["wonders"]), "as_of_chapter": r["as_of_chapter"],
            "model": r["model"], "generated_at": r["generated_at"]}
