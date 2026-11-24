"""ECDSA P-256 signature of a model image, stored as a 64-byte trailer (raw r || s)."""
import struct
from typing import Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature, encode_dss_signature,
)

from .image_format import HEADER, SIGNATURE_SIZE

_ALGORITHM = ec.ECDSA(hashes.SHA256())


def generate_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def private_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def public_pem(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def load_private_key(pem: bytes) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("The signing key must be an ECDSA P-256 private key")
    return key


def load_public_key(pem: bytes) -> ec.EllipticCurvePublicKey:
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("The verification key must be an ECDSA P-256 public key")
    return key


def split_signature(image: bytes) -> Tuple[bytes, Optional[bytes]]:
    """Image bytes and the signature trailer (None when the image is unsigned)."""
    (size,) = struct.unpack_from("<I", image, 8)
    if len(image) < HEADER.size or len(image) not in (size, size + SIGNATURE_SIZE):
        raise ValueError(f"Image size field {size} does not match {len(image)} bytes")
    return image[:size], (image[size:] or None)


def sign_image(image: bytes, key: ec.EllipticCurvePrivateKey) -> bytes:
    body, signature = split_signature(image)
    if signature is not None:
        raise ValueError("The image is already signed")
    r, s = decode_dss_signature(key.sign(body, _ALGORITHM))
    return body + r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify_image(image: bytes, key: ec.EllipticCurvePublicKey) -> bool:
    """True only for a signed image whose signature matches ``key``."""
    body, signature = split_signature(image)
    if signature is None:
        return False
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    try:
        key.verify(encode_dss_signature(r, s), body, _ALGORITHM)
    except InvalidSignature:
        return False
    return True
