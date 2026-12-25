#!/usr/bin/env -S python -u
"""How long does loading a model cost, and how long does switching cost?

    python scripts/measure_model_switch.py            # what it would do
    python scripts/measure_model_switch.py --yes      # actually measure

**This is the exchange rate roadmap item 25e is missing.** Nate, 2026-08-29:
*"switching models on one GPU takes TIME... we need to be able to do bulk
edits on a smaller model in one pass, then filling out with a larger model on
another pass."* Whether that reordering is a nicety or a redesign depends
entirely on what a switch actually costs, and nothing in this app has ever
measured it -- the speed test only works AROUND it, warming a model first so
the load does not get charged to the tokens/sec figure.

IT OCCUPIES VRAM, which is why it does nothing without --yes. It unloads
everything it loaded when it finishes, including on Ctrl+C, so the GPU is left
as it was found. It writes nothing to the database.

What it measures, in the order that matters:

  cold load   nothing resident -> model up. The price of the first pass.
  warm call   already resident. The floor: everything above this is overhead.
  switch      model A resident -> model B up. What 25e would be avoiding.

A switch is not the same as a cold load: Ollama has to evict A before B fits,
so it can cost more than loading B into an empty GPU. That difference is the
whole point of measuring rather than assuming.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wikimatica import ai, db

TIMEOUT = 600.0


def _client():
    import httpx
    return httpx.Client(timeout=httpx.Timeout(TIMEOUT, connect=3.0))


def api(base: str) -> str:
    """Ollama's native API root, from the OpenAI-compatible base_url."""
    return base.rstrip("/").removesuffix("/v1")


def resident(base: str) -> list:
    """Models currently in memory."""
    try:
        with _client() as c:
            r = c.get(api(base) + "/api/ps", timeout=10)
        return [m.get("name") or m.get("model")
                for m in (r.json().get("models") or [])]
    except Exception:                                         # noqa: BLE001
        return []


def load(base: str, model: str, keep: str = "15m") -> float:
    """Load a model, return seconds. The empty-prompt generate returns as soon
    as the model is up, which is exactly the thing being timed."""
    t = time.monotonic()
    with _client() as c:
        r = c.post(api(base) + "/api/generate",
                   json={"model": model, "prompt": "", "keep_alive": keep})
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:200]}")
    return time.monotonic() - t


def unload(base: str, model: str) -> None:
    try:
        with _client() as c:
            c.post(api(base) + "/api/generate",
                   json={"model": model, "prompt": "", "keep_alive": 0})
    except Exception:                                         # noqa: BLE001
        pass


def unload_all(base: str) -> None:
    for m in resident(base):
        unload(base, m)
    # Eviction is not instant; give it a moment to actually free the VRAM.
    for _ in range(20):
        if not resident(base):
            return
        time.sleep(0.5)


def size_of(base: str, model: str) -> str:
    try:
        with _client() as c:
            r = c.post(api(base) + "/api/show", json={"model": model},
                       timeout=30)
        d = r.json()
        n = (d.get("details") or {}).get("parameter_size") or ""
        q = (d.get("details") or {}).get("quantization_level") or ""
        return f"{n} {q}".strip() or "?"
    except Exception:                                         # noqa: BLE001
        return "?"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true",
                    help="actually load models; without it, nothing happens")
    ap.add_argument("--models", default="",
                    help="comma-separated; defaults to the configured ones")
    a = ap.parse_args()

    con = db.connect()
    cfg = ai.provider_config(con, "openai_compat")
    base = (cfg.get("base_url") or "").strip()
    if not base:
        print("No local backend is configured (openai_compat has no base_url).", flush=True)
        return 1

    models = ([m.strip() for m in a.models.split(",") if m.strip()]
              or list(cfg.get("models") or []))
    if len(models) < 2:
        print("Need at least two models configured to measure a switch.", flush=True)
        return 1

    print(f"backend: {base}", flush=True)
    try:
        with _client() as c:
            up = c.get(api(base) + "/api/tags", timeout=5).status_code == 200
    except Exception:                                         # noqa: BLE001
        up = False
    if not up:
        print("Ollama is not answering. Start it first -- this script measures\n"
              "model loading, not service startup, and cannot start it for you.")
        return 1
    print("Ollama is up.", flush=True)
    print(f"currently resident: {resident(base) or 'nothing'}")
    print(flush=True)
    for m in models:
        print(f"  {m}", flush=True)
    print(f"\nThis will load each of the {len(models)} models at least twice, "
          "and unload\neverything afterwards. It occupies VRAM while it runs.")
    if not a.yes:
        print("\nNothing done. Re-run with --yes to measure.", flush=True)
        return 0

    results = []
    try:
        print("\nClearing VRAM first...", flush=True)
        unload_all(base)

        for i, m in enumerate(models):
            print(f"\n--- {m}", flush=True)
            print(f"    ({size_of(base, m)})")
            cold = load(base, m)
            print(f"    cold load      {cold:7.1f}s", flush=True)
            warm = load(base, m)
            print(f"    already loaded {warm:7.1f}s", flush=True)
            row = {"model": m, "cold": cold, "warm": warm, "switch": None}

            # The switch: with THIS model resident, how long to bring up the
            # next one? Measured in the order a real two-pass workflow would
            # hit it.
            nxt = models[(i + 1) % len(models)]
            if nxt != m:
                sw = load(base, nxt)
                print(f"    switch to next {sw:7.1f}s  -> {nxt.split('/')[-1]}", flush=True)
                row["switch"] = sw
                row["switch_to"] = nxt
                unload(base, nxt)
                time.sleep(1)
            results.append(row)
            unload(base, m)
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nInterrupted.", flush=True)
    except Exception as e:                                    # noqa: BLE001
        print(f"\nFailed: {type(e).__name__}: {e}", flush=True)
    finally:
        print("\nUnloading everything...", flush=True)
        unload_all(base)
        print(f"resident now: {resident(base) or 'nothing'}", flush=True)

    if not results:
        return 1
    print("\n" + "=" * 62, flush=True)
    print(f"{'model':34} {'cold':>7} {'warm':>7} {'switch':>8}")
    for r in results:
        sw = f"{r['switch']:.1f}s" if r["switch"] is not None else "-"
        print(f"{r['model'].split('/')[-1][:34]:34} {r['cold']:6.1f}s "
              f"{r['warm']:6.1f}s {sw:>8}")
    switches = [r["switch"] for r in results if r["switch"] is not None]
    if switches:
        avg = sum(switches) / len(switches)
        print(f"\nmean switch: {avg:.1f}s", flush=True)
        # The number 25e actually needs: what a two-pass plan costs in
        # switches versus interleaving per article.
        print(f"\nWhat this means for roadmap 25e, on 156 articles:", flush=True)
        print(f"  two passes (2 switches):        {2 * avg / 60:.1f} min of loading")
        print(f"  interleaved per article (312):  "
              f"{312 * avg / 60:.1f} min of loading")
        print(f"  difference: {(310 * avg) / 3600:.1f} hours spent loading "
              "models instead of writing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
