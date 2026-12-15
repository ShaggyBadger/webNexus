from django.db import transaction
from django.db.models import OuterRef, Subquery

from atg.models import VeederReading, VeederReadingReview
from atg.services.evidence_refresh import invalidate_tank_evidence, lock_stores, schedule_tank_refresh


REVIEW_TRANSITIONS = {"reject": ("ACCEPTED", "REJECTED"), "restore": ("REJECTED", "ACCEPTED")}


def readings_for_review(queryset):
    return queryset.select_related("batch__store", "fuel_type").annotate(
        last_review_id=Subquery(VeederReadingReview.objects.filter(reading_id=OuterRef("pk")).values("id")[:1])
    ).order_by("pk")


def review_snapshot(readings):
    return [[reading.pk, reading.acceptance_status, reading.last_review_id] for reading in readings]


@transaction.atomic
def review_readings(*, snapshot, action, reason, user):
    previous, next_status = REVIEW_TRANSITIONS[action]
    reason = reason.strip()
    if len(reason) < 12:
        raise ValueError("Describe the evidence for this change in at least 12 characters.")

    ids = [row[0] for row in snapshot]
    queryset = VeederReading.objects.filter(pk__in=ids)
    lock_stores(queryset.values_list("batch__store_id", flat=True))
    list(queryset.order_by("pk").select_for_update())
    readings = list(readings_for_review(queryset))
    if not readings or review_snapshot(readings) != snapshot or any(
        reading.acceptance_status != previous for reading in readings
    ):
        raise ValueError("The selection or its review status changed. Select the readings again.")
    if action == "restore":
        # Restore only observations previously retired from the accepted set by
        # this workflow. Historical rejections have their own review process.
        restorable = VeederReadingReview.objects.filter(
            pk__in=[reading.last_review_id for reading in readings],
            previous_status="ACCEPTED", new_status="REJECTED",
        ).count()
        if restorable != len(readings):
            raise ValueError("Only readings rejected through this workflow can be restored here.")

    queryset.update(acceptance_status=next_status)
    VeederReadingReview.objects.bulk_create([
        VeederReadingReview(reading=reading, previous_status=previous, new_status=next_status, reason=reason, changed_by=user)
        for reading in readings
    ])
    tanks = {
        (reading.batch.store_id, reading.tank_index, reading.fuel_type.name.strip().lower())
        for reading in readings if reading.batch.store_id is not None
    }
    for tank in sorted(tanks):
        invalidate_tank_evidence(*tank)
        schedule_tank_refresh(*tank)
    return len(readings)
