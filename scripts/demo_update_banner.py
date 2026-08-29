"""Pretend a release exists, so the Updates card and banner can be looked at.

    python scripts/demo_update_banner.py 0.3.0     # fake it
    python scripts/demo_update_banner.py --clear   # put it back

Writes nothing but the `update_state` setting, which the real check
overwrites on its next run. Here because the alternative -- publishing a
release to see what the banner looks like -- is a silly way to check a
margin.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wikimatica import db


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else "0.3.0"
    con = db.connect()
    if arg == "--clear":
        db.set_setting(con, "update_state", "")
        con.commit()
        print("Cleared. The card goes back to 'no check has run yet'.")
        return 0
    prio = sys.argv[2] if len(sys.argv) > 2 else "normal"
    db.set_setting(con, "update_state", json.dumps({
        "checked_at": time.time(), "latest": arg, "tag": f"v{arg}",
        "notes": "Faked by scripts/demo_update_banner.py.\n\n"
                 "- Something that changed\n- Something else",
        "priority": prio, "url": "https://github.com/m4gpier/wikimatica/releases",
        "assets": {}, "error": "", "dismissed": "",
    }))
    con.commit()
    print(f"Pretending {arg} exists (priority: {prio}).")
    print("Look at the Library page and System settings -> Updates.")
    print("Run with --clear when you are done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
