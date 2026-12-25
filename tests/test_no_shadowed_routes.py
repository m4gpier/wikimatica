"""No route is registered twice, in any router.

WHY THIS EXISTS: FastAPI matches in REGISTRATION ORDER, so a second handler
for a path that already has one is not an error, not a warning, and not
visible anywhere — the first one simply wins for ever and the second is dead
code that reads like live code. 226 routes across twelve modules is well
past the point where anyone can hold them in their head.

It was written after doing exactly that: a `POST /world/{id}/groups/new`
added near the top of `routers/groups.py` for plan 9.1, when the same path
was already defined a hundred lines below. The new one shadowed the real one
silently, and the only symptom would have been the Create button quietly
doing something slightly different from what it had always done.

The check is by (method, path) and it is deliberately mechanical: a
parameterised sibling that can shadow a literal is a different and subtler
question, and `test_finish.py` asks it where it matters. This one catches the
blunt case, which is the one that actually happens.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP

from wikimatica import web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

# EVERY ROUTER MODULE, discovered rather than listed — a list is a thing to
# forget to add to, and the twelfth router is exactly where the next
# shadowed route will be.
import importlib  # noqa: E402
import pkgutil  # noqa: E402

import wikimatica.routers as _pkg  # noqa: E402

ROUTERS = {}
for _info in pkgutil.iter_modules(_pkg.__path__):
    _mod = importlib.import_module(f"wikimatica.routers.{_info.name}")
    if hasattr(_mod, "router"):
        ROUTERS[_info.name] = _mod

seen: dict = {}
clashes = []
total = 0
for name, mod in ROUTERS.items():
    for r in mod.router.routes:
        for method in sorted(getattr(r, "methods", set()) - {"HEAD", "OPTIONS"}):
            total += 1
            key = (method, r.path)
            if key in seen:
                clashes.append(f"{method} {r.path} — {seen[key]} then "
                               f"{name}.{getattr(r, 'name', '?')}")
            else:
                seen[key] = f"{name}.{getattr(r, 'name', '?')}"

assert not clashes, ("a route is registered twice; the FIRST one wins and the "
                     "second is dead code:\n  " + "\n  ".join(clashes))
print(f"{total} routes across {len(ROUTERS)} routers, none registered twice OK")

# AND EVERY FORM IN A TEMPLATE POSTS SOMEWHERE THAT EXISTS. The other half of
# the same failure: the groups create form had been posting to a path with no
# handler at all, which is a 404 on a button that looks perfectly normal.
# Compared by SHAPE — a template writes `/world/{{ world.id }}/groups/new`
# and a route declares `/world/{world_id}/groups/new`, so both sides are
# reduced to their segment pattern with every expression standing for one
# parameter.
import re  # noqa: E402

_EXPR = re.compile(r"\{\{.*?\}\}")
_PARAM = re.compile(r"\{[^/}]+\}")


def shape(path: str) -> str:
    path = _EXPR.sub("*", path)
    return _PARAM.sub("*", path).rstrip("/") or "/"


known = {shape(p) for _m, p in seen}
missing = []
for tpl in sorted((Path(__file__).resolve().parent.parent / "wikimatica"
                   / "templates").glob("*.html")):
    body = tpl.read_text(encoding="utf-8", errors="replace")
    for m in re.finditer(r'action="(/[^"]*)"', body):
        target = m.group(1)
        # A form whose action is built by JS or carries a query string is out
        # of scope: this checks the literal ones, which is where the mistake
        # was made and where it can be checked exactly.
        if "{%" in target or "?" in target:
            continue
        if shape(target) not in known:
            missing.append(f"{tpl.name}: {target}")

assert not missing, ("a template posts to a path no route handles:\n  "
                     + "\n  ".join(missing))
print("every literal form action in every template reaches a real route OK")
print("all route tests passed")
