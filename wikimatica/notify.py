"""One vocabulary for everything the app says to the author.

Before this, the app spoke five dialects: a `?msg=` flash that rendered a green
tick over EVERY message including refusals, twenty-seven bare HTMLResponse dead
ends with no styling and sometimes no way back, run-log notes, browser
confirms, and health rows. A reader had to learn each one separately, which is
exactly what makes a tutorial long.

**Severity has to be honest.** The distinction that matters most is BLOCKED
(the app refused on purpose, and there is something you can do about it) versus
ERROR (something broke, and there may not be). They used to render identically,
which is to say barely.

**Each severity has its own colour**, added to the theme engine at Nate's
direction while there is no userbase to migrate. `--ok`, `--info`, `--warn`
and `--blocked` join `--danger`, and `--stale` stays what it always was:
content staleness, not a warning. A theme that has never heard of one of these
falls back to the generic button colour, `var(--accent)` — see
`themes.STRUCTURAL` for the standing rule, which is what makes the NEXT colour
free to add.

Colour is still not the only signal: every severity also carries an ICON and a
WORD, so the difference survives a theme that recolours badly and a reader who
cannot separate the two hues. The icon set is deliberately shared — Undo (13c)
reuses SEVERITIES rather than inventing a second one.
"""
from urllib.parse import quote

# severity -> how it presents. `tone` is a theme colour that already exists.
SEVERITIES = {
    "info": {"icon": "ℹ", "word": "Note", "tone": "info"},
    "success": {"icon": "✓", "word": "Done", "tone": "ok"},
    "warning": {"icon": "⚠", "word": "Careful", "tone": "warn"},
    "blocked": {"icon": "⛔", "word": "Blocked", "tone": "blocked"},
    "error": {"icon": "✕", "word": "Error", "tone": "danger"},
}
DEFAULT_SEVERITY = "success"


def clean(severity: str | None) -> str:
    """A severity name that is safe to render. Severity arrives from a query
    string, so an unknown one is treated as the default rather than trusted
    into a CSS class or a dictionary lookup."""
    return severity if severity in SEVERITIES else DEFAULT_SEVERITY


def flash_url(path: str, msg: str, severity: str = DEFAULT_SEVERITY) -> str:
    """A redirect target carrying a one-shot message and its severity.

    Severity rides as its own `sev` parameter rather than being encoded into
    the text, so the message stays a plain sentence the author reads and
    nothing has to parse a prefix back out of it. `sev` is omitted for the
    default, which keeps the common success case's URL exactly as short as it
    was before severity existed."""
    sep = "&" if "?" in path else "?"
    url = f"{path}{sep}msg={quote(msg)}"
    severity = clean(severity)
    return url if severity == DEFAULT_SEVERITY else f"{url}&sev={severity}"


# Specimen copy for the Appearance page, so a theme can be judged against
# every severity at once instead of against whichever one happened to fire.
# It lives here beside SEVERITIES rather than in the template: a severity added
# later gets its sample line where it is defined, and the specimen loops over
# SEVERITIES, so it cannot silently miss one.
#
# NOT lorem ipsum, deliberately (Nate, 2026-08-28), even though the rest of the
# specimen is: the article body is there to be LOOKED at, and meaningless words
# stop the eye reading it. These are there to be READ. A real example of each
# severity is the only thing that shows what the severity is FOR, and the
# difference between a blocked run and a broken one is the whole reason there
# are five of them. Each is a real message the app can produce.
SPECIMEN = {
    "info": ("Nothing to do: every entity above that mention threshold "
             "already has an article.", ""),
    "success": ("Scan finished. 14 chapters read, 9 new entities are waiting "
                "in the Queue.", ""),
    "warning": ("This article was written from a shortened record: the "
                "context window could not hold every fact.",
                "It is a complete page, but a thinner one. A model with a "
                "larger window will do better."),
    "blocked": ("That run would cost more than your remaining token budget.",
                'Tick "override cap" on the form you just left to run it '
                "anyway, or raise the cap in Settings."),
    "error": ("The LLM backend did not answer.",
              "Check that the server is running, or that your API key is "
              "still valid, in Settings."),
}


# --- turning a backend's error into something a writer can act on --------
#
# THE CASE THIS EXISTS FOR (his run 86, 2026-08-28): four entities in a row
# failed and each one showed
#
#   HTTP 429: You exceeded your current quota, please check your plan and
#   billing details. For more information on this error, head to:
#   https://ai.google.dev/gemini-api/docs/rate-limits ...
#
# Nowhere in that wall of Google's prose does it say "you have used up your
# free Gemini allowance for today". The author is told four times, at length,
# in someone else's voice, and still has to go and work out what to do.
#
# Matching is on SUBSTRINGS of the raw text rather than on status codes,
# because the text is all that survives into `run_events.error` — and it is
# deliberately loose: a wrong guess costs a slightly-off suggestion, while no
# guess at all costs the author the whole diagnosis. The raw text is always
# kept alongside, never replaced.
_EXPLAIN = [
    (("429", "quota"),
     "You have used up your allowance on this backend.",
     "Free API tiers reset after a while, usually a day. Wait for the reset, "
     "add billing to the account, or switch to a local model in Settings.",
     "blocked"),
    (("429",),
     "The backend is asking you to slow down.",
     "You are sending calls faster than your plan allows. Lower "
     "\"Concurrent LLM calls\" in Settings and run it again.",
     "blocked"),
    (("401",), "The backend refused your API key.",
     "Check the key in Settings. Keys can be revoked or expire.", "blocked"),
    (("403",), "The backend refused your API key.",
     "The key may be valid but not allowed to use this model. Check it in "
     "Settings.", "blocked"),
    (("404", "model"), "The backend does not have that model.",
     "Model names change, and some are closed to new accounts. Use \"Fetch "
     "from server\" in Settings to see what your key can actually call.",
     "blocked"),
    (("no longer available",), "That model has been retired.",
     "Pick a current one in Settings; \"Fetch from server\" lists what your "
     "key can call.", "blocked"),
    ((("connection refused", "actively refused", "failed to establish"),),
     "Nothing answered at your local server's address.",
     "Start your local server (Ollama or LM Studio), or check the address in "
     "Settings.", "error"),
    ((("timed out", "timeout"),), "The backend took too long to answer.",
     "A local model on a busy machine can simply be slow. Try a smaller "
     "model, or fewer concurrent calls in Settings.", "error"),
    (("context", ("too long", "too large", "exceeds")),
     "The prompt was too big for that model.",
     "Give the model a larger context window in Settings, or use a shorter "
     "article length on the Generation tab.", "blocked"),
    ((("not found on path", "cli not found"),),
     "The command-line tool for this backend is not installed.",
     "Install it, or switch to an API key or a local server in Settings.",
     "error"),
]


def explain(error: str | None) -> dict | None:
    """Plain English for a backend's raw error, or None when it is not one we
    recognise. {'text', 'remedy', 'severity'} — the caller keeps the raw text
    and shows this above it, so nothing is hidden, only led with."""
    if not error:
        return None
    low = str(error).lower()
    for needles, text, remedy, severity in _EXPLAIN:
        # Every requirement must hold; a requirement that is itself a tuple is
        # satisfied by ANY of its alternatives. Backends phrase the same
        # failure differently ("connection refused" / "actively refused"),
        # and requiring all of those at once matched nothing at all.
        if all(any(a in low for a in n) if isinstance(n, tuple) else n in low
               for n in needles):
            return {"text": text, "remedy": remedy, "severity": severity}
    return None
