"""Dependency-free RFC 8032 Ed25519 + FIPS 202 SHA3-512 proof engine for licence bundles.

Provides real asymmetric cryptographic key generation, detached signing, and fail-closed
verification without external C toolchains while remaining byte-identical to RFC 8032.

Copyright (c) 2026 Timothy Charles Holborn. All rights reserved.
License: Attribution-NonCommercial-NoDerivatives 4.0 International (CC BY-NC-ND 4.0).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

PROOF_SCHEME = "Ed25519+SHA3-512-v1"
COMMITMENT_DOMAIN = b"HRO-LICENCE-RECEIPT-V1\x00"
TRANSCRIPT_DOMAIN = b"HRO-ED25519-SHA3-512-V1|"

# RFC 8032 Section 5.1 Curve25519 / Ed25519 parameters
_P = (1 << 255) - 19
_L = (1 << 252) + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_D2 = (2 * _D) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)

Point = tuple[int, int, int, int]
_NEUTRAL: Point = (0, 1, 1, 0)


def _recover_x(y: int, sign: int) -> int | None:
    if y < 0 or y >= _P:
        return None
    y2 = (y * y) % _P
    x2 = ((y2 - 1) * pow((_D * y2 + 1) % _P, _P - 2, _P)) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * _SQRT_M1) % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_BY = (4 * pow(5, _P - 2, _P)) % _P
_BX = _recover_x(_BY, 0)
assert _BX is not None
_BASE: Point = (_BX, _BY, 1, (_BX * _BY) % _P)


def _point_add(p: Point, q: Point) -> Point:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (t1 * _D2 * t2) % _P
    d = (z1 * 2 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_mul(scalar: int, pt: Point) -> Point:
    res = _NEUTRAL
    addend = pt
    k = scalar
    while k > 0:
        if k & 1:
            res = _point_add(res, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return res


def _point_eq(p: Point, q: Point) -> bool:
    x1, y1, z1, _ = p
    x2, y2, z2, _ = q
    return ((x1 * z2 - x2 * z1) % _P == 0) and ((y1 * z2 - y2 * z1) % _P == 0)


def _point_encode(pt: Point) -> bytes:
    x, y, z, _ = pt
    zi = pow(z, _P - 2, _P)
    xp = (x * zi) % _P
    yp = (y * zi) % _P
    raw = bytearray(yp.to_bytes(32, "little"))
    raw[31] |= (xp & 1) << 7
    return bytes(raw)


def _point_decode(enc: bytes) -> Point | None:
    if len(enc) != 32:
        return None
    y_int = int.from_bytes(enc, "little")
    sign = (y_int >> 255) & 1
    y = y_int & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, (x * y) % _P)


def generate_ed25519_keypair(seed: bytes | None = None) -> tuple[bytes, bytes]:
    """Generates an RFC 8032 Ed25519 (seed_32, public_key_32) pair."""
    if seed is None:
        env_hex = os.environ.get("LICENSE_SIGNING_SEED_HEX", "").strip()
        seed = bytes.fromhex(env_hex) if env_hex else secrets.token_bytes(32)
    if len(seed) != 32:
        raise ValueError(f"Ed25519 seed must be 32 bytes (got {len(seed)}).")
    h = hashlib.sha512(seed).digest()
    clamped = bytearray(h[:32])
    clamped[0] &= 248
    clamped[31] &= 127
    clamped[31] |= 64
    s = int.from_bytes(clamped, "little")
    pub_pt = _point_mul(s, _BASE)
    if _point_eq(_point_mul(8, pub_pt), _NEUTRAL):
        raise ValueError("Derived Ed25519 public key is small-order.")
    return seed, _point_encode(pub_pt)


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    """Computes a deterministic 64-byte RFC 8032 Ed25519 signature over message."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes.")
    h = hashlib.sha512(seed).digest()
    clamped = bytearray(h[:32])
    clamped[0] &= 248
    clamped[31] &= 127
    clamped[31] |= 64
    s = int.from_bytes(clamped, "little")
    prefix = h[32:64]
    a_enc = _point_encode(_point_mul(s, _BASE))

    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_enc = _point_encode(_point_mul(r, _BASE))
    k_ram = int.from_bytes(hashlib.sha512(r_enc + a_enc + message).digest(), "little") % _L
    s_scalar = (r + k_ram * s) % _L
    return r_enc + s_scalar.to_bytes(32, "little")


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Strict fail-closed RFC 8032 Ed25519 verification rejecting weak keys and non-canonical S."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    s_scalar = int.from_bytes(signature[32:64], "little")
    if s_scalar < 0 or s_scalar >= _L:
        return False
    a_pt = _point_decode(public_key)
    r_pt = _point_decode(signature[:32])
    if a_pt is None or r_pt is None:
        return False
    if _point_eq(_point_mul(8, a_pt), _NEUTRAL):
        return False
    k_ram = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _L
    lhs = _point_mul(s_scalar, _BASE)
    rhs = _point_add(r_pt, _point_mul(k_ram, a_pt))
    return _point_eq(lhs, rhs) and _point_eq(_point_mul(8, lhs), _point_mul(8, rhs))


