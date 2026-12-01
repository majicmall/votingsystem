from urllib.parse import urlencode

from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse

from ballot.models import NomineeContactVerification

from ballot.nominee_activation_email import (
    prepare_activation_verification,
    send_activation_verification,
)

from ballot.test_nominee_activation_service import (
    NomineeActivationCaptureTests as CaptureFixture,
)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ALLOWED_HOSTS=["testserver"],
)
class NomineeActivationDeliveryTests(CaptureFixture):

    def prepare(self):
        result = self.capture()
        verification_id = result[0]["verification_id"]

        prepared = prepare_activation_verification(
            verification_id
        )

        self.assertIsNotNone(prepared)

        return prepared

    def verification_url(self, prepared):
        return (
            reverse("nominee_activation_verify")
            + "?"
            + urlencode({
                "id": prepared["verification_id"],
                "token": prepared["token"],
            })
        )

    def test_verification_email_delivery(self):
        prepared = self.prepare()

        self.assertTrue(
            send_activation_verification(prepared)
        )

        self.assertEqual(len(mail.outbox), 1)

        message = mail.outbox[0]

        self.assertEqual(
            message.to,
            ["new@example.com"],
        )

        self.assertIn(
            prepared["token"],
            message.body,
        )

        self.assertIn(
            "/nominee/activate/verify/",
            message.body,
        )

    def test_duplicate_token_preparation_blocked(self):
        prepared = self.prepare()

        duplicate = prepare_activation_verification(
            prepared["verification_id"]
        )

        self.assertIsNone(duplicate)

    def test_get_does_not_consume_token(self):
        prepared = self.prepare()

        response = self.client.get(
            self.verification_url(prepared),
            secure=True,
        )

        self.assertEqual(response.status_code, 200)

        record = NomineeContactVerification.objects.get(
            pk=prepared["verification_id"]
        )

        self.assertIsNone(record.email_verified_at)
        self.assertIsNone(
            record.verification_token_used_at
        )

        self.assertContains(
            response,
            "Confirm My Email Address",
        )

        self.assertEqual(
            response["Referrer-Policy"],
            "no-referrer",
        )

    def test_post_verifies_email_without_granting_access(self):
        prepared = self.prepare()

        response = self.client.post(
            reverse("nominee_activation_verify"),
            {
                "id": prepared["verification_id"],
                "token": prepared["token"],
            },
            secure=True,
        )

        self.assertContains(response, "Email Verified!")

        record = NomineeContactVerification.objects.get(
            pk=prepared["verification_id"]
        )

        self.assertIsNotNone(record.email_verified_at)

        self.assertEqual(
            record.authorization_status,
            "pending",
        )

        self.assertFalse(record.is_management_authorized)
        self.assertIsNone(record.user_id)

    def test_token_replay_rejected(self):
        prepared = self.prepare()

        data = {
            "id": prepared["verification_id"],
            "token": prepared["token"],
        }

        url = reverse("nominee_activation_verify")

        first = self.client.post(
            url, data, secure=True
        )

        second = self.client.post(
            url, data, secure=True
        )

        self.assertContains(first, "Email Verified!")

        self.assertContains(
            second,
            "Verification Unavailable",
        )

    def test_invalid_token_rejected(self):
        prepared = self.prepare()

        response = self.client.post(
            reverse("nominee_activation_verify"),
            {
                "id": prepared["verification_id"],
                "token": "invalid-token",
            },
            secure=True,
        )

        self.assertContains(
            response,
            "Verification Unavailable",
        )

        record = NomineeContactVerification.objects.get(
            pk=prepared["verification_id"]
        )

        self.assertIsNone(record.email_verified_at)

    def test_csrf_required(self):
        prepared = self.prepare()

        client = Client(enforce_csrf_checks=True)

        response = client.post(
            reverse("nominee_activation_verify"),
            {
                "id": prepared["verification_id"],
                "token": prepared["token"],
            },
            secure=True,
        )

        self.assertEqual(response.status_code, 403)

    def test_verified_record_cannot_issue_new_token(self):
        prepared = self.prepare()

        self.client.post(
            reverse("nominee_activation_verify"),
            {
                "id": prepared["verification_id"],
                "token": prepared["token"],
            },
            secure=True,
        )

        self.assertIsNone(
            prepare_activation_verification(
                prepared["verification_id"]
            )
        )

    def test_denied_record_cannot_issue_token(self):
        result = self.capture()

        record = NomineeContactVerification.objects.get(
            pk=result[0]["verification_id"]
        )

        record.authorization_status = "denied"
        record.save()

        self.assertIsNone(
            prepare_activation_verification(record.pk)
        )

    def test_malformed_verification_id(self):
        response = self.client.post(
            reverse("nominee_activation_verify"),
            {
                "id": "not-a-number",
                "token": "invalid",
            },
            secure=True,
        )

        self.assertContains(
            response,
            "Verification Unavailable",
        )
