"""Confidence is ONE colour system, everywhere. His note, 2026-09-01:
*"everywhere where confidence markers exist should use the same colour system
as the appendix"*.

The system is `_stylecore.html`'s `--band-*` variables and the `t-<key>`
classes, reached through three macros in `_confidence.html`. This file is the
guard, in the spirit of `test_queue_parity`: a new surface that invents its own
confidence colour fails here rather than being noticed a fortnight later on a
screenshot. The Search page did exactly that and shipped with a bespoke `pill
band` palette for a day.

It also pins the ruling the macros encode — an APPROVED row shows no
confidence mark at all, because once a claim has been ruled on a mark beside it
competes with the claim itself — and the one place that ruling does NOT apply.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

ROOT = Path(__file__).resolve().parent.parent
TPL = ROOT / "wikimatica" / "templates"

BAND_NAMES = ("absolutely real", "probably real", "a coin toss",
              "maybe trash", "complete trash")
KEY_CLASSES = ("t-real", "t-probably", "t-coin-toss", "t-maybe-trash",
               "t-trash", "t-unscored")
MACROS = ("band_dot", "band_swatch", "band_score")

# The shared definitions themselves, and the one screen that builds the same
# classes client-side for a different SHAPE (a weighted total bar, not a dot).
DEFINES = {"_confidence.html", "_stylecore.html", "base.html",
           "review_next.html"}


# ---------------------------------------------- nobody invents their own
offenders = []
for f in sorted(TPL.glob("*.html")):
    text = f.read_text(encoding="utf-8")
    shows_score = bool(re.search(r"\.confidence|confidence\)", text))
    names_band = any(b in text for b in BAND_NAMES)
    if not (shows_score or names_band) or f.name in DEFINES:
        continue
    if not any(m in text for m in MACROS):
        offenders.append(f.name)
assert not offenders, (
    "these templates render confidence without the shared macros, so they "
    "will drift from the appendix: %s" % offenders)
print("every surface showing a score goes through the shared macros OK")

# Whatever a surface builds, it must land on the shared classes and variables.
for name in ("base.html", "review_next.html"):
    text = (TPL / name).read_text(encoding="utf-8")
    # These build the class name at runtime from `band_key`, so a literal
    # `t-real` never appears -- what must be present is the shared PREFIX.
    built = "band-dot t-" in text or "why-total t-" in text
    assert built or any(k in text for k in KEY_CLASSES), \
        "%s colours confidence without the t-<key> classes" % name
print("client-built confidence still lands on the shared classes OK")

# Every band key the code can produce must have a colour defined for it, or a
# band silently renders as nothing.
core = (TPL / "_stylecore.html").read_text(encoding="utf-8")
from wikimatica import confidence  # noqa: E402
keys = {confidence.band_key(v) for v in
        (0.9, 0.7, 0.5, 0.3, 0.1)} | {confidence.band_key(None)}
for k in keys:
    assert ".band-dot.t-%s" % k in core, "no colour defined for band '%s'" % k
    assert "--band-%s" % k in core, "no variable defined for band '%s'" % k
print("every band the scorer can produce has a colour: %s OK"
      % ", ".join(sorted(keys)))


# ------------------------------------------------------- the two rulings
import tempfile  # noqa: E402
import wikimatica.db as db  # noqa: E402
db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
import wikimatica.web as web  # noqa: E402

mod = web.jinja_env.get_template("_confidence.html").make_module({
    "band_of": web.jinja_env.globals["band_of"],
    "band_key_of": web.jinja_env.globals["band_key_of"]})

# HIS RULING: an approved row carries NO confidence mark.
assert str(mod.band_dot("canon", "absolutely real", "real", 0.9)).strip() == "", \
    "a ruled claim must not carry a confidence mark"
assert "band-dot" in str(mod.band_dot("provisional", "a coin toss",
                                      "coin-toss", 0.45))
print("band_dot: silent on an approved row, coloured on an unruled one OK")

# AND WHERE IT DOES NOT APPLY. A chip that selects a band, or a column headed
# "conf", IS the confidence -- hiding it would empty the control.
swatch = str(mod.band_swatch("a coin toss", "coin-toss", 0.45))
assert "t-coin-toss" in swatch and "band-dot" in swatch
assert "a coin toss" in swatch, "colour alone is not a label"
score = str(mod.band_score(0.31))
assert "t-maybe-trash" in score and "0.31" in score
assert str(mod.band_score(None)).strip() == "—", "an unscored cell says so"
print("band_swatch/band_score: always shown, and always labelled OK")

# The label rides in title and aria-label on every one of them: a bare coloured
# circle is nothing at all to a screen reader.
for markup in (str(mod.band_dot("provisional", "maybe trash", "maybe-trash")),
               swatch, score):
    assert "aria-label" in markup and "title=" in markup, markup
print("every mark carries its band as text, not only as colour OK")

print("\ntest_confidence_colour OK")
