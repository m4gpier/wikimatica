"""Does the prefilter change the answer? Measure it before trusting it.

    python scripts/verify_clock_filter.py                 # estimate only
    python scripts/verify_clock_filter.py --yes           # actually run
    python scripts/verify_clock_filter.py --level cheap --chapters 20 --yes

The plan's own condition for item 9: *"Verify dates still land on the same
story before trusting it — this is the one free item here that changes what
the model sees, so it is the one that can silently degrade quality."*

So this asks the SAME model the SAME question twice about the same chapter,
once with the whole text and once with the prefiltered view, and compares the
day it lands on. Nothing else varies.

IT COSTS REAL CALLS AND REAL MONEY, which is why it prints an estimate and
does nothing without --yes. It writes NOTHING to the database — no runs, no
story_day, no token ledger. It is a measurement, not a clock rebuild.

Read the output as: how many chapters landed on exactly the same day, and how
far off the rest were. A prefilter that moves a chapter by half a day is
noise; one that moves it by a week is not.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wikimatica import ai, budget, clockfilter, db
from wikimatica.runner import DATE_EVENTS_PROMPT, EXCERPT_NOTE


def ask(text, label, prev, base, events, model, note):
    data, usage = ai.call_json(
        DATE_EVENTS_PROMPT.format(title=label, text=text, prev=prev, base=base,
                                  events=events, excerpt_note=note),
        model, task="date-events")
    day = None
    if isinstance(data, dict):
        try:
            day = float(data.get("chapter_day"))
        except (TypeError, ValueError):
            day = None
    n_ev = len((data or {}).get("events") or {}) if isinstance(data, dict) else 0
    return day, n_ev, usage


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", default="full", choices=["full", "cheap"])
    ap.add_argument("--chapters", type=int, default=10)
    ap.add_argument("--model", default="")
    ap.add_argument("--yes", action="store_true",
                    help="actually make the calls; without this, estimate only")
    a = ap.parse_args()

    con = db.connect()
    rows = con.execute("SELECT id, ordinal, title, text FROM chapters "
                       "ORDER BY id").fetchall()
    if not rows:
        print("No chapters to check.")
        return 1

    # Spread the sample across the story rather than taking the first N: the
    # opening chapters are the least representative, being the ones that
    # establish time rather than move it.
    step = max(1, len(rows) // a.chapters)
    sample = rows[::step][:a.chapters]

    # date-events is a "utility" task, and the runner takes whatever model
    # the launcher picked. Default to the scan model here, which is the small
    # cheap one this task actually runs on.
    model = a.model or db.get_setting(con, "default_scan_model")
    full_tok = sum(budget.estimate_tokens(r["text"]) for r in sample)
    filt_tok = sum(budget.estimate_tokens(clockfilter.view(r["text"], a.level)[0])
                   for r in sample)
    print(f"{len(sample)} chapters sampled from {len(rows)}, level={a.level}, "
          f"model={model}")
    print(f"input tokens: {full_tok:,} whole + {filt_tok:,} filtered = "
          f"{full_tok + filt_tok:,} for this check")
    print(f"if adopted, a full re-clock of all {len(rows)} chapters would send "
          f"{round(100 * (1 - filt_tok / full_tok)) if full_tok else 0}% fewer "
          "input tokens")

    if not a.yes:
        print("\nEstimate only. Re-run with --yes to make the calls.")
        return 0

    print("\nch    whole    filtered   diff   flashbacks (whole/filtered)")
    same = 0
    diffs = []
    for r in sample:
        srow = con.execute(
            "SELECT w.story_id FROM chapters c JOIN works w ON c.work_id=w.id "
            "WHERE c.id=?", (r["id"],)).fetchone()
        base = db.story_time_base(con, srow["story_id"]) if srow else None
        events = con.execute(
            "SELECT id, description FROM events WHERE chapter_id=? ORDER BY id",
            (r["id"],)).fetchall()
        ev_text = "\n".join(f"[{e['id']}] {e['description']}" for e in events)
        label = f"Ch {r['ordinal']}"
        base_label = base["label"] if base else "the story's first chapter"
        prev = 0.0

        try:
            a_day, a_n, _ = ask(r["text"], label, prev, base_label, ev_text,
                                model, "")
            built, info = clockfilter.view(r["text"], a.level)
            b_day, b_n, _ = ask(built, label, prev, base_label, ev_text, model,
                                EXCERPT_NOTE if info["saved_pct"] else "")
        except Exception as e:                                # noqa: BLE001
            print(f"{r['ordinal']:<5} call failed: {e}")
            continue

        if a_day is None or b_day is None:
            print(f"{r['ordinal']:<5} no answer from one side")
            continue
        d = abs(a_day - b_day)
        diffs.append(d)
        if d < 0.01:
            same += 1
        flag = "" if d < 0.01 else ("  <-- differs" if d >= 1 else "  (minor)")
        print(f"{r['ordinal']:<5} {a_day:<8} {b_day:<10} {d:<6.1f} "
              f"{a_n}/{b_n}{flag}")

    if diffs:
        print(f"\nsame day: {same}/{len(diffs)}")
        print(f"mean difference: {sum(diffs) / len(diffs):.2f} days")
        print(f"worst: {max(diffs):.1f} days")
        print("\nIf that is close enough, set the prefilter in System "
              f"settings to '{a.level}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
