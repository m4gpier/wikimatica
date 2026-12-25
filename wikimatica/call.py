"""Making a call, and what happens when the answer is wrong.

Everything the rebuild asks a model goes through here. It resolves the matrix,
constrains the decoder where the backend allows it, applies the reject ladder to
whatever comes back, and records what it did.

THE REJECT LADDER, his ruling - repair, then narrow, then queue, NEVER a blind
retry:

  0. PREVENT   where the backend can constrain decoding to a schema, a
               malformed reply is impossible rather than repaired. Free, and
               it is why `supports_schema` is declared rather than probed.
  1. REPAIR    if Python can fix it without judgement, fix it. Fences, trailing
               prose, an unescaped quote inside a long string - all mechanical.
  2. NARROW    re-ask ONLY the failing part, with the problem quoted back. Once.
  3. QUEUE     give up on the call, keep what was salvageable, and say so.

A full re-ask of work that was already good never happens. On his measured
corpus that path cost 471,370 tokens and about 72 minutes of decode.
"""
import json
import sqlite3
import time

from . import ai, budget, db_next, instrument, linter, matrix
from .providers import base


def _world_of(con, run_id):
    """Which world a run belongs to, for the ledger.

    `token_log.world_id` is how the meter answers "what has this book cost",
    and the alternative was threading a world through eleven call sites that
    do not otherwise need one. The run already knows.
    """
    if not run_id:
        return None
    try:
        row = con.execute("SELECT world_id FROM runs WHERE id=?",
                          (run_id,)).fetchone()
        return row["world_id"] if row else None
    except Exception:                                         # noqa: BLE001
        return None


class CallRefused(Exception):
    """The ladder ran out. Carries what was learned on the way down."""

    def __init__(self, message, *, task="", attempts=0, last_text=""):
        super().__init__(message)
        self.task, self.attempts, self.last_text = task, attempts, last_text


def _repair(text: str):
    """Mechanical repair only - no judgement, no model. Returns parsed or None.

    `ai._extract_json` already does the hard part: strip fences, find the JSON
    body inside surrounding prose, and iteratively escape a quotation mark that
    terminated a long string early. That last one is a real failure of local
    models writing prose inside JSON, and it is repairable without asking.
    """
    return ai._extract_json(text or "")


def _shape_ok(parsed, schema: dict | None) -> tuple[bool, str]:
    """Is this the shape we asked for? Keys only - the CONTENT guards live in
    `intake`, and mixing the two would make a shape failure look like a
    content failure in the logs."""
    if schema is None:
        return (parsed is not None), "not JSON"
    if not isinstance(parsed, dict):
        return False, "expected a JSON object"
    missing = [k for k in schema.get("required", []) if k not in parsed]
    if missing:
        return False, f"missing required key(s): {', '.join(missing)}"
    return True, ""


def shape_of(schema: dict | None) -> str:
    """A minimal example reply, rendered FROM the schema.

    THE PROMPT AND THE SCHEMA CANNOT DRIFT if one is generated from the other.
    Six of the rebuild's asks passed a schema and never said in words what
    shape the reply should take: under a grammar that is invisible, and the
    grammar is exactly what the ladder DROPS on its unconstrained retry - and
    on `claude_cli`, `agent_cli` and `anthropic_api` there is no grammar at
    all. A model with no shape in front of it answers with bare strings, which
    is the failure that killed his first overnight run.
    """
    def example(node, depth=0):
        if not isinstance(node, dict) or depth > 4:
            return "..."
        kind = node.get("type")
        if kind == "object":
            props = node.get("properties") or {}
            return {k: example(v, depth + 1) for k, v in props.items()}
        if kind == "array":
            return [example(node.get("items") or {}, depth + 1)]
        if kind == "integer" or kind == "number":
            return 0
        if kind == "boolean":
            return False
        enum = node.get("enum")
        return enum[0] if enum else "..."

    if not schema:
        return ""
    return json.dumps(example(schema), indent=2)


# The line that carries it, and the marker that says a prompt already has one.
SHAPE_LINE = "Reply with ONLY this JSON:"


def with_shape(prompt: str, schema: dict | None) -> str:
    """The prompt, guaranteed to state its reply shape at the very END.

    AT THE END because that is where a weak model looks last. The chapter text
    sits between the instructions and the reply on every extraction call, and
    a rule stated before ten thousand words of prose is a rule competing with
    ten thousand words of prose.
    """
    if not schema or SHAPE_LINE in prompt:
        return prompt
    return prompt.rstrip() + "\n\n" + SHAPE_LINE + "\n" + shape_of(schema)


