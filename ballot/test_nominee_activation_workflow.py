from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from ballot.models import (
    Category,
    Nominee,
    VotingCampaign,
    NomineeContactVerification,
    NomineeActivationRateLimit,
)

from ballot.nominee_activation_workflow import (
    process_activation_submission,
    release_failed_delivery,
)

from ballot.nominee_activation_email import (
    prepare_activation_verification,
)

from ballot.nominee_activation_security import (
    activation_key,
)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class NomineeActivationWorkflowTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        VotingCampaign.objects.update(
            is_active_campaign=False
        )

        cls.campaign = VotingCampaign.objects.create(
            name="Workflow Test Campaign",
            slug="workflow-test-campaign",
            is_active_campaign=True,
            campaign_start_date=(
                timezone.now() - timedelta(days=1)
            ),
            campaign_end_date=(
                timezone.now() + timedelta(days=10)
            ),
        )

        cls.category = Category.objects.create(
            name="Workflow Test Category",
            slug="workflow-test-category",
        )

        cls.nominee = Nominee.objects.create(
            name="Workflow Test Nominee",
            category=cls.category,
            campaign=cls.campaign,
            approval_status="approved",
            is_active=True,
            contact_email="original@example.com",
        )

    def submit(
        self,
        name="Workflow Test Nominee",
        email="new@example.com",
        client_key="test-client",
    ):
        with self.captureOnCommitCallbacks(
            execute=True
        ):
            process_activation_submission(
                nominee_name=name,
                email=email,
                client_key=client_key,
            )

    def test_complete_submission(self):
        self.submit()

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            1,
        )

        self.assertEqual(len(mail.outbox), 1)

        record = NomineeContactVerification.objects.get()

        self.assertEqual(record.email, "new@example.com")
        self.assertEqual(
            record.authorization_status,
            "pending",
        )
        self.assertIsNone(record.user_id)
        self.assertIsNone(record.email_verified_at)
        self.assertFalse(record.is_management_authorized)

    def test_original_contact_preserved(self):
        self.submit()

        self.nominee.refresh_from_db()

        self.assertEqual(
            self.nominee.contact_email,
            "original@example.com",
        )

    def test_duplicate_submission(self):
        self.submit()
        self.submit()

        self.assertEqual(len(mail.outbox), 1)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            1,
        )

    def test_multiple_categories_one_email(self):
        category = Category.objects.create(
            name="Second Workflow Category",
            slug="second-workflow-category",
        )

        Nominee.objects.create(
            name=self.nominee.name,
            category=category,
            campaign=self.campaign,
            approval_status="approved",
            is_active=True,
        )

        self.submit()

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            2,
        )

        self.assertEqual(len(mail.outbox), 1)

    def test_unknown_nominee(self):
        self.submit(name="Unknown Test Nominee")

        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            0,
        )

    def test_missing_client_identifier(self):
        self.submit(client_key="")

        self.assertEqual(len(mail.outbox), 0)

        self.assertEqual(
            NomineeContactVerification.objects.count(),
            0,
        )

    def test_failed_delivery_can_retry(self):
        with patch(
            "ballot.nominee_activation_workflow."
            "send_activation_verification",
            return_value=False,
        ):
            self.submit()

        record = NomineeContactVerification.objects.get()

        self.assertLessEqual(
            record.verification_token_expires_at,
            timezone.now(),
        )

        NomineeActivationRateLimit.objects.filter(
            key=activation_key(
                "delivery",
                "new@example.com",
            )
        ).update(
            window_started_at=(
                timezone.now() - timedelta(minutes=16)
            )
        )

        self.submit()

        self.assertEqual(len(mail.outbox), 1)

        record.refresh_from_db()

        self.assertGreater(
            record.verification_token_expires_at,
            timezone.now(),
        )

    def test_delivery_exception_preserves_contact(self):
        with patch(
            "ballot.nominee_activation_workflow."
            "send_activation_verification",
            side_effect=RuntimeError("Simulated failure"),
        ):
            self.submit()

        record = NomineeContactVerification.objects.get()

        self.assertEqual(
            record.authorization_status,
            "pending",
        )

        self.assertLessEqual(
            record.verification_token_expires_at,
            timezone.now(),
        )

    def test_denied_contact_not_sent_email(self):
        NomineeContactVerification.objects.create(
            nominee=self.nominee,
            email="new@example.com",
            authorization_status="denied",
        )

        self.submit()

        self.assertEqual(len(mail.outbox), 0)

        record = NomineeContactVerification.objects.get()

        self.assertEqual(
            record.authorization_status,
            "denied",
        )

    def test_old_failure_cannot_expire_new_token(self):
        record = NomineeContactVerification.objects.create(
            nominee=self.nominee,
            email="new@example.com",
        )

        first = prepare_activation_verification(record.pk)

        self.assertIsNotNone(first)
        self.assertTrue(release_failed_delivery(first))

        second = prepare_activation_verification(record.pk)

        self.assertIsNotNone(second)
        self.assertFalse(release_failed_delivery(first))

        record.refresh_from_db()

        self.assertGreater(
            record.verification_token_expires_at,
            timezone.now(),
        )


    @override_settings(NOMINEE_ACTIVATION_ENABLED=True)
    def test_verified_nomination_progression(self):
        from django.urls import reverse
        from ballot.models import AssociationMembership

        category = Category.objects.create(
            name="Progression Test Category",
            slug="progression-test-category",
        )

        second_nominee = Nominee.objects.create(
            name=self.nominee.name,
            category=category,
            campaign=self.campaign,
            approval_status="approved",
            is_active=True,
        )

        prepared_messages = []

        def capture_preparation(verification_id):
            prepared = prepare_activation_verification(
                verification_id
            )
            if prepared:
                prepared_messages.append(prepared)
            return prepared

        with patch(
            "ballot.nominee_activation_workflow."
            "prepare_activation_verification",
            side_effect=capture_preparation,
        ):
            self.submit()

            self.assertEqual(len(mail.outbox), 1)
            self.assertEqual(len(prepared_messages), 1)

            first = prepared_messages[0]

            response = self.client.post(
                reverse("nominee_activation_verify"),
                {
                    "id": first["verification_id"],
                    "token": first["token"],
                },
            )

            self.assertEqual(response.status_code, 200)

            first_record = (
                NomineeContactVerification.objects.get(
                    pk=first["verification_id"]
                )
            )

            self.assertIsNotNone(
                first_record.email_verified_at
            )

            self.assertFalse(
                first_record.is_management_authorized
            )

            NomineeActivationRateLimit.objects.filter(
                key=activation_key(
                    "delivery",
                    "new@example.com",
                )
            ).update(
                window_started_at=(
                    timezone.now() - timedelta(minutes=16)
                )
            )

            self.submit()

            self.assertEqual(len(mail.outbox), 2)
            self.assertEqual(len(prepared_messages), 2)

            second = prepared_messages[1]

            self.assertNotEqual(
                first["verification_id"],
                second["verification_id"],
            )

            response = self.client.post(
                reverse("nominee_activation_verify"),
                {
                    "id": second["verification_id"],
                    "token": second["token"],
                },
            )

            self.assertEqual(response.status_code, 200)

        records = NomineeContactVerification.objects.filter(
            email="new@example.com",
        )

        self.assertEqual(records.count(), 2)

        self.assertEqual(
            records.filter(
                email_verified_at__isnull=False,
                authorization_status="pending",
                user__isnull=True,
            ).count(),
            2,
        )

        self.assertFalse(
            AssociationMembership.objects.filter(
                nominee_id__in=[
                    self.nominee.pk,
                    second_nominee.pk,
                ],
            ).exists()
        )

        self.nominee.refresh_from_db()

        self.assertEqual(
            self.nominee.contact_email,
            "original@example.com",
        )
