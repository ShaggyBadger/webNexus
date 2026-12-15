from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from missionlog.models import FuelType
from tankgauge.models import Store, StoreTankMapping, TankEstimation, TankType

from .models import VeederReading, VeederReadingBatch, VeederReadingPreflightToken
from .services.auto_mapper import AutoMapperService


class VeederStaffPageAccessTests(TestCase):
    def setUp(self):
        self.normal_user = User.objects.create_user(username="normaluser")
        self.staff_user = User.objects.create_user(username="staffuser", is_staff=True)
        self.store = Store.objects.create(store_num=101, store_name="Store 101")
        self.batch = VeederReadingBatch.objects.create(store=self.store)
        fuel_type = FuelType.objects.create(name="Regular")
        VeederReading.objects.create(
            batch=self.batch,
            fuel_type=fuel_type,
            tank_index=1,
            volume="4200.001",
            ullage="5799.999",
            height="40.125",
        )
        self.urls = [
            "/atg/entry/",
            "/atg/history/",
            reverse("atg:reading_batch_detail", kwargs={"pk": self.batch.pk}),
        ]

    def test_non_staff_cannot_access_atg_pages(self):
        self.client.force_login(self.normal_user)
        for url in self.urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_staff_can_access_atg_pages(self):
        self.client.force_login(self.staff_user)
        for url in self.urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_reading_admin_searches_by_store_number_and_batch_id(self):
        admin_user = User.objects.create_superuser(username="veeder-admin")
        self.client.force_login(admin_user)
        url = reverse("admin:atg_veederreading_changelist")
        reading = self.batch.readings.get()

        for query in (str(self.store.store_num), self.batch.pk):
            with self.subTest(query=query):
                response = self.client.get(url, {"q": query})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context["cl"].result_list), [reading])


class VeederAdminCorrectionTests(TestCase):
    def test_reject_mistaken_reading_then_verify_the_90_percent_endpoint(self):
        admin_user = User.objects.create_superuser(username="capacity-reviewer")
        self.client.force_login(admin_user)
        store = Store.objects.create(store_num=102, store_name="Capacity Review Fixture")
        fuel = FuelType.objects.create(name="Diesel")
        tank_type = TankType.objects.create(name="AUTO_REVIEW_FIXTURE")
        mapping = StoreTankMapping.objects.create(
            store=store, tank_index=1, fuel_type="diesel", tank_type=tank_type,
            physical_capacity_gallons=9000, capacity_verified=True,
            capacity_source="MANUAL_VERIFIED", ullage_endpoint_percent_exact=100,
        )
        original_estimate = TankEstimation.objects.create(
            tank_mapping=mapping, radius=48, length=400, algorithm_version="fixture",
            confidence=0.9, sample_count=2,
        )
        observed_at = timezone.now()
        correct_batch = VeederReadingBatch.objects.create(
            store=store, ticket_timestamp=observed_at,
        )
        wrong_batch = VeederReadingBatch.objects.create(
            store=store, ticket_timestamp=observed_at,
        )
        correct = VeederReading.objects.create(
            batch=correct_batch, fuel_type=fuel, tank_index=1, height=48,
            volume=5000, ullage=4000,
        )
        wrong = VeederReading.objects.create(
            batch=wrong_batch, fuel_type=fuel, tank_index=1, height=48,
            volume=5000, ullage=5000,
        )
        other_tank = VeederReading.objects.create(
            batch=wrong_batch, fuel_type=fuel, tank_index=2, height=48,
            volume=5000, ullage=4000,
        )

        readings_url = reverse("admin:atg_veederreading_changelist")
        selection = {"action": "reject_selected_readings", "_selected_action": [wrong.pk]}
        preview = self.client.post(readings_url, selection)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["readings"], [wrong])
        reason = "The ticket shows 4000 gallons of ullage."
        response = self.client.post(readings_url, {
            **selection, "preview": preview.context["form"]["preview"].value(),
            "reason": reason, "confirm": "on",
        })
        self.assertEqual(response.status_code, 302)
        wrong.refresh_from_db()
        other_tank.refresh_from_db()
        original_estimate.refresh_from_db()
        self.assertEqual(wrong.acceptance_status, "REJECTED")
        self.assertEqual(other_tank.acceptance_status, "ACCEPTED")
        self.assertEqual(wrong.batch, wrong_batch)
        self.assertEqual(wrong.ullage, Decimal("5000"))
        self.assertTrue(wrong.reviews.filter(changed_by=admin_user, reason=reason).exists())
        self.assertFalse(original_estimate.is_active)

        capacity_url = reverse("admin:tankgauge_storetankmapping_capacity_review", args=[mapping.pk])
        preview = self.client.post(capacity_url, {"basis": "90", "confirm_basis": "on"})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(Decimal(preview.context["preview"]["capacity"]), Decimal("10000"))
        self.assertEqual(preview.context["safe_fill"], Decimal("9000"))
        response = self.client.post(capacity_url, {
            "apply": "1", "preview": preview.context["confirmation"]["preview"].value(),
            "reason": "Original ticket confirms its 90 percent endpoint.",
            "confirm": "on",
        })
        self.assertEqual(response.status_code, 302)
        mapping.refresh_from_db()
        self.assertEqual(mapping.physical_capacity_gallons, Decimal("10000"))
        self.assertEqual(mapping.ullage_endpoint_percent_exact, Decimal("90"))
        self.assertEqual(mapping.capacity_history.get().source_evidence_ids, [correct.pk])

        selection["action"] = "restore_selected_readings"
        preview = self.client.post(readings_url, selection)
        response = self.client.post(readings_url, {
            **selection, "preview": preview.context["form"]["preview"].value(),
            "reason": "Restore this observation for the audit test.", "confirm": "on",
        })
        self.assertEqual(response.status_code, 302)
        wrong.refresh_from_db()
        self.assertEqual(wrong.acceptance_status, "ACCEPTED")
        self.assertEqual(wrong.reviews.count(), 2)


class VeederAPITestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", is_staff=True)
        self.store = Store.objects.create(store_num=101, store_name="Store 101")
        self.fuel_type = FuelType.objects.create(name="Regular")
        self.client.force_login(self.user)
        self.url = reverse("atg:reading_batch_create")
        self.reading = {
            "tank_index": 2,
            "fuel_type": self.fuel_type.id,
            "volume": "4200.001",
            "ullage": "5799.999",
            "height": "40.125",
            "temp": 68.4,
            "water": 0.5,
        }
        self.payload = {"store": self.store.pk, "readings": [self.reading]}

    def preflight(self):
        response = self.client.post(
            reverse("atg:readings_preflight"), self.payload, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return response.data["data"]["rows"][0]["preflight_token"]

    def test_manual_batch_saves_exact_readings_and_triggers_mapping(self):
        data = {
            **self.payload,
            "notes": "Manual observation",
            "preflight_tokens": [self.preflight()],
        }
        fake_estimation = SimpleNamespace(id=999, radius=60.0)
        with patch(
            "atg.services.auto_mapper.EstimationService.run_virtual_estimation",
            return_value=fake_estimation,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.url, data, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        batch = VeederReadingBatch.objects.get(pk=response.data["id"])
        self.assertEqual(batch.store, self.store)
        self.assertEqual(batch.uploaded_by, self.user)
        self.assertEqual(batch.notes, "Manual observation")
        reading = batch.readings.get()
        self.assertEqual(reading.volume, Decimal("4200.001"))
        self.assertEqual(reading.ullage, Decimal("5799.999"))
        self.assertEqual(reading.height, Decimal("40.125"))
        self.assertEqual(reading.acceptance_status, "ACCEPTED")
        self.assertEqual(reading.accepted_by, self.user)
        self.assertTrue(reading.is_user_corrected)
        mapping = StoreTankMapping.objects.get(store=self.store, tank_index=2)
        self.assertTrue(mapping.tank_type.name.startswith("AUTO_101_T2_REGULAR"))

    def test_mapping_failure_does_not_rollback_batch(self):
        data = {**self.payload, "preflight_tokens": [self.preflight()]}
        with patch(
            "atg.services.reading_batches.AutoMapperService.trigger_updates",
            side_effect=RuntimeError("simulated mapping error"),
        ) as trigger:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.url, data, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(VeederReadingBatch.objects.get().readings.count(), 1)
        trigger.assert_called_once_with(self.store, "Regular", 2)

    def test_missing_token_does_not_create_batch(self):
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("preflight_tokens", response.data["error"]["details"])
        self.assertFalse(VeederReadingBatch.objects.exists())

    def test_duplicate_tank_indices_are_rejected(self):
        data = {
            **self.payload,
            "readings": [self.reading, self.reading],
            "preflight_tokens": [self.preflight()],
        }
        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Duplicate tank indices", response.data["error"]["message"])
        self.assertFalse(VeederReadingBatch.objects.exists())

    def test_preflight_rejects_reuse_and_binds_decimal_values(self):
        token_id = self.preflight()
        data = {**self.payload, "preflight_tokens": [token_id]}
        changed = {**data, "readings": [{**self.reading, "volume": "4200.002"}]}
        response = self.client.post(self.url, changed, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("changed after preflight", response.data["error"]["message"])
        self.assertFalse(VeederReadingBatch.objects.exists())

        other_staff = User.objects.create_user(username="other-staff", is_staff=True)
        self.client.force_login(other_staff)
        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("tokens are invalid", response.data["error"]["message"])
        self.assertFalse(VeederReadingBatch.objects.exists())

        self.client.force_login(self.user)
        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        token = VeederReadingPreflightToken.objects.get(pk=token_id)
        self.assertEqual(token.consumed_by_batch_id, response.data["id"])

        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("already consumed", response.data["error"]["message"])
        self.assertEqual(VeederReadingBatch.objects.count(), 1)

    def test_unusual_reading_requires_override_reason(self):
        token_id = self.preflight()
        VeederReadingPreflightToken.objects.filter(pk=token_id).update(
            decision=VeederReadingPreflightToken.DECISION_NEEDS_REVIEW
        )
        data = {**self.payload, "preflight_tokens": [token_id]}
        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Override reason is required", response.data["error"]["message"])
        self.assertFalse(VeederReadingBatch.objects.exists())
        response = self.client.post(
            self.url,
            {**data, "preflight_override_reasons": {token_id: "Checked the reading"}},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

    def test_non_staff_cannot_submit_or_read_data(self):
        normal_user = User.objects.create_user(username="normaluser")
        self.client.force_login(normal_user)
        requests = [
            self.client.post(self.url, self.payload, format="json"),
            self.client.post(
                reverse("atg:readings_preflight"), self.payload, format="json"
            ),
            self.client.get(reverse("atg:reading-list")),
            self.client.get(reverse("atg:store-list")),
            self.client.get(reverse("atg:veeder_stats")),
            self.client.get(
                reverse(
                    "atg:store_tank_profile_api",
                    kwargs={"store_num": self.store.store_num},
                )
            ),
        ]
        for response in requests:
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_retired_endpoints_and_multipart_upload_are_unavailable(self):
        for url in (
            "/atg/upload/",
            "/atg/api/v1/tickets/",
            "/atg/api/v1/tickets/quick-capture/",
            "/atg/api/v1/remote-ocr/fetch-job/",
            "/atg/api/v1/review-queue/",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {}).status_code, 404)
        response = self.client.post(
            self.url, {"store": self.store.id}, format="multipart"
        )
        self.assertEqual(response.status_code, status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)

    def test_auto_mapping_preserves_single_reading_identity_when_geometry_pending(self):
        batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )
        VeederReading.objects.create(
            batch=batch,
            tank_index=8,
            fuel_type=self.fuel_type,
            volume=8000,
            ullage=4000,
            height=40.0,
        )

        with patch(
            "atg.services.auto_mapper.EstimationService.run_virtual_estimation",
            return_value=None,
        ):
            created = AutoMapperService.ensure_mapping(
                self.store,
                self.fuel_type.name,
                8,
            )

        self.assertTrue(created)
        mapping = StoreTankMapping.objects.get(
            store=self.store,
            tank_index=8,
            fuel_type="regular",
        )
        self.assertEqual(mapping.tank_type.capacity, 12000)
        self.assertIsNone(mapping.tank_type.max_depth)

    def test_store_tank_profile_api_returns_locked_known_tanks(self):
        tank_type = TankType.objects.create(name="10k96", capacity=10003, max_depth=96)
        StoreTankMapping.objects.create(
            store=self.store,
            tank_type=tank_type,
            fuel_type="regular",
            tank_index=1,
        )
        batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )
        VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=5000,
            ullage=5003,
            height=50.0,
            is_user_corrected=True,
        )

        url = reverse(
            "atg:store_tank_profile_api",
            kwargs={"store_num": self.store.store_num},
        )
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payload = response.json()
        self.assertEqual(payload["store"]["store_num"], self.store.store_num)
        self.assertEqual(len(payload["known_tanks"]), 1)
        self.assertEqual(payload["known_tanks"][0]["tank_index"], 1)
        self.assertEqual(payload["known_tanks"][0]["fuel_type_name"], "Regular")
        self.assertEqual(payload["known_tanks"][0]["baseline_capacity"], 10003)
        self.assertTrue(payload["known_tanks"][0]["locked_identity"])

    def test_store_tank_profile_api_marks_unverified_mapping_as_editable(self):
        tank_type = TankType.objects.create(name="12k96", capacity=12030, max_depth=96)
        StoreTankMapping.objects.create(
            store=self.store,
            tank_type=tank_type,
            fuel_type="regular",
            tank_index=1,
        )

        url = reverse(
            "atg:store_tank_profile_api",
            kwargs={"store_num": self.store.store_num},
        )
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payload = response.json()
        self.assertEqual(payload["known_tanks"], [])

    def test_store_tank_profile_prefers_veeder_estimation_capacity(self):
        tank_type = TankType.objects.create(name="8k96", capacity=8000, max_depth=96)
        mapping = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=tank_type,
            fuel_type="regular",
            tank_index=1,
        )
        TankEstimation.objects.create(
            tank_mapping=mapping,
            radius=30.0,
            length=100.0,
            confidence=0.9,
            mean_error=5.0,
            max_error=8.0,
            sample_count=5,
            algorithm_version="v1",
            diagnostics={"capacity": 9000.0},
            is_active=True,
        )
        batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )
        VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=6000,
            ullage=3000,
            height=50.0,
        )

        url = reverse(
            "atg:store_tank_profile_api",
            kwargs={"store_num": self.store.store_num},
        )
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payload = response.json()
        self.assertEqual(payload["known_tanks"][0]["baseline_capacity"], 9000)
        self.assertEqual(
            payload["known_tanks"][0]["baseline_source"],
            "veeder_estimation",
        )

    def test_store_tank_profile_does_not_resurrect_removed_tanks_from_history(self):
        tank_type = TankType.objects.create(name="10k96", capacity=10003, max_depth=96)
        StoreTankMapping.objects.create(
            store=self.store,
            tank_type=tank_type,
            fuel_type="regular",
            tank_index=1,
        )
        batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )
        VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=5000,
            ullage=5003,
            height=50.0,
        )
        # Tank 2 is historical data only, as it would be after its mapping was
        # removed from the current Site Intelligence configuration.
        VeederReading.objects.create(
            batch=batch,
            tank_index=2,
            fuel_type=self.fuel_type,
            volume=4000,
            ullage=6000,
            height=40.0,
        )

        url = reverse(
            "atg:store_tank_profile_api",
            kwargs={"store_num": self.store.store_num},
        )
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [
                (tank["tank_index"], tank["fuel_type_name"])
                for tank in response.json()["known_tanks"]
            ],
            [(1, "Regular")],
        )

    def test_store_typeahead_search(self):
        Store.objects.create(store_num=202, store_name="Store 202")

        url = reverse("atg:store-list")
        response = self.client.get(url, {"search": "101"})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["store_num"], 101)

    def test_reading_viewset_is_read_only(self):
        batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )
        reading = VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=5000,
            ullage=1200,
            height=92.5,
        )

        url = reverse("atg:reading-list")
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)

        url = reverse("atg:reading-detail", kwargs={"pk": reading.id})
        response = self.client.patch(url, {"volume": 5500})
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        reading.refresh_from_db()
        self.assertEqual(reading.volume, 5000)

    def test_stats_view(self):
        batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )
        VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=5000,
            ullage=1200,
            height=92.5,
        )

        url = reverse("atg:veeder_stats")
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], "success")
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["data"][0]["volume_gal"], 5000)


class ResolveTankConflictsCommandTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(store_num=7974, store_name="Conflict Store")
        self.fuel_type = FuelType.objects.create(name="Diesel")

        self.manual_tank_type = TankType.objects.create(name="Manual Diesel Tank")
        self.auto_tank_type = TankType.objects.create(name="AUTO_7974_T4_DIESEL")

    def test_commit_replaces_confirmed_auto_with_manual_mapping(self):
        manual = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.manual_tank_type,
            fuel_type="diesel",
            tank_index=5,
        )
        auto = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.auto_tank_type,
            fuel_type="diesel",
            tank_index=4,
        )

        batch = VeederReadingBatch.objects.create(store=self.store)
        VeederReading.objects.create(
            batch=batch,
            tank_index=4,
            fuel_type=self.fuel_type,
            volume=3000,
            ullage=7000,
            height=45.0,
        )

        call_command(
            "resolve_tank_conflicts", "--store", str(self.store.store_num), "--commit"
        )

        manual.refresh_from_db()
        self.assertEqual(manual.tank_index, 4)
        self.assertFalse(
            StoreTankMapping.objects.filter(id=auto.id).exists(),
        )

    def test_dry_run_does_not_modify_mappings(self):
        manual = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.manual_tank_type,
            fuel_type="diesel",
            tank_index=5,
        )
        auto = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.auto_tank_type,
            fuel_type="diesel",
            tank_index=4,
        )

        batch = VeederReadingBatch.objects.create(store=self.store)
        VeederReading.objects.create(
            batch=batch,
            tank_index=4,
            fuel_type=self.fuel_type,
            volume=3000,
            ullage=7000,
            height=45.0,
        )

        call_command("resolve_tank_conflicts", "--store", str(self.store.store_num))

        manual.refresh_from_db()
        self.assertEqual(manual.tank_index, 5)
        self.assertTrue(
            StoreTankMapping.objects.filter(id=auto.id).exists(),
        )


class SanitizeVeederReadingsCommandTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(store_num=8123, store_name="Sanitize Store")
        self.user = User.objects.create_user(
            username="sanitize", password="password123"
        )
        self.fuel_type = FuelType.objects.create(name="Diesel")
        self.batch = VeederReadingBatch.objects.create(
            store=self.store, uploaded_by=self.user
        )

    def test_dry_run_does_not_delete_invalid_rows(self):
        reading = VeederReading.objects.create(
            batch=self.batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=-10,
            ullage=100,
            height=10.0,
        )

        call_command("sanitize_veeder_readings", "--store", str(self.store.store_num))

        self.assertTrue(VeederReading.objects.filter(id=reading.id).exists())

    def test_commit_deletes_hard_invalid_rows(self):
        reading = VeederReading.objects.create(
            batch=self.batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=-10,
            ullage=100,
            height=10.0,
        )

        call_command(
            "sanitize_veeder_readings",
            "--store",
            str(self.store.store_num),
            "--commit",
        )

        self.assertFalse(VeederReading.objects.filter(id=reading.id).exists())