def think_for(res, task: str) -> bool:
    """Whether this call may think, from the `think` dial: `off`, `judgements`
    (every task but `extract` - citation reads, type and merge checks, thread
    checks) or `all`. His ruling 2026-09-02: extraction does not need it, and
    on a CLI-backed run it was 3 to 5 s of every 9 s call, citation reads
    included. A backend that cannot be told is declared, not assumed."""
    try:
        mode = str((res.get("think") if res is not None else None)
                   or "off").lower()
    except Exception:                                         # noqa: BLE001
        mode = "off"
    if mode == "all":
        return True
    if mode == "judgements":
        return task != "extract"
    return False


# A BUSY SERVER IS ASKED AGAIN (found live, 2026-12-20). A hosted backend
# answered one call of a scan with 503 "high demand" and the whole run ended
# there, though `ProviderRefused` has always said a 5xx is worth another try.
# This is not the blind retry the ladder forbids: the reply was never read,
# so nothing about the ask is in doubt. 4xx is a no and is not retried; a
# stop is never waited through.
BUSY_WAITS = (4, 15)            # seconds before the second and third try
_sleep = time.sleep


def _stopped_while_waiting(run_id, wait) -> bool:
    """Wait before asking a busy server again. True if the run was told to
    stop first, in which case it is not asked again.

    The wait is on the run's own stop signal, so Stop ends it at once. It
    used to be a plain sleep that only a FORCE stop was checked before: Stop
    pressed during the fifteen seconds was followed by one more call, on a
    metered backend one more paid one, against the comment above."""
    ev = None
    if run_id is not None:
        try:
            from . import runner
            ev = runner._STOP_EVENTS.get(run_id)
        except Exception:                                     # noqa: BLE001
            ev = None
    if ev is None:
        _sleep(wait)
        return False
    return ev.wait(wait)


def _complete(provider, prompt, model, *, run_id=None, **kw):
    from .providers import base
    for wait in BUSY_WAITS + (None,):
        try:
            return provider.complete(prompt, model, run_id=run_id, **kw)
        except base.ProviderRefused as exc:
            busy = exc.status >= 500 or exc.status == 429
            if not busy or wait is None or run_id in base.FORCED_RUNS:
                raise
            if _stopped_while_waiting(run_id, wait):
                raise


