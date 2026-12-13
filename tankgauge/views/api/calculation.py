import logging

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from ...logic.calculations import gravitate_fill_point, perform_tank_calc
from ...logic.capacity_resolution import CapacityResolutionService
from ...logic.tank_lookup import get_store_and_preset_status, get_tank_mapping
from ...models import StoreTankMapping
from ...serializers import CalcRequestSerializer
from .error_contract import (
    drf_error_response,
    drf_success_response,
    flatten_serializer_errors,
)

logger = logging.getLogger("tankgauge")


class CalculateTankAPIView(APIView):
    """Execute tank volume and delivery projection calculations."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = CalcRequestSerializer(data=request.data)
        if not serializer.is_valid():
            message = "Request payload is invalid."
            fields = request.data if isinstance(request.data, dict) else {}
            if "current_ullage_gallons" in fields or "current_inches" not in fields:
                reading_errors = serializer.errors.get("non_field_errors")
                message = (
                    str(reading_errors[0])
                    if reading_errors
                    else flatten_serializer_errors(serializer.errors)
                )
            logger.warning(
                "CALC_REQUEST_INVALID",
                extra={
                    "reason_code": "serializer_invalid",
                    "errors": serializer.errors,
                },
            )
            return drf_error_response(
                request=request,
                code="validation_error",
                message=message,
                details=serializer.errors,
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        data = serializer.validated_data
        store_id = data["store_id"]
        fuel_type = data["fuel_type"]
        tank_id = data.get("tank_id")
        tank_index = data.get("tank_index")
        current_inches = data.get("current_inches")
        ullage = data.get("current_ullage_gallons")
        delivery_gallons = data["delivery_gallons"]
        display_mode = data.get("display_mode", "AUTO")

        virtual_meta = None
        mapping = None
        try:
            if tank_id and tank_id.isdigit():
                mapping = (
                    StoreTankMapping.objects.filter(id=int(tank_id))
                    .select_related("tank_type")
                    .first()
                )
            else:
                store, _ = get_store_and_preset_status(store_id)
                mapping = get_tank_mapping(store, fuel_type, tank_index=tank_index)

                if not mapping and store and tank_index is not None:
                    logger.info(
                        "VIRTUAL_RESOLVER_CANDIDATE",
                        extra={
                            "store_id": store.id,
                            "fuel_type": fuel_type,
                            "tank_index": tank_index,
                            "reason_code": "missing_explicit_mapping",
                        },
                    )
                    virtual_meta = {
                        "store_id": store.id,
                        "fuel_type": fuel_type,
                        "tank_index": tank_index,
                    }
        except Exception:
            logger.error(
                "DATABASE_ERROR_AJAX_CALC",
                extra={"store_id": store_id, "fuel_type": fuel_type},
                exc_info=True,
            )
            return drf_error_response(
                request=request,
                code="database_error",
                message="Database connection error.",
                details={"operation": "tank_mapping_resolution"},
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if not mapping and not virtual_meta:
            logger.warning(
                "CALC_MISSING_MAPPING",
                extra={
                    "store_id": store_id,
                    "fuel_type": fuel_type,
                    "tank_index": tank_index,
                    "reason_code": "mapping_not_found",
                },
            )
            return drf_error_response(
                request=request,
                code="mapping_not_found",
                message="No tank mapping or type found for the requested tank.",
                details={
                    "store_id": store_id,
                    "fuel_type": fuel_type,
                    "tank_index": tank_index,
                },
                status_code=status.HTTP_404_NOT_FOUND,
            )

        full_capacity = None
        if ullage is not None:
            ullage_capacity = CapacityResolutionService.resolve_ullage_capacity(mapping)
            if ullage_capacity is None:
                return drf_error_response(
                    request=request,
                    code="ullage_capacity_unavailable",
                    message="This tank needs a confirmed full capacity. Use measured inches.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            full_capacity = ullage_capacity["gallons"]
            ninety_percent_capacity = gravitate_fill_point(full_capacity)
            if ullage > ninety_percent_capacity:
                return drf_error_response(
                    request=request,
                    code="ullage_above_capacity",
                    message="Gravitate ullage cannot exceed 90% of the tank's full capacity.",
                    details={
                        "full_capacity_gallons": full_capacity,
                        "ninety_percent_capacity_gallons": ninety_percent_capacity,
                    },
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        try:
            result = perform_tank_calc(
                mapping,
                current_inches,
                delivery_gallons,
                virtual_meta=virtual_meta,
                display_mode=display_mode,
                current_ullage_gallons=ullage,
                ullage_full_capacity=full_capacity,
            )
            if ullage is not None:
                if result["status"] == "UNAVAILABLE":
                    return drf_error_response(
                        request=request,
                        code="ullage_depth_unavailable",
                        message="The tank chart or model cannot estimate the starting depth from this ullage. Check the reading or use measured inches.",
                        status_code=status.HTTP_400_BAD_REQUEST,
                    )
                result.update(
                    input_mode="gravitate_ullage", ullage_capacity=ullage_capacity
                )
            final_gallons = result.get("final_gallons")
            logger.info(
                "CALC_SUCCESS",
                extra={
                    "store_id": store_id,
                    "fuel_type": fuel_type,
                    "tank_index": tank_index,
                    "final_gallons": final_gallons,
                    "data_source": result.get("data_source"),
                    "preferred_mode": result.get("preferred_mode"),
                },
            )
            return drf_success_response(data=result, status_code=status.HTTP_200_OK)
        except Exception as exc:
            logger.error(
                "CALCULATION_LOGIC_FAILURE",
                extra={"store_id": store_id, "fuel_type": fuel_type},
                exc_info=True,
            )
            return drf_error_response(
                request=request,
                code="calculation_failed",
                message="Calculation failed.",
                details={"exception": str(exc)},
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
