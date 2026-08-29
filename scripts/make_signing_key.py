"""Generate the release signing key. Run this ONCE, by hand.

    python scripts/make_signing_key.py

WHY THIS IS A SCRIPT YOU RUN AND NOT SOMETHING THAT WAS DONE FOR YOU
--------------------------------------------------------------------
Whoever generates the key has held it. A signing key should exist on exactly
one machine, in exactly one pair of hands, and the way to guarantee that is to
generate it yourself. So this script exists, ran nowhere, and Wikimatica ships
with `updater.PUBKEY_HEX = ""` until you paste your own public key in.

An empty key is not a broken state. `updater._pubkey()` refuses to install
anything without one, which is the correct behaviour for a build that has no
trusted key: it fails closed, and says so in plain words.

WHERE THE PRIVATE KEY GOES
--------------------------
Outside the repository. Not in it, not ignored inside it -- a key that lives
in an ignored file is one `git add -f` or one zip-of-the-folder away from
being published. This script writes it to your user profile by default and
prints the path.

If you lose it, you cannot sign further releases and every installed copy will
refuse the new key, because an install only trusts the key it shipped with.
Rotation has to be planned ahead: see the recipe in docs/RELEASE.md. Back this
file up somewhere that is not this machine.
"""
import os
import secrets
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wikimatica.vendor import ed25519

DEFAULT = Path.home() / ".wikimatica" / "release-signing-key.hex"


def main() -> int:
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    if dest.exists():
        print(f"A key already exists at {dest}")
        print("Refusing to overwrite it. Signing with a new key would make "
              "every installed copy reject your releases.")
        return 1

    repo = Path(__file__).resolve().parent.parent
    try:
        dest.resolve().relative_to(repo)
        print(f"{dest} is inside the repository. Choose a path outside it -- "
              "see this script's docstring for why.")
        return 1
    except ValueError:
        pass                                   # outside the repo, as it must be

    seed = secrets.token_bytes(ed25519.SEED_BYTES)
    pub = ed25519.publickey(seed)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(seed.hex(), "utf-8")
    try:
        os.chmod(dest, stat.S_IRUSR | stat.S_IWUSR)     # owner only
    except OSError:
        pass

    print(f"Private key written to {dest}")
    print("Back it up somewhere that is not this machine, and never commit it.")
    print()
    print("Now paste this line into wikimatica/updater.py, replacing the "
          "empty PUBKEY_HEX:")
    print()
    print(f'PUBKEY_HEX = "{pub.hex()}"')
    print()
    print("Commit that change. Every install from then on trusts this key, "
          "and only this key.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
