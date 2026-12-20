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


# ---------------------------------------------------------------------------
# v1.9 ODRL + CommonsObligation + qinst:SemanticInstrument Policy Bindings
# ---------------------------------------------------------------------------

MAX_COMMONS_ROI_PERCENT = 20

HIGH_MATURITY_TIERS = frozenset(
    {
        "M2",
        "M3",
        "qprod:M2_PhysicsAndPhenomenonCoupled",
        "qprod:M3_SpecialistAndCommunityAttestedBenchmark",
        "https://ns.civics.au/qualiadb/production#M2_PhysicsAndPhenomenonCoupled",
        "https://ns.civics.au/qualiadb/production#M3_SpecialistAndCommunityAttestedBenchmark",
    }
)

VALID_MATURITY_TIERS = frozenset(
    {
        "M0",
        "M1",
        "M2",
        "M3",
        "qprod:M0_AgentSeededProvisionalSketch",
        "qprod:M1_StructurallyAndCohortParameterized",
        "qprod:M2_PhysicsAndPhenomenonCoupled",
        "qprod:M3_SpecialistAndCommunityAttestedBenchmark",
        "https://ns.civics.au/qualiadb/production#M0_AgentSeededProvisionalSketch",
        "https://ns.civics.au/qualiadb/production#M1_StructurallyAndCohortParameterized",
        "https://ns.civics.au/qualiadb/production#M2_PhysicsAndPhenomenonCoupled",
        "https://ns.civics.au/qualiadb/production#M3_SpecialistAndCommunityAttestedBenchmark",
    }
)


def _contains_owl_same_as(text: str) -> bool:
    low = text.lower()
    return "owl:sameas" in low or "owl#sameas" in low


@dataclass(frozen=True)
class CommonsObligationBinding:
    """Parity binding for ``qualiaDB`` ``CommonsObligation`` + ``PC-PAYDOWN-1.0``."""

    licence_class: str = "PC-PAYDOWN-1.0"
    production_cost_cents: int = 0
    roi_cap_percent: int = 0
    accumulated_pool_cents: int = 0
    transaction_cost_per_mib_cents: int = 0
    perpetual_fees_prohibited: bool = True

    def total_capped_cost_cents(self) -> int:
        if self.production_cost_cents <= 0:
            return 0
        roi = min(max(0, self.roi_cap_percent), MAX_COMMONS_ROI_PERCENT)
        margin = (self.production_cost_cents * roi) // 100
        return self.production_cost_cents + margin

    def is_discharged(self) -> bool:
        if self.production_cost_cents <= 0:
            return True
        return self.accumulated_pool_cents >= self.total_capped_cost_cents()

    def outstanding_obligation_cents(self) -> int:
        total = self.total_capped_cost_cents()
        return max(0, total - max(0, self.accumulated_pool_cents))

    def to_paydown_ledger_state(self) -> PaydownLedgerState:
        """Project capped cents obligation into a ``PaydownLedgerState``."""
        total = self.total_capped_cost_cents()
        c_max = total if total > 0 else 1
        c_paid = max(0, self.accumulated_pool_cents) if total > 0 else 1
        return PaydownLedgerState(c_paid=c_paid, c_max=c_max, unit_uri=SEMANTIC_UNIT_URI)


@dataclass(frozen=True)
class SemanticInstrumentPolicyBinding:
    """ODRL policy binding for ``qinst:SemanticInstrument`` (specializing ``si:SemanticInstrument``)."""

    instrument_uri: str
    policy_uri: str
    attributed_to: str
    governs_trait_or_phenomenon: str
    commons_obligation: CommonsObligationBinding
    maturity_tier: str = "M2"
    attested_solely_by_probabilistic_agent: bool = False
    uses_legacy_hex_color_fallback: bool = False
    actor_relation_predicates: tuple[str, ...] = ()
    asserts_owl_same_as_person: bool = False


@dataclass(frozen=True)
class SemanticInstrumentPolicyDecision:
    """Fail-closed evaluation verdict combining v1.9 guardrails and PC-PAYDOWN-1.0."""

    permitted: bool
    paydown_decision: PaydownGateDecision
    commons_discharged: bool
    guardrail_violations: tuple[str, ...]
    instrument_uri: str
    policy_uri: str


