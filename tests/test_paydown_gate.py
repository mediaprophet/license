from __future__ import annotations

import hashlib
import unittest

from src.paydown_gate import (
    SEMANTIC_UNIT_URI,
    AcceptanceRecord,
    ActorKind,
    CommonsObligationBinding,
    PaydownLedgerState,
    PaydownOutcome,
    SemanticInstrumentPolicyBinding,
    evaluate_paydown_gate,
    evaluate_semantic_instrument_policy,
    sign_acceptance_record,
    to_odrl_jsonld,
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

    def test_commons_obligation_discharge_parity_and_odrl_semantic_instrument_binding(self) -> None:
        # 10_000 cents + capped 20% ROI (even if 50% requested) = 12_000 cents total cap.
        active_ob = CommonsObligationBinding(
            licence_class="PC-PAYDOWN-1.0",
            production_cost_cents=10_000,
            roi_cap_percent=50,
            accumulated_pool_cents=5_000,
            transaction_cost_per_mib_cents=2,
            perpetual_fees_prohibited=True,
        )
        self.assertEqual(active_ob.total_capped_cost_cents(), 12_000)
        self.assertFalse(active_ob.is_discharged())
        self.assertEqual(active_ob.outstanding_obligation_cents(), 7_000)

        binding = SemanticInstrumentPolicyBinding(
            instrument_uri="did:q42:zQmEulerBernoulliWindSwayV1",
            policy_uri="urn:policy:pc-paydown-1.0:wind-sway",
            attributed_to="did:qi:z6MkBotanistSpecialist",
            governs_trait_or_phenomenon="qdb:CorrelatedWindField",
            commons_obligation=active_ob,
            maturity_tier="M3",
            attested_solely_by_probabilistic_agent=False,
            uses_legacy_hex_color_fallback=False,
            actor_relation_predicates=("qrel:identifiesViaInstrument",),
        )
        acceptance = make_valid_acceptance(signed=True)
        active_decision = evaluate_semantic_instrument_policy(
            binding=binding,
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
            acceptance=acceptance,
        )
        self.assertTrue(active_decision.permitted)
        self.assertFalse(active_decision.commons_discharged)
        self.assertEqual(active_decision.paydown_decision.outcome, PaydownOutcome.ACCEPTED_CONTRACT)

        # Once accumulated_pool_cents >= 12_000, is_discharged <-> PermissiveCommonsDischarged
        discharged_ob = CommonsObligationBinding(
            licence_class="PC-PAYDOWN-1.0",
            production_cost_cents=10_000,
            roi_cap_percent=50,
            accumulated_pool_cents=12_000,
            transaction_cost_per_mib_cents=2,
            perpetual_fees_prohibited=True,
        )
        self.assertTrue(discharged_ob.is_discharged())
        self.assertEqual(discharged_ob.outstanding_obligation_cents(), 0)
        discharged_binding = SemanticInstrumentPolicyBinding(
            **{**binding.__dict__, "commons_obligation": discharged_ob}
        )
        discharged_decision = evaluate_semantic_instrument_policy(
            binding=discharged_binding,
            actor_kind=ActorKind.COMMERCIAL_ENTITY,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
        )
        self.assertTrue(discharged_decision.permitted)
        self.assertTrue(discharged_decision.commons_discharged)
        self.assertEqual(
            discharged_decision.paydown_decision.outcome,
            PaydownOutcome.PERMISSIVE_COMMONS_DISCHARGED,
        )
        self.assertTrue(discharged_decision.paydown_decision.offline_zero_cost)

        odrl_doc = to_odrl_jsonld(discharged_binding, discharged_decision)
        self.assertIn("qinst:SemanticInstrument", odrl_doc["@type"])
        self.assertIn("si:SemanticInstrument", odrl_doc["@type"])
        self.assertEqual(
            odrl_doc["@context"]["qinst"],
            "https://ns.civics.au/qualiadb/semantic-instruments#",
        )
        self.assertEqual(odrl_doc["odrl:hasPolicy"]["pc:licenceClass"], "SocialPermissiveCommons")
        self.assertTrue(odrl_doc["odrl:hasPolicy"]["pc:commonsDischarged"])

    def test_v19_negative_guardrails_reject_owl_same_as_ai_m2_m3_hex_and_perpetual_fees(self) -> None:
        base_ob = CommonsObligationBinding(
            licence_class="PC-PAYDOWN-1.0",
            production_cost_cents=0,
            perpetual_fees_prohibited=True,
        )
        base = SemanticInstrumentPolicyBinding(
            instrument_uri="did:q42:zQmKirchhoffThermalV1",
            policy_uri="urn:policy:pc-paydown-1.0:thermal",
            attributed_to="did:qi:z6MkPhysicist",
            governs_trait_or_phenomenon="qdb:WaveMatterInteractionProfile",
            commons_obligation=base_ob,
            maturity_tier="M2",
            attested_solely_by_probabilistic_agent=False,
            uses_legacy_hex_color_fallback=False,
        )

        # 1. owl:sameAs person capture rejected
        same_as_flag = SemanticInstrumentPolicyBinding(**{**base.__dict__, "asserts_owl_same_as_person": True})
        res_same_as = evaluate_semantic_instrument_policy(
            binding=same_as_flag,
            actor_kind=ActorKind.NATURAL_PERSON,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
        )
        self.assertFalse(res_same_as.permitted)
        self.assertTrue(any("owl:sameAs" in v for v in res_same_as.guardrail_violations))

        same_as_pred = SemanticInstrumentPolicyBinding(
            **{**base.__dict__, "actor_relation_predicates": ("owl:sameAs",)}
        )
        self.assertFalse(
            evaluate_semantic_instrument_policy(
                binding=same_as_pred,
                actor_kind=ActorKind.NATURAL_PERSON,
                expected_terms_hash=TERMS_HASH,
                expected_release_hash=RELEASE_HASH,
            ).permitted
        )

        # 2. Probabilistic AI self-attestation of M2/M3 rejected (while M0 sketch is allowed)
        for tier in ("M2", "M3"):
            ai_bad = SemanticInstrumentPolicyBinding(
                **{
                    **base.__dict__,
                    "maturity_tier": tier,
                    "attested_solely_by_probabilistic_agent": True,
                }
            )
            res_ai = evaluate_semantic_instrument_policy(
                binding=ai_bad,
                actor_kind=ActorKind.NATURAL_PERSON,
                expected_terms_hash=TERMS_HASH,
                expected_release_hash=RELEASE_HASH,
            )
            self.assertFalse(res_ai.permitted)
            self.assertTrue(any("probabilistic AI" in v for v in res_ai.guardrail_violations))

        m0_sketch = SemanticInstrumentPolicyBinding(
            **{
                **base.__dict__,
                "maturity_tier": "M0",
                "attested_solely_by_probabilistic_agent": True,
                "uses_legacy_hex_color_fallback": True,
            }
        )
        self.assertTrue(
            evaluate_semantic_instrument_policy(
                binding=m0_sketch,
                actor_kind=ActorKind.NATURAL_PERSON,
                expected_terms_hash=TERMS_HASH,
                expected_release_hash=RELEASE_HASH,
            ).permitted
        )

        # 3. M2/M3 legacy HEX color fallback rejected
        hex_bad = SemanticInstrumentPolicyBinding(
            **{**base.__dict__, "maturity_tier": "M3", "uses_legacy_hex_color_fallback": True}
        )
        res_hex = evaluate_semantic_instrument_policy(
            binding=hex_bad,
            actor_kind=ActorKind.NATURAL_PERSON,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
        )
        self.assertFalse(res_hex.permitted)
        self.assertTrue(any("HEX" in v for v in res_hex.guardrail_violations))

        # 4. Perpetual fees prohibited must be True
        perpetual_bad = SemanticInstrumentPolicyBinding(
            **{
                **base.__dict__,
                "commons_obligation": CommonsObligationBinding(
                    licence_class="PC-PAYDOWN-1.0",
                    production_cost_cents=1000,
                    perpetual_fees_prohibited=False,
                ),
            }
        )
        res_perp = evaluate_semantic_instrument_policy(
            binding=perpetual_bad,
            actor_kind=ActorKind.NATURAL_PERSON,
            expected_terms_hash=TERMS_HASH,
            expected_release_hash=RELEASE_HASH,
        )
        self.assertFalse(res_perp.permitted)
        self.assertTrue(any("perpetual_fees_prohibited" in v for v in res_perp.guardrail_violations))


if __name__ == "__main__":
    unittest.main()
