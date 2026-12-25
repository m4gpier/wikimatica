"""The suite's own runner and its offline guard (1.0.0, 2026-12-25).

Both exist because the in-app updater runs `tests/run_all.py` on the user's
machine and installs a release only if it exits 0, inside ten minutes, with no
way to skip it. Run against 1.0.0 for real, 0.3.0's updater refused it: the
new tests need spaCy, which 0.3.0's environment does not have. And six test
files ran the real `claude` or `codex` command wherever one was installed.

What is pinned here:

  * the guard hides LLM command lines, refuses the network and the local
    services, and leaves a test's own loopback server alone;
  * the runner loads the guard into every script it starts;
  * on a staged run the runner installs what the release needs, in the order
    that works, and says plainly when it cannot;
  * setup and a staged run name a missing Visual C++ runtime, with
    Microsoft's link, before the step that fails for want of it (2026-12-26:
    spaCy needs it, nothing installed brings it, and a clean PC was told to
    check its network);
  * a script that fails in company is run again on its own before it counts.
"""
import contextlib
import importlib.util
import io
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import _offline  # noqa: E402 - importing it switches it on
import run_all  # noqa: E402

import shutil  # noqa: E402

# scripts/ is a folder of programs, not a package: loaded by path.
_spec = importlib.util.spec_from_file_location(
    "check_env", HERE.parent / "scripts" / "check_env.py")
check_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_env)

# ------------------------------------------------------- the guard: commands
# A stand-in `claude` and `codex` are put FIRST on PATH, so "not found" below
# is the guard's doing and not an accident of what this machine has installed.
bin_dir = Path(tempfile.mkdtemp())
for name in ("claude", "codex", "ollama"):
    (bin_dir / f"{name}.cmd").write_text("@echo off\r\nexit /b 0\r\n")
    sh = bin_dir / name
    sh.write_text("#!/bin/sh\nexit 0\n")
    sh.chmod(0o755)
os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")

for name in sorted(_offline.CLIS):
    assert shutil.which(name) is None, f"{name} must not be found"
assert shutil.which("claude.cmd") is None and shutil.which("CODEX") is None
py = Path(sys.executable)
assert shutil.which(py.name, path=str(py.parent)), \
    "an ordinary program is still found"
print("an LLM command line cannot be found, and anything else can OK")

