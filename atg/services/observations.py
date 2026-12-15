from dataclasses import dataclass

from django.db.models import F

from atg.models import VeederReading


def accepted_readings(store_id, tank_index, fuel):
    return VeederReading.objects.filter(
        batch__store_id=store_id,
        tank_index=tank_index,
        fuel_type__name__iexact=fuel.strip(),
        acceptance_status="ACCEPTED",
    ).select_related("batch")


def latest_first(readings):
    return readings.order_by(
        F("batch__ticket_timestamp").desc(nulls_last=True),
        "-batch__uploaded_at",
        F("created_at").desc(nulls_last=True),
        "-id",
    )


def evidence_values(reading):
    return (
        reading.volume,
        reading.ullage,
        reading.height,
        reading.printed_physical_capacity_gallons,
        reading.ullage_endpoint_gallons,
        reading.ullage_endpoint_percent_exact,
        reading.basis_status,
    )


@dataclass
class Observations:
    latest: VeederReading | None
    readings: list[VeederReading]
    excluded: dict[str, str]

    @property
    def latest_conflicts(self):
        return self.latest and self.excluded.get(self.latest.pk) == "conflicting_observation"


def select_observations(queryset):
    """Count identical timed re-entries once and omit conflicting observations.

    Preserve individual readings in undated legacy batches. An upload time
    alone cannot establish that two readings describe the same observation.
    """
    ordered = list(latest_first(queryset))
    selected = []
    excluded = {}
    groups = {}
    for reading in ordered:
        key = reading.batch.ticket_timestamp or reading.pk
        groups.setdefault(key, []).append(reading)
    for rows in groups.values():
        if any(evidence_values(row) != evidence_values(rows[0]) for row in rows[1:]):
            excluded.update(dict.fromkeys((row.pk for row in rows), "conflicting_observation"))
        else:
            selected.append(rows[0])
            excluded.update(dict.fromkeys((row.pk for row in rows[1:]), "duplicate_observation"))
    return Observations(ordered[0] if ordered else None, selected, excluded)
