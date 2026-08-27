"""Deterministic house-style linter for generated wiki prose. Zero tokens.

Em-dashes are forbidden outright. Banned phrases and the "not A, but B"
construction are regex checks against a configurable list.
"""
import json
import re
import sqlite3

from . import db

EM_DASH = re.compile(r"[—–]|--")
NOT_A_BUT_B = re.compile(
    r"\b(?:it'?s|it\s+is|this\s+is|that'?s|she'?s|he'?s|they'?re|was)?\s*"
    r"not\s+(?:just\s+|merely\s+|only\s+|simply\s+)?\w[\w\s']{0,40}?[,;]?\s*but\s+(?:rather\s+|also\s+)?\w",
    re.I,
)
RHETORICAL_QUESTION = re.compile(r"\?\s*(?:$|[A-Z])", re.M)
LESS_A_THAN_B = re.compile(r"\bless\s+\w[\w\s']{0,30}?\s+than\s+\w", re.I)


def banned_phrases(con: sqlite3.Connection) -> list[str]:
    return json.loads(db.get_setting(con, "banned_phrases"))


def lint(con: sqlite3.Connection, text: str) -> list[str]:
    """Return a list of violations; empty means the text passes."""
    violations: list[str] = []
    for m in EM_DASH.finditer(text):
        violations.append(f"em-dash at position {m.start()}: ...{text[max(0, m.start()-30):m.end()+30]!r}...")
    for m in NOT_A_BUT_B.finditer(text):
        violations.append(f"'not A, but B' construction: {m.group(0)[:80]!r}")
    for m in LESS_A_THAN_B.finditer(text):
        violations.append(f"'less A than B' construction: {m.group(0)[:80]!r}")
    if RHETORICAL_QUESTION.search(text):
        violations.append("rhetorical question mark in wiki prose")
    lowered = text.lower()
    for phrase in banned_phrases(con):
        idx = lowered.find(phrase.lower())
        if idx != -1:
            violations.append(f"banned phrase {phrase!r} at position {idx}")
    return violations
