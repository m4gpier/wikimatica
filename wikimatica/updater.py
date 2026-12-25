"""In-app updates from GitHub releases (item 8, docs/PLAN-self-update.md).

An installed Wikimatica notices when a notable release exists, PROVES the new
code passes its own suite before adopting it, applies it without touching the
user's worlds, and puts itself back if the new version will not start.

The five phases are separate functions and separate decisions, because
collapsing them into one "Update" button hides the interesting one:

    check()   read-only, cheap, cached for 24h. The only routine network call.
    stage()   download the SIGNED asset, verify, sanity-check, extract.
    prove()   run the staged version's own suite, inside the staged tree.
    apply()   hand off to a detached script that swaps files and restarts.
    verify()  poll the restarted app; put the old one back if it never answers.

THE THINGS THAT MUST NOT DRIFT
------------------------------
* **Never disable certificate verification.** This downloads code that then
  executes. A network that intercepts TLS is a network this updater refuses to
  update over -- it says so and points at the manual path. Convenience does
  not outrank that.
* **Never delete by directory.** `manuscripts/` holds two shipped files and
  otherwise the user's worlds. Deletion is driven by the MANIFEST -- the list
  of files the current version shipped -- and removes only what the old
  manifest names and the new one does not. Anything in neither is the user's,
  by construction.
* **A signature proves origin, not sanity.** The zip-slip and structure checks
  run after verification, not instead of it.
* **No --force and no --skip-tests.** A flag that skips verification is a flag
  that gets pasted into a support conversation.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from . import __version__
from .vendor import ed25519

# ---------------------------------------------------------------- constants

REPO = "m4gpier/wikimatica"
API = f"https://api.github.com/repos/{REPO}/releases"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"

ROOT = Path(__file__).resolve().parent.parent
STAGING = ROOT / ".update-staging"
MANIFEST = ROOT / ".wikimatica-manifest.json"
PENDING = ROOT / ".update-pending.json"

CHECK_EVERY = 24 * 3600
NET_TIMEOUT = 20
# Thirty minutes. It was ten, set when the suite took 76 seconds; by 1.0.0
# it took 320 run one script at a time on a fast desktop, which a slow
# laptop does not finish in ten minutes. The runner now runs several at
# once (46 seconds on that desktop), and may first have to install what the
# release needs. An install on 0.3.0 still allows ten: that is its own code.
SUITE_TIMEOUT = 1800
CHANNELS = ("notable", "all")

# The key this install trusts. Replaced only by a verified update signed with
# the key already here -- see the rotation recipe in docs/RELEASE.md. An empty
# key means no release can be installed, which is the correct state for a
# build that has not been given one: it FAILS CLOSED.
PUBKEY_HEX = "98b13879b48188e5cd620f724f9cb812e95a8eb859da5d47cceeb896c46d3e42"

# Files every release must contain, or it is not a Wikimatica.
REQUIRED = ("wikimatica/__init__.py", "tests/run_all.py", "requirements.txt",
            "run.py")

_PRIORITY = re.compile(r"^\s*Update-Priority:\s*(required|normal|quiet)\s*$",
                       re.IGNORECASE | re.MULTILINE)
_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_DECLARED = re.compile(r"__version__\s*=\s*[\"']([^\"']+)[\"']")


class UpdateError(Exception):
    """Anything that stops an update, phrased for a person to read."""


# ------------------------------------------------------------------ version

def parse_version(s: str):
    m = _SEMVER.match((s or "").strip())
    return tuple(int(g) for g in m.groups()) if m else None


def newer(latest: str, current: str = __version__) -> bool:
    a, b = parse_version(latest), parse_version(current)
    return bool(a and b and a > b)


def majorish(latest: str, current: str = __version__) -> bool:
    """MAJOR or MINOR up. Pre-1.0 the MINOR slot is where breaking changes
    live, so flagging on MINOR now is the same promise as flagging on MAJOR
    later -- no special case for 0.x."""
    a, b = parse_version(latest), parse_version(current)
    return bool(a and b and a > b and a[:2] > b[:2])


def priority_of(body: str) -> str:
    """`Update-Priority:` from the release body. A malformed line falls
    through to 'normal' rather than erroring -- the release author is not here
    to fix it, and a banner is not worth a crash."""
    m = _PRIORITY.search(body or "")
    return m.group(1).lower() if m else "normal"


def should_banner(state: dict, channel: str = "notable",
                  current: str = __version__) -> bool:
    """Whether this rises to a Library banner, as opposed to sitting quietly
    in Settings. Everything newer shows in Settings; this is only the nag."""
    latest = (state or {}).get("latest") or ""
    if not newer(latest, current):
        return False
    if state.get("dismissed") == latest:
        return False
    prio = state.get("priority", "normal")
    if prio == "quiet":
        return False
    if prio == "required" or channel == "all":
        return True
    return majorish(latest, current)


# -------------------------------------------------------------------- check

def _get(url: str, transport=None, accept="application/vnd.github+json"):
    """One GET. `transport` is the test seam, exactly like providers.base."""
    import httpx
    headers = {"Accept": accept, "User-Agent": f"Wikimatica/{__version__}"}
    try:
        # `verify` defaults to True and is never passed False. See the module
        # docstring: this fetches code that will be executed.
        with httpx.Client(timeout=httpx.Timeout(NET_TIMEOUT, connect=15.0),
                          transport=transport, follow_redirects=True) as c:
            r = c.get(url, headers=headers)
    except Exception as e:                                    # noqa: BLE001
        name = type(e).__name__
        blob = (name + " " + str(e)).lower()
        if "ssl" in blob or "certificate" in blob:
            raise UpdateError(
                "Could not confirm GitHub's identity, so nothing was "
                "downloaded. This usually means something on the network is "
                "inspecting secure traffic. Wikimatica will not install code "
                "it cannot verify -- update by hand from "
                f"{RELEASES_PAGE} instead.") from e
        raise UpdateError(f"Could not reach GitHub ({name}).") from e
    if r.status_code == 404:
        raise UpdateError("No releases were found for this project yet.")
    if r.status_code == 403:
        raise UpdateError("GitHub asked us to slow down. Try again later.")
    if r.status_code >= 400:
        raise UpdateError(f"GitHub returned {r.status_code}.")
    return r


def check(transport=None) -> dict:
    """Latest release, as a state dict. Read-only; no identifiers are sent --
    just an unauthenticated GET whose only signal is an IP and the
    User-Agent. The version comparison happens here, locally."""
    r = _get(API, transport=transport)
    try:
        data = r.json()
    except ValueError as e:
        raise UpdateError("GitHub's answer was not readable.") from e
    # Drafts AND pre-releases are skipped, matching what /releases/latest
    # serves. docs/RELEASE.md tells the releaser that ticking pre-release
    # keeps a version out of the update check -- so it has to actually do
    # that, or the instruction is a lie and a test build ships to everyone.
    rels = [x for x in (data or [])
            if not x.get("draft") and not x.get("prerelease")]
    if not rels:
        raise UpdateError("No releases have been published yet.")
    rel = rels[0]
    tag = rel.get("tag_name") or ""
    body = rel.get("body") or ""
    assets = {a.get("name", ""): a.get("browser_download_url", "")
              for a in (rel.get("assets") or [])}
    return {
        "checked_at": time.time(),
        "latest": tag.lstrip("v") if parse_version(tag) else tag,
        "tag": tag,
        "notes": body.strip(),
        "priority": priority_of(body),
        "url": rel.get("html_url") or RELEASES_PAGE,
        "assets": assets,
        "error": "",
    }


def cached_state(con) -> dict:
    from . import db
    raw = db.get_setting(con, "update_state")
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def save_state(con, state: dict) -> None:
    from . import db
    db.set_setting(con, "update_state", json.dumps(state))


def check_and_cache(con, transport=None, force=False) -> dict:
    """The scheduled path. A failed check is REMEMBERED as an error and never
    raised at the caller: being offline is not worth interrupting anyone
    over, and the Settings card is where someone goes to find out why."""
    from . import db
    state = cached_state(con)
    if not force:
        if db.get_setting(con, "update_check_enabled") != "1":
            return state
        if time.time() - float(state.get("checked_at") or 0) < CHECK_EVERY:
            return state
    try:
        fresh = check(transport=transport)
        fresh["dismissed"] = state.get("dismissed", "")
        state = fresh
    except UpdateError as e:
        state = dict(state)
        state["checked_at"] = time.time()
        state["error"] = str(e)
    save_state(con, state)
    con.commit()
    return state


# ----------------------------------------------------------------- refusals

_git_cache = {"at": 0.0, "root": None, "answer": None}


def git_status(root: Path = None):
    """(is_a_clone, is_dirty). A clone and an archive install diverge the
    moment you mix them, so both answers refuse -- differently."""
    root = root or ROOT
    if not (root / ".git").exists():
        return False, False
    # Cached for a few seconds. `refusal()` is called on every Settings
    # render, and a subprocess per page load to answer a question whose
    # answer changes at the speed of a human committing is a waste.
    now = time.time()
    if (_git_cache["answer"] is not None and _git_cache["root"] == str(root)
            and now - _git_cache["at"] < 15):
        return _git_cache["answer"]
    try:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=str(root),
                             capture_output=True, text=True, timeout=30)
        answer = (True, bool(out.stdout.strip()))
    except Exception:                                         # noqa: BLE001
        # git present as a directory but not runnable: still a clone, and
        # still not ours to overwrite.
        answer = (True, True)
    _git_cache.update(at=now, root=str(root), answer=answer)
    return answer


def refusal(root: Path = None) -> str:
    """Empty string if the archive updater may run here, else the reason."""
    clone, dirty = git_status(root)
    if clone and dirty:
        return ("This is a git checkout with uncommitted changes. Updating "
                "would overwrite work that is not committed anywhere. Commit "
                "or stash first, then update with git.")
    if clone:
        return ("This is a git checkout, so it updates with git rather than "
                "by replacing files -- mixing the two leaves a tree that is "
                "neither. Run:  git fetch --tags && git checkout <tag>")
    return ""


# ------------------------------------------------------------------- verify

def _pubkey() -> bytes:
    raw = (PUBKEY_HEX or "").strip()
    if not raw:
        raise UpdateError(
            "This build has no release signing key compiled into it, so it "
            "cannot verify a download. Update by hand from "
            f"{RELEASES_PAGE}.")
    try:
        key = bytes.fromhex(raw)
    except ValueError as e:
        raise UpdateError("The signing key in this build is malformed.") from e
    if len(key) != ed25519.PUBKEY_BYTES:
        raise UpdateError("The signing key in this build is the wrong size.")
    return key


def asset_names(version: str):
    return f"wikimatica-{version}.zip", f"wikimatica-{version}.zip.sig"


def safe_members(zf: zipfile.ZipFile):
    """Every entry, having proved none of them escapes the extraction root.

    ZIP-SLIP IS REAL AND `zipfile` WILL NOT STOP IT FOR YOU. This runs even
    after a good signature, because a signature proves who built the archive,
    not that the archive is sane.
    """
    out = []
    for info in zf.infolist():
        name = info.filename
        if name.endswith("/"):
            continue
        p = Path(name)
        if p.is_absolute() or name.startswith(("/", "\\")):
            raise UpdateError(f"The download contains an absolute path "
                              f"({name}). It was not installed.")
        if p.drive or re.match(r"^[A-Za-z]:", name):
            raise UpdateError(f"The download contains a drive letter "
                              f"({name}). It was not installed.")
        if ".." in p.parts:
            raise UpdateError(f"The download tries to write outside its own "
                              f"folder ({name}). It was not installed.")
        out.append(info)
    return out


def inspect(blob: bytes, version: str) -> list:
    """Structural checks on a verified archive. Returns its file list."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile as e:
        raise UpdateError("The download is not a readable zip file.") from e
    with zf:
        members = safe_members(zf)
        names = {m.filename.replace("\\", "/") for m in members}
        missing = [r for r in REQUIRED if r not in names]
        if missing:
            raise UpdateError(
                "The download does not look like Wikimatica -- it is missing "
                + ", ".join(missing) + ".")
        try:
            declared = zf.read("wikimatica/__init__.py").decode("utf-8")
        except Exception as e:                                # noqa: BLE001
            raise UpdateError("The download's version file is unreadable.") from e
        m = _DECLARED.search(declared)
        got = m.group(1) if m else "(none)"
        if got != version:
            # A mis-tagged release, caught before it can be installed.
            raise UpdateError(
                f"The download says it is version {got}, but the release is "
                f"tagged {version}. It was not installed.")
    return sorted(names)


