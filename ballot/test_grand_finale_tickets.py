from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.utils import timezone

from ballot.models import (
    GrandFinaleTicketRequest,
    VotingCampaign,
    Vote,
)


@override_settings(
    ALLOWED_HOSTS=["testserver"],
    SECURE_SSL_REDIRECT=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class GrandFinaleTests(TestCase):

    def setUp(self):
        VotingCampaign.objects.filter(
            is_active_campaign=True
        ).update(is_active_campaign=False)

        self.campaign = VotingCampaign.objects.create(
            name="Test Awards Campaign",
            slug="test-awards-campaign",
            is_active_campaign=True,
            voting_enabled=True,
            campaign_start_date=timezone.now() - timedelta(days=30),
            campaign_end_date=timezone.now() - timedelta(days=1),
        )

        self.url = reverse("grand_finale_tickets")

        self.data = {
            "name": "Test Guest",
            "email": "guest@example.com",
            "phone": "",
            "regular_quantity": 2,
            "vip_quantity": 0,
        }

    @patch("ballot.grand_finale.registration_open", return_value=True)
    def test_ticket_registration(self, available):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            self.url,
            self.data,
            follow=True,
        )

        self.assertContains(
            response,
            "Your ticket request has been received",
        )

        record = GrandFinaleTicketRequest.objects.get()

        self.assertEqual(record.regular_quantity, 2)
        self.assertEqual(record.vip_quantity, 0)
        self.assertEqual(record.regular_unit_price, 25)
        self.assertEqual(record.estimated_total, 50)
        self.assertEqual(record.estimated_total, 50)
        self.assertEqual(record.status, "received")

        self.client.post(self.url, self.data)

        self.assertEqual(
            GrandFinaleTicketRequest.objects.count(),
            1,
        )

    @patch("ballot.grand_finale.registration_open", return_value=True)
    def test_invalid_ticket_quantities(self, available):
        self.client.get(self.url)

        self.client.post(
            self.url,
            {
                **self.data,
                "regular_quantity": 0,
                "vip_quantity": 0,
            },
        )

        self.assertEqual(
            GrandFinaleTicketRequest.objects.count(),
            0,
        )

    @patch("ballot.grand_finale.registration_open", return_value=False)
    def test_closed_registration(self, available):
        response = self.client.post(
            self.url,
            self.data,
        )

        self.assertContains(
            response,
            "Ticket Registration Is Closed",
        )

        self.assertEqual(
            GrandFinaleTicketRequest.objects.count(),
            0,
        )

    @patch("ballot.grand_finale.registration_open", return_value=True)
    def test_directory_available_after_voting(self, available):
        response = self.client.get(reverse("ballot"))

        self.assertContains(
            response,
            "ATL's Hottest Directory",
        )

        self.assertContains(
            response,
            "REGISTER FOR TICKETS",
        )

        self.assertTrue(self.campaign.has_voting_ended)
        self.assertFalse(self.campaign.is_voting_open)

    @patch("ballot.grand_finale.registration_open", return_value=True)
    def test_expired_voting_blocked(self, available):
        count_before = Vote.objects.count()

        response = self.client.get(
            reverse("ballot_review")
        )

        self.assertContains(
            response,
            "Official Voting Has Ended",
        )

        self.assertEqual(
            Vote.objects.count(),
            count_before,
        )

    @patch("ballot.grand_finale.registration_open", return_value=True)
    def test_csrf_protection(self, available):
        client = Client(enforce_csrf_checks=True)

        client.get(self.url)

        response = client.post(
            self.url,
            self.data,
        )

        self.assertEqual(response.status_code, 403)

        self.assertEqual(
            GrandFinaleTicketRequest.objects.count(),
            0,
        )

    def test_future_voting_reactivation(self):
        self.campaign.campaign_end_date = (
            timezone.now() + timedelta(days=30)
        )

        self.campaign.save(
            update_fields=["campaign_end_date"]
        )

        self.assertFalse(self.campaign.has_voting_ended)
        self.assertTrue(self.campaign.is_voting_open)
