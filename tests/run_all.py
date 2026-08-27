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


def main() -> int:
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