def fetch_and_verify(state: dict, transport=None):
    """Download the signed asset and prove it is ours. Returns (blob, files).

    The order matters and each failure says something different, because "the
    download broke" and "the signature is wrong" call for very different
    reactions from the person reading it.
    """
    version = state.get("latest") or ""
    if not version:
        raise UpdateError("There is no release to install.")
    zip_name, sig_name = asset_names(version)
    assets = state.get("assets") or {}
    if zip_name not in assets or sig_name not in assets:
        raise UpdateError(
            f"Release {version} does not carry a signed download, so this "
            "updater cannot install it. Update by hand from "
            f"{state.get('url') or RELEASES_PAGE}.")
    key = _pubkey()                       # before downloading anything
    blob = _get(assets[zip_name], transport=transport,
                accept="application/octet-stream").content
    sig = _get(assets[sig_name], transport=transport,
               accept="application/octet-stream").content
    sig = bytes.fromhex(sig.decode("ascii").strip()) \
        if len(sig) != ed25519.SIG_BYTES else sig
    try:
        ed25519.checkvalid(sig, blob, key)
    except ed25519.SignatureError as e:
        raise UpdateError(
            "The download's signature does not match this release, so it was "
            "NOT installed. Either the file was damaged in transit or it did "
            "not come from the Wikimatica project. Nothing has changed on "
            "this machine.") from e
    return blob, inspect(blob, version)


