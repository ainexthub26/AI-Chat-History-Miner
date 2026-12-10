from __future__ import annotations

import hashlib
import unittest
from dataclasses import asdict

from history_miner_core.privacy import (
    redact_for_display,
    remove_secret_spans_for_derivation,
    scan_text,
)


class PrivacyTests(unittest.TestCase):
    def test_fake_high_confidence_credentials_are_detected_and_full_value_is_not_exposed(self):
        fake_token = "sk-proj-FAKEFAKEFAKEFAKE1234567890"
        bearer = "FAKE_BEARER_TOKEN_1234567890"
        private_key = "-----BEGIN PRIVATE KEY-----\nFAKEKEYMATERIAL\n-----END PRIVATE KEY-----"
        text = f"token={fake_token}\nAuthorization: Bearer {bearer}\n{private_key}"

        findings = scan_text(text)
        rendered = repr([asdict(finding) for finding in findings])
        redacted = redact_for_display(text)

        self.assertGreaterEqual(len(findings), 3)
        for secret in (fake_token, bearer, private_key):
            self.assertNotIn(secret, rendered)
            self.assertNotIn(secret, redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_routine_findings_do_not_publish_unsalted_secret_hash(self):
        secret = "sk-proj-FAKEFAKEFAKEFAKE1234567890"
        secret_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()

        rendered = repr([asdict(finding) for finding in scan_text(secret)])

        self.assertNotIn(secret, rendered)
        self.assertNotIn(secret_hash, rendered)

    def test_model_ids_commit_shas_and_uuids_are_not_flagged_only_for_length(self):
        text = (
            "Qwen3.5-9B WAN2.2 "
            "0123456789abcdef0123456789abcdef01234567 "
            "123e4567-e89b-12d3-a456-426614174000"
        )
        self.assertEqual(scan_text(text), ())

    def test_detected_secret_spans_are_replaced_with_whitespace_for_derivation(self):
        secret = "sk-proj-FAKEFAKEFAKEFAKE1234567890"
        text = f"before {secret} after"

        derived = remove_secret_spans_for_derivation(text)

        self.assertNotIn(secret, derived)
        self.assertEqual(len(derived), len(text))
        self.assertEqual(derived[:7], "before ")
        self.assertTrue(derived[7 : 7 + len(secret)].isspace())
        self.assertEqual(derived[-6:], " after")

    def test_credential_assignment_redacts_only_value_not_safe_context(self):
        secret = "FAKE_PASSWORD_VALUE_12345"
        text = f"service password={secret} owner=test"

        redacted = redact_for_display(text)

        self.assertEqual(redacted, "service password=[REDACTED] owner=test")


if __name__ == "__main__":
    unittest.main()
