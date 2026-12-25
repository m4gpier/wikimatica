"""In-app updates (item 8).

The updater is the one component where a bug eats someone's install, so it
gets the treatment the providers got: a transport seam, fixture archives built
in-process, and no network in the suite ever.

Most of this file is about REFUSAL. A verifier that accepts everything passes
every happy-path test anyone ever writes, so the properties actually under
test here are the ones where it must say no: a tampered byte, a wrong key, a
missing signature, a zip-slip entry, a mis-tagged version, a dirty checkout.
And the one that matters most -- that an update cannot delete the user's
worlds -- is asserted with a fake world on disk rather than by reading the
code and believing it.
"""
import io
import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

import httpx

from wikimatica import updater as u
from wikimatica.vendor import ed25519

con = db.connect()

# --- the vendored crypto, against the official vectors --------------------
# RFC 8032 section 7.1, test vector 1. If this drifts, nothing below means
# anything.
SEED1 = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
PK1 = bytes.fromhex(
    "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
SIG1 = bytes.fromhex(
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8"
    "821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
assert ed25519.publickey(SEED1) == PK1, "public key derivation drifted"
assert ed25519.signature(b"", SEED1, PK1) == SIG1, "signing drifted"
ed25519.checkvalid(SIG1, b"", PK1)
print("vendored ed25519 matches RFC 8032 vector 1 OK")

# It must FAIL, and fail for each distinct reason. This is the half that a
# broken implementation still passes without.
for sig, msg, key, why in [
    (bytes(64), b"", PK1, "an all-zero signature"),
    (SIG1, b"tampered", PK1, "a message that was changed"),
    (SIG1[:63] + bytes([SIG1[63] ^ 1]), b"", PK1, "a flipped bit"),
    (SIG1, b"", bytes(32), "the wrong key"),
    (SIG1[:32], b"", PK1, "a truncated signature"),
]:
    try:
        ed25519.checkvalid(sig, msg, key)
        raise SystemExit(f"verification ACCEPTED {why} -- it fails open!")
    except ed25519.SignatureError:
        pass
print("verification rejects tampering, wrong keys and junk OK")

# --- a keypair for this test run, and archives to sign --------------------
SEED = bytes(range(32))
PUB = ed25519.publickey(SEED)
u.PUBKEY_HEX = PUB.hex()

GOOD = {
    "wikimatica/__init__.py": '__version__ = "9.9.9"\n',
    "wikimatica/app.py": "# app\n",
    "tests/run_all.py": "print('ok')\n",
    "requirements.txt": "httpx>=0.27\n",
    "run.py": "# run\n",
    "manuscripts/_READ ME FIRST.txt": "shipped\n",
}


def zipped(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def release(version="9.9.9", body="", signed=True, blob=None, sig=None,
            draft=False, prerelease=False):
    blob = zipped(GOOD) if blob is None else blob
    assets = [{"name": f"wikimatica-{version}.zip",
               "browser_download_url": f"https://x/{version}.zip"}]
    if signed:
        assets.append({"name": f"wikimatica-{version}.zip.sig",
                       "browser_download_url": f"https://x/{version}.sig"})
    payload = [{"tag_name": f"v{version}", "body": body, "draft": draft,
                "prerelease": prerelease,
                "html_url": f"https://x/rel/{version}", "assets": assets}]
    signature = ed25519.signature(blob, SEED, PUB) if sig is None else sig

    def handler(request):
        url = str(request.url)
        if "api.github.com" in url:
            return httpx.Response(200, json=payload)
        if url.endswith(".sig"):
            return httpx.Response(200, content=signature)
        return httpx.Response(200, content=blob)
    return httpx.MockTransport(handler)


# --- the majorish rule ----------------------------------------------------
assert u.newer("0.2.1", "0.2.0") and not u.newer("0.2.0", "0.2.0")
assert not u.newer("0.1.9", "0.2.0"), "an older release is not an update"
assert u.majorish("1.0.0", "0.2.0") and u.majorish("0.3.0", "0.2.0")
assert not u.majorish("0.2.1", "0.2.0"), "a patch is not majorish"
assert u.parse_version("not a version") is None
assert u.priority_of("Update-Priority: required") == "required"
assert u.priority_of("update-priority:  QUIET ") == "quiet"
assert u.priority_of("Update-Priority: banana") == "normal", \
    "a malformed line falls through rather than erroring"
assert u.priority_of("") == "normal"

S = {"latest": "0.2.1", "priority": "normal"}
assert not u.should_banner(S, "notable", "0.2.0"), "a patch does not nag"
assert u.should_banner(S, "all", "0.2.0"), "unless the channel is 'all'"
assert u.should_banner({"latest": "0.3.0", "priority": "normal"},
                       "notable", "0.2.0"), "a minor bump does nag"
assert u.should_banner({"latest": "0.2.1", "priority": "required"},
                       "notable", "0.2.0"), "required overrides the rule"
assert not u.should_banner({"latest": "1.0.0", "priority": "quiet"},
                           "notable", "0.2.0"), "quiet suppresses even a major"
assert not u.should_banner({"latest": "0.3.0", "priority": "normal",
                            "dismissed": "0.3.0"}, "notable", "0.2.0"), \
    "a dismissed version stays dismissed"
print("the majorish rule, priority override and dismissal all hold OK")

# --- check, and its caching ----------------------------------------------
state = u.check(transport=release(body="Update-Priority: required"))
assert state["latest"] == "9.9.9" and state["priority"] == "required"
assert state["error"] == ""

db.set_setting(con, "update_check_enabled", "1")
con.commit()
s1 = u.check_and_cache(con, transport=release(), force=True)
assert s1["latest"] == "9.9.9"
assert u.cached_state(con)["latest"] == "9.9.9", "the result is cached"


def explode(request):
    raise httpx.ConnectError("no network")


s2 = u.check_and_cache(con, transport=httpx.MockTransport(explode), force=True)
assert s2["error"], "a failed check is recorded"
assert "ConnectError" in s2["error"] or "reach" in s2["error"]
# A draft or a pre-release must be invisible. RELEASE.md tells the releaser
# that ticking pre-release keeps a version out of the update check, so it has
# to be true -- otherwise a test build ships itself to everyone.
for hidden, what in ((dict(draft=True), "a draft"),
                     (dict(prerelease=True), "a pre-release")):
    try:
        u.check(transport=release(**hidden))
        raise SystemExit(f"{what} was offered as an update")
    except u.UpdateError as e:
        assert "no releases" in str(e).lower(), str(e)
print("drafts and pre-releases are never offered OK")

print("a failed check is remembered as an error, not raised OK")

db.set_setting(con, "update_check_enabled", "0")
con.commit()
before = u.cached_state(con).get("checked_at")
u.check_and_cache(con, transport=release())
assert u.cached_state(con).get("checked_at") == before, \
    "the toggle actually stops the network call"
db.set_setting(con, "update_check_enabled", "1")
con.commit()
print("the update-check toggle is honoured OK")

# TLS interception must be refused, never worked around. This app downloads
# code that then executes; -k is not available to it at any price.
def ssl_fail(request):
    raise httpx.ConnectError("certificate verify failed: self signed")


try:
    u.check(transport=httpx.MockTransport(ssl_fail))
    raise SystemExit("a TLS failure did not stop the check")
except u.UpdateError as e:
    assert "verify" in str(e).lower() or "identity" in str(e).lower()
    assert "by hand" in str(e), "it must point at the manual path"
print("a TLS failure refuses and points at manual update OK")

# --- signature verification, end to end ----------------------------------
good = u.check(transport=release())
blob, files = u.fetch_and_verify(good, transport=release())
assert "run.py" in files
print("a correctly signed release verifies OK")

tampered = bytearray(zipped(GOOD))
tampered[-40] ^= 0x01
# Signed over the REAL archive, but the bytes that arrive are corrupted --
# which is the actual scenario: a damaged download, or a swapped file. The
# fixture must not sign the tampered bytes or it proves nothing.
honest_sig = ed25519.signature(zipped(GOOD), SEED, PUB)
try:
    u.fetch_and_verify(good, transport=release(blob=bytes(tampered),
                                               sig=honest_sig))
    raise SystemExit("a tampered archive was accepted")
except u.UpdateError as e:
    assert "NOT installed" in str(e)
print("a tampered archive is refused OK")

other = ed25519.publickey(bytes(range(1, 33)))
wrong_sig = ed25519.signature(zipped(GOOD), bytes(range(1, 33)), other)
try:
    u.fetch_and_verify(good, transport=release(sig=wrong_sig))
    raise SystemExit("a signature from the wrong key was accepted")
except u.UpdateError:
    pass
print("a signature from the wrong key is refused OK")

unsigned = u.check(transport=release(signed=False))
try:
    u.fetch_and_verify(unsigned, transport=release(signed=False))
    raise SystemExit("an unsigned release was accepted")
except u.UpdateError as e:
    assert "signed download" in str(e), str(e)
print("a release with no .sig is refused before downloading OK")

saved, u.PUBKEY_HEX = u.PUBKEY_HEX, ""
try:
    u.fetch_and_verify(good, transport=release())
    raise SystemExit("a build with no trusted key installed something")
except u.UpdateError as e:
    assert "signing key" in str(e)
u.PUBKEY_HEX = saved
print("a build with no compiled-in key fails closed OK")

# --- structural checks, which run even after a good signature -------------
for name, files_, expect in [
    ("zip-slip", {**GOOD, "../evil.py": "x"}, "outside its own folder"),
    ("absolute path", {**GOOD, "/etc/passwd": "x"}, "absolute path"),
    ("missing run_all", {k: v for k, v in GOOD.items()
                         if k != "tests/run_all.py"}, "missing"),
]:
    try:
        u.inspect(zipped(files_), "9.9.9")
        raise SystemExit(f"{name} was accepted")
    except u.UpdateError as e:
        assert expect in str(e), f"{name}: {e}"
print("zip-slip, absolute paths and missing files are all refused OK")

mistagged = {**GOOD, "wikimatica/__init__.py": '__version__ = "8.8.8"\n'}
try:
    u.inspect(zipped(mistagged), "9.9.9")
    raise SystemExit("a mis-tagged release was accepted")
except u.UpdateError as e:
    assert "8.8.8" in str(e) and "9.9.9" in str(e)
print("a mis-tagged release is caught before install OK")

# --- THE ONE THAT MATTERS: an update cannot delete the user's writing -----
install = TMP / "install"
(install / "wikimatica").mkdir(parents=True)
(install / "manuscripts" / "Aeldra").mkdir(parents=True)
(install / "tests").mkdir()
(install / "wikimatica" / "__init__.py").write_text('__version__ = "0.2.0"')
(install / "wikimatica" / "gone_next_version.py").write_text("# removed later")
(install / "run.py").write_text("# run")
(install / "requirements.txt").write_text("httpx")
(install / "tests" / "run_all.py").write_text("print('ok')")
(install / "manuscripts" / "_READ ME FIRST.txt").write_text("shipped")
# The user's actual work, in the same folder as shipped files.
(install / "manuscripts" / "Aeldra" / "chapter-1.docx").write_text("MY NOVEL")
(install / "manuscripts" / "Aeldra" / "notes.txt").write_text("MY NOTES")
(install / "wikimatica.db").write_text("MY DATABASE")

old_files = u.tracked_files(install)
assert "manuscripts/_READ ME FIRST.txt" not in old_files, \
    "manuscripts is excluded wholesale from the tracked scan"
assert not any("Aeldra" in f for f in old_files)
u.write_manifest(install, "0.2.0", old_files)

staged = TMP / "staged"
(staged / "wikimatica").mkdir(parents=True)
(staged / "tests").mkdir()
(staged / "wikimatica" / "__init__.py").write_text('__version__ = "9.9.9"')
(staged / "run.py").write_text("# run, newer")
(staged / "requirements.txt").write_text("httpx")
(staged / "tests" / "run_all.py").write_text("print('ok')")
# note: gone_next_version.py is NOT in the new release

# A release ships four files inside manuscripts/ (the READ ME and the
# template). They must be COPIED, or the onboarding text can never be
# corrected by an update -- and they must never be DELETABLE, because that
# folder is otherwise entirely the user's writing.
(staged / "manuscripts").mkdir()
(staged / "manuscripts" / "_READ ME FIRST.txt").write_text("updated wording")
assert "manuscripts/_READ ME FIRST.txt" in u.shipped_files(staged),     "a file the release ships in manuscripts must be copied"

# The guarantee does not depend on the manifest being built correctly. Even
# a manifest that explicitly names someone's novel cannot get it deleted.
poisoned = {"files": ["manuscripts/Aeldra/chapter-1.docx",
                      "manuscripts/_READ ME FIRST.txt", "wikimatica/old.py"]}
assert u.removals(poisoned, []) == ["wikimatica/old.py"],     "nothing under manuscripts/ may ever be returned for deletion"

plan = u.plan_apply(staged, "9.9.9", root=install)
assert "wikimatica/gone_next_version.py" in plan["delete"], \
    "a file the release dropped must be deleted"
for doomed in plan["delete"]:
    assert "manuscripts" not in doomed and "wikimatica.db" not in doomed
u.swap(plan, root=install)

# THE ASSERTIONS THIS WHOLE FEATURE EXISTS TO SATISFY.
assert (install / "manuscripts" / "Aeldra" / "chapter-1.docx").read_text() \
    == "MY NOVEL", "an update deleted the user's manuscript"
assert (install / "manuscripts" / "Aeldra" / "notes.txt").is_file()
assert (install / "wikimatica.db").read_text() == "MY DATABASE"
assert (install / "manuscripts" / "Aeldra").is_dir()
assert not (install / "wikimatica" / "gone_next_version.py").exists()
assert (install / "run.py").read_text() == "# run, newer", "new code landed"
assert (install / "manuscripts" / "_READ ME FIRST.txt").read_text()     == "updated wording", "a shipped manuscripts file is refreshed"
assert u.read_manifest(install)["version"] == "9.9.9"
print("an update replaces code and leaves every user file untouched OK")

# --- what is the release's and what is the author's, at 1.0.0 -------------
# Found by running 0.3.0's updater against 1.0.0 for real (2026-12-25). The
# skip list matched a folder name ANYWHERE in a path, so `wikimatica/themes/`,
# the five themes a release ships, was skipped along with the author's own
# `themes/` and no update ever copied one. And the database had been renamed
# since the list was written: `wikimatica-next.db-wal` matched nothing in it.
mix = TMP / "mix"
for folder in ("wikimatica/themes", "wikimatica/profiles", "themes",
               "profiles", "portraits", "My World", "wikimatica/__pycache__"):
    (mix / folder).mkdir(parents=True)
for name, body in {
        "wikimatica/__init__.py": "x", "wikimatica/themes/parchment.json": "{}",
        "wikimatica/profiles/max.json": "{}",
        "themes/my-own.json": "{}", "profiles/my-own.json": "{}",
        "portraits/1.png": "p", "wikimatica/__pycache__/a.pyc": "c",
        "wikimatica-next.db": "db", "wikimatica-next.db-wal": "wal",
        "wikimatica-next.db-shm": "shm", "wikimatica.db-wal": "wal",
        "wikimatica.log": "l", "wikimatica.log.1": "l",
        "google_credentials.json": "SECRET", "projects.json": "[]",
        "active_project.txt": "x", "local_servers.pids.json": "[]",
        "last-run-crash.txt": "x", "packages-before-update.txt": "x",
        "My World/wikimatica-project.json": "{}",
        "My World/notes.txt": "the author's"}.items():
    (mix / name).write_text(body)
got = u.tracked_files(mix)
assert got == ["wikimatica/__init__.py", "wikimatica/profiles/max.json",
               "wikimatica/themes/parchment.json"], got
print("bundled themes ship; the author's themes, profiles, sign-in, project "
      "folders and every database side file do not OK")

# An install with no manifest deletes NOTHING, whatever the release drops.
fresh = TMP / "nomanifest"
(fresh / "wikimatica").mkdir(parents=True)
(fresh / "wikimatica" / "legacy.py").write_text("# predates manifests")
plan2 = u.plan_apply(staged, "9.9.9", root=fresh)
assert plan2["delete"] == [], "no manifest means copy-only"
assert plan2["had_manifest"] is False, "and the UI is told to say so"
u.swap(plan2, root=fresh)
assert (fresh / "wikimatica" / "legacy.py").is_file()
print("an install with no manifest deletes nothing at all OK")

# --- code snapshot and rollback -------------------------------------------
zip_path = u.snapshot_code(install, "9.9.9")
(install / "run.py").write_text("# broken by a bad update")
u.restore_code(zip_path, install)
assert (install / "run.py").read_text() == "# run, newer", "rollback works"
assert (install / "manuscripts" / "Aeldra" / "chapter-1.docx").read_text() \
    == "MY NOVEL", "and rollback does not touch user files either"
print("a code snapshot restores the tree and spares user files OK")

# --- refusals -------------------------------------------------------------
clone = TMP / "clone"
(clone / ".git").mkdir(parents=True)
why = u.refusal(clone)
assert why and "git" in why.lower(), "a checkout must be refused"
assert u.refusal(TMP / "install") == "", "a plain install is allowed"
print("a git checkout is refused, an archive install is not OK")

# --- the staged suite cannot reach the live database ----------------------
# Structural, not a promise: DB_PATH resolves from the tree the code lives
# in, so a suite run inside staging points at a database that does not exist.
probe = TMP / "probe"
(probe / "tests").mkdir(parents=True)
(probe / "tests" / "run_all.py").write_text(
    "import os, sys\n"
    "print('staged flag:', os.environ.get('WIKIMATICA_STAGED_TEST'))\n"
    "sys.exit(0 if os.environ.get('WIKIMATICA_STAGED_TEST') == '1' else 3)\n")
res = u.prove(probe, timeout=60)
assert res["ok"], res["output"]
assert "staged flag: 1" in res["output"], "the guard env var is set"
print("a staged suite runs in its own tree with the guard set OK")

(probe / "tests" / "run_all.py").write_text("import sys; sys.exit(1)")
res = u.prove(probe, timeout=60)
assert not res["ok"], "a failing suite must abort the update"
print("a release that fails its own tests is refused OK")


# --- the pages a person actually clicks -----------------------------------
# The app is imported LAST and only now, because importing it takes a
# database backup; DB_PATH was redirected at the top of this file, so that
# copy lands in the temp tree rather than the developer's backups folder.
from fastapi.testclient import TestClient
from wikimatica.app import app

client = TestClient(app)
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Aeldra')")
con.commit()
flat = lambda t: " ".join(t.split())            # noqa: E731

# A CHECKOUT AND AN INSTALLED COPY ARE BOTH SIMULATED. These assertions used
# to ask the real tree, so they held in the developer's repository and failed
# in every installed copy - which is where the updater runs this file. Found
# 2026-12-25 by running 0.3.0's updater against 1.0.0.
from unittest.mock import patch

AS_CHECKOUT = patch.object(u, "refusal", return_value=u.refusal(clone))
AS_INSTALL = patch.object(u, "refusal", return_value="")

with AS_CHECKOUT:
    page = flat(client.get("/settings").text)
assert "Updates" in page and "once a day" in page,     "the card must say plainly that the app talks to GitHub"
assert "no identifier" in page, "and what the request does not carry"
assert "git checkout" in page,     "on a developer's checkout the card says it updates with git instead"
with AS_INSTALL:
    assert "git checkout" not in flat(client.get("/settings").text), \
        "an installed copy is not told to use git"

# Derived from the installed version rather than written down, so a version
# bump does not turn this file into a chore. NEXT is one MINOR ahead (which
# the majorish rule banners on); PATCH is one patch ahead (which it must not).
_MAJ, _MIN, _PAT = u.parse_version(u.__version__)
NEXT = f"{_MAJ}.{_MIN + 1}.0"
PATCH = f"{_MAJ}.{_MIN}.{_PAT + 1}"
NOTABLE = {"latest": NEXT, "priority": "normal", "notes": "Lots of things.",
           "checked_at": 1756400000, "url": "https://x/rel", "assets": {},
           "error": ""}
u.save_state(con, NOTABLE)
con.commit()
assert f"{NEXT} is available" in flat(client.get("/settings").text)
assert "Lots of things" in flat(client.get("/settings").text), "notes show"
home = flat(client.get("/").text)
assert f"Wikimatica {NEXT} is available" in home,     "a minor bump banners on the Library"
# The banner compares two versions, so both have to actually be in it. This
# read "You have ." until the view was told what version it is running.
assert f"You have {u.__version__}." in home,     "the banner must name the installed version, not an empty span"
# Dismissing is not worth a page load: the click removes the banner and
# records the choice in the background.
assert "fetch(this.action" in client.get("/").text and     "return false" in client.get("/").text,     "Not now dismisses in place rather than reloading the page"
print("the Updates card and the Library banner both render OK")

client.post("/updates/dismiss", follow_redirects=False)
assert f"{NEXT} is available" not in flat(client.get("/").text),     "dismissing hides the banner"
assert f"{NEXT} is available" in flat(client.get("/settings").text),     "but never hides it from Settings, which is where you go to look"
print("dismissal hides the nag and not the fact OK")

u.save_state(con, {**NOTABLE, "latest": PATCH, "notes": ""})
con.commit()
assert f"{PATCH} is available" not in flat(client.get("/").text),     "a patch release must not nag"
assert f"{PATCH} is available" in flat(client.get("/settings").text)
print("a patch is quiet on the Library and visible in Settings OK")

client.post("/updates/settings", data={"update_channel": "all"},
            follow_redirects=False)
assert db.get_setting(con, "update_check_enabled") == "0",     "an unticked box turns the check off"
assert db.get_setting(con, "update_channel") == "all"
print("the toggle and the channel save OK")

with AS_CHECKOUT:
    r = client.post("/updates/stage", follow_redirects=False)
assert "blocked" in r.headers["location"],     "staging refuses on a git checkout, and says so as 'blocked' not 'error'"
print("staging refuses on a developer checkout OK")

# An installed copy gets past that refusal. The release in the state above
# names no signed download, so it is refused for THAT, before any request.
with AS_INSTALL:
    r = client.post("/updates/stage", follow_redirects=False)
assert "sev=error" in r.headers["location"] and \
    "signed" in r.headers["location"], r.headers["location"]
print("an installed copy is offered the download, and an unsigned release "
      "is refused OK")

print("test_updater OK")