def stage(state: dict, transport=None) -> Path:
    """Download, verify, and extract to `.update-staging/<version>/`."""
    version = state.get("latest") or ""
    blob, _files = fetch_and_verify(state, transport=transport)
    dest = STAGING / version
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for info in safe_members(zf):
            target = dest / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    return dest


# -------------------------------------------------------------------- prove

def deps_changed(staged: Path) -> bool:
    a = (staged / "requirements.txt")
    b = (ROOT / "requirements.txt")
    if not a.is_file() or not b.is_file():
        return True
    norm = lambda t: sorted(  # noqa: E731
        x.strip() for x in t.splitlines() if x.strip() and not x.startswith("#"))
    return norm(a.read_text("utf-8")) != norm(b.read_text("utf-8"))


def prove(staged: Path, python: str = None, timeout: int = SUITE_TIMEOUT):
    """Run the STAGED version's own suite, inside the staged tree.

    Why this cannot touch the live database: `db.DB_PATH` resolves relative to
    the tree the code lives in, so a suite running here reads and writes a
    staging database that does not exist yet. WIKIMATICA_STAGED_TEST is belt
    and braces on top of that structural argument -- tests/run_all.py asserts
    on it.

    Returns {"ok", "output", "seconds", "timeout"}.
    """
    python = python or sys.executable
    env = dict(os.environ)
    env["WIKIMATICA_STAGED_TEST"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.time()
    try:
        p = subprocess.run([python, "tests/run_all.py"], cwd=str(staged),
                           capture_output=True, text=True, errors="replace",
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "timeout": True, "seconds": time.time() - started,
                "output": f"The new version's tests did not finish within "
                          f"{timeout // 60} minutes, so it was not installed."}
    out = (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")
    return {"ok": p.returncode == 0, "timeout": False,
            "seconds": round(time.time() - started, 1), "output": out.strip()}


# ----------------------------------------------------------------- manifest

# The author's data and the machinery beside it, at the TOP of an install.
# Matched on the FIRST part of a path only: `themes/` is the author's own
# themes and `wikimatica/themes/` is the five a release ships. Until 1.0.0
# this matched any part, so a bundled theme was never copied by an update.
_TOP_SKIP = {".git", ".venv", "backups", "call_logs", "wiki_export",
             "portraits", "themes", "profiles", "tools", "manuscripts",
             ".update-staging", "node_modules", ".claude", ".idea", ".vscode"}
# Files the app writes beside its code. `google_credentials.json` holds the
# Google sign-in, which must never be zipped into a code snapshot.
_STATE_FILES = {"projects.json", "active_project.txt",
                "google_credentials.json", "local_servers.pids.json",
                "last-run-crash.txt", "packages-before-update.txt"}
# A database and its -wal and -shm, a log and its rotations, under either
# name the database has had. `wikimatica-next.db-wal` matched none of the
# earlier tests, and copying a staged one over a live one would corrupt it.
_STATE_PREFIXES = ("wikimatica.db", "wikimatica-next.db", "wikimatica.log",
                   "autowiki.db", "autowiki.log")
# A world saved as a project folder carries this file; the folder is the
# author's wherever it sits.
_PROJECT_MARK = "wikimatica-project.json"


def tracked_files(root: Path) -> list:
    """Every file in a tree, relative and slash-separated, skipping the
    things that are never shipped."""
    # ERR TOWARDS EXCLUDING. Getting this wrong in one direction leaves a
    # stale file behind; getting it wrong in the other direction lets an
    # update delete something that was never ours. Only the first is
    # recoverable, so anything uncertain stays out.
    projects: dict = {}

    def in_project(rel: Path) -> bool:
        folder = root
        for part in rel.parts[:-1]:
            folder = folder / part
            if folder not in projects:
                projects[folder] = (folder / _PROJECT_MARK).is_file()
            if projects[folder]:
                return True
        return False

    out = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if rel.parts[0] in _TOP_SKIP or "__pycache__" in rel.parts:
            continue
        name = rel.name
        if name.startswith(".update-") or name == MANIFEST.name:
            continue
        if rel.suffix in (".pyc", ".db", ".log") or name in _STATE_FILES \
                or name.startswith(_STATE_PREFIXES):
            continue
        if in_project(rel):
            continue
        out.append(rel.as_posix())
    return sorted(out)


def read_manifest(root: Path = None) -> dict:
    root = root or ROOT
    f = root / MANIFEST.name
    if not f.is_file():
        return {}
    try:
        return json.loads(f.read_text("utf-8"))
    except ValueError:
        return {}


def write_manifest(root: Path, version: str, files: list) -> None:
    (root / MANIFEST.name).write_text(json.dumps(
        {"version": version, "written_at": time.time(),
         "files": sorted(files)}, indent=1), "utf-8")


# Directories an update may COPY INTO but must never DELETE FROM, whatever a
# manifest says. `manuscripts/` ships four files -- the READ ME and the
# template -- alongside every world the author has ever written, so it is the
# one place where "the old manifest named it" is not a good enough reason.
NEVER_DELETE_UNDER = ("manuscripts/",)


def shipped_files(staged: Path) -> list:
    """What a release ACTUALLY contains, for copying.

    Wider than tracked_files(): it includes the handful of files a release
    ships inside `manuscripts/`, which tracked_files() excludes because that
    folder is mostly the user's writing. Safe here because this reads a
    pristine extracted release, and because copying is not deleting -- the
    deletion side goes through removals(), which refuses that folder outright.
    """
    out = set(tracked_files(staged))
    for p in (staged / "manuscripts").rglob("*"):
        if p.is_file():
            out.add(p.relative_to(staged).as_posix())
    return sorted(out)


def removals(old: dict, new_files: list) -> list:
    """Files the update should DELETE.

    THIS IS THE FUNCTION THAT PROTECTS THE USER'S WRITING. It returns only
    paths the OLD MANIFEST named and the new release does not. A file in
    neither -- every world, theme, export and database -- is not returned,
    cannot be returned, and there is a test that puts a fake world on disk and
    proves it.

    No manifest yet (every install predating this feature) means an empty old
    list, so nothing is deleted at all: copy-only, and the UI says so.
    """
    keep = set(new_files)
    return sorted(f for f in (old.get("files") or [])
                  if f not in keep
                  and not f.startswith(NEVER_DELETE_UNDER))


# -------------------------------------------------------------------- apply

def plan_apply(staged: Path, version: str, root: Path = None) -> dict:
    """Everything the swap will do, decided BEFORE anything is written.

    Separated from doing it so the UI can show it, the tests can assert on it,
    and the PowerShell script stays a dumb executor of a decision Python has
    already made and checked.
    """
    root = root or ROOT
    new_files = shipped_files(staged)
    old = read_manifest(root)
    return {
        "version": version,
        "staging_path": str(staged),
        "copy": new_files,
        "delete": removals(old, new_files),
        "manifest": new_files,
        "had_manifest": bool(old.get("files")),
        "deps_changed": deps_changed(staged),
    }


def write_pending(plan: dict, root: Path = None) -> Path:
    root = root or ROOT
    f = root / PENDING.name
    f.write_text(json.dumps(plan, indent=1), "utf-8")
    return f


def swap(plan: dict, root: Path = None) -> dict:
    """Copy staged files over the install and remove what the release dropped.

    Called by apply_update.ps1 through `python -m wikimatica.updater
    --finish`, NOT by the running app -- the app cannot replace itself while
    it is serving. Kept in Python rather than PowerShell so that the one piece
    of logic that can destroy someone's work has tests.
    """
    root = root or ROOT
    staged = Path(plan["staging_path"])
    copied, deleted = [], []
    for rel in plan["copy"]:
        src = staged / rel
        if not src.is_file():
            continue
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)
    for rel in plan["delete"]:
        # Only ever a path the OLD MANIFEST named. See removals().
        p = root / rel
        if p.is_file():
            p.unlink()
            deleted.append(rel)
        # Tidy away a directory that the deletion just emptied, but never one
        # that still holds anything -- that "anything" could be the user's.
        parent = p.parent
        while parent != root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    write_manifest(root, plan["version"], plan["manifest"])
    return {"copied": len(copied), "deleted": deleted}


def snapshot_code(root: Path = None, version: str = None) -> Path:
    """Zip the currently-installed tracked files, so a failed start can be
    undone. The database is snapshotted separately by db.backup(), because
    old code cannot read a schema the new version has already migrated."""
    root = root or ROOT
    version = version or __version__
    out_dir = root / "backups"
    out_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = out_dir / f"code-{version}-{stamp}.zip"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in tracked_files(root):
            zf.write(root / rel, rel)
    return dest


def restore_code(zip_path: Path, root: Path = None) -> int:
    root = root or ROOT
    n = 0
    with zipfile.ZipFile(zip_path) as zf:
        for info in safe_members(zf):
            target = root / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            n += 1
    return n


def alive(url: str = "http://127.0.0.1:8377/", seconds: int = 90,
          transport=None) -> bool:
    """Poll the restarted app. Answering at all is the bar -- a 500 from a
    running app is a bug to report, not a reason to roll code back."""
    import httpx
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with httpx.Client(timeout=5.0, transport=transport) as c:
                c.get(url)
            return True
        except Exception:                                     # noqa: BLE001
            time.sleep(2)
    return False


# ---------------------------------------------------------------------- CLI

def _say(*a):
    print(*a, flush=True)


def cli_check(transport=None) -> int:
    """`--check`: answers "what version are they on?" in one line over chat."""
    _say(f"Installed: {__version__}")
    try:
        state = check(transport=transport)
    except UpdateError as e:
        _say(f"Could not check for updates: {e}")
        return 1
    latest = state["latest"]
    if not newer(latest):
        _say(f"Latest release: {latest}. You are up to date.")
        return 0
    kind = "an important update" if state["priority"] == "required" else (
        "a notable update" if majorish(latest) else "a small update")
    _say(f"Latest release: {latest} -- {kind}.")
    _say(f"Release page: {state['url']}")
    zip_name, sig_name = asset_names(latest)
    if zip_name not in state["assets"] or sig_name not in state["assets"]:
        _say("It has no signed download, so it must be installed by hand.")
    return 0


def cli_apply(transport=None) -> int:
    """`--apply-latest`: the same phase functions the buttons call, so the
    two paths cannot drift into parallel implementations."""
    why = refusal()
    if why:
        _say(why)
        return 2
    try:
        state = check(transport=transport)
        latest = state["latest"]
        if not newer(latest):
            _say(f"Already on {__version__}; nothing to do.")
            return 0
        _say(f"Found {latest}. Downloading and checking the signature...")
        staged = stage(state, transport=transport)
        _say(f"Verified. Staged at {staged}")
        if deps_changed(staged):
            # The staged runner installs them itself (tests/run_all.py,
            # `ensure_environment`). 0.3.0 printed a pip command here and ran
            # the tests anyway, which then failed for want of the packages.
            _say("This release needs packages this install may not have "
                 "yet. They are installed before its tests run.")
        _say("Running the new version's own tests. This takes a couple of "
             "minutes...")
        result = prove(staged)
        if not result["ok"]:
            _say("The new version did not pass its own tests on this "
                 "machine, so it was NOT installed.")
            _say(result["output"][-2000:])
            _say(f"The download is still at {staged} if you want to look.")
            return 1
        _say(f"Tests passed in {result['seconds']}s.")
        plan = plan_apply(staged, latest)
        if not plan["had_manifest"]:
            _say("This install has no file manifest yet, so this update only "
                 "adds and replaces files -- it deletes nothing.")
        write_pending(plan)
        _say(f"Ready to apply {latest}. Close Wikimatica, then run "
             "install.bat --update again to finish, or use the Updates card "
             "in Settings.")
        return 0
    except UpdateError as e:
        _say(str(e))
        return 1


def cli_finish() -> int:
    """Called by apply_update.ps1 once the port is free and the app is down."""
    if not PENDING.is_file():
        _say("There is no pending update to finish.")
        return 1
    plan = json.loads(PENDING.read_text("utf-8"))
    _say(f"Applying {plan['version']}...")
    zip_path = snapshot_code()
    _say(f"Saved the current code to {zip_path}")
    result = swap(plan)
    _say(f"Copied {result['copied']} files; removed {len(result['deleted'])}.")
    PENDING.unlink(missing_ok=True)
    shutil.rmtree(Path(plan["staging_path"]), ignore_errors=True)
    _say("Done. Start Wikimatica normally.")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--check" in argv:
        return cli_check()
    if "--apply-latest" in argv:
        return cli_apply()
    if "--finish" in argv:
        return cli_finish()
    _say("Wikimatica updater")
    _say(f"  installed version: {__version__}")
    _say("  --check         report the latest release and stop")
    _say("  --apply-latest  download, verify, test, and prepare an update")
    _say("There is deliberately no --force and no --skip-tests.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