def ask(con: sqlite3.Connection, task: str, prompt: str, *,
        schema: dict | None = None, model: str = "", provider=None,
        run_id: int | None = None, res=None, timeout: int = 600,
        sample: dict | None = None, constrain: bool = True,
        chapter_id: int | None = None, call_kind: str = "",
        raw: bool = False, **resolve_kw):
    """One call, guarded. Returns (parsed, resolution, usage).

    Raises `matrix.UnassignedTask` if nobody registered the task - which is the
    point of registering them - and `CallRefused` if the ladder ran out.

    `raw=True` RETURNS THE TEXT rather than parsed JSON, and skips the shape
    ladder with it. Two calls in the app want prose back - the article
    verifier's section rewrite, which asks for HTML, and the speed test,
    which asks for anything at all - and both were stranded on the legacy
    door because this one parses. Everything else here still applies to them:
    the matrix, the profile, the ledger, the trail, the thinking dial and the
    empty-thinking retry. Only the JSON steps are meaningless for a reply
    that was never JSON, and step 0 goes with them because a schema is what
    constrains a decoder.
    """
    if raw:
        schema = None
    # A RESOLUTION HANDED IN FOR ANOTHER TASK IS CORRECTED, not used as-is
    # (2026-09-05). Nine call sites thread the SCAN's `extract` resolution
    # into a citation read, an entity check, a thread check or a durability
    # check, because that is where the profile and the run were in scope. So
    # `matrix.record` filed all of them as `extract`: on his own record,
    # 1,600 `call_resolutions` rows every one of which says `extract`, beside
    # a ledger showing 1,049 citation reads, 114 entity checks and 60 thread
    # checks. The trail the six-layer matrix exists to leave was wrong for
    # three calls in four.
    #
    # Two things were broken by it besides the record. The `task` LAYER never
    # applied to those calls — a per-task dial override was silently ignored
    # — and neither did their own tier floor, so `matrix.CALLS` was
    # decorative for five of the six tasks that reach a model.
    #
    # `sibling` caches, so this is one extra resolve per task per run.
    #
    # `getattr`/`hasattr` rather than `res.task`: a caller may hand in a plain
    # MAPPING of dials, which every reader here already tolerates because
    # they all use `.get`. Demanding a real `Resolution` here would turn that
    # into an AttributeError swallowed by a caller's broad except, which is a
    # call silently not happening.
    if (res is not None and hasattr(res, "sibling")
            and getattr(res, "task", task) != task):
        res = res.sibling(con, task)
    res = res or matrix.resolve(con, task, model=model, **resolve_kw)
    model = model or res.get("model", "")
    # ROUTING, THE SAME WAY `ai.call` DOES IT (2026-09-05). Two faults sat
    # here, and both are the reason `ai.resolve` was split out in the first
    # place.
    #
    # THE SELECTOR DECIDES THE PROVIDER. A model may arrive as
    # `openai_compat:hf.co/…`; handing that whole string to whichever
    # provider is active is precisely the misrouting that tried to open an
    # OpenAI-compatible model id as an Ollama manifest path. `ai.resolve`
    # takes the prefix off and returns the provider it names.
    #
    # AND A CATEGORY, NOT A TASK, WHERE THERE IS NO MODEL. `ai.provider_for`
    # looks its argument up in `task_providers`, which is keyed on
    # scan | prose | utility, so the raw task name matched nothing and the
    # call fell through to the active backend - ignoring the routing he set.
    #
    # A caller that hands in a provider still wins: `scan` resolves once for
    # a whole run and passes it down, which is cheaper than resolving per
    # call and is why that path exists.
    if provider is None:
        if model:
            provider, model = ai.resolve(model, task=task, con=con)
        else:
            provider = ai._load(ai.TASK_CATEGORY.get(task, task), con=con)
    think = think_for(res, task)

    # `constrain=False` keeps the schema for VALIDATING the reply while not
    # handing it to the decoder. Under a grammar the model can satisfy a
    # single-key schema with `{"facts": []}` in fourteen tokens, and it will:
    # six identical calls, six identical empty replies. Unconstrained it has
    # to write something, and the repair ladder below already knows how to
    # read free JSON - that is what it was built for.
    constrained = (constrain and bool(schema)
                   and getattr(provider, "supports_schema", False))
    # EVERY UNCONSTRAINED CALLER GETS THE SHAPE, in one place rather than six
    # prompts that each have to remember; a prompt that already states its
    # own is left alone. A CONSTRAINED call gets NONE (2026-09-06, run 2's
    # payoff): the grammar already guarantees the shape, so a rendered
    # example can only add bias - and for a boolean ask the example IS a
    # worked "no". His first full Cydonia run answered all 83 payoff
    # questions with the example echoed back, 72 of 83 byte-identical down
    # to the whitespace, and run 13's verifier had refused all 70 closes
    # over the same kind of line (`{"stated": false, "answers": false}` sat
    # in its own prompt). The shape's whole purpose was the backends and
    # retries that have NO grammar - so that is now exactly where it rides.
    if not constrained:
        prompt = with_shape(prompt, schema)
    guards: list[str] = []
    attempts = 0
    text = ""

    def attempt(p, why=""):
        nonlocal attempts, text
        attempts += 1
        _t0 = time.time()
        out = _complete(provider, p, model, timeout=timeout, run_id=run_id,
                        schema=schema if constrained else None,
                        sample=sample, think=think)
        _secs = round(time.time() - _t0, 2)
        text = out.get("text", "")
        # THE LEDGER, AND IT HAD NEVER BEEN WRITTEN FROM HERE (2026-09-01).
        # `token_log` held not one row for `extract`, `entity-check`,
        # `citation-check` or `thread-check` - EVER - because only the legacy
        # `ai.call_json` recorded, and everything the rebuild asks goes
        # through this function instead. So the whole pipeline that does the
        # work was invisible to the meter, to the Runs page's per-segment
        # count, and to item 10's spend gate: a run that costs real money
        # could not stop and ask, because as far as `budget` was concerned it
        # had spent nothing.
        #
        # EVERY ATTEMPT, not the accepted one. A narrowed re-ask burned real
        # tokens whether or not its answer was usable, and a ledger that
        # counts only what worked understates exactly the runs that went
        # worst. `usage2` already sums the two for the CALLER; this is the
        # separate question of what was spent.
        #
        # UNDER THE PROVIDER THAT ANSWERED. `model` lost its prefix when it was
        # routed, so a Claude call made from a world whose active backend is
        # local was charged to the local one, and the Claude cap counted
        # nothing (found 2026-12-25, after 6.5M tokens).
        pid = getattr(provider, "id", "")
        spent_on = ai.selector(pid, model) if pid in ai.PROVIDERS else model
        # WRAPPED, because a ledger write must never be what kills a run.
        try:
            budget.record(con, run_id, task, spent_on,
                          _world_of(con, run_id),
                          int(out.get("input_tokens") or 0),
                          int(out.get("output_tokens") or 0),
                          chapter_id=chapter_id,
                          call_kind=call_kind or task,
                          attempt=attempts, seconds=_secs,
                          thinking_tokens=out.get("thinking_tokens"))
        except Exception:                                     # noqa: BLE001
            pass
        return out

    # STEP 0b: A REASONING MODEL THAT THOUGHT AWAY ITS WHOLE BUDGET (plan
    # 5.4). Run 2 died at chapter 16 on "empty completion, the reasoning model
    # spent the budget thinking" — a failure that is neither a bad backend nor
    # a bad prompt but a SETTING, and the ladder had no answer for it because
    # every provider failure was one class.
    #
    # `BadReply(cause='empty_thinking')` is now nameable, so the answer is the
    # obvious one: ask again with thinking OFF. Once, and only when thinking
    # was on to begin with — retrying an already-thinkless call with thinking
    # off is the same call, and doing it twice is the blind retry this ladder
    # exists to refuse.
    try:
        usage = attempt(prompt)
    except base.BadReply as e:
        if getattr(e, "cause", "") != "empty_thinking" or not think:
            raise
        instrument.log(con, "retry", run_id=run_id, task=task,
                       detail="empty completion: the model spent its output "
                              "budget thinking; asked again with thinking off")
        guards.append("no-think")
        think = False
        usage = attempt(prompt)
    if raw:
        matrix.record(con, res, run_id=run_id, model=model,
                      guards=",".join(guards),
                      log_name=usage.get("log_name", ""))
        return usage.get("text", ""), res, usage

    parsed = _repair(usage["text"])
    ok, why = _shape_ok(parsed, schema)

    if not ok:
        # Step 1 already happened inside _repair. Record that it was needed,
        # because "how often did the model need repairing" is a structure
        # measurement and the Lab wants it.
        instrument.log(con, "repaired", run_id=run_id, task=task, detail=why)
        guards.append("repair")

        # Step 2: NARROW. One re-ask, with the problem quoted back - not a
        # fresh attempt at the whole job, and not a second one after this.
        narrowed = (
            f"{prompt}\n\n---\nYour previous reply could not be used: {why}.\n"
            "Reply with ONLY the JSON object described above. Do not explain.")
        instrument.log(con, "retry", run_id=run_id, task=task, detail=why)
        guards.append("narrow")
        usage2 = attempt(narrowed, why)
        for k in ("input_tokens", "output_tokens"):
            usage2[k] = usage2.get(k, 0) + usage.get(k, 0)
        usage = usage2
        parsed = _repair(usage["text"])
        ok, why2 = _shape_ok(parsed, schema)
        if not ok:
            # Step 3: QUEUE. Stop. Nothing is retried a third time, and the
            # caller decides whether the run continues without this piece.
            instrument.log(con, "rejected", run_id=run_id, task=task,
                           detail=f"{why} -> {why2}")
            matrix.record(con, res, run_id=run_id, model=model,
                          guards=",".join(guards + ["refused"]),
                          log_name=usage.get("log_name", ""))
            raise CallRefused(
                f"{task}: the reply could not be used ({why2}) after one "
                "narrowed re-ask", task=task, attempts=attempts,
                last_text=text[:400])

    if constrained:
        guards.append("schema")
    matrix.record(con, res, run_id=run_id, model=model,
                  guards=",".join(guards), log_name=usage.get("log_name", ""))
    # THE DASH FIX, on the way out (2026-09-05). `ai.call_json` has scrubbed
    # every string it returns since the house style was written; this door
    # never did, so the same fact statement kept its em dash if a rebuild
    # call produced it and lost it if the legacy pipeline did. The linter
    # only ever sees article HTML, so this is the one place that reaches the
    # statements, summaries, clarifiers and relationship notes riding in an
    # ordinary reply. Mechanical, structure-preserving, and now on BOTH
    # doors rather than one.
    return linter.scrub(parsed), res, usage


def preflight(con: sqlite3.Connection, tasks, **kw) -> str:
    """What a run will resolve to, before a minute of GPU time is spent.

    The mitigation he chose in place of a fairness rule: most-specific wins and
    nothing warns you, so the warning happens up front. An unregistered task
    surfaces HERE rather than an hour in.
    """
    lines = []
    for item in matrix.preview(con, tasks, **kw):
        if isinstance(item, matrix.UnassignedTask):
            lines.append(f"  REFUSED  {item}")
        else:
            lines.append(f"  {item.task:<18} tier {item.tier:<9} "
                         f"granularity {item.get('granularity')}  "
                         f"gate {item.get('quote_gate')}")
    return "\n".join(lines)