def _canonical_receipt_without_proof(receipt: dict[str, Any]) -> bytes:
    filtered = {k: v for k, v in receipt.items() if k != "signature_or_proof"}
    return json.dumps(filtered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_receipt_sha3_512_commitment(receipt: dict[str, Any]) -> str:
    return hashlib.sha3_512(COMMITMENT_DOMAIN + _canonical_receipt_without_proof(receipt)).hexdigest()


def create_license_proof(
    receipt: dict[str, Any],
    signing_seed: bytes | None = None,
    purpose: str = "offer-bundle-integrity",
) -> dict[str, str]:
    """Creates a cryptographic Ed25519 + SHA3-512 proof binding all receipt fields and artifact hashes."""
    seed, pk = generate_ed25519_keypair(signing_seed)
    signer = str(receipt.get("offeree") if purpose == "offeree-acceptance" else receipt.get("offeror", ""))
    if not signer:
        raise ValueError("Receipt must identify a non-empty signer (offeror or offeree).")
    commitment_hex = compute_receipt_sha3_512_commitment(receipt)
    transcript = TRANSCRIPT_DOMAIN + purpose.encode("utf-8") + b"|" + signer.encode("utf-8") + b"|" + commitment_hex.encode("ascii")
    sig = ed25519_sign(seed, transcript)
    return {
        "scheme": PROOF_SCHEME,
        "purpose": purpose,
        "signer": signer,
        "ed25519_public_key_hex": pk.hex(),
        "public_key_sha256_fingerprint": hashlib.sha256(pk).hexdigest(),
        "sha3_512_commitment_hex": commitment_hex,
        "ed25519_signature_hex": sig.hex(),
    }


def verify_license_proof(
    receipt: dict[str, Any],
    trusted_public_key_hex: str | None = None,
    artifacts_dir: Path | None = None,
) -> bool:
    """Fail-closed verification of a receipt's SHA3-512 commitment, Ed25519 signature, and optional artifact files."""
    if not isinstance(receipt, dict):
        return False
    proof = receipt.get("signature_or_proof")
    if not isinstance(proof, dict) or proof.get("scheme") != PROOF_SCHEME:
        return False
    purpose = proof.get("purpose")
    signer = proof.get("signer")
    pk_hex = proof.get("ed25519_public_key_hex")
    fp_hex = proof.get("public_key_sha256_fingerprint")
    comm_hex = proof.get("sha3_512_commitment_hex")
    sig_hex = proof.get("ed25519_signature_hex")
    if not all(isinstance(v, str) and v for v in (purpose, signer, pk_hex, fp_hex, comm_hex, sig_hex)):
        return False

    expected_signer = receipt.get("offeree") if purpose == "offeree-acceptance" else receipt.get("offeror")
    if signer != expected_signer:
        return False
    try:
        pk_bytes = bytes.fromhex(pk_hex)
        sig_bytes = bytes.fromhex(sig_hex)
    except ValueError:
        return False
    if not hmac.compare_digest(hashlib.sha256(pk_bytes).hexdigest(), fp_hex.lower()):
        return False
    if trusted_public_key_hex is not None:
        if not hmac.compare_digest(pk_bytes.hex(), trusted_public_key_hex.strip().lower()):
            return False

    expected_commitment = compute_receipt_sha3_512_commitment(receipt)
    if not hmac.compare_digest(comm_hex.lower(), expected_commitment):
        return False

    if artifacts_dir is not None:
        artifacts = receipt.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            return False
        for item in artifacts:
            if not isinstance(item, dict):
                return False
            art_path = artifacts_dir / str(item.get("name", ""))
            if not art_path.is_file():
                return False
            actual_sha256 = hashlib.sha256(art_path.read_bytes()).hexdigest()
            if not hmac.compare_digest(actual_sha256, str(item.get("sha256", "")).lower()):
                return False

    transcript = TRANSCRIPT_DOMAIN + purpose.encode("utf-8") + b"|" + signer.encode("utf-8") + b"|" + expected_commitment.encode("ascii")
    return ed25519_verify(pk_bytes, transcript, sig_bytes)
