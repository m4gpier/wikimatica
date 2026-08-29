"""Ed25519, the public-domain reference implementation, vendored.

WHY THIS IS HERE AND NOT A DEPENDENCY
-------------------------------------
The updater verifies a signature over code it is about to execute, so the
verification cannot be optional and cannot be skipped. But `cryptography` and
`PyNaCl` are compiled wheels, and this project's requirements.txt is six pure
lines that install on a writer's laptop without a toolchain. One verify per
update does not earn that weight. `scripts/sign_release.py` imports this same
file to sign, so the release machine needs nothing installed either.

DO NOT REUSE THIS FOR ANYTHING ELSE
-----------------------------------
It is the reference implementation: correct, and deliberately simple rather
than fast or hardened. It is NOT constant-time and leaks timing information
about the secret scalar. That is fine for the two things this app does with
it — verifying one public signature, and signing on a trusted machine that
holds the key anyway — and is NOT fine for anything where an attacker can
time repeated operations against a secret. If you need that, take the
dependency.

Source: the Ed25519 reference code released into the public domain by Daniel
J. Bernstein et al. (http://ed25519.cr.yp.to/software.html), transcribed to
Python 3. Two changes from the reference, both mechanical:

  * `expmod` is Python's built-in three-argument `pow`, which is the same
    operation in C rather than a 255-deep Python recursion.
  * `scalarmult` is iterative for the same reason. The reference version
    recurses once per bit, and nesting that inside `inv` came within a few
    frames of the default recursion limit.

Neither changes a result; both are covered by the round-trip and
known-answer tests in tests/test_updater.py.
"""
import hashlib

__all__ = ["publickey", "signature", "checkvalid", "SignatureError",
           "SEED_BYTES", "PUBKEY_BYTES", "SIG_BYTES"]

b = 256
q = 2 ** 255 - 19
ell = 2 ** 252 + 27742317777372353535851937790883648493

SEED_BYTES = 32
PUBKEY_BYTES = 32
SIG_BYTES = 64


class SignatureError(Exception):
    """Verification failed. Raised for every reason, so callers cannot
    accidentally treat 'malformed' as different from 'forged'."""


def _sha512(m: bytes) -> bytes:
    return hashlib.sha512(m).digest()


def _inv(x):
    return pow(x, q - 2, q)


d = -121665 * _inv(121666) % q
I = pow(2, (q - 1) // 4, q)


def _xrecover(y):
    xx = (y * y - 1) * _inv(d * y * y + 1)
    x = pow(xx, (q + 3) // 8, q)
    if (x * x - xx) % q != 0:
        x = (x * I) % q
    if x % 2 != 0:
        x = q - x
    return x


By = 4 * _inv(5)
Bx = _xrecover(By)
B = (Bx % q, By % q)


def _edwards(P, Q):
    x1, y1 = P
    x2, y2 = Q
    k = d * x1 * x2 * y1 * y2
    x3 = (x1 * y2 + x2 * y1) * _inv(1 + k)
    y3 = (y1 * y2 + x1 * x2) * _inv(1 - k)
    return (x3 % q, y3 % q)


def _scalarmult(P, e):
    # Double-and-add, low bit first. The reference recurses per bit; this is
    # the same sequence of doublings and additions without the stack depth.
    Q = (0, 1)
    while e > 0:
        if e & 1:
            Q = _edwards(Q, P)
        P = _edwards(P, P)
        e >>= 1
    return Q


def _bit(h, i):
    return (h[i // 8] >> (i % 8)) & 1


def _encodeint(y):
    return y.to_bytes(32, "little")


def _encodepoint(P):
    x, y = P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _secret_scalar(h):
    return 2 ** (b - 2) + sum(2 ** i * _bit(h, i) for i in range(3, b - 2))


def _hint(m):
    h = _sha512(m)
    return int.from_bytes(h, "little")


def publickey(seed: bytes) -> bytes:
    """32-byte public key from a 32-byte seed (the private key)."""
    if len(seed) != SEED_BYTES:
        raise ValueError(f"seed must be {SEED_BYTES} bytes, got {len(seed)}")
    return _encodepoint(_scalarmult(B, _secret_scalar(_sha512(seed))))


def signature(m: bytes, seed: bytes, pk: bytes) -> bytes:
    """64-byte signature over `m`."""
    h = _sha512(seed)
    a = _secret_scalar(h)
    r = _hint(h[32:64] + m)
    R = _scalarmult(B, r)
    S = (r + _hint(_encodepoint(R) + pk + m) * a) % ell
    return _encodepoint(R) + _encodeint(S)


def _isoncurve(P):
    x, y = P
    return (-x * x + y * y - 1 - d * x * x * y * y) % q == 0


def _decodepoint(s):
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    x = _xrecover(y)
    if x & 1 != _bit(s, b - 1):
        x = q - x
    P = (x, y)
    if not _isoncurve(P):
        raise SignatureError("point is not on the curve")
    return P


def checkvalid(sig: bytes, m: bytes, pk: bytes) -> None:
    """Return None if `sig` is a valid signature over `m` by `pk`.

    RAISES on every failure and returns nothing on success, so a caller
    cannot get this backwards by ignoring a return value. A verifier that
    fails open is worse than no verifier at all.
    """
    if len(sig) != SIG_BYTES:
        raise SignatureError(
            f"signature must be {SIG_BYTES} bytes, got {len(sig)}")
    if len(pk) != PUBKEY_BYTES:
        raise SignatureError(
            f"public key must be {PUBKEY_BYTES} bytes, got {len(pk)}")
    R = _decodepoint(sig[:32])
    A = _decodepoint(pk)
    S = int.from_bytes(sig[32:64], "little")
    if S >= ell:
        raise SignatureError("signature scalar is out of range")
    h = _hint(_encodepoint(R) + pk + m)
    if _scalarmult(B, S) != _edwards(R, _scalarmult(A, h)):
        raise SignatureError("signature does not verify")
