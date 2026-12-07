import json
from statistics import median
from uuid import uuid4

from django.db.models import Avg, Count, ExpressionWrapper, F, FloatField, Q
from rest_framework.parsers import JSONParser
from rest_framework.views import APIView
from rest_framework import viewsets, permissions, status, serializers
from rest_framework.response import Response
from missionlog.models import FuelType
from tankgauge.logic.utils import canonicalize_fuel
from tankgauge.logic.veeder_source_policy import VeederSourcePolicy
from tankgauge.logic.capacity_resolution import CapacityResolutionService
from tankgauge.logic.capacity_profile_service import (
    CapacityProfileError,
    CapacityProfileService,
)
from tankgauge.models import (
    Store,
    StoreTankMapping,
    TankEstimation,
    VirtualTankEstimation,
)
from ..models import VeederReading
from ..serializers import (
    VeederReadingBatchInputSerializer,
    VeederReadingSerializer,
    StoreSerializer,
)
from ..services import save_reading_batch
from ..services.reading_preflight import ReadingPreflightService


class StoreViewSet(viewsets.ReadOnlyModelViewSet):
    """
    TACTICAL API:
    Retrieve stores or search stores by store number or RISO number.
    GET /atg/api/v1/stores/?search=
    """

    queryset = Store.objects.all().select_related("location")
    serializer_class = StoreSerializer
    permission_classes = [permissions.IsAdminUser]

    def get_queryset(self):
        queryset = super().get_queryset()
        search_query = self.request.query_params.get("search", "").strip()

        if search_query:
            if search_query.isdigit():
                search_value = int(search_query)
                queryset = queryset.filter(
                    Q(store_num=search_value)
                    | Q(riso_num=search_value)
                    | Q(id=search_value)
                )
            else:
                queryset = queryset.filter(store_name__icontains=search_query)

        return queryset.order_by("store_num", "id")[:10]


class VeederReadingBatchCreateAPIView(APIView):
    """Accept a batch of manually entered, preflight-validated tank readings."""

    permission_classes = [permissions.IsAdminUser]
    parser_classes = [JSONParser]

    def post(self, request):
        serializer = VeederReadingBatchInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            batch = save_reading_batch(user=request.user, **serializer.validated_data)
        except ValueError as error:
            raise serializers.ValidationError({"error": str(error)}) from error
        return Response(
            {"id": batch.id, "uploaded_at": batch.uploaded_at.isoformat()},
            status=status.HTTP_201_CREATED,
        )


class VeederReadingViewSet(viewsets.ReadOnlyModelViewSet):
    """
    TACTICAL API:
    Read individual tank observations.
    """

    queryset = VeederReading.objects.all()
    serializer_class = VeederReadingSerializer
    permission_classes = [permissions.IsAdminUser]
    filterset_fields = ["fuel_type", "batch__store"]


class VeederStatsView(APIView):
    """
    ML DATA EXPORT:
    Returns a flattened dataset of all tank readings across the fleet.
    Optimized for JSON/CSV consumption in Machine Learning environments.
    """

    permission_classes = [permissions.IsAdminUser]

    def get(self, request):
        readings = VeederReading.objects.select_related(
            "batch__store", "fuel_type"
        ).all()

        data = []
        for r in readings:
            store_num = r.batch.store.store_num if r.batch.store else None
            data.append(
                {
                    "batch_id": r.batch_id,
                    "store_num": store_num,
                    "tank_index": r.tank_index,
                    "fuel_type": r.fuel_type.name,
                    "volume_gal": r.volume,
                    "ullage_gal": r.ullage,
                    "height_in": r.height,
                    "temp_f": r.temp,
                    "water_in": r.water,
                    "timestamp": r.batch.ticket_timestamp or r.batch.uploaded_at,
                    "is_verified": r.is_user_corrected,
                }
            )

        return Response({"status": "success", "count": len(data), "data": data})


