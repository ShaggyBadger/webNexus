from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from missionlog.models import FuelType
from tankgauge.models import Store

from .models import VeederReading, VeederReadingBatch


class ManualReadingPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.staff = users.create_user(username="reading-staff", is_staff=True)
        cls.member = users.create_user(username="reading-member")
        store = Store.objects.create(store_num=809, store_name="History Store")
        cls.batch = VeederReadingBatch.objects.create(
            store=store, uploaded_by=cls.staff
        )
        cls.empty_batch = VeederReadingBatch.objects.create(
            store=store, uploaded_by=cls.staff
        )
        fuel, _ = FuelType.objects.get_or_create(name="Regular")
        VeederReading.objects.create(
            batch=cls.batch,
            tank_index=1,
            fuel_type=fuel,
            volume="1290.125",
            ullage="2005.025",
            height="17.125",
            acceptance_status="PENDING_REVIEW",
        )

    def test_manual_entry_and_history_use_staff_pages(self):
        entry_url = reverse("atg:manual_entry")
        history_url = reverse("atg:reading_history")
        detail_url = reverse("atg:reading_batch_detail", args=[self.batch.pk])

        for url in (entry_url, history_url, detail_url):
            self.assertEqual(self.client.get(url).status_code, 302)

        self.client.force_login(self.member)
        for url in (entry_url, history_url, detail_url):
            self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(self.staff)
        entry = self.client.get(entry_url)
        self.assertContains(entry, "Enter Gauge Readings")
        self.assertContains(entry, reverse("atg:reading_batch_create"))
        self.assertNotContains(entry, 'type="file"')
        history = self.client.get(history_url)
        self.assertContains(history, "History Store")
        self.assertContains(history, detail_url)
        empty_url = reverse("atg:reading_batch_detail", args=[self.empty_batch.pk])
        self.assertNotContains(history, empty_url)
        self.assertEqual(self.client.get(empty_url).status_code, 404)
        detail = self.client.get(detail_url)
        self.assertContains(detail, "1290.125")
        self.assertContains(detail, "17.125")
        self.assertContains(detail, "Pending review")

    def test_retired_entry_and_review_endpoints_are_gone(self):
        self.client.force_login(self.staff)
        for path in (
            "/atg/upload/",
            "/atg/archive/",
            "/atg/review-queue/",
            "/atg/api/v1/tickets/",
            "/atg/api/v1/tickets/quick-capture/",
            "/atg/api/v1/remote-ocr/instructions/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
