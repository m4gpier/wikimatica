"""Canned model replies, for tests written against the legacy door.

WHY THIS EXISTS. Until 2026-09-05 most of the app reached a model through
`ai.call_json(prompt, model, timeout=, run_id=, task=) -> (parsed, usage)`,
and two dozen tests stubbed exactly that to hand a call site a canned reply.
Then every call moved onto `call.ask`, whose signature and return shape are
both different — so those stubs stopped intercepting anything, and the tests
either failed or, worse, reached a REAL backend (`test_fixes` tried
localhost:11434 and said so).

Rewriting two dozen fakes by hand would have been two dozen chances to change
what a test asserts while moving it. This adapts the OLD fake shape onto the
NEW door instead, so a test changes its patch target and nothing else:

    with fakecall.patched(fake_sweep):        # was patch("wikimatica.ai.call_json", ...)
        ...

    fakecall.install(_reply("<p>…</p>"))      # was ai.call_json = _reply(...)
    sent = fakecall.last_prompt()             # was ai.call_json.prompt

A fake may return `(parsed, usage)` or just `parsed`; usage defaults to
zeroes, because a test that cared about tokens passed them and one that did
not should not have to.

IT DELIBERATELY DOES NOT RUN THE LADDER. These tests are about what a call
site does with a reply, not about how a malformed reply is repaired — that is
`test_call`'s subject, and it patches the provider. Handing a canned dict
straight back keeps the two apart.
"""
import inspect
from unittest.mock import patch

import wikimatica.call as _call


class _Res:
    """Enough of a `matrix.Resolution` for a call site that holds one.

    Every dial reads as its default, which is what a test not about dials
    wants. A test that IS about a dial passes `res=` itself, and `call.ask`
    is not in play for it.
    """

    def __init__(self, task: str):
        self.task, self.tier, self.dials, self.won = task, "medium", {}, {}
        self.floor, self.blast, self.scopes = "freeform", "reads", {}

    def get(self, name, default=None):
        return default

    def __getitem__(self, name):
        raise KeyError(name)

    def sibling(self, con, task):
        return _Res(task)


_LAST: dict = {}


def _invoke(fake, prompt, model, kw, task):
    """Call the fake with only the arguments it actually declares.

    The old door took `(prompt, model, timeout=, run_id=, task=)` and the
    fakes written against it kept whichever of those they cared about — some
    take `**kw`, some take two positionals and nothing else. Passing all five
    to a two-argument fake is a TypeError that reads like a bug in the test.
    """
    try:
        params = inspect.signature(fake).parameters
        wildcard = any(p.kind is p.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):          # a builtin or a C callable
        params, wildcard = {}, True
    extra = {}
    for name, value in (("timeout", kw.get("timeout", 600)),
                        ("run_id", kw.get("run_id")),
                        ("task", task)):
        if wildcard or name in params:
            extra[name] = value
    return fake(prompt, model, **extra)


def adapt(fake, raw_fake=None):
    """An `ai.call_json`-shaped fake, callable as `call.ask`.

    `fake` may also be an EXCEPTION, which is raised — `patch(side_effect=e)`
    accepts one and several of these tests use it to prove a call site
    survives a backend saying no.
    """
    def ask(con, task, prompt, *, model="", raw=False, **kw):
        _LAST["prompt"], _LAST["task"] = prompt, task
        if isinstance(fake, BaseException) or (
                isinstance(fake, type) and issubclass(fake, BaseException)):
            raise fake
        # A RAW CALL HAS ITS OWN FAKE where one was given: `raw=True` used to
        # be `ai.call`, which returns `{"text": ...}` rather than a parsed
        # body, and a test stubbing both stubbed two different functions.
        if raw and raw_fake is not None:
            got = _invoke(raw_fake, prompt, model, kw, task)
            body = got.get("text", "") if isinstance(got, dict) else str(got)
            return body, _Res(task), {"input_tokens": 0, "output_tokens": 0,
                                      "log_name": "", **(got if isinstance(got, dict) else {})}
        out = _invoke(fake, prompt, model, kw, task)
        data, usage = out if isinstance(out, tuple) else (out, {})
        usage = {"input_tokens": 0, "output_tokens": 0, "log_name": "",
                 "text": "", **(usage or {})}
        _LAST["prompt"] = prompt
        _LAST["task"] = task
        if raw:
            return (data if isinstance(data, str) else ""), _Res(task), usage
        return data, _Res(task), usage
    ask.fake = fake
    return ask


def patched(fake=None, *, side_effect=None, return_value=None,
            raw_fake=None):
    """A context manager, for `with patch(...)` sites.

    Takes the fake positionally or as `side_effect=`, so a call site keeps
    whatever shape it already had - which is what let two dozen of these move
    by rewriting a PREFIX rather than re-reading every fake.
    """
    target = fake if fake is not None else side_effect
    if target is None:
        # `return_value=` — the same reply every time, which several of these
        # use where the prompt does not matter to what is being proved.
        target = lambda *_a, **_k: return_value          # noqa: E731
    if target is None and raw_fake is not None:
        target = lambda *_a, **_k: ({}, {})                # noqa: E731
    return patch("wikimatica.call.ask", side_effect=adapt(target, raw_fake))


def install(fake, raw_fake=None):
    """A bare assignment, for tests that swap the door and read it back.

    `raw_fake` is the old `ai.call` stub, for a test that stubbed both — the
    JSON door and the prose one. They are one door now, told apart by `raw`.
    """
    _call.ask = adapt(fake, raw_fake)
    return _call.ask


def last_prompt() -> str:
    """What the most recent call was sent."""
    return _LAST.get("prompt", "")


def last_task() -> str:
    return _LAST.get("task", "")
