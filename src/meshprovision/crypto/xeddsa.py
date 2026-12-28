"""XEdDSA signature verification: who signed this, by their X25519 public key.

A Meshtastic node has one key pair, an X25519 one, made for key exchange.
XEdDSA (the Signal specification) lets the same key sign: the signature is
an ordinary Ed25519 one, under the Edwards form of the X25519 public key.
So checking it needs only that conversion and ``cryptography``'s Ed25519.

Verification only, with public keys: nothing here signs, and nothing takes
a private key.
"""

from __future__ import annotations

from typing import Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from meshprovision.crypto.keys import X25519_KEY_SIZE
from meshprovision.crypto.weakkeys import canonical_public_u, is_small_order

__all__ = ["SIGNATURE_SIZE", "verify_xeddsa"]

SIGNATURE_SIZE: Final[int] = 64
"""Byte length of an XEdDSA signature."""

_FIELD_PRIME: Final[int] = 2**255 - 19
"""The field both curves are defined over."""


def _edwards_public(public: bytes) -> bytes | None:
    """Convert an X25519 public key to its Ed25519 form, of sign bit 0.

    Args:
        public: The raw X25519 public key.

    Returns:
        The Ed25519 public key, or ``None`` for a value that is no usable
        X25519 key: a wrong length, a non-canonical number, or a point of
        small order, for which anyone can make a signature.
    """
    if len(public) != X25519_KEY_SIZE or is_small_order(public):
        return None
    u = int.from_bytes(canonical_public_u(public), "little")
    if u >= _FIELD_PRIME:
        return None
    y = (u - 1) * pow(u + 1, -1, _FIELD_PRIME) % _FIELD_PRIME
    return y.to_bytes(X25519_KEY_SIZE, "little")


def verify_xeddsa(public: bytes, message: bytes, signature: bytes) -> bool:
    """Check whether the holder of an X25519 key signed a message.

    Args:
        public: The raw X25519 public key.
        message: The signed bytes.
        signature: The signature.

    Returns:
        ``True`` if the signature is valid. ``False`` for any other, also
        when a value is malformed or the key is of small order.
    """
    edwards = _edwards_public(public)
    if edwards is None:
        return False
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(edwards).verify(signature, message)
    except (InvalidSignature, ValueError):
        return False
    return True
