from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from ballot.models import (
    AssociationMembership,
    Category,
    Nominee,
    NomineeContactVerification,
    VotingCampaign,
)

from ballot.nominee_activation_service import (
    capture_nominee_contact,
)


class NomineeActivationCaptureTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        VotingCampaign.objects.update(
            is_active_campaign=False
        )

        cls.campaign = VotingCampaign.objects.create(
            name="NAC Capture Test Campaign",
            slug="nac-capture-test",
            is_active_campaign=True,
            campaign_start_date=timezone.now() - timedelta(days=1),
            campaign_end_date=timezone.now() + timedelta(days=10),
        )

        cls.category = Category.objects.create(
            name="NAC Capture Category",
            slug="nac-capture-category",
        )

        cls.nominee = Nominee.objects.create(
            name="NAC Capture Nominee",
            category=cls.category,
            campaign=cls.campaign,
            approval_status="approved",
            is_active=True,
            contact_email="original@example.com",
        )

    def capture(self, email="new@example.com"):
        return capture_nominee_contact(
            nominee_name=self.nominee.name,
            email=email,
        )

    def test_contact_capture(self):
        result = self.capture()
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["created"])

        record = NomineeContactVerification.objects.get(
            nominee=self.nominee,
            email="new@example.com",
        )

        self.assertEqual(
            record.authorization_status,
            "pending",
        )
        self.assertEqual(record.contact_role, "unverified")
        self.assertIsNone(record.user_id)
        self.assertIsNone(record.email_verified_at)
        self.assertFalse(record.is_management_authorized)

    def test_duplicate_prevention(self):
        self.capture()
        result = self.capture("NEW@example.com")

        self.assertEqual(len(result), 1)
        self.assertFalse(result[0]["created"])
        self.assertEqual(
            NomineeContactVerification.objects.filter(
                nominee=self.nominee
            ).count(),
            1,
        )

    def test_existing_contact_preserved(self):
        self.capture()
        self.nominee.refresh_from_db()

        self.assertEqual(
            self.nominee.contact_email,
            "original@example.com",
        )

    def test_multiple_categories(self):
        category = Category.objects.create(
            name="NAC Second Category",
            slug="nac-second-category",
        )

        second = Nominee.objects.create(
            name=self.nominee.name,
            category=category,
            campaign=self.campaign,
            approval_status="approved",
            is_active=True,
        )

        result = self.capture()

        self.assertEqual(len(result), 2)
        self.assertEqual(
            {item["nominee_id"] for item in result},
            {self.nominee.pk, second.pk},
        )

    def test_inactive_nominee_excluded(self):
        Nominee.objects.filter(
            pk=self.nominee.pk
        ).update(is_active=False)

        self.assertEqual(self.capture(), [])

    def test_pending_nominee_excluded(self):
        Nominee.objects.filter(
            pk=self.nominee.pk
        ).update(approval_status="pending")

        self.assertEqual(self.capture(), [])

    def test_deleted_nominee_excluded(self):
        Nominee.objects.filter(
            pk=self.nominee.pk
        ).update(deleted_at=timezone.now())

        self.assertEqual(self.capture(), [])

    def test_archived_category_excluded(self):
        Category.objects.filter(
            pk=self.category.pk
        ).update(name="Archived - NAC Test Category")

        self.assertEqual(self.capture(), [])

    def test_no_active_campaign(self):
        VotingCampaign.objects.filter(
            pk=self.campaign.pk
        ).update(is_active_campaign=False)

        self.assertEqual(self.capture(), [])

    def test_unknown_nominee(self):
        self.assertEqual(
            capture_nominee_contact(
                nominee_name="Unknown Nominee",
                email="test@example.com",
            ),
            [],
        )

    def test_invalid_email(self):
        with self.assertRaises(ValidationError):
            self.capture("invalid-email")

    def test_empty_name(self):
        self.assertEqual(
            capture_nominee_contact(
                nominee_name=" ",
                email="test@example.com",
            ),
            [],
        )

    def test_existing_account_and_membership_preserved(self):
        User = get_user_model()

        user = User.objects.create_user(
            username="nac_existing_user",
            email="original@example.com",
            password="test-only-password",
        )

        membership = AssociationMembership.objects.create(
            user=user,
            nominee=self.nominee,
            is_active=True,
        )

        original_password = user.password
        original_user_count = User.objects.count()
        original_membership_count = (
            AssociationMembership.objects.count()
        )

        self.capture()

        user.refresh_from_db()
        membership.refresh_from_db()

        self.assertEqual(user.password, original_password)
        self.assertTrue(membership.is_active)

        self.assertEqual(
            User.objects.count(),
            original_user_count,
        )

        self.assertEqual(
            AssociationMembership.objects.count(),
            original_membership_count,
        )

    def test_existing_verification_preserved(self):
        record = NomineeContactVerification.objects.create(
            nominee=self.nominee,
            email="new@example.com",
            contact_role="manager",
        )

        self.capture()
        record.refresh_from_db()

        self.assertEqual(record.contact_role, "manager")
        self.assertEqual(record.security_revision, 0)
