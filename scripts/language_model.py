"""Fetch spaCy's English model, whatever this machine's network is like.

    python scripts/language_model.py

Exits 0 once `en_core_web_sm` can be imported, 1 if it could not be fetched,
and says which on STDOUT. Called by scripts/bootstrap.ps1 on install and by
tests/run_all.py when an update needs it.

WHY THIS IS NOT ONE LINE. `spacy download en_core_web_sm` first asks GitHub
which model version fits the installed spaCy, then has pip fetch that wheel.
An antivirus or a company proxy that inspects HTTPS breaks the first step:
spaCy asks with a certificate list that does not include the inspector's own,
so the request is refused as untrusted. pip reads the system's certificate
store and gets through on the same machine. Measured 2026-12-25 on a PC with
such an antivirus: the ordinary command failed every time and install.bat
stopped there, while pip had just installed spaCy itself without trouble.

So the ordinary way is tried first, because it picks the exact version, and
when it fails the version is worked out here and pip is asked for it
directly. A model is published as X.Y.0 for every spaCy X.Y, which is what
the fallback asks for.
"""
import importlib
import importlib.util
import os
import subprocess
import sys

MODEL = "en_core_web_sm"


def present() -> bool:
    importlib.invalidate_caches()
    return importlib.util.find_spec(MODEL) is not None


def fallback_name(spacy_version: str) -> str:
    """The model release that goes with a spaCy version: 3.8.21 -> 3.8.0."""
    major, minor = spacy_version.split(".")[:2]
    return f"{MODEL}-{major}.{minor}.0"


def _quietly(args: list, **env) -> tuple:
    """(exit code, last lines of output). Output is captured rather than
    passed through: bootstrap.ps1 treats anything on stderr as a failure."""
    try:
        p = subprocess.run([sys.executable, "-m", *args], capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=900, env={**os.environ, **env})
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-3:]
    return p.returncode, " ".join(tail)[-400:]


def main() -> int:
    if present():
        print("  Language model already present.")
        return 0
    code, said = _quietly(["spacy", "download", MODEL])
    if code == 0 and present():
        print("  Language model installed.")
        return 0
    try:
        import spacy
        name = fallback_name(spacy.about.__version__)
    except Exception as e:                                    # noqa: BLE001
        print(f"  spaCy itself is not usable here ({type(e).__name__}), so "
              "its language model was not fetched.")
        return 1
    print("  The usual download was refused, which happens where an "
          f"antivirus inspects secure traffic. Fetching {name} directly.")
    code, said = _quietly(["spacy", "download", name, "--direct"])
    if code == 0 and present():
        print("  Language model installed.")
        return 0
    # AND ONCE MORE, TELLING PIP TO READ THE SYSTEM'S CERTIFICATES. pip does
    # that by itself only from 24.2; the pip Python 3.11 ships is older and
    # is refused exactly as spaCy was. Last, because a pip older still does
    # not know the option and stops on it.
    code, said = _quietly(["spacy", "download", name, "--direct"],
                          PIP_USE_FEATURE="truststore")
    if code == 0 and present():
        print("  Language model installed.")
        return 0
    print("  The language model could not be downloaded: " + (said or "no "
          "reason was given") + ".")
    return 1


if __name__ == "__main__":
    sys.exit(main())
