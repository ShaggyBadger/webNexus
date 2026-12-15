import logging
import random

from atg.models import VeederReading
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from ...logic.capacity_resolution import CapacityResolutionService
from ...logic.mode_resolver import ModeResolver
from ...logic.curve_generator import generate_inch_gallon_curve
from ...logic.store_lookup import get_store_by_any_id
from ...logic.tank_limits import resolve_tank_limits
from ...logic.veeder_source_policy import VeederSourcePolicy
from ...models import StoreTankMapping, TankChart, TankEstimation
from .error_contract import drf_error_response, drf_success_response

logger = logging.getLogger("tankgauge")

_TRUTHY_METADATA_VALUES = {"1", "true", "yes", "y", "on"}
_FALSY_METADATA_VALUES = {"0", "false", "no", "n", "off"}
_UNKNOWN_METADATA_VALUES = {"", "unknown", "n/a", "na", "null", "none"}


def _coerce_metadata_boolean(value):
    """Normalize SiteIntel metadata values into True / False / None."""
    if value is None:
        return None

    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return bool(value)

    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _UNKNOWN_METADATA_VALUES:
            return None
        if normalized in _TRUTHY_METADATA_VALUES:
            return True
        if normalized in _FALSY_METADATA_VALUES:
            return False
        return None

    return None


def _resolve_vapor_manifold(store):
    """
    Resolve vapor manifold status from store's linked Location metadata.

    Returns True (manifolded), False (not manifolded), or None (unknown).
    """
    if not store.location or not store.location.metadata:
        return None
    value = store.location.metadata.get("vapor_manifold")
    return _coerce_metadata_boolean(value)


class StoreTanksAPIView(APIView):
    """Return tank mapping records for a store number."""

    permission_classes = [AllowAny]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.mode_resolver = ModeResolver()

    def _unavailable_limits(self, mode_value: str, reason: str) -> dict:
        return {
            "capacity_gallons": None,
            "max_depth_inches": None,
            "ninety_percent_gallons": None,
            "source": "UNAVAILABLE",
            "mode": mode_value,
            "warnings": [reason] if reason else [],
        }

    def _serialize_mapping(self, mapping):
        available_modes, mode_meta = (
            self.mode_resolver.resolve_available_modes_for_mapping(
                mapping,
                allow_estimation_run=True,
            )
        )
        default_mode = self.mode_resolver.select_default_mode(available_modes)

        limits_by_mode = {}
        for mode_availability in available_modes:
            if mode_availability.available:
                mode_limits = self.mode_resolver.build_limits_for_mode(
                    mapping,
                    mode=mode_availability.mode,
                    source_meta=mode_meta.get(mode_availability.mode),
                ).to_dict()
            else:
                mode_limits = self._unavailable_limits(
                    mode_availability.mode.value,
                    mode_availability.reason,
                )
            limits_by_mode[mode_availability.mode.value] = mode_limits

        limits = limits_by_mode.get(default_mode.value) or self._unavailable_limits(
            default_mode.value,
            "No data available for selected calculation mode.",
        )
        legacy_limits = resolve_tank_limits(mapping)

        return {
            "id": mapping.id,
            "tank_index": mapping.tank_index,
            "fuel_type": mapping.fuel_type,
            "tank_type_name": mapping.tank_type.name if mapping.tank_type else None,
            "capacity": legacy_limits["capacity_gallons"],
            "ullage_capacity": CapacityResolutionService.resolve_ullage_capacity(mapping),
            "max_depth": legacy_limits["max_depth_inches"],
            "limits_source": legacy_limits["source"],
            "available_modes": [mode.to_dict() for mode in available_modes],
            "default_mode": default_mode.value,
            "limits": limits,
            "limits_by_mode": limits_by_mode,
        }

    def get(self, request, store_num):
        store = get_store_by_any_id(store_num)
        if not store:
            logger.warning(
                "STORE_TANKS_NOT_FOUND",
                extra={"store_num": store_num, "reason_code": "store_not_found"},
            )
            return drf_error_response(
                request=request,
                code="store_not_found",
                message="Store not found.",
                details={"store_num": store_num},
                status_code=status.HTTP_404_NOT_FOUND,
            )

        mappings = (
            StoreTankMapping.objects.filter(store=store)
            .select_related("tank_type")
            .order_by("tank_index", "id")
        )
        mappings = VeederSourcePolicy.filter_operational_mappings(mappings)
        tanks = [self._serialize_mapping(mapping) for mapping in mappings]

        logger.info(
            "STORE_TANKS_FETCHED",
            extra={"store_num": store_num, "tank_count": len(tanks)},
        )
        return drf_success_response(
            data={
                "store": {
                    "store_num": store.store_num,
                    "riso_num": store.riso_num,
                    "store_name": store.store_name,
                    "address": store.address,
                    "city": store.city,
                    "state": store.state,
                    "vapor_manifold": _resolve_vapor_manifold(store),
                    "source_policy": VeederSourcePolicy.resolve_store(store).source,
                },
                "tanks": tanks,
            }
        )