def _check_semantic_instrument_guardrails(
    binding: SemanticInstrumentPolicyBinding,
) -> list[str]:
    violations: list[str] = []

    for label, value in (
        ("instrument_uri", binding.instrument_uri),
        ("policy_uri", binding.policy_uri),
        ("attributed_to", binding.attributed_to),
        ("governs_trait_or_phenomenon", binding.governs_trait_or_phenomenon),
    ):
        if not value or not value.strip():
            violations.append(f"missing required qinst:SemanticInstrument field '{label}'")
        elif _contains_prohibited_nomenclature(value):
            violations.append(f"prohibited nomenclature in '{label}'")
        elif _contains_owl_same_as(value):
            violations.append(f"owl:sameAs person capture prohibited in '{label}'")

    if binding.asserts_owl_same_as_person or any(
        _contains_owl_same_as(pred) for pred in binding.actor_relation_predicates
    ):
        violations.append("owl:sameAs person capture is prohibited in policy/actor metadata")

    if not binding.commons_obligation.perpetual_fees_prohibited:
        violations.append("perpetual_fees_prohibited must be True under PC-PAYDOWN-1.0")

    if binding.commons_obligation.production_cost_cents < 0 or binding.commons_obligation.accumulated_pool_cents < 0:
        violations.append("CommonsObligation cost and accumulated pool cents must be non-negative")

    if binding.maturity_tier not in VALID_MATURITY_TIERS:
        violations.append(f"unrecognized qprod:CommonsMaturityTier '{binding.maturity_tier}'")

    if binding.maturity_tier in HIGH_MATURITY_TIERS:
        if binding.attested_solely_by_probabilistic_agent:
            violations.append(
                "probabilistic AI self-attestation of M2/M3 maturity tiers is prohibited"
            )
        if binding.uses_legacy_hex_color_fallback:
            violations.append(
                "M2/M3 maturity tiers prohibit legacy HEX color fallback (require .emf wave-matter profiles)"
            )

    return violations


def evaluate_semantic_instrument_policy(
    *,
    binding: SemanticInstrumentPolicyBinding,
    actor_kind: ActorKind,
    expected_terms_hash: str,
    expected_release_hash: str,
    acceptance: AcceptanceRecord | None = None,
    unit_rate_dollars: int = 1,
) -> SemanticInstrumentPolicyDecision:
    """Evaluate a ``qinst:SemanticInstrument`` ODRL + ``CommonsObligation`` policy fail-closed."""
    violations = _check_semantic_instrument_guardrails(binding)
    discharged = binding.commons_obligation.is_discharged()

    if violations:
        blocked = PaydownGateDecision(
            outcome=PaydownOutcome.NON_LICENSEE_NOTICE,
            pathway="PathwayB",
            rdf_class="custody:PathwayBNonLicenseeNotice",
            licence_granted=False,
            offline_zero_cost=False,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=max(0, binding.commons_obligation.accumulated_pool_cents),
            c_max=binding.commons_obligation.total_capped_cost_cents(),
            remaining_cap_units=binding.commons_obligation.outstanding_obligation_cents(),
            unit_uri=SEMANTIC_UNIT_URI,
            reasons=tuple(violations),
        )
        return SemanticInstrumentPolicyDecision(
            permitted=False,
            paydown_decision=blocked,
            commons_discharged=discharged,
            guardrail_violations=tuple(violations),
            instrument_uri=binding.instrument_uri,
            policy_uri=binding.policy_uri,
        )

    # Discharged CommonsObligation automatically sunsets to offline $0 PermissiveCommonsDischarged.
    if discharged and actor_kind == ActorKind.COMMERCIAL_ENTITY:
        discharged_decision = PaydownGateDecision(
            outcome=PaydownOutcome.PERMISSIVE_COMMONS_DISCHARGED,
            pathway="PathwayA",
            rdf_class="pc:PermissiveCommonsDischarged",
            licence_granted=True,
            offline_zero_cost=True,
            amount_due_dollars=0,
            contractual_debt_asserted=False,
            statutory_notice_reserved=True,
            c_paid=binding.commons_obligation.accumulated_pool_cents,
            c_max=binding.commons_obligation.total_capped_cost_cents(),
            remaining_cap_units=0,
            unit_uri=SEMANTIC_UNIT_URI,
            reasons=(
                "CommonsObligation discharged (accumulated_pool_cents >= capped production cost); sunset to offline $0 PermissiveCommonsDischarged",
            ),
        )
        return SemanticInstrumentPolicyDecision(
            permitted=True,
            paydown_decision=discharged_decision,
            commons_discharged=True,
            guardrail_violations=(),
            instrument_uri=binding.instrument_uri,
            policy_uri=binding.policy_uri,
        )

    ledger = binding.commons_obligation.to_paydown_ledger_state()
    gate_decision = evaluate_paydown_gate(
        actor_kind=actor_kind,
        expected_terms_hash=expected_terms_hash,
        expected_release_hash=expected_release_hash,
        paydown_state=ledger,
        acceptance=acceptance,
        unit_rate_dollars=unit_rate_dollars,
    )
    return SemanticInstrumentPolicyDecision(
        permitted=gate_decision.licence_granted,
        paydown_decision=gate_decision,
        commons_discharged=discharged or gate_decision.outcome == PaydownOutcome.PERMISSIVE_COMMONS_DISCHARGED,
        guardrail_violations=(),
        instrument_uri=binding.instrument_uri,
        policy_uri=binding.policy_uri,
    )


