"""Keep the suite on this machine and out of the user's accounts.

WHY THIS EXISTS. The in-app updater runs this suite on the USER'S computer
before it installs a release, and there is deliberately no flag to skip it.
So a test that behaves one way where the Claude or Codex command line is
installed and signed in, where Ollama is listening on 11434, or where the
network answers, and another way where none of that is true, is not only a
test problem: it is an update some people cannot install, or one that spends
their quota to find out. Found 2026-12-25: six test files ran the real
`claude` or `codex` command wherever it was installed, and one made a request
to Google.

This makes every machine look like a clean, offline one. While it is on:

  * `shutil.which` cannot find an LLM command line, and starting one by its
    full path fails as though the file were not there;
  * a connection that would leave the machine is refused, and so is one to a
    local LLM server's usual port or to the app's own port;
  * a host name other than this machine's is not looked up;
  * no browser window is opened.

Each refusal raises the error the real condition raises, so the code under
test takes the path it takes on a machine that has none of these things.

HOW IT IS LOADED. Importing this module switches it on.

  * `tests/run_all.py` puts tests/_startup on PYTHONPATH and sets
    WIKIMATICA_OFFLINE_TESTS=1 for every script it starts. Python imports a
    module named `sitecustomize` at start-up when one is on the path, and the
    one in that folder imports this. So the whole suite is guarded before a
    test's first line runs, including tests nobody has written yet.
  * A test that would reach a backend when run on its own
    (`python tests/test_x.py`) says `import _offline` at its top.
"""
import os
import re
import sys

# Command lines that talk to a model. Matched on the file's name with its
# extension dropped, so `claude`, `claude.cmd` and a full path all count.
CLIS = frozenset({"claude", "codex", "gemini", "ollama", "lms"})

# Loopback ports that are somebody else's service: Ollama, LM Studio,
# llama.cpp, KoboldCpp, and Wikimatica itself, which is running on 8377 while
# an in-app update tests the new version.
LOCAL_PORTS = frozenset({11434, 1234, 8080, 5001, 8377})

_EXTS = (".exe", ".cmd", ".bat", ".com", ".ps1")
# Up to the first program extension: `C:\Program Files\X\y.exe serve`.
_NAMED = re.compile(r"^(.*?\.(?:exe|cmd|bat|com|ps1))(?=\s|$)", re.IGNORECASE)


def _program(command) -> str:
    """The name of the program a command would start, lower-cased, without its
    folder or extension. Takes a path, an argv list or a whole command line."""
    argv = isinstance(command, (list, tuple))
    if argv:
        command = command[0] if command else ""
    text = os.fsdecode(command) if isinstance(command, (bytes, os.PathLike)) \
        else str(command or "")
    text = text.strip()
    if not argv:
        # A command line. The program is its first word, which may be quoted
        # or may be an unquoted path with spaces in it.
        named = _NAMED.match(text)
        if text.startswith('"'):
            text = text[1:].split('"', 1)[0]
        elif named:
            text = named.group(1)
        elif text and not os.path.exists(text):
            text = text.split(None, 1)[0]
    name = os.path.basename(text.replace("\\", "/")).lower()
    for ext in _EXTS:
        if name.endswith(ext):
            return name[:-len(ext)]
    return name


def _this_machine(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    h = str(host).strip().strip("[]").lower()
    if h in ("", "localhost", "::1", "::", "0.0.0.0") or h.startswith("127."):
        return True
    try:
        import socket
        return h == socket.gethostname().lower()
    except Exception:                                         # noqa: BLE001
        return False


def install() -> None:
    """Switch the guard on for this process. Safe to call twice."""
    if getattr(sys, "_wikimatica_offline", False):
        return
    sys._wikimatica_offline = True

    import shutil
    import socket

    real_which = shutil.which

    def which(cmd, *args, **kwargs):
        if _program(cmd) in CLIS:
            return None
        return real_which(cmd, *args, **kwargs)

    shutil.which = which

    def hook(event, args):
        if event == "subprocess.Popen":
            # On Windows the second argument is the whole command line; on
            # POSIX it is the argv list. `executable` is usually None.
            name = _program(args[0]) if args[0] else _program(args[1])
            if name in CLIS:
                raise FileNotFoundError(
                    2, f"the test suite does not run {name!r} (tests/_offline)")
        elif event == "socket.connect":
            addr = args[1]
            if isinstance(addr, tuple) and len(addr) >= 2:
                host, port = addr[0], addr[1]
                if not _this_machine(host) or port in LOCAL_PORTS:
                    raise ConnectionRefusedError(
                        f"the test suite stays on this machine and away from "
                        f"its services: {host}:{port} (tests/_offline)")
        elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
            if not _this_machine(args[0]):
                raise socket.gaierror(
                    socket.EAI_NONAME,
                    f"the test suite does not look up {args[0]!r} "
                    f"(tests/_offline)")
        elif event == "webbrowser.open":
            raise RuntimeError(
                "the test suite does not open a browser (tests/_offline)")

    sys.addaudithook(hook)


install()
