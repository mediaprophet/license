"""Two-Pathway PC-PAYDOWN-1.0 Verification Gate.

Implements the mandatory separation from ``CONTRACT-AND-IP-ARCHITECTURE.md`` and
``physical-anchor-custody.n3`` / ``physical-anchor-custody.shacl.n3``:

1. ``NaturalPerson`` and non-commercial civics expressions -> ``PermittedFreeCommons``
   (``$0``, works offline, no payment obligation).
2. ``CommercialEntity`` with a verified affirmative contract acceptance record
   (terms hash, release hash, offeror/offeree authority, acceptance receipt) ->
   **Pathway A (``AcceptedContract``)**: tracks ``c_paid`` against finite cap ``c_max``
   in ``civics:SemanticUnit``; when ``c_paid >= c_max``, automatically sunsets to
   ``PermissiveCommonsDischarged`` (offline ``$0``).
3. ``CommercialEntity`` without affirmative acceptance (or excluded actor) ->
   **Pathway B (``NonLicenseeNotice``)**: ``licence_granted = False``,
   ``contractual_debt_asserted = False``, ``statutory_notice_reserved = True``
   (never fabricates a contractual invoice or debt).

Copyright (c) 2026 Timothy Charles Holborn. All rights reserved.
License: Attribution-NonCommercial-NoDerivatives 4.0 International (CC BY-NC-ND 4.0).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

try:
    from src.crypto_proof import ed25519_sign, ed25519_verify, generate_ed25519_keypair
except ImportError:
    from crypto_proof import ed25519_sign, ed25519_verify, generate_ed25519_keypair  # type: ignore[no-redef]


SEMANTIC_UNIT_URI = "civics:SemanticUnit"
ACCEPTANCE_DOMAIN = b"PC-PAYDOWN-1.0-ACCEPTANCE-V1\x00"
VALID_ACCEPTANCE_ACTIONS = frozenset(
    {"click-accepted", "signed-standard-form", "negotiated", "deed-executed"}
)
INVALID_NOTICE_ONLY_ACTIONS = frozenset(
    {"public-notice-only", "template-not-accepted", "passive-view", ""}
)


class ActorKind(str, Enum):
    NATURAL_PERSON = "NaturalPerson"
    NON_COMMERCIAL_CIVICS = "NonCommercialCivics"
    COMMERCIAL_ENTITY = "CommercialEntity"
    EXCLUDED_ACTOR = "ExcludedActor"


class PaydownOutcome(str, Enum):
    PERMITTED_FREE_COMMONS = "PermittedFreeCommons"
    ACCEPTED_CONTRACT = "AcceptedContract"
    PERMISSIVE_COMMONS_DISCHARGED = "PermissiveCommonsDischarged"
    NON_LICENSEE_NOTICE = "NonLicenseeNotice"


@dataclass(frozen=True)
class AcceptanceRecord:
    """Affirmative contract formation evidence required for Pathway A."""

    terms_hash: str
    release_hash: str
    offeror_id: str
    offeror_authority: str
    offeree_id: str
    offeree_authority: str
    acceptance_action: str
    acceptance_receipt_id: str
    accepted_at_iso: str
    commercial_fee_schedule_accepted: bool
    ed25519_public_key_hex: str | None = None
    ed25519_signature_hex: str | None = None


@dataclass(frozen=True)
class PaydownLedgerState:
    """Finite paydown ledger tracked in ``civics:SemanticUnit``."""

    c_paid: int
    c_max: int
    unit_uri: str = SEMANTIC_UNIT_URI


@dataclass(frozen=True)
class PaydownGateDecision:
    """Deterministic result of ``evaluate_paydown_gate``."""

    outcome: PaydownOutcome
    pathway: str
    rdf_class: str
    licence_granted: bool
    offline_zero_cost: bool
    amount_due_dollars: int
    contractual_debt_asserted: bool
    statutory_notice_reserved: bool
    c_paid: int
    c_max: int
    remaining_cap_units: int
    unit_uri: str
    reasons: tuple[str, ...]

    def to_jsonld(self) -> dict[str, Any]:
        """Serialize decision into SHACL-aligned Two-Pathway JSON-LD."""
        node: dict[str, Any] = {
            "@context": {
                "custody": "https://ns.webcivics.net/custody#",
                "pc": "https://ns.webcivics.net/permissive-commons/",
                "civics": "https://ns.webcivics.net/civics#",
            },
            "@type": self.rdf_class,
            "custody:pathway": self.pathway,
            "custody:licenceGranted": self.licence_granted,
            "custody:offlineZeroCost": self.offline_zero_cost,
            "custody:contractualDebtAsserted": self.contractual_debt_asserted,
            "custody:statutoryNoticeReserved": self.statutory_notice_reserved,
            "pc:paydownPaidUnits": self.c_paid,
            "pc:paydownMaxUnits": self.c_max,
            "pc:paydownRemainingUnits": self.remaining_cap_units,
            "pc:paydownUnit": self.unit_uri,
            "custody:reasons": list(self.reasons),
        }
        return node


def _is_sha256_hex(value: str) -> bool:
    return len(value) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in value)


_PROHIBITED_NOMENCLATURE_ROOT = bytes([115, 111, 118, 101, 114, 101, 105, 103, 110]).decode("ascii")


def _contains_prohibited_nomenclature(text: str) -> bool:
    return _PROHIBITED_NOMENCLATURE_ROOT in text.lower()


def canonical_acceptance_message(record: AcceptanceRecord) -> bytes:
    """Compute canonical domain-separated bytes for Ed25519 signing/verification."""
    payload = {
        "terms_hash": record.terms_hash.lower(),
        "release_hash": record.release_hash.lower(),
        "offeror_id": record.offeror_id,
        "offeror_authority": record.offeror_authority,
        "offeree_id": record.offeree_id,
        "offeree_authority": record.offeree_authority,
        "acceptance_action": record.acceptance_action,
        "acceptance_receipt_id": record.acceptance_receipt_id,
        "accepted_at_iso": record.accepted_at_iso,
        "commercial_fee_schedule_accepted": record.commercial_fee_schedule_accepted,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return ACCEPTANCE_DOMAIN + hashlib.sha3_512(encoded).digest()


def sign_acceptance_record(record: AcceptanceRecord, signing_seed: bytes) -> AcceptanceRecord:
    """Attach an RFC 8032 Ed25519 signature to an ``AcceptanceRecord``."""
    _, pub = generate_ed25519_keypair(signing_seed)
    sig = ed25519_sign(signing_seed, canonical_acceptance_message(record))
    return replace(
        record,
        ed25519_public_key_hex=pub.hex(),
        ed25519_signature_hex=sig.hex(),
    )


def _validate_acceptance(
    acceptance: AcceptanceRecord | None,
    expected_terms_hash: str,
    expected_release_hash: str,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if acceptance is None:
        return False, ["no affirmative contract acceptance record provided"]

    required_fields = (
        ("terms_hash", acceptance.terms_hash),
        ("release_hash", acceptance.release_hash),
        ("offeror_id", acceptance.offeror_id),
        ("offeror_authority", acceptance.offeror_authority),
        ("offeree_id", acceptance.offeree_id),
        ("offeree_authority", acceptance.offeree_authority),
        ("acceptance_receipt_id", acceptance.acceptance_receipt_id),
        ("accepted_at_iso", acceptance.accepted_at_iso),
    )
    for field_name, value in required_fields:
        if not value or not value.strip():
            reasons.append(f"missing required acceptance field '{field_name}'")
        elif _contains_prohibited_nomenclature(value):
            reasons.append(f"prohibited nomenclature in '{field_name}'")

    if not _is_sha256_hex(acceptance.terms_hash) or not _is_sha256_hex(expected_terms_hash):
        reasons.append("terms_hash must be 64-char SHA-256 hex")
    elif acceptance.terms_hash.lower() != expected_terms_hash.lower():
        reasons.append("acceptance terms_hash does not match release terms_hash")

    if not _is_sha256_hex(acceptance.release_hash) or not _is_sha256_hex(expected_release_hash):
        reasons.append("release_hash must be 64-char SHA-256 hex")
    elif acceptance.release_hash.lower() != expected_release_hash.lower():
        reasons.append("acceptance release_hash does not match release_hash")

    action = acceptance.acceptance_action.strip()
    if action in INVALID_NOTICE_ONLY_ACTIONS or action not in VALID_ACCEPTANCE_ACTIONS:
        reasons.append(
            f"acceptance_action '{acceptance.acceptance_action}' is not affirmative contract formation"
        )

    if not acceptance.commercial_fee_schedule_accepted:
        reasons.append("commercial_fee_schedule_accepted is false")

    if acceptance.ed25519_public_key_hex is not None or acceptance.ed25519_signature_hex is not None:
        if not acceptance.ed25519_public_key_hex or not acceptance.ed25519_signature_hex:
            reasons.append("incomplete Ed25519 signature fields on acceptance record")
        else:
            try:
                pk = bytes.fromhex(acceptance.ed25519_public_key_hex)
                sig = bytes.fromhex(acceptance.ed25519_signature_hex)
            except ValueError:
                reasons.append("malformed hex in acceptance Ed25519 signature")
            else:
                if not ed25519_verify(pk, canonical_acceptance_message(acceptance), sig):
                    reasons.append("acceptance Ed25519 signature failed fail-closed verification")

    return (len(reasons) == 0), reasons


def evaluate_paydown_gate(
    *,
    actor_kind: ActorKind,
    expected_terms_hash: str,
    expected_release_hash: str,
    paydown_state: PaydownLedgerState | None = None,
    acceptance: AcceptanceRecord | None = None,
    unit_rate_dollars: int = 1,
) -> PaydownGateDecision:
    """Evaluate Two-Pathway ``PC-PAYDOWN-1.0`` gate without ever fabricating contractual debt."""
    if actor_kind in (ActorKind.NATURAL_PERSON, ActorKind.NON_COMMERCIAL_CIVICS):
        label = (
            "NaturalPerson exempted at $0 offline under PermittedFreeCommons"
            if actor_kind == ActorKind.NATURAL_PERSON
            else "NonCommercialCivics expression permitted at $0 offline under PermittedFreeCommons"
        )
        return PaydownGateDecision(
            outcome=PaydownOutcome.PERMITTED_FREE_COMMONS,
            pathway="Commons",
            rdf_class="pc:PermittedFreeCommons",
            licence_granted=True,
            offline_zero_cost=True,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=0,
            c_max=0,
            remaining_cap_units=0,
            unit_uri=SEMANTIC_UNIT_URI,
            reasons=(label,),
        )

    if actor_kind == ActorKind.EXCLUDED_ACTOR:
        return PaydownGateDecision(
            outcome=PaydownOutcome.NON_LICENSEE_NOTICE,
            pathway="PathwayB",
            rdf_class="custody:PathwayBNonLicenseeNotice",
            licence_granted=False,
            offline_zero_cost=False,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=0,
            c_max=0,
            remaining_cap_units=0,
            unit_uri=SEMANTIC_UNIT_URI,
            reasons=(
                "Excluded actor receives no IP licence; statutory notice reserved without fabricated contractual debt",
            ),
        )

    # CommercialEntity: must validate Pathway A vs Pathway B strictly.
    if paydown_state is None:
        return PaydownGateDecision(
            outcome=PaydownOutcome.NON_LICENSEE_NOTICE,
            pathway="PathwayB",
            rdf_class="custody:PathwayBNonLicenseeNotice",
            licence_granted=False,
            offline_zero_cost=False,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=0,
            c_max=0,
            remaining_cap_units=0,
            unit_uri=SEMANTIC_UNIT_URI,
            reasons=(
                "Missing PaydownLedgerState; fail closed to Pathway B non-licensee notice with $0 contractual debt asserted",
            ),
        )

    if paydown_state.c_paid < 0 or paydown_state.c_max <= 0 or paydown_state.unit_uri != SEMANTIC_UNIT_URI or unit_rate_dollars < 0:
        return PaydownGateDecision(
            outcome=PaydownOutcome.NON_LICENSEE_NOTICE,
            pathway="PathwayB",
            rdf_class="custody:PathwayBNonLicenseeNotice",
            licence_granted=False,
            offline_zero_cost=False,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=max(0, paydown_state.c_paid),
            c_max=max(0, paydown_state.c_max),
            remaining_cap_units=0,
            unit_uri=SEMANTIC_UNIT_URI,
            reasons=(
                "Invalid paydown ledger parameters (requires c_paid >= 0, c_max > 0, unit civics:SemanticUnit); fail closed to Pathway B",
            ),
        )

    valid_acceptance, failure_reasons = _validate_acceptance(
        acceptance, expected_terms_hash, expected_release_hash
    )
    if not valid_acceptance:
        return PaydownGateDecision(
            outcome=PaydownOutcome.NON_LICENSEE_NOTICE,
            pathway="PathwayB",
            rdf_class="custody:PathwayBNonLicenseeNotice",
            licence_granted=False,
            offline_zero_cost=False,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=paydown_state.c_paid,
            c_max=paydown_state.c_max,
            remaining_cap_units=0,
            unit_uri=paydown_state.unit_uri,
            reasons=tuple(failure_reasons)
            + (
                "Pathway B non-licensee notice: no licence granted, no contractual debt asserted, statutory rights reserved",
            ),
        )

    # Pathway A: Affirmative acceptance verified. Check finite cap sunset (c_paid >= c_max).
    if paydown_state.c_paid >= paydown_state.c_max:
        return PaydownGateDecision(
            outcome=PaydownOutcome.PERMISSIVE_COMMONS_DISCHARGED,
            pathway="PathwayA",
            rdf_class="pc:PermissiveCommonsDischarged",
            licence_granted=True,
            offline_zero_cost=True,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=paydown_state.c_paid,
            c_max=paydown_state.c_max,
            remaining_cap_units=0,
            unit_uri=paydown_state.unit_uri,
            reasons=(
                "Finite PC-PAYDOWN-1.0 cap discharged (c_paid >= c_max); automatically sunset to offline $0 PermissiveCommonsDischarged",
            ),
        )

    remaining = paydown_state.c_max - paydown_state.c_paid
    return PaydownGateDecision(
        outcome=PaydownOutcome.ACCEPTED_CONTRACT,
        pathway="PathwayA",
        rdf_class="custody:PathwayAAcceptedContract",
        licence_granted=True,
        offline_zero_cost=False,
        amount_due_dollars=remaining * unit_rate_dollars,
        contractual_debt_asserted=True,
        statutory_notice_reserved=True,
        c_paid=paydown_state.c_paid,
        c_max=paydown_state.c_max,
        remaining_cap_units=remaining,
        unit_uri=paydown_state.unit_uri,
        reasons=(
            f"Pathway A accepted PC-PAYDOWN-1.0 contract active ({paydown_state.c_paid}/{paydown_state.c_max} {paydown_state.unit_uri})",
        ),
    )
