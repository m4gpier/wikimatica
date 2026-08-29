"""Run the whole offline test suite: python tests/run_all.py

Each test is a standalone script that builds its own throwaway database, so
they run as subprocesses, not pytest collections. Exit code 0 means everything
passed. One-off debug scripts live in tests/scratch/ and are not run.
"""
import subprocess
import sys
import time
from pathlib import Path

# Windows consoles may be cp1252; test output can carry anything.
sys.stdout.reconfigure(errors="replace")

TESTS_DIR = Path(__file__).resolve().parent


def _assert_staged_is_isolated() -> None:
    """When the updater runs THIS suite from a staging tree, prove the tests
    cannot reach the live install's database before running any of them.

    The structural argument is already sound: db.DB_PATH resolves relative to
    the tree the code lives in, so a suite running inside .update-staging
    points at a database that does not exist yet. This is belt and braces on
    top of that -- cheap, and the failure it guards against is one where
    someone loses a world.
    """
    import os
    if os.environ.get("WIKIMATICA_STAGED_TEST") != "1":
        return
    sys.path.insert(0, str(TESTS_DIR.parent))
    from wikimatica import db
    here = TESTS_DIR.parent.resolve()
    if here not in db.DB_PATH.resolve().parents:
        print(f"REFUSING TO RUN: staged tests would use {db.DB_PATH}, which "
              f"is outside the staged tree at {here}.")
        raise SystemExit(2)
    print(f"staged run: database confined to {here}")



def main() -> int:
    _assert_staged_is_isolated()
    scripts = sorted(TESTS_DIR.glob("test_*.py")) + [TESTS_DIR / "smoke.py"]
    failed: list[str] = []
    t0 = time.time()
    for script in scripts:
        t = time.time()
        proc = subprocess.run([sys.executable, str(script)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", cwd=str(TESTS_DIR.parent))
        secs = time.time() - t
        if proc.returncode == 0:
            print(f"  ok: {script.name} ({secs:.1f}s)")
        else:
            failed.append(script.name)
            print(f"FAIL: {script.name} ({secs:.1f}s)")
            tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-15:]
            for line in tail:
                print(f"      {line}")
    print()
    print(f"{len(scripts) - len(failed)}/{len(scripts)} passed "
          f"in {time.time() - t0:.0f}s")
    if failed:
        print(f"FAILED: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