for command in ([str(bin_dir / "codex.cmd"), "exec", "-"],
                [str(bin_dir / "claude"), "-p"],
                f'"{bin_dir / "ollama.cmd"}" serve'):
    try:
        subprocess.Popen(command, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        raise SystemExit(f"the guard let {command!r} start")
    except FileNotFoundError as e:
        assert "tests/_offline" in str(e), e
out = subprocess.run([sys.executable, "-c", "print('ordinary')"],
                     capture_output=True, text=True)
assert out.stdout.strip() == "ordinary", "an ordinary program still runs"
print("one started by its full path fails as though it were missing OK")

for command, name in (("C:\\Program Files\\Ollama\\ollama.exe", "ollama"),
                      ('"C:\\Some Folder\\lms.exe" server start', "lms"),
                      ("/usr/local/bin/gemini -m x", "gemini"),
                      (["codex.CMD", "exec"], "codex"),
                      ("python.exe -c \"print('codex')\"", "python"),
                      ("git status --porcelain", "git")):
    assert _offline._program(command) == name, (command,
                                                _offline._program(command))
print("the program is read from a path, an argv list or a command line OK")

# -------------------------------------------------------- the guard: network
# 203.0.113.0/24 is reserved for documentation and routed nowhere, so even a
# broken guard could not reach anybody with this.
for address in (("203.0.113.7", 443), ("127.0.0.1", 11434),
                ("127.0.0.1", 8377), ("localhost", 1234)):
    s = socket.socket()
    try:
        s.connect(address)
        raise SystemExit(f"the guard let a connection to {address} through")
    except ConnectionRefusedError as e:
        assert "tests/_offline" in str(e), e
    finally:
        s.close()
for host in ("generativelanguage.googleapis.com", "fake", "example.invalid"):
    try:
        socket.getaddrinfo(host, 443)
        raise SystemExit(f"the guard looked {host} up")
    except socket.gaierror as e:
        assert "tests/_offline" in str(e), e
assert socket.getaddrinfo("localhost", 80), "this machine is still a name"
assert socket.getaddrinfo(None, 80) and socket.getaddrinfo("127.0.0.1", 80)

# A test's own server on a port the system picked is not anybody's service.
srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen(1)
c = socket.create_connection(srv.getsockname(), timeout=5)
c.close()
srv.close()
print("the network and the local services are refused; a test's own "
      "loopback server is not OK")

import webbrowser  # noqa: E402

try:
    webbrowser.open("http://127.0.0.1:1/")
    raise SystemExit("the guard let a browser open")
except RuntimeError as e:
    assert "tests/_offline" in str(e), e
print("no browser is opened OK")

# The app's own HTTP client meets the guard as an ordinary refusal, which is
# what makes a guarded run the same as a run on a machine with no network.
import httpx  # noqa: E402

try:
    httpx.get("https://generativelanguage.googleapis.com/v1beta/models",
              timeout=5)
    raise SystemExit("httpx got through")
except httpx.ConnectError:
    pass
print("httpx sees a refused connection, not a strange error OK")

# ------------------------------------- the runner loads it into every script
env = run_all.child_env()
assert env["WIKIMATICA_OFFLINE_TESTS"] == "1"
assert env["PYTHONPATH"].split(os.pathsep)[0] == str(HERE / "_startup")
probe = ("import shutil, sys; "
         "print(shutil.which('claude'), getattr(sys, '_wikimatica_offline', 0))")
got = subprocess.run([sys.executable, "-c", probe], env=env,
                     capture_output=True, text=True).stdout.split()
assert got == ["None", "True"], \
    f"a script started by the runner must be guarded from its first line: {got}"
# ...and a script started without the runner's environment is not, which is
# why a test that reaches for a backend says `import _offline` itself.
bare = {k: v for k, v in os.environ.items()
        if k not in ("WIKIMATICA_OFFLINE_TESTS", "PYTHONPATH")}
got = subprocess.run([sys.executable, "-c", probe], env=bare,
                     capture_output=True, text=True).stdout.split()
assert got[1] == "0", got
print("every script the runner starts is guarded before its first line OK")

# ------------------------------------------------------ how many at a time
assert 2 <= run_all.default_jobs() <= run_all.MAX_JOBS
assert run_all._arguments([]) == (run_all.default_jobs(), [])
assert run_all._arguments(["--serial"])[0] == 1
assert run_all._arguments(["-j", "3"])[0] == 3
assert run_all._arguments(["-j5"])[0] == 5
assert run_all._arguments(["-j", "0"])[0] == 1, "never fewer than one"
assert run_all._arguments(["test_ties", "smoke.py"])[1] == \
    ["test_ties.py", "smoke.py"]
assert run_all.main(["test_no_such_script"]) == 2, \
    "a misspelt name is an error, not an empty pass"
print("the runner's arguments read as documented OK")


# ------------------------------------- the environment, on a staged run
class Machine:
    """What `ensure_environment` would find, and every command it runs."""

    def __init__(self, missing, pip=True, ensurepip=True, install=True,
                 model=True, inspected=False, runtime=True):
        self.missing, self.pip = list(missing), pip
        self.ensurepip, self.install, self.model = ensurepip, install, model
        # A network whose secure traffic is inspected: an older pip gets
        # through only when told to read the system's certificates.
        self.inspected = inspected
        # Whether Windows has Microsoft's Visual C++ runtime.
        self.runtime = runtime
        self.ran: list = []
        self.said: list = []

    def run(self, cmd, timeout=900):
        words = [str(c) for c in cmd]
        self.ran.append(" ".join(words[1:4]) if words[1] == "-m"
                        else Path(words[1]).name)
        if words[1].endswith("check_env.py"):
            if "--runtime" in words:
                if self.runtime:
                    return 0, ""
                return (check_env.RUNTIME_MISSING,
                        "\n".join(check_env.runtime_words()))
            if not self.missing:
                return 0, "  All packages present."
            return 1, "  Missing: " + ", ".join(self.missing)
        if words[1:3] == ["-m", "ensurepip"]:
            self.pip = self.pip or self.ensurepip
            return (0 if self.ensurepip else 1), ""
        if words[1:3] == ["-m", "pip"]:
            if not self.pip:
                return 1, "No module named pip"
            if words[3] == "install":
                if not self.install or (
                        self.inspected
                        and "--use-feature=truststore" not in words):
                    return 1, "ERROR: Could not find a version (no network)"
                self.missing = [m for m in self.missing if "model" in m]
            return 0, "fastapi==1.0"
        if words[1].endswith("language_model.py"):
            if not self.model:
                return 1, "  The language model could not be downloaded"
            self.missing = []
            return 0, ""
        raise AssertionError(f"an unexpected command: {words}")

    def go(self):
        return run_all.ensure_environment(run=self.run, say=self.said.append)


MODEL = "the English language model (spacy download en_core_web_sm)"

# The record of what was installed before is written beside the staged copy,
# so this points the runner at a folder of the test's own. Without it the
# file landed in the real repository on every run.
STAGED = Path(tempfile.mkdtemp())
RECORD = HERE.parent / "packages-before-update.txt"
_before = RECORD.read_bytes() if RECORD.exists() else None
run_all.ROOT = STAGED

# Nothing missing: one look, and nothing is installed.
m = Machine([])
assert m.go() is True and m.ran == ["check_env.py"] and not m.said, \
    (m.ran, m.said)

# 0.3.0 meeting 1.0.0: spaCy and its model, in that order, then a last look.
m = Machine(["spacy", MODEL])
assert m.go() is True, m.said
steps = [r for r in m.ran if r != "check_env.py"]
assert steps == ["-m pip --version", "-m pip freeze", "-m pip install",
                 "language_model.py"], steps
assert "spacy" in m.said[0] and "Installing" in m.said[0], m.said
assert m.said[-1] == "staged run: packages installed."
assert (STAGED / "packages-before-update.txt").read_text() == "fastapi==1.0\n", \
    "what was there before is kept, so the step can be undone"

# An environment uv built has no pip; Python's own copy is installed first.
m = Machine(["spacy", MODEL], pip=False)
assert m.go() is True, m.said
assert "-m ensurepip --upgrade" in m.ran, m.ran
assert m.ran.index("-m ensurepip --upgrade") < m.ran.index("-m pip install")

# No pip and no way to add one: refused in a sentence, nothing half-done.
real_uv = run_all._uv
run_all._uv = lambda: ""
try:
    m = Machine(["spacy", MODEL], pip=False, ensurepip=False)
    assert m.go() is False
    assert "install.bat" in m.said[-1] and "-m pip install" not in m.ran
finally:
    run_all._uv = real_uv

# Secure traffic is inspected and pip is an older one: the second try, with
# the system's certificates, is the one that gets through.
m = Machine(["spacy", MODEL], inspected=True)
assert m.go() is True, m.said
assert m.ran.count("-m pip install") == 2, m.ran

# The network is down: the reason is passed on, and the run does not start.
m = Machine(["spacy", MODEL], install=False)
assert m.go() is False and "Check the network" in m.said[-1], m.said
assert "no network" in m.said[-1], "pip's own words are shown"
m = Machine(["spacy", MODEL], model=False)
assert m.go() is False and "language model" in m.said[-1], m.said
print("a staged run installs what the release needs, or says why not OK")

# A PC WITHOUT MICROSOFT'S VISUAL C++ RUNTIME. The packages would install and
# still not import, so it is said in a sentence, with the link, before
# anything is added to the environment the installed version runs on.
m = Machine(["spacy", MODEL], runtime=False)
assert m.go() is False
assert check_env.RUNTIME_URL in m.said[-1] and "Visual C++" in m.said[-1], \
    m.said
assert m.said[-1].endswith("Then update again."), m.said
assert "\n" not in m.said[-1], "one line: the updater shows the last of them"
assert not [r for r in m.ran if r.startswith("-m pip")], \
    f"nothing is installed into an environment that cannot use it: {m.ran}"
# With the runtime there, the same machine goes on exactly as before.
m = Machine(["spacy", MODEL], runtime=True)
assert m.go() is True and "-m pip install" in m.ran
print("a staged run names a missing Visual C++ runtime before it installs "
      "anything OK")


# --------------------------- scripts/check_env.py and the runtime, by itself
def _absent(name):
    raise FileNotFoundError(f"Could not find module '{name}'")


if sys.platform == "win32":
    asked: list = []
    assert check_env.runtime_missing(load=asked.append) is False
    assert asked == ["msvcp140.dll"], asked
    assert check_env.runtime_missing(load=_absent) is True
    assert isinstance(check_env.runtime_missing(), bool), \
        "asked of this machine for real, it answers and does not raise"
else:
    assert check_env.runtime_missing(load=_absent) is False, \
        "only Windows has this file to lack"


def _check(args, no_runtime, gone=()):
    """(exit code, what was printed) of check_env.py on a machine with or
    without the runtime, and with these packages missing."""
    real = check_env.runtime_missing, check_env.missing, sys.argv
    check_env.runtime_missing = lambda load=None: no_runtime
    check_env.missing = lambda fast=False: list(gone)
    sys.argv = ["check_env.py", *args]
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = check_env.main()
    finally:
        check_env.runtime_missing, check_env.missing, sys.argv = real
    return code, out.getvalue()


assert _check(["--runtime"], False) == (0, "")
code, said = _check(["--runtime"], True)
assert code == check_env.RUNTIME_MISSING == 3, code
lines = said.splitlines()
assert len(lines) == 3 and "Visual C++ runtime" in lines[0], said
assert lines[2].strip() == check_env.RUNTIME_URL, \
    "the link has a line to itself, so it can be copied whole"
assert check_env.RUNTIME_URL.startswith("https://aka.ms/"), \
    "Microsoft's own address, and nobody else's"
assert _check(["--runtime", "--quiet"], True) == (3, "")
# The ordinary report names it FIRST: `spacy` after it is then the same
# fault, not a package that failed to install.
code, said = _check([], True, ["spacy", MODEL])
assert code == 1 and said.strip().startswith(
    "Missing: Microsoft's Visual C++ runtime, spacy"), said
# start.bat's question on every launch: no runtime, so setup is run, and
# setup is what says so.
assert _check(["--fast"], True)[0] == 1
assert _check(["--quiet"], True) == (1, "")
assert _check([], False) == (0, "  All packages present.\n")
assert _check([], False, ["spacy"]) == (1, "  Missing: spacy\n")

# Setup asks before the first step that loads spaCy, and acts on the answer.
boot = (HERE.parent / "scripts" / "bootstrap.ps1").read_text(encoding="utf-8")
ask = boot.index("$checkEnv --runtime")
assert ask < boot.index("scripts\\language_model.py"), \
    "asked before the language model is fetched, not after it has failed"
assert "-eq 3" in boot[ask:ask + 300] and "Fail " in boot[ask:ask + 300], \
    "exit code 3 stops setup with check_env's own words"
# The link is written once. Everything else prints what check_env.py prints.
for name in ("scripts/bootstrap.ps1", "tests/run_all.py", "start.bat",
             "install.bat", "scripts/language_model.py"):
    text = (HERE.parent / name).read_text(encoding="utf-8")
    assert "aka.ms" not in text, f"{name} must not carry its own copy"
print("setup names a missing Visual C++ runtime, with Microsoft's link, "
      "before the step that fails for want of it OK")

run_all.ROOT = HERE.parent
# Compared, not asserted absent: when the updater runs this file the staged
# run has just written a real one of these beside it.
assert (RECORD.read_bytes() if RECORD.exists() else None) == _before, \
    "this test must not write into the tree it runs from"

# Only a staged run touches the environment at all.
src = (HERE / "run_all.py").read_text(encoding="utf-8")
call = src[src.index("def main("):]
assert 'os.environ.get("WIKIMATICA_STAGED_TEST") == "1"' in \
    call[:call.index("ensure_environment()")], \
    "an ordinary run of the suite must never install anything"
print("an ordinary run installs nothing OK")

# --------------------------------- a failure in company gets one turn alone
tree = Path(tempfile.mkdtemp())
(tree / "tests").mkdir()
(tree / "scripts").mkdir()
flag = tree / "second-time"
(tree / "tests" / "test_steady.py").write_text("print('fine')\n")
(tree / "tests" / "test_flaky.py").write_text(
    "import pathlib, sys\n"
    f"p = pathlib.Path(r'{flag}')\n"
    "if p.exists():\n    sys.exit(0)\n"
    "p.write_text('x')\nsys.exit(1)\n")
(tree / "tests" / "test_broken.py").write_text(
    "raise SystemExit('this one is really broken')\n")
(tree / "tests" / "smoke.py").write_text("print('smoke')\n")
shutil.copy(HERE / "run_all.py", tree / "tests" / "run_all.py")
shutil.copytree(HERE / "_startup", tree / "tests" / "_startup")
shutil.copy(HERE / "_offline.py", tree / "tests" / "_offline.py")
env = {k: v for k, v in os.environ.items() if k != "WIKIMATICA_STAGED_TEST"}
env["PYTHONIOENCODING"] = "utf-8"
p = subprocess.run([sys.executable, "tests/run_all.py", "-j", "3"],
                   cwd=str(tree), env=env, capture_output=True, text=True,
                   encoding="utf-8", errors="replace")
out = p.stdout
assert p.returncode == 1, out + p.stderr
assert "ok on its own: test_flaky.py" in out, out
assert "Passed only on their own: test_flaky.py" in out, out
assert "FAILED: test_broken.py" in out and "test_flaky.py" not in \
    out.split("FAILED:")[-1], out
assert "2/4 passed" not in out and "3/4 passed" in out, out
assert "this one is really broken" in out, "the failure's own words are shown"
# With the broken one gone the same tree passes, flaky script and all.
(tree / "tests" / "test_broken.py").unlink()
flag.unlink()
p = subprocess.run([sys.executable, "tests/run_all.py", "-j", "3"],
                   cwd=str(tree), env=env, capture_output=True, text=True,
                   encoding="utf-8", errors="replace")
assert p.returncode == 0 and "3/3 passed" in p.stdout, p.stdout + p.stderr
# One at a time there is no second turn: a failure is a failure.
flag.unlink()
p = subprocess.run([sys.executable, "tests/run_all.py", "--serial"],
                   cwd=str(tree), env=env, capture_output=True, text=True,
                   encoding="utf-8", errors="replace")
assert p.returncode == 1 and "FAILED: test_flaky.py" in p.stdout, p.stdout
print("a script that fails in company is tried alone before it counts OK")

print("test_runner OK")
