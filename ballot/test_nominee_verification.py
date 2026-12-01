from django.core.exceptions import ValidationError
"""
NAC-004: Nominee Activation Center security tests.
"""

import hashlib
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .models import (
    Category,
    Nominee,
    AssociationMembership,
    NomineeContactVerification,
)

from .nominee_verification import (
    _token_digest,
    issue_verification_token,
    redeem_verification_token,
    invalidate_verification,
)


class NomineeVerificationTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="nac_test_user",
            email="nominee@example.com",
            password="test-only-password",
        )

        cls.category = Category.objects.create(
            name="NAC Test Category",
            slug="nac-test-category",
        )

        cls.nominee = Nominee.objects.create(
            name="NAC Test Nominee",
            category=cls.category,
            contact_email="nominee@example.com",
        )

        cls.record = NomineeContactVerification.objects.create(
            nominee=cls.nominee,
            user=cls.user,
            email="nominee@example.com",
            contact_role="nominee",
        )

    def test_valid_token(self):
        token = issue_verification_token(self.record.pk)
        self.assertTrue(
            redeem_verification_token(self.record.pk, token)
        )
        self.record.refresh_from_db()
        self.assertTrue(self.record.is_email_verified)

    def test_invalid_token(self):
        issue_verification_token(self.record.pk)
        self.assertFalse(
            redeem_verification_token(self.record.pk, "invalid")
        )

    def test_expired_token(self):
        token = issue_verification_token(self.record.pk)

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(
            verification_token_expires_at=(
                timezone.now() - timedelta(seconds=1)
            )
        )

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

    def test_token_cannot_be_reused(self):
        token = issue_verification_token(self.record.pk)

        self.assertTrue(
            redeem_verification_token(self.record.pk, token)
        )

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

    def test_reissued_token_invalidates_previous_token(self):
        first = issue_verification_token(self.record.pk)
        second = issue_verification_token(self.record.pk)

        self.assertNotEqual(first, second)

        self.assertFalse(
            redeem_verification_token(self.record.pk, first)
        )

        self.assertTrue(
            redeem_verification_token(self.record.pk, second)
        )

    def test_only_token_hash_is_stored(self):
        token = issue_verification_token(self.record.pk)
        self.record.refresh_from_db()

        self.assertNotEqual(
            self.record.verification_token_hash,
            token,
        )

        self.assertEqual(
            self.record.verification_token_hash,
            _token_digest(token, self.record),
        )

    def test_verification_does_not_grant_management(self):
        token = issue_verification_token(self.record.pk)
        redeem_verification_token(self.record.pk, token)

        self.record.refresh_from_db()

        self.assertTrue(self.record.is_email_verified)
        self.assertFalse(self.record.is_management_authorized)

        self.assertFalse(
            AssociationMembership.objects.filter(
                user=self.user,
                nominee=self.nominee,
            ).exists()
        )

    def test_invalidation_resets_verification(self):
        token = issue_verification_token(self.record.pk)
        redeem_verification_token(self.record.pk, token)

        invalidate_verification(self.record.pk)
        self.record.refresh_from_db()

        self.assertFalse(self.record.is_email_verified)
        self.assertFalse(self.record.is_management_authorized)
        self.assertEqual(
            self.record.authorization_status,
            "pending",
        )
        self.assertEqual(
            self.record.verification_token_hash,
            "",
        )

    def test_existing_membership_is_preserved(self):
        membership = AssociationMembership.objects.create(
            user=self.user,
            nominee=self.nominee,
            is_active=True,
        )

        token = issue_verification_token(self.record.pk)
        redeem_verification_token(self.record.pk, token)
        invalidate_verification(self.record.pk)

        membership.refresh_from_db()
        self.assertTrue(membership.is_active)


    def test_email_change_invalidates_token(self):
        token = issue_verification_token(self.record.pk)
        self.record.refresh_from_db()
        self.record.email = "changed@example.com"
        self.record.save(update_fields=["email"])

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

    def test_account_change_invalidates_token(self):
        token = issue_verification_token(self.record.pk)

        other_user = get_user_model().objects.create_user(
            username="nac_other_user",
            email="other@example.com",
        )

        self.record.refresh_from_db()
        self.record.user = other_user
        self.record.save(update_fields=["user"])

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

    def test_role_change_invalidates_token(self):
        token = issue_verification_token(self.record.pk)
        self.record.refresh_from_db()
        self.record.contact_role = "manager"
        self.record.save(update_fields=["contact_role"])

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

    def test_nominee_change_invalidates_token(self):
        token = issue_verification_token(self.record.pk)

        other_nominee = Nominee.objects.create(
            name="NAC Other Nominee",
            category=self.category,
        )

        self.record.refresh_from_db()
        self.record.nominee = other_nominee
        self.record.save(update_fields=["nominee"])

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

    def test_email_change_resets_completed_authorization(self):
        token = issue_verification_token(self.record.pk)

        self.assertTrue(
            redeem_verification_token(self.record.pk, token)
        )

        reviewer = get_user_model().objects.create_user(
            username="nac_reviewer",
            email="reviewer@example.com",
            is_staff=True,
        )

        self.record.refresh_from_db()
        self.record.authorization_status = "approved"
        self.record.reviewed_by = reviewer
        self.record.reviewed_at = timezone.now()
        self.record.save()

        self.assertTrue(self.record.is_management_authorized)

        self.record.email = "replacement@example.com"
        self.record.save(update_fields=["email"])
        self.record.refresh_from_db()

        self.assertFalse(self.record.is_email_verified)
        self.assertFalse(self.record.is_management_authorized)
        self.assertEqual(
            self.record.authorization_status,
            "pending",
        )
        self.assertIsNone(self.record.reviewed_by_id)
        self.assertIsNone(self.record.reviewed_at)

    def test_unrelated_save_preserves_verification(self):
        token = issue_verification_token(self.record.pk)

        self.assertTrue(
            redeem_verification_token(self.record.pk, token)
        )

        self.record.refresh_from_db()
        self.record.review_notes = "Test review note."
        self.record.save(update_fields=["review_notes"])
        self.record.refresh_from_db()

        self.assertTrue(self.record.is_email_verified)

    def test_direct_email_update_invalidates_outstanding_token(self):
        token = issue_verification_token(self.record.pk)

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(email="direct-change@example.com")

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )


    def _create_authorized_contact(self):
        token = issue_verification_token(self.record.pk)

        self.assertTrue(
            redeem_verification_token(self.record.pk, token)
        )

        reviewer = get_user_model().objects.create_user(
            username="nac_account_reviewer",
            email="reviewer@example.com",
            is_staff=True,
        )

        self.record.refresh_from_db()
        self.record.authorization_status = "approved"
        self.record.reviewed_by = reviewer
        self.record.reviewed_at = timezone.now()
        self.record.save()

        self.assertTrue(self.record.is_management_authorized)

    def test_active_matching_account_is_authorized(self):
        self._create_authorized_contact()
        self.assertTrue(self.record.is_management_authorized)

    def test_inactive_account_denies_authorization(self):
        self._create_authorized_contact()

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(is_active=False)

        self.assertFalse(self.record.is_management_authorized)

    def test_changed_account_email_denies_authorization(self):
        self._create_authorized_contact()

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="changed-account@example.com")

        self.assertFalse(self.record.is_management_authorized)

    def test_empty_account_email_denies_authorization(self):
        self._create_authorized_contact()

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="")

        self.assertFalse(self.record.is_management_authorized)

    def test_missing_account_denies_authorization(self):
        self._create_authorized_contact()

        get_user_model().objects.filter(
            pk=self.user.pk
        ).delete()

        self.assertFalse(self.record.is_management_authorized)

    def test_account_email_matching_is_case_insensitive(self):
        self._create_authorized_contact()

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="NOMINEE@EXAMPLE.COM")

        self.assertTrue(self.record.is_management_authorized)


    def test_restored_email_requires_fresh_verification(self):
        self._create_authorized_contact()

        User = get_user_model()

        User.objects.filter(pk=self.user.pk).update(
            email="replacement@example.com"
        )
        User.objects.filter(pk=self.user.pk).update(
            email="nominee@example.com"
        )

        self.assertFalse(self.record.is_management_authorized)

        self.record.refresh_from_db()
        self.assertFalse(self.record.is_email_verified)
        self.assertEqual(
            self.record.authorization_status, "pending"
        )

    def test_reactivated_account_requires_fresh_verification(self):
        self._create_authorized_contact()

        User = get_user_model()

        User.objects.filter(pk=self.user.pk).update(
            is_active=False
        )
        User.objects.filter(pk=self.user.pk).update(
            is_active=True
        )

        self.assertFalse(self.record.is_management_authorized)

        self.record.refresh_from_db()
        self.assertFalse(self.record.is_email_verified)

    def test_account_save_invalidates_verification(self):
        self._create_authorized_contact()

        self.user.email = "replacement@example.com"
        self.user.save(update_fields=["email"])

        self.record.refresh_from_db()
        self.assertFalse(self.record.is_email_verified)
        self.assertIsNone(self.record.reviewed_by_id)
        self.assertIsNone(self.record.reviewed_at)

    def test_account_change_invalidates_outstanding_token(self):
        token = issue_verification_token(self.record.pk)

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        self.assertFalse(
            redeem_verification_token(self.record.pk, token)
        )

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.verification_token_hash, ""
        )

    def test_account_change_preserves_revoked_status(self):
        self._create_authorized_contact()

        self.record.authorization_status = "revoked"
        self.record.save(
            update_fields=["authorization_status"]
        )

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.authorization_status, "revoked"
        )
        self.assertFalse(self.record.is_email_verified)

    def test_account_change_preserves_denied_status(self):
        self.record.authorization_status = "denied"
        self.record.save(
            update_fields=["authorization_status"]
        )

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.authorization_status, "denied"
        )

    def test_unrelated_account_save_preserves_authorization(self):
        self._create_authorized_contact()

        self.user.first_name = "Updated"
        self.user.save(update_fields=["first_name"])

        self.record.refresh_from_db()
        self.assertTrue(self.record.is_management_authorized)

    def test_password_change_preserves_authorization(self):
        self._create_authorized_contact()

        self.user.set_password("new-test-only-password")
        self.user.save(update_fields=["password"])

        self.record.refresh_from_db()
        self.assertTrue(self.record.is_management_authorized)

    def test_stale_record_cannot_bypass_revocation(self):
        self._create_authorized_contact()

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(authorization_status="revoked")

        self.assertFalse(self.record.is_management_authorized)

    def test_account_invalidation_preserves_membership(self):
        self._create_authorized_contact()

        membership, _ = AssociationMembership.objects.get_or_create(
            user=self.user,
            nominee=self.nominee,
            defaults={"is_active": True},
        )

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        membership.refresh_from_db()
        self.assertTrue(membership.is_active)
        self.assertFalse(self.record.is_management_authorized)


    def test_stale_full_save_after_invalidation(self):
        self._create_authorized_contact()
        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        with self.assertRaises(ValidationError):
            self.record.save()

        self.record.refresh_from_db()
        self.assertFalse(self.record.is_email_verified)
        self.assertFalse(self.record.is_management_authorized)

    def test_stale_partial_save_after_invalidation(self):
        self._create_authorized_contact()
        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(is_active=False)

        with self.assertRaises(ValidationError):
            self.record.save(update_fields=[
                "authorization_status"
            ])

        self.record.refresh_from_db()
        self.assertFalse(self.record.is_management_authorized)

    def test_account_invalidation_increments_revision(self):
        self._create_authorized_contact()
        previous = self.record.security_revision

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.security_revision,
            previous + 1,
        )

    def test_token_issuance_increments_revision(self):
        self.record.refresh_from_db()
        previous = self.record.security_revision

        issue_verification_token(self.record.pk)

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.security_revision,
            previous + 1,
        )

    def test_token_redemption_increments_revision(self):
        token = issue_verification_token(self.record.pk)
        self.record.refresh_from_db()
        previous = self.record.security_revision

        self.assertTrue(
            redeem_verification_token(
                self.record.pk,
                token,
            )
        )

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.security_revision,
            previous + 1,
        )

    def test_stale_save_after_token_redemption(self):
        token = issue_verification_token(self.record.pk)
        self.record.refresh_from_db()

        self.assertTrue(
            redeem_verification_token(
                self.record.pk,
                token,
            )
        )

        with self.assertRaises(ValidationError):
            self.record.save()

        self.record.refresh_from_db()
        self.assertTrue(self.record.is_email_verified)

    def test_fresh_partial_save_increments_revision(self):
        self.record.refresh_from_db()
        previous = self.record.security_revision

        self.record.review_notes = "Revision test"
        self.record.save(update_fields=["review_notes"])

        self.record.refresh_from_db()
        self.assertEqual(
            self.record.security_revision,
            previous + 1,
        )
        self.assertEqual(
            self.record.review_notes,
            "Revision test",
        )

    def test_refresh_allows_save_after_invalidation(self):
        self._create_authorized_contact()

        get_user_model().objects.filter(
            pk=self.user.pk
        ).update(email="replacement@example.com")

        self.record.refresh_from_db()
        self.record.review_notes = "Reviewed after invalidation"
        self.record.save(update_fields=["review_notes"])

        self.record.refresh_from_db()
        self.assertFalse(self.record.is_email_verified)
        self.assertFalse(self.record.is_management_authorized)
        self.assertEqual(
            self.record.review_notes,
            "Reviewed after invalidation",
        )


    def _assert_database_identity_reset(self):
        self.record.refresh_from_db()

        self.assertFalse(self.record.is_email_verified)
        self.assertFalse(self.record.is_management_authorized)
        self.assertEqual(
            self.record.authorization_status,
            "pending",
        )
        self.assertEqual(
            self.record.verification_token_hash,
            "",
        )
        self.assertIsNone(
            self.record.verification_token_issued_at
        )
        self.assertIsNone(
            self.record.verification_token_expires_at
        )
        self.assertIsNone(
            self.record.verification_token_used_at
        )
        self.assertIsNone(self.record.reviewed_by_id)
        self.assertIsNone(self.record.reviewed_at)

    def test_direct_email_change_resets_authorization(self):
        self._create_authorized_contact()

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(email="replacement@example.com")

        self._assert_database_identity_reset()

    def test_direct_user_change_resets_authorization(self):
        self._create_authorized_contact()

        replacement = get_user_model().objects.create_user(
            username="nac_replacement_account",
            email="nominee@example.com",
        )

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(user=replacement)

        self._assert_database_identity_reset()

    def test_direct_nominee_change_resets_authorization(self):
        self._create_authorized_contact()

        replacement = Nominee.objects.create(
            name="NAC Replacement Nominee",
            category=self.category,
        )

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(nominee=replacement)

        self._assert_database_identity_reset()

    def test_direct_role_change_resets_authorization(self):
        self._create_authorized_contact()

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(contact_role="manager")

        self._assert_database_identity_reset()

    def test_direct_email_restoration_cannot_restore_access(self):
        self._create_authorized_contact()

        records = NomineeContactVerification.objects.filter(
            pk=self.record.pk
        )

        records.update(email="replacement@example.com")
        records.update(email="nominee@example.com")

        self._assert_database_identity_reset()

    def test_direct_identity_restoration_cannot_restore_token(self):
        token = issue_verification_token(self.record.pk)

        records = NomineeContactVerification.objects.filter(
            pk=self.record.pk
        )

        records.update(contact_role="manager")
        records.update(contact_role="nominee")

        self.assertFalse(
            redeem_verification_token(
                self.record.pk,
                token,
            )
        )

        self._assert_database_identity_reset()

    def test_direct_revocation_increments_revision(self):
        self._create_authorized_contact()

        previous = self.record.security_revision

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(authorization_status="revoked")

        self.record.refresh_from_db()

        self.assertEqual(
            self.record.security_revision,
            previous + 1,
        )
        self.assertFalse(
            self.record.is_management_authorized
        )

    def test_stale_save_cannot_overwrite_direct_revocation(self):
        self._create_authorized_contact()

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(authorization_status="revoked")

        with self.assertRaises(ValidationError):
            self.record.save()

        self.record.refresh_from_db()

        self.assertEqual(
            self.record.authorization_status,
            "revoked",
        )

    def test_direct_identity_change_preserves_membership(self):
        self._create_authorized_contact()

        membership, _ = (
            AssociationMembership.objects.get_or_create(
                user=self.user,
                nominee=self.nominee,
                defaults={"is_active": True},
            )
        )

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(contact_role="manager")

        membership.refresh_from_db()

        self.assertTrue(membership.is_active)
        self._assert_database_identity_reset()

    def test_direct_unrelated_update_preserves_authorization(self):
        self._create_authorized_contact()

        previous = self.record.security_revision

        NomineeContactVerification.objects.filter(
            pk=self.record.pk
        ).update(review_notes="Direct update test")

        self.record.refresh_from_db()

        self.assertTrue(
            self.record.is_management_authorized
        )
        self.assertEqual(
            self.record.security_revision,
            previous,
        )
