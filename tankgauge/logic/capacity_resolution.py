"""Resolve physical tank capacity and ullage-basis facts for calculations."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from atg.services.observations import accepted_readings, select_observations

GALLON_PRECISION = Decimal("0.001")
BASIS_PRECISION = Decimal("0.0001")
MAX_CAPACITY = Decimal("999999999.999")


def valid_basis(percent):
    return percent is not None and percent.is_finite() and 0 < percent <= 100


def full_capacity_from_endpoint(endpoint, percent):
    if not valid_basis(percent) or not endpoint.is_finite() or endpoint <= 0:
        raise ValueError("A positive endpoint and a basis above 0% and at most 100% are required.")
    capacity = (endpoint * 100 / percent).quantize(GALLON_PRECISION)
    if not 0 < capacity <= MAX_CAPACITY:
        raise ValueError("The candidate full capacity is outside the supported range.")
    return capacity


@dataclass(frozen=True)
class CapacityEvidence:
    reading: object = None
    endpoint: Decimal | None = None
    basis: Decimal | None = None
    capacity: Decimal | None = None
    source: str = ""
    issue: str = ""


def review_capacity(observations, mapping=None, confirmed_basis=None):
    reading = observations.latest
    if reading is None:
        return CapacityEvidence(issue="No accepted Veeder reading matches this store, tank, and fuel.")

    endpoint = reading.volume + reading.ullage
    reading_basis = reading.ullage_endpoint_percent_exact
    mapping_basis = (
        mapping.ullage_endpoint_percent_exact
        if mapping and confirmed_basis is None
        else None
    )
    basis = next((value for value in (confirmed_basis, reading_basis, mapping_basis) if value is not None), None)
    result = {"reading": reading, "endpoint": endpoint, "basis": basis}
    if observations.latest_conflicts:
        return CapacityEvidence(**result, issue="Conflicting accepted readings share the latest observation time. Review those readings first.")
    if any(value is not None and not valid_basis(value) for value in (basis, reading_basis, mapping_basis)):
        return CapacityEvidence(**result, issue="An endpoint percentage must be above 0% and at most 100%.")
    if reading.basis_status in {"AMBIGUOUS", "CONFLICTING"} or any(
        value is not None and value != basis for value in (reading_basis, mapping_basis)
    ):
        return CapacityEvidence(**result, issue="The endpoint evidence conflicts. Verify the ticket and resolve the recorded basis before applying.")
    if reading.volume < 0 or reading.ullage < 0 or endpoint <= 0 or (
        reading.ullage_endpoint_gallons is not None and reading.ullage_endpoint_gallons != endpoint
    ):
        return CapacityEvidence(**result, issue="The recorded endpoint does not agree with the reading's gross volume and ullage.")

    printed = reading.printed_physical_capacity_gallons
    if printed is not None:
        if printed <= 0 or endpoint > printed:
            return CapacityEvidence(**result, issue="The printed full capacity conflicts with the observed endpoint.")
        printed_basis = (endpoint * 100 / printed).quantize(BASIS_PRECISION)
        if basis is not None and printed_basis != basis:
            return CapacityEvidence(**result, issue="The printed full capacity conflicts with the recorded endpoint basis.")
        result["basis"] = printed_basis

    if confirmed_basis is None and mapping and mapping.capacity_verified and mapping.physical_capacity_gallons:
        return CapacityEvidence(**result, capacity=mapping.physical_capacity_gallons, source="verified profile")
    if printed is not None:
        return CapacityEvidence(**result, capacity=printed, source="printed full capacity")
    if not valid_basis(basis) or (confirmed_basis is None and reading.basis_status != "CONFIRMED"):
        return CapacityEvidence(**result, issue="Confirm the endpoint percentage against the original ticket for this exact reading.")
    try:
        capacity = full_capacity_from_endpoint(endpoint, basis)
    except ValueError as exc:
        return CapacityEvidence(**result, issue=str(exc))
    return CapacityEvidence(**result, capacity=capacity, source="confirmed Veeder endpoint")


@dataclass(frozen=True)
class CapacityResolution:
    """Describe the capacity available to one mapped or virtual calculation."""

    scope: str
    status: str
    physical_capacity_gallons: Decimal | None
    ullage_endpoint_percent_exact: Decimal | None
    authority: str
    evidence_ids: tuple[str, ...] = ()
    profile_version: int | None = None
    warning_codes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def usable(self) -> bool:
        """Return whether a geometry calculation may use this resolution."""

        return self.physical_capacity_gallons is not None and self.status in {
            "READY",
            "LEGACY_UNVERIFIED",
        }


class CapacityResolutionService:
    """Resolve canonical mapped capacity or a provisional legacy baseline."""

    LEGACY_WARNING = "legacy_capacity_unverified"

    @staticmethod
    def resolve_ullage_capacity(mapping) -> dict | None:
        """Return the confirmed full capacity used with a current ullage reading."""
        if mapping is None:
            return None

        capacity = mapping.physical_capacity_gallons
        if mapping.capacity_verified and capacity is not None and capacity > 0:
            return {"gallons": float(capacity), "source": "verified_profile"}

        capacity = mapping.tank_type.capacity if mapping.tank_type else None
        if capacity is not None and capacity > 0 and not (mapping.tank_type.name or "").startswith("AUTO_"):
            return {"gallons": capacity, "source": "official_tank_type"}
        return None

    def resolve_mapping(self, mapping) -> CapacityResolution:
        """Resolve capacity for a mapped tank without mutating database state."""

        capacity = self._decimal(mapping.physical_capacity_gallons)
        if capacity and capacity > 0 and mapping.capacity_verified:
            return CapacityResolution(
                scope="MAPPED_AUTHORITATIVE",
                status="READY",
                physical_capacity_gallons=capacity,
                ullage_endpoint_percent_exact=mapping.ullage_endpoint_percent_exact,
                authority=mapping.capacity_source,
                profile_version=mapping.profile_version,
            )

        observations = self.mapping_observations(mapping)
        evidence = review_capacity(observations, mapping)
        if observations.latest:
            result = self.resolve_observations(observations, mapping, evidence=evidence)
            if evidence.capacity is not None or not result.usable or capacity is None:
                return CapacityResolution(
                    scope="MAPPED_AUTHORITATIVE",
                    status=result.status,
                    physical_capacity_gallons=result.physical_capacity_gallons,
                    ullage_endpoint_percent_exact=result.ullage_endpoint_percent_exact,
                    authority=result.authority,
                    evidence_ids=result.evidence_ids,
                    profile_version=mapping.profile_version,
                    warning_codes=result.warning_codes,
                )

        if capacity and capacity > 0:
            return CapacityResolution(
                scope="MAPPED_AUTHORITATIVE",
                status="LEGACY_UNVERIFIED",
                physical_capacity_gallons=capacity,
                ullage_endpoint_percent_exact=self._decimal(
                    mapping.ullage_endpoint_percent_exact
                ),
                authority=mapping.capacity_source or "LEGACY_ASSUMED",
                profile_version=mapping.profile_version,
                warning_codes=(self.LEGACY_WARNING,),
            )

        tank_type_capacity = self._decimal(
            mapping.tank_type.capacity
            if mapping.tank_type and not (mapping.tank_type.name or "").startswith("AUTO_")
            else None
        )
        if tank_type_capacity and tank_type_capacity > 0:
            return CapacityResolution(
                scope="MAPPED_AUTHORITATIVE",
                status="LEGACY_UNVERIFIED",
                physical_capacity_gallons=tank_type_capacity,
                ullage_endpoint_percent_exact=None,
                authority="OFFICIAL_AVAILABLE",
                profile_version=mapping.profile_version,
                warning_codes=(self.LEGACY_WARNING,),
            )

        return CapacityResolution(
            scope="MAPPED_AUTHORITATIVE",
            status="UNRESOLVED",
            physical_capacity_gallons=None,
            ullage_endpoint_percent_exact=None,
            authority="UNRESOLVED",
            profile_version=mapping.profile_version,
            warning_codes=("capacity_unresolved",),
        )

    def resolve_virtual(
        self,
        *,
        total_capacity_gallons,
        evidence_ids: tuple[str, ...] = (),
        basis_percent_exact=None,
    ) -> CapacityResolution:
        """Resolve a provisional capacity for an unmapped tank estimate."""

        capacity = self._decimal(total_capacity_gallons)
        if capacity is None or capacity <= 0:
            return CapacityResolution(
                scope="VIRTUAL_PROVISIONAL",
                status="UNRESOLVED",
                physical_capacity_gallons=None,
                ullage_endpoint_percent_exact=None,
                authority="UNRESOLVED",
                warning_codes=("capacity_unresolved",),
            )

        return CapacityResolution(
            scope="VIRTUAL_PROVISIONAL",
            status="LEGACY_UNVERIFIED",
            physical_capacity_gallons=capacity,
            ullage_endpoint_percent_exact=self._decimal(basis_percent_exact),
            authority="LEGACY_ASSUMED",
            evidence_ids=evidence_ids,
            warning_codes=(self.LEGACY_WARNING,),
        )

    def resolve_observations(self, observations, mapping=None, *, evidence=None):
        evidence = evidence or review_capacity(observations, mapping)
        reading = evidence.reading
        evidence_ids = (str(reading.pk),) if reading else ()
        if evidence.capacity is not None:
            return CapacityResolution(
                scope="VIRTUAL_PROVISIONAL",
                status="LEGACY_UNVERIFIED",
                physical_capacity_gallons=evidence.capacity,
                ullage_endpoint_percent_exact=evidence.basis,
                authority=("VEEDER_EXPLICIT_SELECTED" if evidence.source == "printed full capacity" else "VEEDER_DERIVED_SELECTED"),
                evidence_ids=evidence_ids,
                warning_codes=("capacity_requires_verification",),
            )
        # Keep the historical geometry baseline for completely unlabelled data.
        # A recorded percentage or conflicting observation requires review.
        if (
            reading
            and evidence.basis is None
            and reading.basis_status == "UNKNOWN"
            and reading.printed_physical_capacity_gallons is None
            and reading.ullage_endpoint_gallons is None
            and reading.volume >= 0
            and reading.ullage >= 0
            and not observations.latest_conflicts
        ):
            return self.resolve_virtual(total_capacity_gallons=evidence.endpoint, evidence_ids=evidence_ids)
        return CapacityResolution(
            scope="VIRTUAL_PROVISIONAL",
            status="REVIEW_REQUIRED" if reading else "UNRESOLVED",
            physical_capacity_gallons=None,
            ullage_endpoint_percent_exact=evidence.basis,
            authority="UNRESOLVED",
            evidence_ids=evidence_ids,
            warning_codes=("veeder_endpoint_needs_review",) if reading else ("capacity_unresolved",),
        )

    @staticmethod
    def mapping_observations(mapping):
        return select_observations(accepted_readings(mapping.store_id, mapping.tank_index, mapping.fuel_type))

    @staticmethod
    def _decimal(value) -> Decimal | None:
        if value is None or value == "":
            return None
        try:
            number = Decimal(str(value))
            return number if number.is_finite() else None
        except (InvalidOperation, TypeError, ValueError):
            return None
