from django.test import TestCase

from atg.models import VeederReading, VeederReadingBatch
from missionlog.models import FuelType
from tankcharts.services import TankFieldChartService
from tankgauge.models import (
    Store,
    StoreTankMapping,
    TankChart,
    TankEstimation,
    TankType,
)


class TankFieldChartServiceTests(TestCase):
    def setUp(self):
        self.fuel_type = FuelType.objects.create(name="Regular", abbreviation="RUL")
        self.store = Store.objects.create(
            store_num=7974,
            store_name="Midland",
            city="Midland",
            state="NC",
        )
        self.tank_type = TankType.objects.create(
            name="12k96",
            capacity=11990,
            max_depth=120,
        )
        self.mapping = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.tank_type,
            fuel_type="regular",
            tank_index=1,
        )

        for inches in range(1, 97):
            TankChart.objects.create(
                tank_type=self.tank_type,
                is_official=True,
                inches=inches,
                gallons=inches * 120,
                tank_name="12k96",
            )

        self.estimation = TankEstimation.objects.create(
            tank_mapping=self.mapping,
            radius=48.0,
            length=384.0,
            confidence=0.8,
            mean_error=4.2,
            max_error=8.0,
            sample_count=7,
            algorithm_version="1.0.0",
            is_active=True,
        )

        batch = VeederReadingBatch.objects.create(store=self.store)
        VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=1700,
            ullage=10000,
            height=19.0,
        )
        VeederReading.objects.create(
            batch=batch,
            tank_index=1,
            fuel_type=self.fuel_type,
            volume=6400,
            ullage=5600,
            height=50.0,
        )

    def test_build_returns_complete_chart(self):
        service = TankFieldChartService()

        chart = service.build(store_num=7974, tank_index=1)

        self.assertEqual(chart.store_num, 7974)
        self.assertEqual(chart.tank_index, 1)
        self.assertEqual(chart.max_depth_inches, 96)
        self.assertEqual(chart.capacity_gallons, 12000)
        self.assertEqual(chart.capacity_status, "LEGACY_UNVERIFIED")
        self.assertEqual(chart.capacity_source, "LEGACY_ASSUMED")
        self.assertNotEqual(
            chart.geometry_implied_capacity_gallons, chart.capacity_gallons
        )
        self.assertFalse(chart.has_official_chart)
        self.assertIsNone(chart.official_chart_source)
        self.assertEqual(len(chart.table_rows), 96)
        self.assertIn("gallons", chart.table_rows[0])
        self.assertNotIn("official_gallons", chart.table_rows[0])
        self.assertEqual(len(chart.curves), 1)
        self.assertIn("Veeder", chart.curves[0]["label"])
        self.assertGreaterEqual(chart.coverage_percent, 0.0)
        self.assertGreaterEqual(chart.veeder_observation_count, 2)

    def test_build_uses_mapping_capacity_resolution_over_tank_type_capacity(self):
        self.mapping.physical_capacity_gallons = "14981.700"
        self.mapping.capacity_verified = True
        self.mapping.capacity_source = "MANUAL_VERIFIED"
        self.mapping.save()

        chart = TankFieldChartService().build(store_num=7974, tank_index=1)

        self.assertEqual(chart.capacity_gallons, 14982)
        self.assertEqual(chart.capacity_status, "READY")
        self.assertEqual(chart.capacity_source, "MANUAL_VERIFIED")
        self.assertEqual(chart.max_depth_inches, 96)

    def test_compute_coverage_empty_is_zero(self):
        service = TankFieldChartService()
        coverage_percent = service._compute_coverage(
            veeder_points=[],
            max_depth_inches=96,
        )
        self.assertEqual(coverage_percent, 0.0)

    def test_build_store_omits_unobserved_tanks_for_active_store(self):
        tank_two = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.tank_type,
            fuel_type="diesel",
            tank_index=2,
        )
        TankEstimation.objects.create(
            tank_mapping=tank_two,
            radius=48.0,
            length=360.0,
            confidence=0.8,
            mean_error=4.2,
            max_error=8.0,
            sample_count=7,
            algorithm_version="1.0.0",
            is_active=True,
        )

        service = TankFieldChartService()
        store_chart = service.build_store(store_num=self.store.store_num)

        self.assertEqual(store_chart.store_num, self.store.store_num)
        self.assertEqual([tank.tank_index for tank in store_chart.tanks], [1])
        self.assertEqual(store_chart.tanks[0].capacity_gallons, 12000)
        self.assertEqual(store_chart.tanks[0].capacity_status, "LEGACY_UNVERIFIED")
        self.assertEqual(store_chart.tanks[0].capacity_source, "LEGACY_ASSUMED")
        self.assertGreater(len(store_chart.combined_table_rows), 0)
        first_row = store_chart.combined_table_rows[0]
        self.assertIn("tank_1_gallons", first_row)
        self.assertNotIn("tank_2_gallons", first_row)
        self.assertEqual(store_chart.omitted_tanks[0].reason_code, "no_veeder_readings")

        chunks = service.chunk_store_tanks(store_chart, page_size=4)
        self.assertEqual(chunks, [[1]])

    def test_build_store_omits_null_tank_index(self):
        tank_none = StoreTankMapping.objects.create(
            store=self.store,
            tank_type=self.tank_type,
            fuel_type="diesel",
            tank_index=None,
        )
        TankEstimation.objects.create(
            tank_mapping=tank_none,
            radius=48.0,
            length=360.0,
            confidence=0.8,
            mean_error=4.2,
            max_error=8.0,
            sample_count=7,
            algorithm_version="1.0.0",
            is_active=True,
        )

        service = TankFieldChartService()
        store_chart = service.build_store(store_num=self.store.store_num)

        self.assertEqual([tank.tank_index for tank in store_chart.tanks], [1])
        self.assertEqual(service.chunk_store_tanks(store_chart), [[1]])

        omitted = store_chart.omitted_tanks
        self.assertEqual(len(omitted), 1)
        self.assertIsNone(omitted[0].tank_index)
        self.assertEqual(omitted[0].reason_code, "null_tank_index")
