"""Run the whole offline test suite: python tests/run_all.py

Each test is a standalone script that builds its own throwaway database, so
they run as subprocesses, not pytest collections. Exit code 0 means everything
passed. One-off debug scripts live in tests/scratch/ and are not run.

    python tests/run_all.py              every script, several at a time
    python tests/run_all.py --serial     one at a time
    python tests/run_all.py -j 4         four at a time
    python tests/run_all.py test_x ...   only the scripts named

THE UPDATER RUNS THIS FILE ON THE USER'S MACHINE. An installed copy downloads
a release, runs that release's `tests/run_all.py` with its own Python, and
installs only on exit code 0. It allows ten minutes and has no flag to skip
the step. Three things here exist because of that, and were added for 1.0.0
after 0.3.0's updater was run against it for real (2026-12-25):

  * SEVERAL AT A TIME. One after another, 180 scripts took 320 seconds on a
    fast desktop, which is over the ten minutes on a slow laptop. A script
    that fails while others are running is run again on its own before it
    counts, because a test that only fails on a busy machine says nothing
    about the release.
  * THE ENVIRONMENT IS BROUGHT UP TO THIS VERSION FIRST, on a staged run. A
    release that needs a package the installed version did not (1.0.0 needs
    spaCy and its English model; 0.3.0 had neither) would otherwise fail its
    own tests for a reason that has nothing to do with the release.
  * NOTHING LEAVES THE MACHINE. Every script runs under tests/_offline.py,
    which hides the LLM command lines and refuses the network.
"""
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Windows consoles may be cp1252; test output can carry anything.
sys.stdout.reconfigure(errors="replace")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent

# One script, however busy the machine. The slowest takes seven seconds alone.
SCRIPT_TIMEOUT = 300
# Half the logical processors, eight at most: each script imports the whole
# app, and a few hold a language model in memory while they run. Never fewer
# than two, because the machine with two processors is the slow one, and the
# one that most needs the ten minutes.
MAX_JOBS = 8


