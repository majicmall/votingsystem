from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    AssociationMembership,
    Category,
    Nominee,
    NomineeContactVerification,
    NomineeLetterDelivery,
    VotingCampaign,
)
from .nominee_activation_email import (
    prepare_activation_verification,
)
from .nominee_authorization_service import (
    review_activation_contact,
)
from .nominee_account_integration import (
    prepare_reviewed_nominee_account,
)
from .nominee_final_authorization import (
    authorize_verified_nominee,
)
from .nominee_letter_dispatch import (
    dispatch_authorized_nomination_letter,
)


@override_settings(
    NOMINEE_ACTIVATION_ENABLED=True,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class NomineeActivationIntegrationTests(TransactionTestCase):

    def setUp(self):
        User = get_user_model()

        VotingCampaign.objects.update(
            is_active_campaign=False
        )

        self.campaign = VotingCampaign.objects.create(
            name="Integration Test Campaign",
            slug="integration-test-campaign",
            is_active_campaign=True,
            campaign_start_date=(
                timezone.now() - timedelta(days=1)
            ),
            campaign_end_date=(
                timezone.now() + timedelta(days=10)
            ),
        )

        self.category = Category.objects.create(
            name="Integration Test Category",
            slug="integration-test-category",
        )

        self.nominee = Nominee.objects.create(
            name="Integration Test Nominee",
            category=self.category,
            campaign=self.campaign,
            approval_status="approved",
            is_active=True,
        )

        self.reviewer = User.objects.create_superuser(
            username="integration_reviewer",
            email="reviewer@example.com",
            password="TestOnlyReviewerPassword2026!",
        )

        self.email = "integration@example.com"

        self.record = (
            NomineeContactVerification.objects.create(
                nominee=self.nominee,
                email=self.email,
            )
        )

        mail.get_connection()
        mail.outbox.clear()

    def verify_contact(self):
        prepared = prepare_activation_verification(
            self.record.pk
        )

        self.assertIsNotNone(prepared)

        response = self.client.post(
            reverse("nominee_activation_verify"),
            {
                "id": self.record.pk,
                "token": prepared["token"],
            },
        )

        self.assertEqual(response.status_code, 200)

        self.record.refresh_from_db()

        self.assertIsNotNone(
            self.record.email_verified_at
        )

    def complete_authorization(self):
        self.verify_contact()

        review_activation_contact(
            verification_id=self.record.pk,
            reviewer=self.reviewer,
            notes="Test identity evidence reviewed.",
        )

        result = prepare_reviewed_nominee_account(
            verification_id=self.record.pk,
            reviewer=self.reviewer,
            contact_role="nominee",
        )

        self.record.refresh_from_db()

        self.assertIsNone(
            self.record.email_verified_at
        )

        self.verify_contact()

        authorize_verified_nominee(
            verification_id=self.record.pk,
            reviewer=self.reviewer,
            notes="Test final identity authorization.",
            expected_revision=self.record.security_revision,
        )

        self.record.refresh_from_db()

        self.assertTrue(
            self.record.is_management_authorized
        )

        self.assertTrue(
            AssociationMembership.objects.filter(
                nominee=self.nominee,
                user_id=result["user_id"],
                is_active=True,
            ).exists()
        )

        return get_user_model().objects.get(
            pk=result["user_id"]
        )

    def dispatch(self):
        return dispatch_authorized_nomination_letter(
            verification_id=self.record.pk,
            reviewer=self.reviewer,
        )

    def test_new_account_authorization_and_letter(self):
        user = self.complete_authorization()

        self.assertFalse(user.has_usable_password())

        self.assertEqual(
            self.dispatch(),
            "smtp_accepted",
        )

        self.assertEqual(len(mail.outbox), 1)

        self.assertIn(
            "/nominee/activate/password/",
            mail.outbox[0].body,
        )

        self.nominee.refresh_from_db()

        self.assertEqual(
            self.nominee.contact_email,
            self.email,
        )

        self.assertIsNotNone(
            self.nominee.approval_notice_sent_at
        )

        delivery = NomineeLetterDelivery.objects.get(
            verification=self.record
        )

        self.assertEqual(delivery.status, "accepted")

        self.assertIsNotNone(delivery.accepted_at)

        user.refresh_from_db()

        self.assertFalse(user.has_usable_password())

    def test_existing_password_and_membership_preserved(self):
        User = get_user_model()

        user = User.objects.create_user(
            username=self.email,
            email=self.email,
            password="ExistingTestPassword2026!",
        )

        original_password = user.password

        membership = AssociationMembership.objects.create(
            nominee=self.nominee,
            user=user,
            is_active=True,
        )

        authorized_user = self.complete_authorization()

        self.assertEqual(
            authorized_user.pk,
            user.pk,
        )

        self.assertEqual(
            self.dispatch(),
            "smtp_accepted",
        )

        self.assertEqual(
            self.dispatch(),
            "previously_sent",
        )

        self.assertEqual(len(mail.outbox), 1)

        user.refresh_from_db()
        membership.refresh_from_db()

        self.assertEqual(
            user.password,
            original_password,
        )

        self.assertTrue(membership.is_active)

        self.assertEqual(
            AssociationMembership.objects.filter(
                nominee=self.nominee,
                user=user,
            ).count(),
            1,
        )

    def test_uncertain_delivery_blocks_automatic_retry(self):
        self.complete_authorization()

        with patch(
            "ballot.nominee_letter_dispatch."
            "send_nominee_approved_email",
            side_effect=TimeoutError(
                "Simulated SMTP timeout"
            ),
        ) as sender:

            with self.assertRaises(ValidationError):
                self.dispatch()

            with self.assertRaises(ValidationError):
                self.dispatch()

            self.assertEqual(sender.call_count, 1)

        delivery = NomineeLetterDelivery.objects.get(
            verification=self.record
        )

        self.assertEqual(
            delivery.status,
            "uncertain",
        )

        self.nominee.refresh_from_db()

        self.assertIsNone(
            self.nominee.approval_notice_sent_at
        )

        self.assertEqual(len(mail.outbox), 0)

    def test_unverified_contact_cannot_receive_letter(self):
        with self.assertRaises(ValidationError):
            self.dispatch()

        self.assertEqual(
            NomineeLetterDelivery.objects.count(),
            0,
        )

        self.assertEqual(len(mail.outbox), 0)

    def test_ordinary_user_cannot_dispatch_letter(self):
        user = get_user_model().objects.create_user(
            username="ordinary_test_user",
            password="OrdinaryTestPassword2026!",
        )

        with self.assertRaises(PermissionDenied):
            dispatch_authorized_nomination_letter(
                verification_id=self.record.pk,
                reviewer=user,
            )

        self.assertEqual(len(mail.outbox), 0)

    def test_stale_authorization_revision_rejected(self):
        self.verify_contact()

        review_activation_contact(
            verification_id=self.record.pk,
            reviewer=self.reviewer,
            notes="Test identity review.",
        )

        prepare_reviewed_nominee_account(
            verification_id=self.record.pk,
            reviewer=self.reviewer,
            contact_role="nominee",
        )

        self.verify_contact()

        with self.assertRaises(ValidationError):
            authorize_verified_nominee(
                verification_id=self.record.pk,
                reviewer=self.reviewer,
                notes="Stale authorization test.",
                expected_revision=(
                    self.record.security_revision + 1
                ),
            )

        self.assertFalse(
            AssociationMembership.objects.filter(
                nominee=self.nominee,
                is_active=True,
            ).exists()
        )

    @override_settings(
        NOMINEE_ACTIVATION_ENABLED=False
    )
    def test_disabled_activation_blocks_dispatch(self):
        with self.assertRaises(ValidationError):
            self.dispatch()

        self.assertEqual(len(mail.outbox), 0)


    def test_secure_password_creation(self):
        from urllib.parse import urlsplit
        from .nominee_activation_letter import (
            build_nominee_password_setup_url,
        )

        user = self.complete_authorization()

        setup_url = build_nominee_password_setup_url(
            user, self.record
        )

        setup_path = urlsplit(setup_url).path

        response = self.client.get(setup_path)

        self.assertEqual(response.status_code, 302)

        password = "NewPersonalTestPassword2026!"

        response = self.client.post(
            response["Location"],
            {
                "new_password1": password,
                "new_password2": password,
            },
        )

        self.assertIn(
            response.status_code,
            [200, 302],
        )

        user.refresh_from_db()

        self.assertTrue(
            user.check_password(password)
        )

        original_hash = user.password

        self.client.get(setup_path)

        user.refresh_from_db()

        self.assertEqual(
            user.password,
            original_hash,
        )

    def test_outreach_team_browser_restrictions(self):
        from django.contrib.auth.models import Group
        from .nominee_outreach_access import (
            OUTREACH_GROUP,
        )

        group, _ = Group.objects.get_or_create(
            name=OUTREACH_GROUP
        )

        self.assertEqual(
            group.permissions.count(), 0
        )

        user = get_user_model().objects.create_user(
            username="outreach_integration_test",
            password="OutreachTestPassword2026!",
        )

        user.groups.add(group)

        self.client.force_login(user)

        dashboard = reverse(
            "nominee_outreach_dashboard"
        )

        response = self.client.get(dashboard)

        self.assertEqual(response.status_code, 200)

        for restricted_path in [
            "/admin/",
            "/staff/",
            "/association/dashboard/",
        ]:
            response = self.client.get(
                restricted_path
            )

            self.assertEqual(
                response.status_code, 302
            )

            self.assertEqual(
                response["Location"], dashboard
            )

            response = self.client.post(
                restricted_path, {}
            )

            self.assertEqual(
                response.status_code, 403
            )

        profile_path = (
            f"/nominee/{self.nominee.pk}/"
        )

        response = self.client.get(profile_path)

        self.assertEqual(
            response.status_code, 200
        )

        response = self.client.post(
            profile_path, {}
        )

        self.assertEqual(
            response.status_code, 403
        )

    def test_ordinary_account_denied_outreach(self):
        user = get_user_model().objects.create_user(
            username="ordinary_outreach_test",
            password="OrdinaryTestPassword2026!",
        )

        self.client.force_login(user)

        response = self.client.get(
            reverse("nominee_outreach_dashboard")
        )

        self.assertEqual(
            response.status_code, 403
        )

    def test_superuser_can_access_outreach(self):
        self.client.force_login(self.reviewer)

        response = self.client.get(
            reverse("nominee_outreach_dashboard")
        )

        self.assertEqual(
            response.status_code, 200
        )


    def test_gateway_membership_invalidation(self):
        from .models import AssociationMembership
        from .nominee_verification import invalidate_verification
        from .views import _user_can_manage_nominee

        user = self.complete_authorization()

        membership = AssociationMembership.objects.get(
            user=user,
            nominee=self.nominee,
        )

        self.assertTrue(
            membership.requires_gateway_authorization
        )
        self.assertTrue(
            _user_can_manage_nominee(user, self.nominee)
        )

        invalidate_verification(self.record.pk)

        membership.refresh_from_db()

        self.assertFalse(membership.has_management_access)
        self.assertFalse(
            _user_can_manage_nominee(user, self.nominee)
        )


    def test_legacy_membership_survives_invalidation(self):
        from .models import AssociationMembership
        from .nominee_verification import invalidate_verification
        from .views import _user_can_manage_nominee

        user = self.complete_authorization()

        # Simulate independently established legacy access
        # inside the isolated test database only.
        AssociationMembership.objects.filter(
            user=user,
            nominee=self.nominee,
        ).update(requires_gateway_authorization=False)

        invalidate_verification(self.record.pk)

        self.assertTrue(
            _user_can_manage_nominee(user, self.nominee)
        )


    def test_legacy_notice_duplicate_guard(self):
        from unittest.mock import patch
        from django.utils import timezone
        from .models import Nominee

        stale = Nominee.objects.get(pk=self.nominee.pk)

        Nominee.objects.filter(
            pk=self.nominee.pk
        ).update(
            approval_notice_sent_at=timezone.now()
        )

        with patch.object(
            Nominee,
            "_send_existing_approval_notice",
        ) as original:
            result = stale.send_approval_notice()

        self.assertIsNone(result)
        original.assert_not_called()


    def test_legacy_notice_normal_path_preserved(self):
        from unittest.mock import patch
        from .models import Nominee

        with patch.object(
            Nominee,
            "_send_existing_approval_notice",
            return_value="legacy-result",
        ) as original:
            result = self.nominee.send_approval_notice()

        self.assertEqual(result, "legacy-result")
        original.assert_called_once_with(
            user=None,
            temporary_password=None,
        )


    def test_legacy_notice_cannot_bypass_gateway(self):
        from unittest.mock import patch
        from .models import Nominee

        self.complete_authorization()

        with patch.object(
            Nominee,
            "_send_existing_approval_notice",
        ) as original:
            result = self.nominee.send_approval_notice()

        self.assertIsNone(result)
        original.assert_not_called()


    def test_multiple_categories_share_one_account(self):
        from django.contrib.auth import get_user_model
        from .models import (
            Category,
            Nominee,
            NomineeContactVerification,
            AssociationMembership,
        )

        user = self.complete_authorization()

        user.set_password("TestOnlyExistingPassword2026!")
        user.save(update_fields=["password"])

        original_password = user.password

        original_nominee = self.nominee
        original_record = self.record

        second_category = Category.objects.create(
            name="Second Integration Category",
            slug="second-integration-category",
        )

        second_nominee = Nominee.objects.create(
            name=original_nominee.name,
            category=second_category,
            campaign=self.campaign,
            approval_status="approved",
            is_active=True,
        )

        second_record = (
            NomineeContactVerification.objects.create(
                nominee=second_nominee,
                email=self.email,
            )
        )

        self.assertFalse(
            AssociationMembership.objects.filter(
                user=user,
                nominee=second_nominee,
            ).exists()
        )

        self.nominee = second_nominee
        self.record = second_record

        second_user = self.complete_authorization()

        self.assertEqual(second_user.pk, user.pk)

        user.refresh_from_db()

        self.assertEqual(user.password, original_password)

        self.assertEqual(
            get_user_model().objects.filter(
                email__iexact=self.email,
            ).count(),
            1,
        )

        memberships = AssociationMembership.objects.filter(
            user=user,
            nominee_id__in=[
                original_nominee.pk,
                second_nominee.pk,
            ],
        )

        self.assertEqual(memberships.count(), 2)

        self.assertTrue(
            all(
                membership.has_management_access
                for membership in memberships
            )
        )

        original_record.refresh_from_db()

        self.assertTrue(
            original_record.is_management_authorized
        )


    def test_concurrent_letter_delivery(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        from django.db import connection, connections
        from django.contrib.auth import get_user_model
        from .models import NomineeLetterDelivery
        from .nominee_letter_dispatch import (
            dispatch_authorized_nomination_letter,
        )

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locking required.")

        self.complete_authorization()

        verification_id = self.record.pk
        reviewer_id = self.reviewer.pk

        barrier = Barrier(2)

        def worker():
            try:
                reviewer = get_user_model().objects.get(
                    pk=reviewer_id
                )

                barrier.wait(timeout=10)

                try:
                    return dispatch_authorized_nomination_letter(
                        verification_id=verification_id,
                        reviewer=reviewer,
                    )
                except Exception as exc:
                    return exc
            finally:
                connections.close_all()

        with patch(
            "ballot.nominee_letter_dispatch.send_nominee_approved_email"
        ) as sender:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(worker)
                second = executor.submit(worker)

                results = [
                    first.result(timeout=30),
                    second.result(timeout=30),
                ]

            self.assertEqual(
                sender.call_count,
                1,
                msg=str(results),
            )

        deliveries = NomineeLetterDelivery.objects.filter(
            verification_id=verification_id,
            purpose="nomination",
        )

        self.assertEqual(deliveries.count(), 1)

        self.assertEqual(
            deliveries.get().status,
            "accepted",
        )

        self.nominee.refresh_from_db()

        self.assertIsNotNone(
            self.nominee.approval_notice_sent_at
        )
