"""Is this environment complete? Exits 0 if yes, 1 if not, and says what is
missing on STDOUT.

It exists as a file rather than a `python -c` one-liner for one reason:
bootstrap.ps1 runs under `$ErrorActionPreference = 'Stop'`, where ANY stderr
output from a native exe becomes a terminating NativeCommandError. A plain
`python -c "import spacy"` that fails prints a traceback and kills the script
before it can reach its own "rebuild the packages" branch. Nothing here ever
writes to stderr, so a missing package is an exit code, which is what the caller
actually wants to branch on.

    python scripts/check_env.py            # report and exit 0/1
    python scripts/check_env.py --quiet    # exit code only
    python scripts/check_env.py --fast     # is each package THERE; imports none
    python scripts/check_env.py --runtime  # exit 3 and say why, if Windows
                                           # lacks the Visual C++ runtime

--quiet is for the early "is there anything to do?" probe; the full form is the
proof at the end, where naming the missing package beats "imports still fail".

--fast is start.bat's question, asked on every launch: was this environment
built for an earlier version? It looks each package up without importing it,
which takes a tenth of a second where importing spaCy takes more than one. A
package that is present but broken passes it, and that is bootstrap's to find.

--runtime is asked by scripts/bootstrap.ps1 and by tests/run_all.py before
either fetches the language model, which is the first step to load spaCy. On
a PC without the runtime that step fails, and what it then says is "check
your network".
"""
import importlib
import importlib.util
import sys

# MICROSOFT'S VISUAL C++ RUNTIME. spaCy's compiled parts load msvcp140.dll
# from Windows, and nothing installed here brings it: Python carries the C
# half of that runtime (vcruntime140.dll) and no more, and the copy inside
# numpy is under a name of its own. A PC has the file once any program has
# installed the runtime, which most have and a clean one has not. Read off
# the import tables 2026-12-26: 17 files of spacy, 3 of thinc and 1 of preshed
# ask for it, and it sat in System32 on the development PC only because the
# runtime was installed there.
#
# The link is Microsoft's permanent one for the current x64 runtime. It is
# written here and nowhere else: bootstrap.ps1 and run_all.py print what this
# file prints.
RUNTIME_DLL = "msvcp140.dll"
RUNTIME_NAME = "Microsoft's Visual C++ runtime"
RUNTIME_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
RUNTIME_MISSING = 3

# (import name, what to call it when it is missing)
REQUIRED = [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("jinja2", "jinja2"),
    ("docx", "python-docx"),
    ("multipart", "python-multipart"),
    ("httpx", "httpx"),
    ("spacy", "spacy"),
    ("en_core_web_sm", "the English language model (spacy download en_core_web_sm)"),
]


def missing(fast: bool = False) -> list[str]:
    out = []
    for module, label in REQUIRED:
        try:
            if fast:
                if importlib.util.find_spec(module) is None:
                    out.append(label)
            else:
                importlib.import_module(module)
        except Exception:
            out.append(label)
    return out


def runtime_missing(load=None) -> bool:
    """True where Windows cannot load the Visual C++ runtime for this Python.

    Asked of Windows the way an extension module asks: a copy beside the
    interpreter counts, and one that is only somewhere on PATH does not.
    `load` is ctypes.WinDLL unless a test hands in its own."""
    if sys.platform != "win32":
        return False
    if load is None:
        import ctypes
        load = ctypes.WinDLL
    try:
        load(RUNTIME_DLL)
    except OSError:
        return True
    return False


def runtime_words() -> list[str]:
    """What to tell the person, one line each. The caller adds what to do
    afterwards, because setup and an update end differently."""
    return [f"This PC does not have {RUNTIME_NAME}, which Wikimatica needs.",
            "Download and run Microsoft's installer for it:",
            "    " + RUNTIME_URL]


def main() -> int:
    quiet = "--quiet" in sys.argv
    if "--runtime" in sys.argv:
        if not runtime_missing():
            return 0
        if not quiet:
            print("\n".join(runtime_words()))
        return RUNTIME_MISSING
    gone = missing(fast="--fast" in sys.argv)
    if runtime_missing():
        # Named first. "spacy" further along the list is then this, and not
        # a package that failed to install.
        gone.insert(0, RUNTIME_NAME)
    if not quiet:
        if gone:
            print("  Missing: " + ", ".join(gone))
        else:
            print("  All packages present.")
    return 1 if gone else 0


if __name__ == "__main__":
    sys.exit(main())