class TankChartDataAPIView(APIView):
    """Return official, generated, and scatter chart series for a tank."""

    permission_classes = [AllowAny]

    def _get_official_chart(self, mapping):
        if VeederSourcePolicy.store_has_readings(mapping.store):
            return []

        official_chart = list(
            TankChart.objects.filter(
                store=mapping.store,
                tank_index=mapping.tank_index,
                is_official=True,
            )
            .order_by("inches")
            .values("inches", "gallons")
        )
        if official_chart or not mapping.tank_type:
            return official_chart

        return list(
            TankChart.objects.filter(
                tank_type=mapping.tank_type,
                is_official=True,
            )
            .order_by("inches")
            .values("inches", "gallons")
        )

    def _get_generated_curve(self, mapping, max_depth):
        if max_depth is None:
            return []

        estimation = TankEstimation.objects.filter(
            tank_mapping=mapping,
            is_active=True,
        ).first()
        if not estimation or not estimation.radius or not estimation.length:
            return []

        try:
            return generate_inch_gallon_curve(
                radius_inches=float(estimation.radius),
                length_inches=float(estimation.length),
                max_depth=int(max_depth),
            )
        except ValueError:
            logger.warning(
                "TANK_CHART_GENERATED_CURVE_INVALID_PARAMS",
                extra={
                    "tank_mapping_id": mapping.id,
                    "radius_inches": float(estimation.radius),
                    "length_inches": float(estimation.length),
                    "reason_code": "curve_math_invalid_params",
                },
            )
            return []

    def _get_scatter_points(self, mapping):
        readings = VeederReading.objects.filter(
            batch__store=mapping.store,
            tank_index=mapping.tank_index,
            fuel_type__name__iexact=mapping.fuel_type,
            acceptance_status="ACCEPTED",
            height__isnull=False,
            volume__isnull=False,
        ).select_related("batch")

        recent_readings = list(readings.order_by("-batch__uploaded_at", "-id")[:5])
        if len(recent_readings) < 5:
            selected_readings = recent_readings
        else:
            remaining_ids = list(
                readings.exclude(
                    id__in=[reading.id for reading in recent_readings]
                ).values_list("id", flat=True)
            )
            random_ids = random.sample(remaining_ids, k=min(5, len(remaining_ids)))
            random_readings_by_id = {
                reading.id: reading
                for reading in readings.filter(
                    id__in=random_ids
                ).select_related("batch")
            }
            random_readings = [
                random_readings_by_id[reading_id]
                for reading_id in random_ids
                if reading_id in random_readings_by_id
            ]
            selected_readings = recent_readings + random_readings

        scatter_points = []
        for reading in selected_readings:
            scatter_points.append(
                {
                    "inches": float(reading.height),
                    "gallons": float(reading.volume),
                    "date": (
                        reading.batch.uploaded_at.isoformat()
                        if reading.batch and reading.batch.uploaded_at
                        else None
                    ),
                }
            )
        return scatter_points

    def _get_veeder_reading_count(self, mapping):
        """Return the full count represented by the sampled chart points."""
        return VeederReading.objects.filter(
            batch__store=mapping.store,
            tank_index=mapping.tank_index,
            fuel_type__name__iexact=mapping.fuel_type,
            acceptance_status="ACCEPTED",
            height__isnull=False,
            volume__isnull=False,
        ).count()

    def get(self, request, tank_id):
        try:
            mapping = StoreTankMapping.objects.select_related("tank_type", "store").get(
                id=tank_id
            )
        except StoreTankMapping.DoesNotExist:
            logger.warning(
                "TANK_CHART_DATA_NOT_FOUND",
                extra={"tank_id": tank_id, "reason_code": "mapping_not_found"},
            )
            return drf_error_response(
                request=request,
                code="tank_not_found",
                message="Tank not found.",
                details={"tank_id": tank_id},
                status_code=status.HTTP_404_NOT_FOUND,
            )

        store_decision = VeederSourcePolicy.resolve_store(mapping.store)
        has_veeder_identity = VeederSourcePolicy.mapping_has_readings(mapping)
        if (
            store_decision.source == VeederSourcePolicy.VEEDER_ONLY
            and not has_veeder_identity
        ):
            limits = {
                "capacity_gallons": None,
                "max_depth_inches": None,
                "source": "VEEDER",
            }
            official_chart = []
            generated_curve = []
            scatter_points = []
        else:
            limits = resolve_tank_limits(mapping)
            max_depth = limits["max_depth_inches"]
            official_chart = self._get_official_chart(mapping)
            generated_curve = self._get_generated_curve(mapping, max_depth)
            scatter_points = self._get_scatter_points(mapping)
            veeder_reading_count = self._get_veeder_reading_count(mapping)
        if (
            store_decision.source == VeederSourcePolicy.VEEDER_ONLY
            and not has_veeder_identity
        ):
            veeder_reading_count = 0
        readiness = (
            VeederSourcePolicy.READY
            if store_decision.source == VeederSourcePolicy.OFFICIAL
            else VeederSourcePolicy.mapping_readiness(
                mapping,
                has_geometry=bool(generated_curve),
            )
        )

        logger.info(
            "TANK_CHART_DATA_FETCHED",
            extra={
                "tank_id": mapping.id,
                "store_num": mapping.store.store_num,
                "official_points": len(official_chart),
                "generated_points": len(generated_curve),
                "scatter_points": len(scatter_points),
            },
        )

        return drf_success_response(
            data={
                "tank": {
                    "id": mapping.id,
                    "fuel_type": mapping.fuel_type,
                    "capacity": limits["capacity_gallons"],
                    "max_depth": limits["max_depth_inches"],
                    "limits_source": limits["source"],
                    "tank_index": mapping.tank_index,
                    "source_policy": store_decision.source,
                    "readiness": readiness,
                    "veeder_reading_count": veeder_reading_count,
                },
                "series": {
                    "official_chart": official_chart,
                    "generated_curve": generated_curve,
                    "scatter_points": scatter_points,
                },
            }
        )
