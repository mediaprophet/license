from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from src.license_generator import (
    OUTPUT_NAMES,
    ed25519_sign,
    ed25519_verify,
    generate,
    generate_ed25519_keypair,
    load_json,
    validate_profile,
    verify_license_proof,
)


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = load_json(ROOT / "schemas" / "license-profile.schema.json")


class GeneratorValidationTests(unittest.TestCase):
    def load_profile(self, name: str = "public-inspection-profile.json") -> dict:
        return load_json(ROOT / "examples" / name)

    def test_example_profiles_pass(self) -> None:
        for name in ("public-inspection-profile.json", "controlled-deployment-profile.json"):
            with self.subTest(name=name):
                result = validate_profile(self.load_profile(name), SCHEMA)
                self.assertTrue(result.valid, [issue.as_dict() for issue in result.errors])

    def test_schema_rejects_unknown_property(self) -> None:
        profile = self.load_profile()
        profile["unexpected"] = True
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "schema.additional" for issue in result.errors))

    def test_unknown_agent_reference_is_rejected(self) -> None:
        profile = self.load_profile()
        profile["rights_relations"][0]["holder"] = "missing-agent"
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.agent_ref" for issue in result.errors))

    def test_public_notice_cannot_create_contractual_money(self) -> None:
        profile = self.load_profile()
        profile["formation"]["mode"] = "public-notice-only"
        remedy = copy.deepcopy(profile["enforcement"]["financial_remedies"][-1])
        remedy["id"] = "invalid-public-charge"
        remedy["formation_stage"] = "pre_event_contract"
        remedy["becomes_payable_when"] = "Public notice is viewed"
        profile["enforcement"]["financial_remedies"] = [remedy]
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.nonassenter_debt" for issue in result.errors))

    def test_public_notice_preserves_later_voluntary_settlement(self) -> None:
        profile = self.load_profile()
        profile["formation"]["mode"] = "public-notice-only"
        settlement = copy.deepcopy(profile["enforcement"]["financial_remedies"][-1])
        self.assertEqual(settlement["formation_stage"], "post_event_agreement")
        profile["enforcement"]["financial_remedies"] = [settlement]
        result = validate_profile(profile, SCHEMA)
        self.assertFalse(any(issue.code in {"semantic.nonassenter_debt", "semantic.remedy_assent"} for issue in result.errors))

    def test_creator_autonomy_safeguards_are_mandatory(self) -> None:
        profile = self.load_profile()
        profile["creator_protection"]["may_refuse_or_condition_licence"] = False
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.creator_safeguard" for issue in result.errors))

    def test_creator_investment_requires_creator_contributor(self) -> None:
        profile = self.load_profile()
        profile["creator_protection"]["investments"][0]["contributor"] = "eligible-inspector"
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.investment_creator" for issue in result.errors))

    def test_creator_held_relation_over_work_is_required(self) -> None:
        profile = self.load_profile()
        profile["rights_relations"] = [profile["rights_relations"][0]]
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.creator_relation" for issue in result.errors))

    def test_ai_use_boundary_is_required(self) -> None:
        profile = self.load_profile()
        profile["grant"]["prohibited_actions"] = ["commercial operation", "redistribution"]
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.ai_boundary" for issue in result.errors))

    def test_creator_recovery_has_leading_priority(self) -> None:
        profile = self.load_profile()
        profile["enforcement"]["recovery_waterfall"] = ["Lawyer fees", "Funder return", "Project treasury", "Creator last"]
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.creator_recovery_priority" for issue in result.errors))

    def test_deterrent_character_is_reviewed_not_blanket_rejected(self) -> None:
        profile = self.load_profile()
        remedy = profile["enforcement"]["financial_remedies"][2]
        remedy["trigger"] += " This pathway is punitive and deterrent where the governing statute permits."
        self.assertEqual(remedy["remedy_character"], "deterrent")
        result = validate_profile(profile, SCHEMA)
        self.assertFalse(any(issue.code == "semantic.punitive_money" for issue in result.errors))
        self.assertTrue(result.valid, [issue.as_dict() for issue in result.errors])

    def test_enabled_funding_preserves_creator_control(self) -> None:
        profile = self.load_profile()
        profile["enforcement"]["enforcement_funding"]["creator_control_preserved"] = False
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.funding_safeguard" for issue in result.errors))

    def test_automated_adjudication_is_rejected(self) -> None:
        profile = self.load_profile()
        profile["technical_instruments"][0]["automated_adjudication"] = True
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.automated_adjudication" for issue in result.errors))

    def test_technical_capability_is_not_normative_authority(self) -> None:
        profile = self.load_profile()
        profile["rights_relations"][0]["authority_sources"] = ["capability-token", "ledger-record"]
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.capability_not_authority" for issue in result.errors))

    def test_public_notice_cannot_give_token_contractual_effect(self) -> None:
        profile = self.load_profile()
        profile["formation"]["mode"] = "public-notice-only"
        profile["technical_instruments"][0]["legal_effect"] = "contractually_recognised"
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.technical_contract" for issue in result.errors))

    def test_sensitive_immutable_ledger_is_rejected(self) -> None:
        profile = self.load_profile()
        profile["ledger"]["stores_sensitive_data"] = True
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.ledger_sensitive" for issue in result.errors))

    def test_orphan_artificial_agent_is_rejected(self) -> None:
        profile = self.load_profile("controlled-deployment-profile.json")
        artificial = next(agent for agent in profile["agents"] if agent["agent_type"] == "artificial_agent")
        artificial["principal"] = None
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.orphan_agent" for issue in result.errors))

    def test_adoption_requires_legal_approval_record(self) -> None:
        profile = self.load_profile()
        profile["profile"]["status"] = "adopted"
        result = validate_profile(profile, SCHEMA)
        self.assertTrue(any(issue.code == "semantic.legal_approval" for issue in result.errors))

    def test_generation_writes_complete_hashed_bundle(self) -> None:
        profile = self.load_profile()
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "generated"
            manifest = generate(profile, SCHEMA, output)
            self.assertEqual(set(path.name for path in output.iterdir()), set(OUTPUT_NAMES))
            for artifact in manifest["artifacts"]:
                path = output / artifact["name"]
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                self.assertEqual(digest, artifact["sha256"])
            receipt = json.loads((output / "ACCEPTANCE-RECEIPT-TEMPLATE.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "template-not-accepted")
            self.assertIsInstance(receipt["signature_or_proof"], dict)
            self.assertEqual(receipt["signature_or_proof"]["scheme"], "Ed25519+SHA3-512-v1")
            self.assertTrue(verify_license_proof(receipt, artifacts_dir=output))
            pk_hex = receipt["signature_or_proof"]["ed25519_public_key_hex"]
            self.assertTrue(verify_license_proof(receipt, trusted_public_key_hex=pk_hex, artifacts_dir=output))

            # Tampering with receipt field, signature, wrong key, or on-disk artifact must fail closed
            tampered_receipt = copy.deepcopy(receipt)
            tampered_receipt["offeror"] = "forged-offeror"
            self.assertFalse(verify_license_proof(tampered_receipt, artifacts_dir=output))

            tampered_sig = copy.deepcopy(receipt)
            orig_sig = bytes.fromhex(tampered_sig["signature_or_proof"]["ed25519_signature_hex"])
            flipped = bytes([orig_sig[0] ^ 0x01]) + orig_sig[1:]
            tampered_sig["signature_or_proof"]["ed25519_signature_hex"] = flipped.hex()
            self.assertFalse(verify_license_proof(tampered_sig, artifacts_dir=output))

            _, other_pk = generate_ed25519_keypair(bytes([0x42]) * 32)
            self.assertFalse(verify_license_proof(receipt, trusted_public_key_hex=other_pk.hex(), artifacts_dir=output))

            policy = json.loads((output / "RIGHTS-POLICY.jsonld").read_text(encoding="utf-8"))
            self.assertGreater(len(policy["@graph"]), 0)
            self.assertTrue(any("hro:CreatorInvestment" == node.get("type") for node in policy["@graph"]))
            creator_schedule = (output / "CREATOR-INTERESTS-AND-INVESTMENT-SCHEDULE.md").read_text(encoding="utf-8")
            self.assertIn("The creator is not required to donate labour", creator_schedule)

            # Tampering with an on-disk generated artifact must fail verify_license_proof(..., artifacts_dir=output)
            (output / "CONTRACT-AND-IP-LICENCE.md").write_text(
                (output / "CONTRACT-AND-IP-LICENCE.md").read_text(encoding="utf-8") + "\nTampered.",
                encoding="utf-8",
            )
            self.assertFalse(verify_license_proof(receipt, artifacts_dir=output))

    def test_rfc8032_ed25519_test_vectors_and_strict_rejection(self) -> None:
        # RFC 8032 Section 7.1 TEST 1 (empty message)
        seed1 = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        expected_pk1 = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        expected_sig1 = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        _, pk1 = generate_ed25519_keypair(seed1)
        self.assertEqual(pk1, expected_pk1)
        sig1 = ed25519_sign(seed1, b"")
        self.assertEqual(sig1, expected_sig1)
        self.assertTrue(ed25519_verify(pk1, b"", sig1))
        self.assertFalse(ed25519_verify(pk1, b"x", sig1))

        # RFC 8032 Section 7.1 TEST 2 (1-byte message 0x72)
        seed2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        expected_pk2 = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        expected_sig2 = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        _, pk2 = generate_ed25519_keypair(seed2)
        self.assertEqual(pk2, expected_pk2)
        self.assertEqual(ed25519_sign(seed2, b"\x72"), expected_sig2)
        self.assertTrue(ed25519_verify(pk2, b"\x72", expected_sig2))

        # Reject weak small-order identity point public key (1, 0, ..., 0)
        weak_pk = b"\x01" + (b"\x00" * 31)
        self.assertFalse(ed25519_verify(weak_pk, b"", b"\x01" + (b"\x00" * 63)))

    def test_generation_refuses_nonempty_directory(self) -> None:
        profile = self.load_profile()
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            (output / "existing.txt").write_text("user content", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                generate(copy.deepcopy(profile), SCHEMA, output)


if __name__ == "__main__":
    unittest.main()
