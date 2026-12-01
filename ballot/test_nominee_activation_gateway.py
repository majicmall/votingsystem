from datetime import timedelta
from urllib.parse import urlsplit

from django.core import mail
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.utils import timezone

from ballot.models import (
    Category,
    Nominee,
    VotingCampaign,
    NomineeContactVerification,
)


@override_settings(
    NOMINEE_ACTIVATION_ENABLED=True,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ALLOWED_HOSTS=["testserver"],
)
class NomineeActivationGatewayTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        VotingCampaign.objects.update(
            is_active_campaign=False
        )

        cls.campaign = VotingCampaign.objects.create(
            name="Gateway Test Campaign",
            slug="gateway-test-campaign",
            is_active_campaign=True,
            campaign_start_date=(
                timezone.now() - timedelta(days=1)
            ),
            campaign_end_date=(
                timezone.now() + timedelta(days=10)
            ),
        )

        cls.category = Category.objects.create(
            name="Gateway Test Category",
            slug="gateway-test-category",
        )

        cls.nominee = Nominee.objects.create(
            name="Gateway Test Nominee",
            category=cls.category,
            campaign=cls.campaign,
            approval_status="approved",
            is_active=True,
            contact_email="original@example.com",
        )

    def setUp(self):
        self.url = reverse("nominee_activation_gateway")

    def submit(
        self,
        name="Gateway Test Nominee",
        email="new@example.com",
        **extra,
    ):
        with self.captureOnCommitCallbacks(
            execute=True
        ):
            return self.client.post(
                self.url,
                {
                    "nominee_name": name,
                    "email": email,
                },
                **extra,
            )

    def test_gateway_loads(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Nominee Activation Gateway",
        )
        self.assertNotContains(
            response,
            "Development preview:",
        )

    @override_settings(NOMINEE_ACTIVATION_ENABLED=False)
    def test_disabled_gateway_cannot_process(self):
        response = self.submit()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            0,
        )

    def test_valid_submission(self):
        response = self.submit()

        self.assertContains(
            response,
            "Activation Request Received",
        )

        self.assertEqual(len(mail.outbox), 1)

        record = NomineeContactVerification.objects.get()

        self.assertEqual(record.email, "new@example.com")
        self.assertEqual(
            record.authorization_status,
            "pending",
        )
        self.assertIsNone(record.user_id)
        self.assertFalse(record.is_management_authorized)

    def test_unknown_name_generic_response(self):
        response = self.submit(
            name="Unknown Gateway Nominee"
        )

        self.assertContains(
            response,
            "Activation Request Received",
        )

        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            0,
        )

    def test_invalid_email_rejected(self):
        response = self.submit(
            email="invalid-email"
        )

        self.assertEqual(response.status_code, 200)

        self.assertNotContains(
            response,
            "Activation Request Received",
        )

        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            0,
        )

    def test_duplicate_submission_one_email(self):
        self.submit()
        self.submit()

        self.assertEqual(len(mail.outbox), 1)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            1,
        )

    def test_csrf_protection(self):
        client = Client(enforce_csrf_checks=True)

        response = client.post(
            self.url,
            {
                "nominee_name": self.nominee.name,
                "email": "new@example.com",
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_invalid_client_address(self):
        response = self.submit(
            REMOTE_ADDR="invalid-address"
        )

        self.assertContains(
            response,
            "Activation Request Received",
        )

        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            0,
        )

    def test_original_contact_preserved(self):
        self.submit()

        self.nominee.refresh_from_db()

        self.assertEqual(
            self.nominee.contact_email,
            "original@example.com",
        )

    def test_complete_email_verification_journey(self):
        self.submit()

        self.assertEqual(len(mail.outbox), 1)

        link = next(
            line.strip()
            for line in mail.outbox[0].body.splitlines()
            if line.strip().startswith("https://")
            and "/nominee/activate/verify/" in line
        )

        parsed = urlsplit(link)
        local_url = parsed.path + "?" + parsed.query

        response = self.client.get(local_url)

        self.assertEqual(response.status_code, 200)

        record = NomineeContactVerification.objects.get()

        self.assertIsNone(record.email_verified_at)

        from urllib.parse import parse_qs

        query = parse_qs(parsed.query)

        response = self.client.post(
            parsed.path,
            {
                "id": query["id"][0],
                "token": query["token"][0],
            },
        )

        self.assertEqual(response.status_code, 200)

        record.refresh_from_db()

        self.assertIsNotNone(record.email_verified_at)
        self.assertEqual(
            record.authorization_status,
            "pending",
        )
        self.assertIsNone(record.user_id)
        self.assertFalse(record.is_management_authorized)
