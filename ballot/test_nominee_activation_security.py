from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from ballot.models import NomineeActivationRateLimit

from ballot.nominee_activation_security import (
    activation_key,
    consume_activation_limit,
    allow_activation_submission,
    allow_activation_email,
)


class NomineeActivationSecurityTests(TestCase):

    def test_email_submission_limit(self):
        for _ in range(3):
            self.assertTrue(
                allow_activation_submission(
                    email="nominee@example.com",
                    client_key="test-client",
                )
            )

        self.assertFalse(
            allow_activation_submission(
                email="nominee@example.com",
                client_key="test-client",
            )
        )

    def test_client_submission_limit(self):
        for i in range(20):
            self.assertTrue(
                allow_activation_submission(
                    email=f"nominee{i}@example.com",
                    client_key="test-client",
                )
            )

        self.assertFalse(
            allow_activation_submission(
                email="another@example.com",
                client_key="test-client",
            )
        )

    def test_delivery_limit(self):
        self.assertTrue(
            allow_activation_email("nominee@example.com")
        )

        self.assertFalse(
            allow_activation_email("nominee@example.com")
        )

    def test_case_normalization(self):
        self.assertTrue(
            allow_activation_email("Nominee@Example.com")
        )

        self.assertFalse(
            allow_activation_email("nominee@example.com")
        )

    def test_independent_email_addresses(self):
        self.assertTrue(
            allow_activation_email("first@example.com")
        )

        self.assertTrue(
            allow_activation_email("second@example.com")
        )

    def test_expired_window_resets(self):
        email = "nominee@example.com"

        self.assertTrue(allow_activation_email(email))
        self.assertFalse(allow_activation_email(email))

        NomineeActivationRateLimit.objects.filter(
            key=activation_key("delivery", email)
        ).update(
            window_started_at=(
                timezone.now() - timedelta(minutes=16)
            )
        )

        self.assertTrue(allow_activation_email(email))
        self.assertFalse(allow_activation_email(email))

    def test_hashed_identifier_storage(self):
        email = "private@example.com"

        allow_activation_email(email)

        record = NomineeActivationRateLimit.objects.get()

        self.assertEqual(len(record.key), 64)
        self.assertNotIn(email, record.key)
        self.assertEqual(
            record.key,
            activation_key("delivery", email),
        )

    def test_missing_identifiers_rejected(self):
        self.assertFalse(
            allow_activation_submission(
                email="",
                client_key="test-client",
            )
        )

        self.assertFalse(
            allow_activation_submission(
                email="nominee@example.com",
                client_key="",
            )
        )

        self.assertFalse(allow_activation_email(""))

    def test_security_scopes_are_independent(self):
        email = "nominee@example.com"

        self.assertNotEqual(
            activation_key("email", email),
            activation_key("delivery", email),
        )

        self.assertTrue(
            allow_activation_submission(
                email=email,
                client_key="test-client",
            )
        )

        self.assertTrue(allow_activation_email(email))

    def test_invalid_limits_rejected(self):
        self.assertFalse(
            consume_activation_limit(
                "test",
                "identifier",
                limit=0,
                window_seconds=900,
            )
        )

        self.assertFalse(
            consume_activation_limit(
                "test",
                "identifier",
                limit=1,
                window_seconds=0,
            )
        )

        self.assertEqual(
            NomineeActivationRateLimit.objects.count(),
            0,
        )
