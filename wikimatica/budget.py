"""Token tracking and the per-provider budget.

Real usage lands in token_log stamped with the provider that served it, so
meters never mix ledgers. What the meter MEANS depends on the provider's
budget_mode:

  weighted_window — the Claude-subscription meter: a self-imposed cap as a
      percent of a calibrated rolling-window capacity, weighted per model.
  dollars — estimated spend from per-model $/Mtok pricing, with an optional
      dollar cap per window (0 = meter only).
  none — local/unmetered backends: plain token counts, no cap, no gate.
"""
import json
import sqlite3
import time
from datetime import date

from . import ai, db


def estimate_tokens(text: str) -> int:
    """Local estimate: ~4 chars per token. No API call."""
    return max(1, len(text) // 4)


# Expected output as a fraction of input; the preview and the launch gate must
# both apply it so a run never displays as blocked yet launches (or vice versa).
OUTPUT_RATIO = 0.25


def with_output(raw_tokens: int) -> int:
    """Input estimate plus the expected output share."""
    return raw_tokens + int(raw_tokens * OUTPUT_RATIO)


# ---------- per-provider configuration ----------

def _cfg(con: sqlite3.Connection, task: str | None = None) -> tuple[str, dict]:
    """(provider id, provider config) for a task category (None = active)."""
    pid = ai.provider_for(con, task)
    return pid, ai.provider_config(con, pid)


def _cfg_for_model(con: sqlite3.Connection, model: str,
                   task: str | None = None) -> tuple[str, dict, str]:
    """(provider id, provider config, bare model) — the selector's provider
    prefix wins; otherwise task routing / the active provider."""
    pid, bare = ai.parse_selector(model)
    if pid is None:
        pid = ai.provider_for(con, task)
    return pid, ai.provider_config(con, pid), bare


def mode(con: sqlite3.Connection, task: str | None = None) -> str:
    return _cfg(con, task)[1].get("budget_mode") or "none"


def _match_weight(weights: dict, model: str) -> float:
    """Exact model-id match first; substring second (so 'sonnet' still
    matches 'claude-sonnet-5'); 1.0 otherwise."""
    if model in weights:
        return float(weights[model])
    for key, w in weights.items():
        if key and key in model:
            return float(w)
    return 1.0


# Crude tier speeds relative to Sonnet, the LAST resort for an article ETA:
# used only when this model has never been speed-tested AND history exists to
# scale. Keyed by substring for the same reason weights are — the exact-match
# dict this replaced only ever matched the Claude CLI's bare aliases, so
# "claude-haiku-4-5", every Gemini id and every local model silently took
# Sonnet's 1.0 and their ETAs were wrong by the width of the tier.
SPEED_FACTORS = {"haiku": 0.6, "flash-lite": 0.5, "flash": 0.7,
                 "sonnet": 1.0, "opus": 1.8, "pro": 1.8}


def _speed_factor(model: str) -> float:
    mid = (model or "").lower()
    for key in sorted(SPEED_FACTORS, key=len, reverse=True):
        if key in mid:
            return SPEED_FACTORS[key]
    return 1.0


def weight_for(con: sqlite3.Connection, model: str,
               task: str | None = None) -> float:
    _pid, cfg, bare = _cfg_for_model(con, model, task)
    return _match_weight(cfg.get("weights") or {}, bare)


def scheduled_price(entry: dict, today: str | None = None) -> dict:
    """Apply a price entry's scheduled successor, if its date has arrived.

    A published price can be promotional, and the promotion ends on a date the
    vendor announced months ahead. Without this, the meter keeps quoting the
    old rate after the change and under-reports spend until someone notices and
    edits a constant. An entry may therefore carry
    `"then": {"from": "YYYY-MM-DD", "in": X, "out": Y}` and switch itself over.
    Dates are ISO, so a string compare is a date compare."""
    nxt = entry.get("then")
    if not isinstance(nxt, dict) or not nxt.get("from"):
        return entry
    if (today or date.today().isoformat()) < str(nxt["from"]):
        return entry
    return {"in": nxt.get("in", entry.get("in", 0)),
            "out": nxt.get("out", entry.get("out", 0))}


def price_changes(cfg: dict, today: str | None = None) -> list[dict]:
    """Scheduled price changes in this provider's pricing, for the settings
    card to say out loud. [{model, from, in, out, pending}]."""
    now = today or date.today().isoformat()
    out = []
    for model, entry in (cfg.get("pricing") or {}).items():
        nxt = entry.get("then") if isinstance(entry, dict) else None
        if isinstance(nxt, dict) and nxt.get("from"):
            out.append({"model": model, "date": str(nxt["from"]),
                        # not "in"/"out": those are Jinja keywords and a
                        # template could only reach them by subscript.
                        "price_in": nxt.get("in"), "price_out": nxt.get("out"),
                        "pending": now < str(nxt["from"])})
    return sorted(out, key=lambda c: (c["date"], c["model"]))


def _price(cfg: dict, model: str) -> dict | None:
    pricing = cfg.get("pricing") or {}
    if model in pricing:
        return scheduled_price(pricing[model])
    for key, p in pricing.items():
        if key and key in model:
            return scheduled_price(p)
    return None


def dollars_for(cfg: dict, model: str, input_tokens: float,
                output_tokens: float) -> float | None:
    """Estimated $ for a call, or None when the model has no pricing."""
    p = _price(cfg, model)
    if not p:
        return None
    return (input_tokens / 1e6 * float(p.get("in", 0))
            + output_tokens / 1e6 * float(p.get("out", 0)))


# ---------- the meter ----------

def window_state(con: sqlite3.Connection,
                 provider_id: str | None = None) -> dict:
    """Spend inside the current rolling window on ONE provider's ledger
    (default: the active provider), in that provider's budget mode. Weighted
    keys stay populated (zeros where not applicable) so templates can always
    read them."""
    pid = provider_id or ai.active_provider_id(con)
    cfg = ai.provider_config(con, pid)
    m = cfg.get("budget_mode") or "none"
    hours = float(db.get_setting(con, "window_hours"))
    since = time.time() - hours * 3600
    rows = con.execute(
        "SELECT model, input_tokens, output_tokens, created_at FROM token_log "
        "WHERE created_at >= ? AND provider = ?", (since, pid)).fetchall()
    oldest = min((r["created_at"] for r in rows), default=None)
    state = {
        "mode": m, "provider": pid, "window_hours": hours,
        "resets_at": (oldest + hours * 3600) if oldest else None,
        "spent_weighted": 0, "cap_weighted": 0, "remaining_weighted": 0,
        "spent_dollars": 0.0, "cap_dollars": 0.0, "remaining_dollars": 0.0,
        "spent_tokens": sum(r["input_tokens"] + r["output_tokens"] for r in rows),
        "unpriced_models": [],
    }
    weights = cfg.get("weights") or {}
    if m == "weighted_window":
        capacity = int(db.get_setting(con, "window_capacity_tokens"))
        cap = capacity * float(db.get_setting(con, "cap_percent")) / 100.0
        spent = sum((r["input_tokens"] + r["output_tokens"])
                    * _match_weight(weights, r["model"]) for r in rows)
        state.update(spent_weighted=int(spent), cap_weighted=int(cap),
                     remaining_weighted=int(max(0, cap - spent)))
    elif m == "dollars":
        spent = 0.0
        unpriced = set()
        for r in rows:
            d = dollars_for(cfg, r["model"], r["input_tokens"], r["output_tokens"])
            if d is None:
                unpriced.add(r["model"])
            else:
                spent += d
        cap = float(cfg.get("dollar_cap") or 0)
        state.update(spent_dollars=round(spent, 4), cap_dollars=cap,
                     remaining_dollars=round(max(0.0, cap - spent), 4),
                     unpriced_models=sorted(unpriced))
    return state


# Prompt processing runs far faster than generation on every backend here,
# and the speed test measures GENERATION (its prompt is deliberately tiny),
# so input tokens are charged at a fraction of that rate. Approximate, but
# applied uniformly: every ETA in the app is the tokens we predicted divided
# by the speed we measured, never a per-item flat average.
PREFILL_RATIO = 8.0
CALL_OVERHEAD_S = 6.0


# HOW LONG A CALL TAKES IS TWO NUMBERS, NOT ONE (measured on his own record,
# 2026-09-03, after his report that "all the time estimates are wrong now").
#
# Fitted over 74 of his qwen calls and 51 haiku ones:
#
#     qwen3:14b-q4_K_M    seconds = 2.4  + out / 63
#     claude_cli:haiku    seconds = 5.7  + out / 114
#
# The stored `tps` from the speed test is a BLEND of the two — 37.6 for a
# model that generates at 63 once it starts — so using it as pure throughput
# is wrong in both directions at once: too slow for one big call, far too fast
# for the dozens of small ones a scan makes. On Everything, which fans out
# into the most small checks, it was out by two to three times.
#
# INPUT TOKENS EARN NO TERM. Adding one moved the mean squared error from 1.91
# to 1.82 on his qwen calls and not at all on haiku: prefill is fast enough to
# be absorbed by the per-call overhead, and a term that buys nothing is a term
# that will be wrong on somebody else's hardware.
MIN_TIMED_CALLS = 10        # my choice: below this the fit is noise


def measured_pair(con: sqlite3.Connection, model: str) -> tuple | None:
    """`(overhead_seconds, out_tokens_per_second)` fitted from what this model
    has ACTUALLY done, or None when it has not done enough.

    Self-correcting by construction: every call already records its own
    seconds and tokens, so the estimate learns from his runs instead of from a
    one-off speed test taken on an idle machine.
    """
    bare = ai.parse_selector(model)[1] or model
    rows = con.execute(
        "SELECT seconds s, output_tokens o FROM token_log "
        "WHERE model=? AND seconds > 0 AND output_tokens > 0", (bare,)
    ).fetchall()
    n = len(rows)
    if n < MIN_TIMED_CALLS:
        return None
    xs = [r["o"] for r in rows]
    ys = [r["s"] for r in rows]
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:                       # every call the same size: no slope
        return None
    rate_inv = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    overhead = my - rate_inv * mx
    # A NEGATIVE FIT IS NOT AN ANSWER. Too few sizes, or a machine that was
    # doing something else, and the honest move is the speed test instead.
    if rate_inv <= 0 or overhead < 0:
        return None
    return overhead, 1.0 / rate_inv


def seconds_for(tokens_in: float, tokens_out: float, tps: float,
                calls: int = 1, pair: tuple | None = None) -> float:
    """Predicted wall-clock. 0 when nothing is known about this model's speed —
    callers render a dash and point at the speed test.

    `pair` is `(overhead, rate)` from `measured_pair` and wins when present:
    it is what the model has actually done rather than what one test said.
    """
    if pair:
        overhead, rate = pair
        return calls * overhead + tokens_out / rate
    if not tps or tps <= 0:
        return 0.0
    return (tokens_out / tps + tokens_in / (tps * PREFILL_RATIO)
            + calls * CALL_OVERHEAD_S)


# What one wiki article costs to write, as a fixed typical size. The
# per-backend "~Nm/article" figure is a COMPARISON between backends, so it
# uses this constant rather than history: a stable yardstick that moves only
# when the measured speed does. Real per-run predictions (scan, refine, the
# generate modal) still price their own actual tokens.
ARTICLE_TOKENS = 2500


def article_seconds(tps: float) -> float:
    """Time to write one typical article at this measured speed."""
    return seconds_for(0, ARTICLE_TOKENS, tps)


def split_tokens(raw_tokens: float) -> tuple[float, float]:
    """(input, output) halves of a with_output() estimate."""
    in_est = raw_tokens / (1 + OUTPUT_RATIO)
    return in_est, raw_tokens - in_est


def fmt_secs(s: float) -> str:
    s = int(s)
    if s < 90:
        return f"~{s}s"
    m, sec = divmod(s, 60)
    if m < 90:
        return f"~{m}m {sec:02d}s" if sec else f"~{m}m"
    h, m = divmod(m, 60)
    return f"~{h}h {m}m"


# What a prose call always carries besides the entity's own facts: ranked
# manuscript scenes, related entities, notes, and the instructions.
PROSE_CONTEXT_TOKENS = 9000


def prose_estimate(con: sqlite3.Connection, entity_id: int) -> int:
    """Raw tokens to write ONE article: this entity's canon facts plus the
    context every prose call carries. The page preview and the launch gate
    both call this, so a preview can never promise a run the gate blocks."""
    row = con.execute(
        "SELECT COALESCE(SUM(LENGTH(statement)), 0) c FROM facts "
        "WHERE entity_id=? AND status='canon'", (entity_id,)).fetchone()
    return with_output(max(1, (row["c"] or 0) // 4) + PROSE_CONTEXT_TOKENS)


def eta_seconds(con: sqlite3.Connection, model: str, raw_tokens: int,
                calls: int = 1) -> int | None:
    """Wall-clock for a run already sized in tokens, at the model's measured
    speed. None when the model was never speed-tested — callers omit the
    'expected' figure rather than invent one."""
    try:
        speeds = json.loads(db.get_setting(con, "model_speeds") or "{}")
    except ValueError:
        speeds = {}
    tps = (speeds.get(model) or {}).get("tps")
    pair = measured_pair(con, model)
    if not tps and not pair:
        return None
    return max(5, int(seconds_for(*split_tokens(raw_tokens), tps, calls,
                                  pair=pair)))


def page_eta_seconds(con: sqlite3.Connection, model: str) -> int:
    """ETA for one article. A measured speed beats everything: the tokens a
    page actually costs (prompt and output) over measured tokens/sec.
    Otherwise the historical average scaled by crude model factors."""
    try:
        speeds = json.loads(db.get_setting(con, "model_speeds") or "{}")
    except ValueError:
        speeds = {}
    tps = (speeds.get(model) or {}).get("tps")
    pair = measured_pair(con, model)
    if tps or pair:
        row = con.execute(
            "SELECT AVG(input_tokens) i, AVG(output_tokens) o FROM token_log "
            "WHERE task='page' AND output_tokens > 0").fetchone()
        tok_in = (row["i"] if row and row["i"] else 12000)
        tok_out = (row["o"] if row and row["o"] else 1400)
        return max(10, int(seconds_for(tok_in, tok_out, tps, pair=pair)))
    row = con.execute(
        "SELECT AVG(e.seconds) s FROM run_events e JOIN runs r ON e.run_id=r.id "
        "WHERE r.kind='generate' AND e.status='ok'").fetchone()
    base = row["s"] if row and row["s"] else 60.0
    return max(15, int(base * _speed_factor(ai.parse_selector(model)[1])))


def group_estimate(con: sqlite3.Connection, group_id: int) -> int:
    """Raw tokens to write one GROUP article: the members' canon facts plus
    the context the pass carries. Preview and gate share it, as with
    prose_estimate()."""
    row = con.execute(
        "SELECT COALESCE(SUM(LENGTH(f.statement)), 0) c FROM facts f "
        "JOIN group_members gm ON gm.entity_id = f.entity_id "
        "WHERE gm.group_id=? AND f.status='canon'", (group_id,)).fetchone()
    return with_output(max(1, (row["c"] or 0) // 4) + PROSE_CONTEXT_TOKENS)


# WHAT ONE CHAPTER ACTUALLY COSTS, from his own completed scans.
#
# The estimate priced a scan as ONE call per chapter over the chapter's own
# text. Measured on his record 2026-09-03, the day before a 40-chapter run:
#
#     run 1   4 chapters   134 calls   33/chapter    615s
#     run 2   3 chapters   126 calls   42/chapter    852s
#     run 4   1 chapter     50 calls   50/chapter    355s
#     run 5   1 chapter     74 calls   74/chapter    350s
#
# A scan on Everything fans out into entities, events, facts, relationships,
# threads, aliases, a type check, a second fact pass, an entity sweep per name
# and a citation check per claim — and every one of them re-sends context. So
# both terms were wrong: calls by roughly fifty times, and tokens by
# twenty-five (3k predicted against 78k real for one chapter).
#
# The fix is the same shape as the ETA's: measure what this model has actually
# done rather than model it. A scan that has run is worth more than any
# formula about the text.
MIN_TIMED_CHAPTERS = 2      # my choice: one chapter is an anecdote


def chapter_cost(con: sqlite3.Connection, model: str) -> dict | None:
    """`{calls, tokens, seconds}` for ONE chapter, measured. None with no
    history — the caller then falls back to sizing from the text, which is
    what it always did."""
    bare = ai.parse_selector(model)[1] or model
    rows = con.execute(
        "SELECT t.run_id, COUNT(*) calls, "
        "       SUM(t.input_tokens + t.output_tokens) tok, "
        "       COUNT(DISTINCT t.chapter_id) chapters "
        "FROM token_log t JOIN runs r ON r.id = t.run_id "
        "WHERE r.kind='scan' AND t.model=? AND t.chapter_id IS NOT NULL "
        "GROUP BY t.run_id HAVING chapters > 0", (bare,)).fetchall()
    chapters = sum(r["chapters"] for r in rows)
    if chapters < MIN_TIMED_CHAPTERS:
        return None
    calls = sum(r["calls"] for r in rows)
    tokens = sum(r["tok"] or 0 for r in rows)
    pair = measured_pair(con, model)
    per_calls = calls / chapters
    per_tokens = tokens / chapters
    # Seconds from the same two-term fit the ETA uses, applied to one
    # chapter's measured shape.
    out_share = per_tokens * (OUTPUT_RATIO / (1 + OUTPUT_RATIO))
    seconds = (per_calls * pair[0] + out_share / pair[1]) if pair else 0.0
    return {"calls": per_calls, "tokens": per_tokens, "seconds": seconds,
            "measured_over": chapters}


def estimate_run(con: sqlite3.Connection, texts: list[str],
                 overhead_per_call: int = 700,
                 task: str | None = "scan",
                 raw_tokens: int | None = None,
                 calls: int | None = None,
                 chapters: int | None = None) -> dict:
    """Estimated cost of a run over the given prompt texts, for every model
    of every configured provider — grouped by provider so the picker can
    render optgroups. per_model is keyed by 'provider:model' selector; each
    row carries a mode-appropriate cost, display string, and fit against
    that provider's own ledger. raw_tokens/calls let a caller price a run it
    already sized (one article, say) instead of handing over its prompts."""
    raw = (raw_tokens if raw_tokens is not None
           else with_output(sum(estimate_tokens(t) + overhead_per_call
                                for t in texts)))
    n_calls = calls if calls is not None else len(texts)
    per_model: dict = {}
    groups = []
    states: dict[str, dict] = {}
    # Time predictions ride along wherever tokens are predicted, computed
    # from THIS run's token estimate and the model's measured tokens/sec.
    try:
        speeds = json.loads(db.get_setting(con, "model_speeds") or "{}")
    except ValueError:
        speeds = {}
    in_est, out_est = split_tokens(raw)
    for g in ai.model_groups(con):
        pid = g["provider"]
        cfg = ai.provider_config(con, pid)
        m = cfg.get("budget_mode") or "none"
        state = states.setdefault(pid, window_state(con, pid))
        opts = []
        for entry in g["models"]:
            # Weights and pricing must match the real model id — `name` is
            # the display nickname and may share nothing with the id.
            sel, name, bare = entry["value"], entry["name"], entry["full"]
            if m == "weighted_window":
                weighted = int(raw * _match_weight(cfg.get("weights") or {}, bare))
                row = {"weighted": weighted, "unit": "weighted",
                       "display": f"{weighted:,} weighted",
                       "fits": weighted <= state["remaining_weighted"],
                       "remaining_after": state["remaining_weighted"] - weighted}
            elif m == "dollars":
                d = dollars_for(cfg, bare, in_est, out_est)
                cap = float(cfg.get("dollar_cap") or 0)
                row = {"weighted": raw, "unit": "dollars",
                       "display": f"~${d:,.2f}" if d is not None else "unpriced",
                       "fits": (d is None or not cap
                                or d <= state["remaining_dollars"]),
                       "remaining_after": 0}
            else:
                row = {"weighted": raw, "unit": "tokens",
                       "display": f"{raw:,} tokens (unmetered)", "fits": True,
                       "remaining_after": 0}
            # MEASURED PER CHAPTER WHERE THIS MODEL HAS SCANNED BEFORE.
            # Sizing a scan from the chapter's own text prices ONE pass over
            # it; a real scan on Everything fans out into thirty to seventy
            # calls that each re-send context. On his record the text-based
            # figure was 8 minutes for 40 chapters and the measured one is
            # over two hours (2026-09-03).
            m_secs = m_calls = None
            if chapters:
                cost = chapter_cost(con, sel)
                if cost and cost["seconds"]:
                    m_secs = cost["seconds"] * chapters
                    m_calls = int(round(cost["calls"] * chapters))
            secs = m_secs if m_secs else seconds_for(
                in_est, out_est, (speeds.get(sel) or {}).get("tps"), n_calls)
            row["time_display"] = fmt_secs(secs) if secs else ""
            row["seconds"] = int(secs or 0)
            row["calls"] = m_calls if m_calls else n_calls
            row["measured"] = bool(m_secs)
            row.update(label=name, provider=pid, provider_label=g["label"])
            per_model[sel] = row
            opts.append({"value": sel, "name": name})
        groups.append({"provider": pid, "label": g["label"], "options": opts})
    return {"raw_tokens": raw, "per_model": per_model, "groups": groups,
            "window": window_state(con)}


def check(con: sqlite3.Connection, raw_tokens: int, model: str,
          override: bool = False, task: str | None = None) -> tuple[bool, str]:
    """Gate a run before launch against the serving provider's own ledger.
    Returns (allowed, reason)."""
    pid, cfg, bare = _cfg_for_model(con, model, task)
    m = cfg.get("budget_mode") or "none"
    if m == "none":
        return True, "unmetered backend"
    state = window_state(con, pid)
    if m == "dollars":
        cap = float(cfg.get("dollar_cap") or 0)
        if not cap:
            return True, "no dollar cap set"
        in_est = raw_tokens / (1 + OUTPUT_RATIO)
        d = dollars_for(cfg, bare, in_est, raw_tokens - in_est)
        if d is None or d <= state["remaining_dollars"]:
            return True, "within budget"
        if override:
            return True, "cap overridden for this run"
        return False, (
            f"Run needs ~${d:,.2f}; ${state['remaining_dollars']:,.2f} remain "
            f"under the cap this window. Trim the run, raise the cap, or override.")
    weighted = int(raw_tokens * _match_weight(cfg.get("weights") or {}, bare))
    if weighted <= state["remaining_weighted"]:
        return True, "within budget"
    if override:
        return True, "cap overridden for this run"
    return False, (
        f"Run needs ~{weighted:,} weighted tokens; {state['remaining_weighted']:,} "
        f"remain under the cap this window. Trim the run, wait for the window, or override."
    )


def record(con: sqlite3.Connection, run_id: int | None, task: str, model: str,
           world_id: int | None, input_tokens: int, output_tokens: int,
           overridden: bool = False, chapter_id: int | None = None,
           call_kind: str | None = None, attempt: int = 1,
           seconds: float | None = None,
           thinking_tokens: int | None = None) -> None:
    """Log real usage. The provider comes from the model selector's prefix
    when present (cross-provider picks), else task routing; the bare model
    id is what lands in the ledger.

    `attempt`, `seconds` and `thinking_tokens` complete the per-call
    accounting of plan 5.1.5. On a local model TIME is the currency, not
    dollars, and "which call kind is slow" was unanswerable: run 4's chapters
    took 240 to 605 seconds over 6 to 9 calls and nothing recorded which of
    them. `attempt` is what stops a ledger of accepted answers understating
    exactly the runs that went worst.
    """
    pid, _cfg_, bare = _cfg_for_model(con, model, ai.TASK_CATEGORY.get(task))
    con.execute(
        "INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
        "output_tokens, overridden_cap, provider, created_at, chapter_id, "
        "call_kind, attempt, seconds, thinking_tokens) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, task, bare, world_id, input_tokens, output_tokens,
         int(overridden), pid, time.time(), chapter_id, call_kind or task,
         int(attempt or 1), seconds, thinking_tokens),
    )
    con.commit()


def history(con: sqlite3.Connection, days: int = 30) -> list[dict]:
    since = time.time() - days * 86400
    return [dict(r) for r in con.execute(
        "SELECT date(created_at, 'unixepoch', 'localtime') AS day, provider, model, "
        "SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, "
        "COUNT(*) AS calls FROM token_log WHERE created_at >= ? "
        "GROUP BY day, provider, model ORDER BY day DESC", (since,)).fetchall()]

# ---------- preflight: what a run will cost, before it costs it ----------
#
# The meter REPORTED and did not PROTECT. date-events ran 1,640,197 input
# tokens over 181 calls -- 28% of this project's lifetime spend -- and nobody
# noticed until an audit counted it. A writer on a metered key has no audit.
#
# THREE TRIGGERS, and a run asks if ANY of them fires (Nate's ruling,
# 2026-08-29: "either threshold"):
#
#   calls       a long run, however cheap each call is
#   dollars     a short run on an expensive model
#   budget_pct  a run that would eat a quarter of what is left, even if it
#               trips neither of the above
#
# The first two catch opposite failures, which is why it is "either" and not
# "both": 20 calls is 13c on flash-lite and $1.66 on opus. Whichever fires
# first is the one that was worth firing.
#
# GLOBAL, WITH PER-MODEL OVERRIDE (his ruling, 2026-08-29). The global values
# are the answer for most models; a model that costs twelve times as much per
# call deserves its own tighter number, and stating that per model is easier
# to reason about than picking one figure that suits both. Overrides live in
# `preflight_overrides`, keyed by the same 'provider:model' selector as
# model_speeds and pricing, so the three tables agree on what a model is.

class NeedsConfirmation(Exception):
    """A run that must be shown to the author before it spends anything.

    RAISED, not returned, on purpose. A launcher that forgets to handle this
    gets a visible refusal; a launcher that forgot a boolean return value
    would spend the money quietly. The one global handler in app.py means a
    NEW launcher is covered without anyone remembering to cover it.
    """

    def __init__(self, info: dict):
        self.info = info
        super().__init__("; ".join(info.get("reasons") or ["confirmation"]))


PREFLIGHT_KEYS = ("calls", "dollars", "budget_pct")


def preflight_policy(con: sqlite3.Connection, model: str | None = None) -> dict:
    """Resolved thresholds for `model`: the globals, with any per-model
    override laid on top. A malformed override is ignored rather than
    obeyed -- a bad number here would silently stop asking."""
    out = {}
    for key in PREFLIGHT_KEYS:
        try:
            out[key] = float(db.get_setting(con, f"preflight_{key}"))
        except (ValueError, KeyError):
            out[key] = float(db.DEFAULT_SETTINGS[f"preflight_{key}"])
    out["source"] = "global"
    if not model:
        return out
    try:
        over = json.loads(db.get_setting(con, "preflight_overrides") or "{}")
    except ValueError:
        return out
    row = over.get(model) if isinstance(over, dict) else None
    if not isinstance(row, dict):
        return out
    for key in PREFLIGHT_KEYS:
        if key in row:
            try:
                out[key] = float(row[key])
                out["source"] = "model"
            except (TypeError, ValueError):
                pass
    return out


def preflight(con: sqlite3.Connection, model: str, calls: int,
              dollars: float | None, task: str | None = None,
              raw_tokens: int = 0) -> dict:
    """Should this run stop and ask first?

    `dollars` is None for an UNPRICED model. That is not treated as free: it
    is reported as unknown and it makes the run ask, because "we cannot say
    what this costs" is exactly the case a writer should see before spending.
    """
    pid, cfg, bare = _cfg_for_model(con, model, task)
    p = preflight_policy(con, model)
    mode = cfg.get("budget_mode") or "none"
    reasons = []
    unpriced = False

    # The call count applies to every backend. A hundred calls is worth
    # seeing whether they cost money, subscription quota, or nothing at all:
    # it is also a hundred chances to have picked the wrong thing.
    if calls >= p["calls"]:
        reasons.append(f"{calls:,} calls")

    if mode == "dollars":
        # A MISSING PRICE IS NOT A FREE MODEL. On a metered key, "we cannot
        # say what this costs" is precisely the case worth stopping for.
        if dollars is None:
            unpriced = True
            reasons.append("this model has no price set, so the cost is unknown")
        else:
            if dollars >= p["dollars"]:
                reasons.append(f"about ${dollars:,.2f}")
            left = window_state(con, pid).get("remaining_dollars") or 0
            if float(cfg.get("dollar_cap") or 0) and left > 0 and p["budget_pct"]:
                share = 100 * dollars / left
                if share >= p["budget_pct"]:
                    reasons.append(
                        f"{share:.0f}% of the ${left:,.2f} left under the cap")
    elif mode == "weighted_window":
        # A SUBSCRIPTION HAS NO DOLLAR PRICE BY DESIGN, and that is not the
        # same as an unpriced model -- calling it "cost unknown" would make
        # every single run on a Claude plan stop and ask. What is scarce here
        # is the window, so the same share rule reads the weighted ledger.
        weighted = int(raw_tokens * _match_weight(cfg.get("weights") or {}, bare))             if raw_tokens else 0
        left = window_state(con, pid).get("remaining_weighted") or 0
        if weighted and left > 0 and p["budget_pct"]:
            share = 100 * weighted / left
            if share >= p["budget_pct"]:
                reasons.append(
                    f"{share:.0f}% of what is left in this window")

    return {"needs_ok": bool(reasons), "reasons": reasons, "mode": mode,
            "calls": calls, "dollars": dollars, "unpriced": unpriced,
            "metered": mode != "none", "policy": p}