class StoreTankProfileAPIView(APIView):
    """
    Returns a normalized tank profile for ingest UI prefill/locking.
    """

    permission_classes = [permissions.IsAdminUser]

    @staticmethod
    def _capacity_from_estimation(estimation):
        if not estimation:
            return None

        diagnostics = estimation.diagnostics or {}
        if diagnostics.get("capacity"):
            return float(diagnostics["capacity"])

        radius_inches = float(estimation.radius or 0)
        length_inches = float(estimation.length or 0)
        if radius_inches <= 0 or length_inches <= 0:
            return None

        return (3.141592653589793 * (radius_inches**2) * length_inches) / 231.0

    def get(self, request, store_num):
        try:
            store = Store.objects.get(store_num=store_num)
        except Store.DoesNotExist:
            return Response(
                {"error": "Store not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        fuel_lookup = {
            canonicalize_fuel(fuel.name): fuel
            for fuel in FuelType.objects.all().only("id", "name")
        }

        known_tanks = []
        covered_keys = set()
        mappings = (
            StoreTankMapping.objects.filter(store=store)
            .select_related("tank_type")
            .order_by("tank_index", "fuel_type", "id")
        )
        has_canonical_mappings = mappings.filter(tank_index__isnull=False).exists()

        for mapping in mappings:
            if mapping.tank_index is None:
                continue

            # Official mappings describe defaults, rather than Veeder reading identity.
            # Never prefill a batch with a tank that has no accepted reading.
            if not VeederSourcePolicy.mapping_has_readings(mapping):
                continue

            fuel_key = canonicalize_fuel(mapping.fuel_type)
            if not fuel_key:
                continue

            readings_qs = VeederReading.objects.filter(
                batch__store=store,
                tank_index=mapping.tank_index,
                fuel_type__name__iexact=fuel_key,
                acceptance_status="ACCEPTED",
            )
            implied_caps = [
                float(volume + ullage)
                for volume, ullage in readings_qs.values_list("volume", "ullage")
                if volume is not None and ullage is not None
            ]
            history_resolution = (
                CapacityResolutionService().resolve_virtual(
                    total_capacity_gallons=median(implied_caps)
                )
                if implied_caps
                else None
            )

            capacity_resolution = CapacityResolutionService().resolve_mapping(mapping)
            mapped_capacity = (
                float(capacity_resolution.physical_capacity_gallons)
                if mapping.physical_capacity_gallons is not None
                else None
            )
            history_capacity = (
                float(history_resolution.physical_capacity_gallons)
                if history_resolution and history_resolution.usable
                else None
            )
            active_estimation = TankEstimation.objects.filter(
                tank_mapping=mapping,
                is_active=True,
            ).first()
            estimation_capacity = self._capacity_from_estimation(active_estimation)

            baseline_capacity = (
                mapped_capacity or estimation_capacity or history_capacity
            )
            if mapped_capacity:
                baseline_source = "tank_profile"
            elif estimation_capacity:
                baseline_source = "veeder_estimation"
            elif history_capacity:
                baseline_source = "veeder_history"
            elif mapped_capacity:
                baseline_source = "mapped_capacity"
            else:
                baseline_source = None
            fuel_obj = fuel_lookup.get(fuel_key)

            exact_capacity = (
                str(capacity_resolution.physical_capacity_gallons)
                if capacity_resolution.physical_capacity_gallons is not None
                else None
            )
            warning_codes = list(capacity_resolution.warning_codes)
            known_tanks.append(
                {
                    "mapping_id": mapping.id,
                    "tank_index": mapping.tank_index,
                    "fuel_key": fuel_key,
                    "fuel_type_id": fuel_obj.id if fuel_obj else None,
                    "fuel_type_name": fuel_obj.name if fuel_obj else mapping.fuel_type,
                    "tank_type_name": (
                        mapping.tank_type.name if mapping.tank_type else None
                    ),
                    "max_depth": (
                        mapping.tank_type.max_depth
                        if mapping.tank_type and mapping.tank_type.max_depth
                        else None
                    ),
                    "baseline_capacity": (
                        int(round(baseline_capacity)) if baseline_capacity else None
                    ),
                    "baseline_source": baseline_source,
                    "capacity_status": capacity_resolution.status,
                    "capacity_warning_codes": list(capacity_resolution.warning_codes),
                    "capacity_gallons_exact": (
                        str(mapping.physical_capacity_gallons)
                        if mapping.physical_capacity_gallons is not None
                        else None
                    ),
                    "capacity_verified": mapping.capacity_verified,
                    "profile_version": mapping.profile_version,
                    "physical_capacity_gallons_exact": exact_capacity,
                    "capacity_source": capacity_resolution.authority,
                    "verification_warning": (
                        "Capacity requires admin verification."
                        if not mapping.capacity_verified
                        else ("; ".join(warning_codes) if warning_codes else None)
                    ),
                    "ullage_endpoint_percent_exact": (
                        str(capacity_resolution.ullage_endpoint_percent_exact)
                        if capacity_resolution.ullage_endpoint_percent_exact is not None
                        else None
                    ),
                    "basis_display_percent": self._basis_display_percent(
                        capacity_resolution.ullage_endpoint_percent_exact
                    ),
                    "readings_count": len(implied_caps),
                    "locked_identity": len(implied_caps) > 0,
                    "verification_status": (
                        "verified" if mapping.capacity_verified else "needs_review"
                    ),
                    "source": "mapping",
                }
            )
            covered_keys.add((fuel_key, mapping.tank_index))

        # Historical readings can outlive a removed canonical mapping. Only
        # discover tanks from history when the store has no explicit profile.
        history_only_groups = []
        if not has_canonical_mappings:
            history_only_groups = (
                VeederReading.objects.filter(
                    batch__store=store,
                    acceptance_status="ACCEPTED",
                )
                .values("fuel_type__name", "tank_index")
                .annotate(
                    reading_count=Count("id"),
                    avg_capacity=Avg(
                        ExpressionWrapper(
                            F("volume") + F("ullage"),
                            output_field=FloatField(),
                        )
                    ),
                )
                .order_by("tank_index", "fuel_type__name")
            )

        for group in history_only_groups:
            tank_index = group["tank_index"]
            if tank_index is None:
                continue

            fuel_key = canonicalize_fuel(group["fuel_type__name"])
            if not fuel_key or (fuel_key, tank_index) in covered_keys:
                continue

            fuel_obj = fuel_lookup.get(fuel_key)
            active_virtual_estimation = VirtualTankEstimation.objects.filter(
                store=store,
                fuel_type=fuel_key,
                tank_index=tank_index,
                is_active=True,
            ).first()
            estimation_capacity = self._capacity_from_estimation(
                active_virtual_estimation
            )
            history_capacity = group["avg_capacity"]
            capacity_resolution = CapacityResolutionService().resolve_virtual(
                total_capacity_gallons=history_capacity,
            )
            if not capacity_resolution.usable:
                continue
            baseline_capacity = estimation_capacity or float(
                capacity_resolution.physical_capacity_gallons
            )
            known_tanks.append(
                {
                    "mapping_id": None,
                    "tank_index": tank_index,
                    "fuel_key": fuel_key,
                    "fuel_type_id": fuel_obj.id if fuel_obj else None,
                    "fuel_type_name": (
                        fuel_obj.name if fuel_obj else group["fuel_type__name"]
                    ),
                    "tank_type_name": None,
                    "max_depth": None,
                    "baseline_capacity": (
                        int(round(baseline_capacity)) if baseline_capacity else None
                    ),
                    "baseline_source": (
                        "veeder_estimation" if estimation_capacity else "veeder_history"
                    ),
                    "capacity_status": capacity_resolution.status,
                    "capacity_warning_codes": list(capacity_resolution.warning_codes),
                    "physical_capacity_gallons_exact": str(
                        capacity_resolution.physical_capacity_gallons
                    ),
                    "capacity_source": capacity_resolution.authority,
                    "ullage_endpoint_percent_exact": None,
                    "basis_display_percent": None,
                    "verification_warning": "Capacity is provisional historical evidence.",
                    "readings_count": group["reading_count"],
                    "locked_identity": True,
                    "verification_status": "confirmed_from_history",
                    "source": "history_only",
                }
            )

        known_tanks.sort(
            key=lambda item: (
                item["tank_index"] if item["tank_index"] is not None else 999,
                item["fuel_key"],
                item["source"],
            )
        )

        return Response(
            {
                "store": {
                    "store_pk": store.id,
                    "store_num": store.store_num,
                    "name": store.store_name,
                    "city": store.city,
                    "state": store.state,
                },
                "known_tanks": known_tanks,
            }
        )

    @staticmethod
    def _basis_display_percent(value):
        if value is None:
            return None
        numeric = float(value)
        return min((90, 95, 100), key=lambda candidate: abs(candidate - numeric))


class VerifyTankCapacityAPIView(APIView):
    """Confirm one tank's physical capacity and ullage endpoint basis."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request):
        try:
            mapping = CapacityProfileService.verify_mapping(
                mapping_id=request.data.get("mapping_id"),
                physical_capacity_gallons=request.data.get("physical_capacity_gallons"),
                ullage_endpoint_percent_exact=request.data.get(
                    "ullage_endpoint_percent_exact"
                ),
                profile_version=int(request.data.get("profile_version")),
                reason=request.data.get("reason", ""),
                user=request.user,
            )
        except StoreTankMapping.DoesNotExist:
            return Response(
                {
                    "error": {
                        "code": "mapping_not_found",
                        "message": "Tank mapping not found.",
                    }
                },
                status=status.HTTP_404_NOT_FOUND,
            )
        except (TypeError, ValueError) as exc:
            code = getattr(exc, "code", "invalid_capacity_profile")
            return Response(
                {"error": {"code": code, "message": str(exc)}},
                status=(
                    status.HTTP_409_CONFLICT
                    if code == "stale_profile_version"
                    else status.HTTP_400_BAD_REQUEST
                ),
            )

        return Response(
            {
                "status": "success",
                "mapping_id": mapping.id,
                "capacity_verified": mapping.capacity_verified,
                "profile_version": mapping.profile_version,
            }
        )


class VeederReadingsPreflightAPIView(APIView):
    """Run server-side reading checks and mint one-time preflight tokens."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request):
        store_id = request.data.get("store")
        try:
            store = Store.objects.get(id=store_id)
        except Store.DoesNotExist:
            return Response(
                {
                    "error": {
                        "code": "store_not_found",
                        "message": "Store not found.",
                        "details": {"store": store_id},
                        "trace_id": str(uuid4()),
                    }
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        readings_raw = request.data.get("readings")
        if isinstance(readings_raw, str):
            try:
                readings_raw = json.loads(readings_raw)
            except (TypeError, ValueError):
                readings_raw = None

        if not isinstance(readings_raw, list) or not readings_raw:
            return Response(
                {
                    "error": {
                        "code": "readings_required",
                        "message": "At least one reading is required for preflight.",
                        "details": {},
                        "trace_id": str(uuid4()),
                    }
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = VeederReadingSerializer(data=readings_raw, many=True)
        if not serializer.is_valid():
            return Response(
                {
                    "error": {
                        "code": "reading_validation_error",
                        "message": "One or more readings are invalid.",
                        "details": serializer.errors,
                        "trace_id": str(uuid4()),
                    }
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        tank_indices = [row.get("tank_index") for row in serializer.validated_data]
        if len(tank_indices) != len(set(tank_indices)):
            return Response(
                {
                    "error": {
                        "code": "duplicate_tank_index",
                        "message": "Duplicate tank indices are not allowed.",
                        "details": {},
                        "trace_id": str(uuid4()),
                    }
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        analysis = ReadingPreflightService.validate_and_issue_tokens(
            store=store,
            validated_readings=serializer.validated_data,
            user=request.user,
        )
        return Response(
            {
                "status": "success",
                "data": {
                    "rows": analysis["rows"],
                },
                "meta": {"trace_id": analysis["trace_id"]},
            }
        )
