"""Sign a release archive.

    git archive --format=zip --prefix= v0.3.0 -o wikimatica-0.3.0.zip
    python scripts/sign_release.py wikimatica-0.3.0.zip

Writes `wikimatica-0.3.0.zip.sig`. Upload BOTH to the GitHub release: an
install refuses a release that has the zip but not the signature, which is
also the honest answer for anyone sitting on a version that predates signing.

`git archive` rather than GitHub's auto-generated archive, for two reasons:
the zip then contains exactly the tracked tree (which is exactly the manifest
the updater needs, so it comes free), and the bytes are ours and stable --
GitHub does not promise its generated tarballs are byte-identical over time,
which would make a signature over one of them a liability.

The private key is read from ~/.wikimatica/release-signing-key.hex, or from
the path given as the second argument. It is never read from inside the repo.

`--rotating` signs with a key that does not match `updater.PUBKEY_HEX`. It is
for one release only, the one that hands installed copies a new key; see
"Rotating the signing key" in docs/RELEASE.md.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wikimatica.vendor import ed25519
from wikimatica import updater

DEFAULT_KEY = Path.home() / ".wikimatica" / "release-signing-key.hex"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    # `--rotating` anywhere: the one release that is signed with the OLD key
    # while the app already carries the NEW one (docs/RELEASE.md, "Rotating
    # the signing key"). Without it a mismatch is refused, as it always was.
    rotating = "--rotating" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--rotating"]
    if not args:
        print(__doc__)
        return 2
    archive = Path(args[0])
    key_path = Path(args[1]) if len(args) > 1 else DEFAULT_KEY

    if not archive.is_file():
        print(f"No such archive: {archive}")
        return 1
    if not key_path.is_file():
        print(f"No signing key at {key_path}")
        print("Run: python scripts/make_signing_key.py")
        return 1

    seed = bytes.fromhex(key_path.read_text("utf-8").strip())
    pub = ed25519.publickey(seed)

    # Catch the wrong key BEFORE writing a signature nobody can verify. An
    # install only trusts the key compiled into it, so signing with anything
    # else produces a release every existing copy will reject -- and it would
    # look like a tampered download rather than a mistake at this end.
    trusted = (updater.PUBKEY_HEX or "").strip().lower()
    if trusted and pub.hex() != trusted and rotating:
        print("ROTATING: signing with a key that is NOT the one in "
              "wikimatica/updater.py.")
        print("Installed copies verify this release with the key they "
              "already trust, and trust the new one from then on.")
    elif trusted and pub.hex() != trusted:
        print("This key does not match PUBKEY_HEX in wikimatica/updater.py.")
        print(f"  key here:  {pub.hex()}")
        print(f"  app trusts: {trusted}")
        print("Signing anyway would produce a release that every installed "
              "copy refuses. If you are rotating keys, follow the recipe in "
              "docs/RELEASE.md -- the new key must ship inside a release "
              "signed by the old one.")
        return 1
    if not trusted:
        print("Note: updater.PUBKEY_HEX is empty, so nothing can verify this "
              "yet. Paste the public key in and commit it before releasing.")

    blob = archive.read_bytes()
    sig = ed25519.signature(blob, seed, pub)
    ed25519.checkvalid(sig, blob, pub)          # never ship an unverified sig

    out = archive.with_suffix(archive.suffix + ".sig")
    out.write_bytes(sig)
    print(f"Signed {archive.name} ({len(blob)} bytes)")
    print(f"Wrote  {out.name}")
    print("Upload both files to the GitHub release.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
