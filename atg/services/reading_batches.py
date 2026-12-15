import logging

from django.db import transaction
from django.utils import timezone

from tankgauge.logic.veeder_source_policy import VeederSourcePolicy
from .evidence_refresh import invalidate_tank_evidence, lock_stores
from .observations import accepted_readings, select_observations

from ..models import VeederReading, VeederReadingBatch
from .auto_mapper import AutoMapperService
from .reading_preflight import ReadingPreflightService
from .reading_quality import validate_readings_for_store

logger = logging.getLogger("webnexus")


def save_reading_batch(
    *,
    user,
    store,
    readings,
    preflight_tokens,
    preflight_override_reasons,
    ticket_timestamp=None,
    notes=None,
):
    """Save validated manual readings and schedule their downstream updates."""
    tank_indices = [reading["tank_index"] for reading in readings]
    if len(tank_indices) != len(set(tank_indices)):
        raise ValueError("Duplicate tank indices are not allowed in one batch.")
    if errors := validate_readings_for_store(store, readings):
        raise ValueError("Invalid readings data: " + " | ".join(errors))

    with transaction.atomic():
        lock_stores([store.pk])
        store_was_veeder_active = VeederSourcePolicy.store_has_readings(store)
        batch = VeederReadingBatch.objects.create(
            store=store,
            ticket_timestamp=ticket_timestamp,
            notes=notes,
            uploaded_by=user,
        )
        ReadingPreflightService.verify_and_consume_tokens(
            store=store,
            validated_readings=readings,
            preflight_tokens=preflight_tokens,
            override_reasons=preflight_override_reasons,
            batch=batch,
            user=user,
        )

        accepted_at = timezone.now()
        VeederReading.objects.bulk_create(
            [
                VeederReading(
                    batch=batch,
                    **reading,
                    acceptance_status="ACCEPTED",
                    accepted_at=accepted_at,
                    accepted_by=user,
                    is_user_corrected=True,
                )
                for reading in readings
            ]
        )

        if batch.ticket_timestamp is not None:
            for reading in readings:
                tank = (store.pk, reading["tank_index"], reading["fuel_type"].name)
                same_observation = accepted_readings(*tank).filter(batch__ticket_timestamp=batch.ticket_timestamp)
                if select_observations(same_observation).latest_conflicts:
                    invalidate_tank_evidence(*tank)

        if not store_was_veeder_active:
            logger.info(
                "VEEDER_SOURCE_ACTIVATED",
                extra={
                    "store_num": store.store_num,
                    "reading_count": len(readings),
                    "reason_code": "first_accepted_veeder_batch",
                },
            )

        def update_mappings():
            for reading in readings:
                tank_index = reading["tank_index"]
                fuel_name = reading["fuel_type"].name
                try:
                    AutoMapperService.trigger_updates(store, fuel_name, tank_index)
                except Exception:
                    logger.exception(
                        "Veeder mapping update failed for batch %s store %s tank %s fuel %s",
                        batch.id,
                        store.store_num,
                        tank_index,
                        fuel_name,
                    )

        transaction.on_commit(update_mappings)

    return batch
