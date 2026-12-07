from __future__ import annotations

import hashlib
import unittest

from src.paydown_gate import (
    SEMANTIC_UNIT_URI,
    AcceptanceRecord,
    ActorKind,
    PaydownLedgerState,
    PaydownOutcome,
    evaluate_paydown_gate,
    sign_acceptance_record,
)


TERMS_HASH = hashlib.sha256(b"pc-paydown-1.0-terms-v1").hexdigest()
RELEASE_HASH = hashlib.sha256(b"physical-anchor-release-v0.5.1").hexdigest()
SIGNING_SEED = bytes([0x2A]) * 32


def make_valid_acceptance(*, signed: bool = True) -> AcceptanceRecord:
    rec = AcceptanceRecord(
        terms_hash=TERMS_HASH,
        release_hash=RELEASE_HASH,
        offeror_id="did:qi:z6MkAuthorOfferor1111111111111111111111111",
        offeror_authority="rights-holder-natural-person",
        offeree_id="did:qi:z6MkAcmeCorpOfferee222222222222222222222",
        offeree_authority="authorized-company-director",
        acceptance_action="signed-standard-form",
        acceptance_receipt_id="RCPT-PC-PAYDOWN-2026-0001",
        accepted_at_iso="2026-12-06T04:50:00Z",
        commercial_fee_schedule_accepted=True,
    )
    return sign_acceptance_record(rec, SIGNING_SEED) if signed else rec


class PaydownGateTests(unittest.TestCase):
    def test_natural_person_and_non_commercial_civics_are_zero_dollar_offline(self) -> None:
        for actor in (ActorKind.NATURAL_PERSON, ActorKind.NON_COMMERCIAL_CIVICS):
            with self.subTest(actor=actor):
                decision = evaluate_paydown_gate(
                    actor_kind=actor,
                    expected_terms_hash=TERMS_HASH,
                    expected_release_hash=RELEASE_HASH,
                )
                self.assertEqual(decision.outcome, PaydownOutcome.PERMITTED_FREE_COMMONS)
                self.assertTrue(decision.licence_granted)
                self.assertTrue(decision.offline_zero_cost)
                self.assertEqual(decision.amount_due_dollars, 0)
                self.assertFalse(decision.contractual_debt_asserted)
                self.assertTrue(decision.statutory_notice_reserved)

    def test_pathway_a_tracks_semantic_units_and_sunsets_to_permissive_commons(self) -> None:
        acceptance = make_valid_acceptance(signed=True)

        active = evaluate_paydown_gate(
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
            paydown_state=PaydownLedgerState(c_paid=400, c_max=1000, unit_uri=SEMANTIC_UNIT_URI),
            acceptance=acceptance,
            unit_rate_dollars=2,
        )
        self.assertEqual(active.outcome, PaydownOutcome.ACCEPTED_CONTRACT)
        self.assertEqual(active.pathway, "PathwayA")
        self.assertTrue(active.licence_granted)
        self.assertFalse(active.offline_zero_cost)
        self.assertTrue(active.contractual_debt_asserted)
        self.assertEqual(active.remaining_cap_units, 600)
        self.assertEqual(active.amount_due_dollars, 1200)

        # Once c_paid >= c_max, automatically sunsets to $0 offline PermissiveCommonsDischarged
        discharged = evaluate_paydown_gate(
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
            paydown_state=PaydownLedgerState(c_paid=1000, c_max=1000, unit_uri=SEMANTIC_UNIT_URI),
            acceptance=acceptance,
            unit_rate_dollars=2,
        )
        self.assertEqual(discharged.outcome, PaydownOutcome.PERMISSIVE_COMMONS_DISCHARGED)
        self.assertEqual(discharged.pathway, "PathwayA")
        self.assertTrue(discharged.licence_granted)
        self.assertTrue(discharged.offline_zero_cost)
        self.assertEqual(discharged.amount_due_dollars, 0)
        self.assertFalse(discharged.contractual_debt_asserted)
        self.assertEqual(discharged.remaining_cap_units, 0)

    def test_pathway_b_non_licensee_notice_never_fabricates_debt(self) -> None:
        # Missing acceptance -> Pathway B, zero contractual debt asserted
        no_accept = evaluate_paydown_gate(
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
            paydown_state=PaydownLedgerState(c_paid=0, c_max=1000),
            acceptance=None,
        )
        self.assertEqual(no_accept.outcome, PaydownOutcome.NON_LICENSEE_NOTICE)
        self.assertEqual(no_accept.pathway, "PathwayB")
        self.assertFalse(no_accept.licence_granted)
        self.assertFalse(no_accept.contractual_debt_asserted)
        self.assertTrue(no_accept.statutory_notice_reserved)
        self.assertEqual(no_accept.amount_due_dollars, 0)

        # Public-notice-only action cannot form a Pathway A contract
        notice_only = AcceptanceRecord(
            terms_hash=TERMS_HASH,
            release_hash=RELEASE_HASH,
            offeror_id="did:qi:z6MkAuthorOfferor1111111111111111111111111",
            offeror_authority="rights-holder-natural-person",
            offeree_id="did:qi:z6MkAcmeCorpOfferee222222222222222222222",
            offeree_authority="authorized-company-director",
            acceptance_action="public-notice-only",
            acceptance_receipt_id="RCPT-PUBLIC-ONLY",
            accepted_at_iso="2026-12-06T04:50:00Z",
            commercial_fee_schedule_accepted=True,
        )
        rejected_notice = evaluate_paydown_gate(
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
            paydown_state=PaydownLedgerState(c_paid=0, c_max=1000),
            acceptance=notice_only,
        )
        self.assertEqual(rejected_notice.outcome, PaydownOutcome.NON_LICENSEE_NOTICE)
        self.assertFalse(rejected_notice.licence_granted)
        self.assertFalse(rejected_notice.contractual_debt_asserted)
        self.assertEqual(rejected_notice.amount_due_dollars, 0)

        # Tampered Ed25519 signature must fail closed to Pathway B
        signed = make_valid_acceptance(signed=True)
        assert signed.ed25519_signature_hex is not None
        bad_sig = AcceptanceRecord(
            **{
                **signed.__dict__,
                "ed25519_signature_hex": ("ff" if not signed.ed25519_signature_hex.startswith("ff") else "00")
                + signed.ed25519_signature_hex[2:],
            }
        )
        tampered = evaluate_paydown_gate(
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
            paydown_state=PaydownLedgerState(c_paid=0, c_max=1000),
            acceptance=bad_sig,
        )
        self.assertEqual(tampered.outcome, PaydownOutcome.NON_LICENSEE_NOTICE)
        self.assertFalse(tampered.licence_granted)
        self.assertFalse(tampered.contractual_debt_asserted)
        self.assertTrue(tampered.statutory_notice_reserved)
        self.assertEqual(tampered.to_jsonld()["@type"], "custody:PathwayBNonLicenseeNotice")


if __name__ == "__main__":
    unittest.main()
