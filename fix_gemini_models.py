"""Point a Wikimatica install at Gemini model ids that still work.

Installs seeded before this script shipped were configured with
gemini-2.5-flash / gemini-2.5-pro. Google closed those ids to keys that had
never called them, so a key made today gets

    HTTP 404: This model models/gemini-2.5-flash is no longer available to
    new users.

on every call. Listing the API's models doesn't help - it still returns
gemini-2.5-flash for keys that can't use it - so this just writes the current
Gemini 3 flash ids, both of which are free-tier eligible. No network, no key
needed.

Usage: drop this next to wikimatica.db, stop the app, then run

    python fix_gemini_models.py

and start the app again.
"""
import json
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent / "wikimatica.db"
SETTING = "provider_gemini_api"

# Cheap model for scanning and utility checks, the better flash for prose.
# Deliberately no Pro tier: gemini-3.1-pro-preview is the only Gemini 3 pro
# id Google serves and it is paid-tier only, so it would fail on a free key
# exactly where it costs most - the article writing.
SCAN = "gemini-3.5-flash-lite"
PROSE = "gemini-3.7-flash"
MODELS = [SCAN, PROSE]
# $/Mtok, Google's paid tier. Flash is promotional through 2026-12-31 and
# doubles on 2027-01-01; on the free tier these are simply never charged.
PRICING = {SCAN: {"in": 0.30, "out": 2.50},
           PROSE: {"in": 0.75, "out": 3.75}}
NICKNAMES = {SCAN: "Flash-Lite", PROSE: "Flash"}


def main() -> int:
    if not DB.is_file():
        print(f"No database at {DB}")
        print("Put this file in the same folder as wikimatica.db and rerun.")
        return 1
    con = sqlite3.connect(DB)
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (SETTING,)).fetchone()
    if not row:
        print("This install has no Gemini backend configured - nothing to fix.")
        return 1
    cfg = json.loads(row[0])
    before = [m for m in (cfg.get("models") or []) if m]

    cfg["models"] = list(MODELS)
    cfg["scan_model"] = SCAN
    cfg["prose_model"] = PROSE
    cfg["utility_model"] = SCAN
    cfg["nicknames"] = dict(NICKNAMES)
    cfg["pricing"] = dict(PRICING)
    cfg["hidden_models"] = []

    backup = DB.parent / "provider_gemini_api.before-fix.json"
    backup.write_text(row[0], encoding="utf-8")
    con.execute("UPDATE settings SET value=? WHERE key=?",
                (json.dumps(cfg), SETTING))
    con.commit()
    con.close()

    print(f"Was:  {', '.join(before) or '(nothing)'}")
    print(f"Now:  {', '.join(MODELS)}")
    print(f"  scan     {SCAN}")
    print(f"  prose    {PROSE}")
    print(f"  utility  {SCAN}")
    print(f"\nYour API key and base URL were left alone.")
    print(f"Old settings saved to {backup.name}.")
    print("Restart Wikimatica and run again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