def default_jobs() -> int:
    return max(2, min(MAX_JOBS, (os.cpu_count() or 2) // 2))


def _assert_staged_is_isolated() -> None:
    """When the updater runs THIS suite from a staging tree, prove the tests
    cannot reach the live install's database before running any of them.

    The structural argument is already sound: db.DB_PATH resolves relative to
    the tree the code lives in, so a suite running inside .update-staging
    points at a database that does not exist yet. This is belt and braces on
    top of that -- cheap, and the failure it guards against is one where
    someone loses a world.
    """
    if os.environ.get("WIKIMATICA_STAGED_TEST") != "1":
        return
    sys.path.insert(0, str(ROOT))
    from wikimatica import db
    here = ROOT.resolve()
    if here not in db.DB_PATH.resolve().parents:
        print(f"REFUSING TO RUN: staged tests would use {db.DB_PATH}, which "
              f"is outside the staged tree at {here}.")
        raise SystemExit(2)
    print(f"staged run: database confined to {here}")


# --------------------------------------------------------------------------
# The environment, on a staged run
# --------------------------------------------------------------------------
def _run(cmd: list, timeout: int = 900):
    """(exit code, output). Never raises: a command that cannot start is a
    non-zero answer like any other."""
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return 1, f"{cmd[0]} did not finish within {timeout} seconds"
    except OSError as e:
        return 1, f"{cmd[0]} could not be started: {e}"


def missing_packages(run=_run) -> str:
    """What this version needs and this environment lacks, as the sentence
    scripts/check_env.py prints. Empty when nothing is missing.

    Asked of a FRESH interpreter rather than imported here: after an install,
    this process's import caches still say the package is absent."""
    code, out = run([sys.executable, str(ROOT / "scripts" / "check_env.py")],
                    120)
    if code == 0:
        return ""
    for line in out.splitlines():
        if "Missing:" in line:
            return line.split("Missing:", 1)[1].strip()
    return out[-300:] or "the environment check did not run"


def _have_pip(run=_run) -> bool:
    return run([sys.executable, "-m", "pip", "--version"], 120)[0] == 0


def _uv() -> str:
    """The uv that built this environment, when one did. bootstrap.ps1 keeps
    it in tools/ beside the install; a staged tree sits two folders below."""
    import shutil
    for root in (ROOT, ROOT.parent.parent):
        exe = root / "tools" / "uv.exe"
        if exe.is_file():
            return str(exe)
    return shutil.which("uv") or ""


def ensure_environment(run=_run, say=print) -> bool:
    """Install what this version needs into the environment running it.

    Only on a staged run, and only when something is missing. True when the
    environment is complete afterwards. This is docs/PLAN-self-update.md's
    handling of a dependency change ("install the new requirements into the
    existing venv, then run the suite"), which 0.3.0's updater described to
    the user and left for the user to do by hand.

    What was installed before is written beside the staged copy first, so the
    step can be undone with `pip install -r` on that file.
    """
    gone = missing_packages(run)
    if not gone:
        return True
    # WITHOUT MICROSOFT'S VISUAL C++ RUNTIME NOTHING BELOW CAN HELP. spaCy's
    # compiled parts load it from Windows and no package carries it, so on a
    # PC that lacks it the packages install and still do not import. Said
    # before anything is installed, because the environment being added to is
    # the one the installed version is running on. check_env.py owns the
    # words and the link; 3 is its "the runtime is missing".
    code, why = run([sys.executable, str(ROOT / "scripts" / "check_env.py"),
                     "--runtime"], 120)
    if code == 3:
        say("staged run: " + " ".join(w.strip() for w in why.splitlines())
            + " Then update again.")
        return False
    say(f"staged run: this version needs {gone}. Installing into "
        f"{Path(sys.executable).parent.parent} ...")
    have_pip = _have_pip(run)
    if not have_pip:
        # An environment uv built has no pip in it: 0.3.0's bootstrap did not
        # ask for one. Python carries its own copy to install from.
        run([sys.executable, "-m", "ensurepip", "--upgrade"], 300)
        have_pip = _have_pip(run)
        if not have_pip and _uv():
            run([_uv(), "pip", "install", "--python", sys.executable, "pip"],
                600)
            have_pip = _have_pip(run)
    if not have_pip:
        say("staged run: this environment has no pip and one could not be "
            "added, so the packages were not installed. Download the release "
            "by hand and run install.bat.")
        return False
    code, frozen = run([sys.executable, "-m", "pip", "freeze",
                        "--disable-pip-version-check"], 120)
    if code == 0:
        try:
            (ROOT / "packages-before-update.txt").write_text(frozen + "\n",
                                                             "utf-8")
        except OSError:
            pass
    install = [sys.executable, "-m", "pip", "install",
               "--disable-pip-version-check", "-q", "-r",
               str(ROOT / "requirements.txt")]
    code, out = run(install)
    if code != 0:
        # Once more with the system's certificates: see scripts/bootstrap.ps1.
        code, out = run(install + ["--use-feature=truststore"])
    if code != 0:
        say("staged run: the packages could not be installed. Check the "
            "network and try again.\n" + out[-1500:])
        return False
    if "language model" in missing_packages(run):
        # The script, not `spacy download` on its own: see its docstring.
        code, out = run([sys.executable,
                         str(ROOT / "scripts" / "language_model.py")])
        if code != 0:
            say("staged run: the English language model could not be "
                "downloaded. Check the network and try again.\n" + out[-1500:])
            return False
    gone = missing_packages(run)
    if gone:
        say(f"staged run: still missing after installing: {gone}.")
        return False
    say("staged run: packages installed.")
    return True


# --------------------------------------------------------------------------
# Running the scripts
# --------------------------------------------------------------------------
def child_env() -> dict:
    """What every test script runs under: UTF-8 output, and the offline guard
    (tests/_offline.py) loaded before its first import."""
    env = dict(os.environ)
    guard = str(TESTS_DIR / "_startup")
    env["PYTHONPATH"] = guard + (os.pathsep + env["PYTHONPATH"]
                                 if env.get("PYTHONPATH") else "")
    env["WIKIMATICA_OFFLINE_TESTS"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_script(script: Path, env: dict) -> dict:
    t = time.time()
    try:
        proc = subprocess.run([sys.executable, str(script)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", cwd=str(ROOT), env=env,
                              timeout=SCRIPT_TIMEOUT)
        code, out = proc.returncode, proc.stdout + "\n" + proc.stderr
    except subprocess.TimeoutExpired as e:
        code = 1
        out = (f"{(e.stdout or '')}\n{(e.stderr or '')}\n"
               f"did not finish within {SCRIPT_TIMEOUT} seconds")
    return {"script": script, "ok": code == 0, "secs": time.time() - t,
            "tail": out.strip().splitlines()[-15:]}


def _report(r: dict, word: str = "ok") -> None:
    name = r["script"].name
    if r["ok"]:
        print(f"  {word}: {name} ({r['secs']:.1f}s)", flush=True)
        return
    print(f"FAIL: {name} ({r['secs']:.1f}s)", flush=True)
    for line in r["tail"]:
        print(f"      {line}", flush=True)


def _arguments(argv: list) -> tuple:
    """(jobs, names). Unknown words are script names, with or without .py."""
    jobs, names, i = default_jobs(), [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--serial":
            jobs = 1
        elif a in ("-j", "--jobs") and i + 1 < len(argv):
            i += 1
            try:
                jobs = max(1, int(argv[i]))
            except ValueError:
                pass
        elif a.startswith("-j") and a[2:].isdigit():
            jobs = max(1, int(a[2:]))
        else:
            names.append(a if a.endswith(".py") else a + ".py")
        i += 1
    return jobs, names


def main(argv=None) -> int:
    jobs, names = _arguments(list(sys.argv[1:] if argv is None else argv))
    _assert_staged_is_isolated()
    if os.environ.get("WIKIMATICA_STAGED_TEST") == "1" \
            and not ensure_environment():
        return 2
    scripts = sorted(TESTS_DIR.glob("test_*.py")) + [TESTS_DIR / "smoke.py"]
    if names:
        unknown = [n for n in names if not (TESTS_DIR / n).is_file()]
        if unknown:
            print("No such test script: " + ", ".join(unknown))
            return 2
        scripts = [s for s in scripts if s.name in names]
    env = child_env()
    jobs = min(jobs, len(scripts)) or 1
    failed: list[dict] = []
    t0 = time.time()
    # `map` hands results back in the order the scripts were given, so the
    # output reads the same however many ran at once.
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for r in pool.map(lambda s: run_script(s, env), scripts):
            _report(r)
            if not r["ok"]:
                failed.append(r)

    # A SCRIPT THAT FAILED IN COMPANY GETS ONE TURN ALONE. Several of these
    # wait on a background thread or time something, and a machine running
    # eight of them at once is the busy machine those waits were not written
    # for. Run alone it either passes, and was never a fault in the release,
    # or fails again, and is one.
    alone: list[str] = []
    if failed and jobs > 1:
        print(f"\n{len(failed)} failed while others were running. "
              f"Each again, on its own:", flush=True)
        still = []
        for r in failed:
            again = run_script(r["script"], env)
            _report(again, "ok on its own")
            if again["ok"]:
                alone.append(r["script"].name)
            else:
                still.append(again)
        failed = still

    print()
    print(f"{len(scripts) - len(failed)}/{len(scripts)} passed "
          f"in {time.time() - t0:.0f}s"
          + (f", {jobs} at a time" if jobs > 1 else ""))
    if alone:
        print(f"Passed only on their own: {', '.join(alone)}")
    if failed:
        print(f"FAILED: {', '.join(r['script'].name for r in failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