def to_odrl_jsonld(
    binding: SemanticInstrumentPolicyBinding,
    decision: SemanticInstrumentPolicyDecision,
) -> dict[str, Any]:
    """Serialize a ``qinst:SemanticInstrument`` + ``CommonsObligation`` ODRL policy to JSON-LD."""
    ob = binding.commons_obligation
    return {
        "@context": {
            "odrl": "http://www.w3.org/ns/odrl/2/",
            "prov": "http://www.w3.org/ns/prov#",
            "pc": "https://ns.webcivics.net/permissive-commons/",
            "si": "https://ns.webizen.org/semantic-instrument/",
            "custody": "https://ns.webcivics.net/custody#",
            "qinst": "https://ns.civics.au/qualiadb/semantic-instruments#",
            "qprod": "https://ns.civics.au/qualiadb/production#",
            "qdb": "https://ns.civics.au/qualiadb/core#",
        },
        "@id": binding.instrument_uri,
        "@type": ["qinst:SemanticInstrument", "si:SemanticInstrument"],
        "prov:wasAttributedTo": binding.attributed_to,
        "qinst:governsTraitOrPhenomenon": binding.governs_trait_or_phenomenon,
        "qprod:commonsMaturityTier": binding.maturity_tier,
        "qprod:attestedSolelyByProbabilisticAgent": binding.attested_solely_by_probabilistic_agent,
        "qdb:usesLegacyHexColorFallback": binding.uses_legacy_hex_color_fallback,
        "odrl:hasPolicy": {
            "@id": binding.policy_uri,
            "@type": ["odrl:Policy", decision.paydown_decision.rdf_class],
            "pc:licenceClass": "SocialPermissiveCommons" if decision.commons_discharged else ob.licence_class,
            "pc:productionCostCents": ob.production_cost_cents,
            "pc:roiCapPercent": min(max(0, ob.roi_cap_percent), MAX_COMMONS_ROI_PERCENT),
            "pc:accumulatedPoolCents": ob.accumulated_pool_cents,
            "pc:transactionCostPerMibCents": ob.transaction_cost_per_mib_cents,
            "pc:perpetualFeesProhibited": ob.perpetual_fees_prohibited,
            "pc:commonsDischarged": decision.commons_discharged,
            "custody:licenceGranted": decision.paydown_decision.licence_granted,
            "custody:offlineZeroCost": decision.paydown_decision.offline_zero_cost,
            "custody:contractualDebtAsserted": decision.paydown_decision.contractual_debt_asserted,
            "custody:reasons": list(decision.paydown_decision.reasons),
        },
    }

