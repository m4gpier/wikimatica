"""Nothing leaves the app looking like a stack trace (item 5a).

There were no exception handlers at all, so anything nobody anticipated
rendered FastAPI's own error page: no sidebar, no theme, no way back, and for
a 500 a full traceback carrying the user's directory structure, their Windows
username, and whatever text happened to be in the exception — which for this
app can be a paragraph of an unpublished novel.

A writer cannot act on a traceback, and it is exactly what they would paste
into a public issue.
"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app

# raise_server_exceptions=False makes the client behave like a browser rather
# than re-raising, which is the only way to see what the handler actually
# renders.
c = TestClient(app, raise_server_exceptions=False)


# --- a mistyped URL stays inside the app ----------------------------------
r = c.get("/no/such/page")
assert r.status_code == 404
assert 'class="wm-notice' in r.text, "a 404 must use item 4's page"
assert "Back to the Library" in r.text, "and must offer a way out"
print("a mistyped URL lands in the app, with an exit OK")

# --- a stale bookmark is a 404, not a crash -------------------------------
r = c.get("/world/99999")
assert r.status_code == 404 and 'class="wm-notice' in r.text
print("a stale bookmark is a 404 in the app's chrome OK")


# --- the genuinely unexpected -------------------------------------------
SECRET = "a paragraph of someone's unpublished novel"


@app.get("/__test_boom")
def _boom():
    raise RuntimeError(SECRET)


r = TestClient(app, raise_server_exceptions=False).get("/__test_boom")
assert r.status_code == 500
assert 'class="wm-notice' in r.text, "a 500 must use item 4's page too"
assert "Traceback" not in r.text, "never show a traceback to a writer"
assert "RuntimeError" not in r.text, "nor the exception class"
assert SECRET not in r.text, \
    "an exception can carry manuscript text: it must never reach the page"
# Paths leak the user's directory structure and Windows username.
assert "site-packages" not in r.text and "C:\\Users" not in r.text
assert "Back to the Library" in r.text, "even a crash offers a way out"

# The detail is not lost, it is filed: a short code the author can quote,
# which is also what makes the diagnostic bundle worth attaching.
ref = re.search(r"quote the code ([0-9a-f]{8})", r.text)
assert ref, "a 500 must give the author something to quote"
print(f"a crash shows a reference code ({ref.group(1)}), never the trace OK")

# Two crashes get two codes, or the code cannot identify anything.
r2 = TestClient(app, raise_server_exceptions=False).get("/__test_boom")
ref2 = re.search(r"quote the code ([0-9a-f]{8})", r2.text)
assert ref2 and ref2.group(1) != ref.group(1), "each crash needs its own code"
print("each crash gets its own reference OK")

print("test_failure_pages OK")
