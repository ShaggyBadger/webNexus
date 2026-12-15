from django.db import transaction

from tankgauge.models import Store, StoreTankMapping, TankChart, TankEstimation, VirtualTankEstimation


def invalidate_tank_evidence(store_id, tank_index, fuel):
    """Retire derived estimates and discard the regenerable chart cache."""
    TankEstimation.objects.filter(
        tank_mapping__store_id=store_id,
        tank_mapping__tank_index=tank_index,
        tank_mapping__fuel_type__iexact=fuel,
        is_active=True,
    ).update(is_active=False, active_slot=None, estimate_status="STALE")
    VirtualTankEstimation.objects.filter(
        store_id=store_id, tank_index=tank_index, fuel_type__iexact=fuel, is_active=True
    ).update(is_active=False, active_slot=None, estimate_status="STALE")
    TankChart.objects.filter(store_id=store_id, tank_index=tank_index, is_official=False).delete()


def schedule_tank_refresh(store_id, tank_index, fuel):
    def rebuild():
        from tankgauge.logic.calculations import determine_virtual_operating_mode
        from tankgauge.logic.estimation_service import EstimationService

        mappings = StoreTankMapping.objects.filter(
            store_id=store_id, tank_index=tank_index, fuel_type__iexact=fuel
        )
        mapping = mappings.first()
        if mapping is not None:
            if not mapping.estimations.filter(is_active=True).exists():
                EstimationService().run_estimation_for_tank(mapping)
        else:
            determine_virtual_operating_mode(store_id, fuel, tank_index)

    transaction.on_commit(rebuild, robust=True)


def lock_stores(store_ids):
    """Serialize changes to the reading evidence used by profile/fit writers."""
    list(Store.objects.select_for_update().filter(pk__in=store_ids).order_by("pk"))
