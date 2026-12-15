from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import redirect, render
from django.urls import reverse

from atg.services.evidence_refresh import lock_stores
from atg.services.observations import evidence_values
from tankgauge.logic.capacity_profile_service import CapacityProfileService
from tankgauge.logic.capacity_resolution import CapacityResolutionService, review_capacity


REVIEW_SALT = "tankgauge.capacity-review"


class CapacityEvidenceForm(forms.Form):
    basis = forms.DecimalField(
        label="Confirmed ticket endpoint (%)", min_value=Decimal("0.0001"),
        max_value=100, max_digits=7, decimal_places=4,
    )
    independent_capacity = forms.DecimalField(
        label="Independently verified full capacity (gal)", required=False,
        min_value=Decimal("0.001"), max_digits=12, decimal_places=3,
        help_text="Leave blank to calculate from VOL and ULLAGE. Enter a value here only when an independent source establishes the full capacity.",
    )
    confirm_basis = forms.BooleanField(label="I checked this endpoint against the original ticket or the tank's documented ullage configuration")


class CapacityConfirmationForm(forms.Form):
    preview = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason and evidence", min_length=12, max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Identify the ticket or independent source and explain what it verifies.",
    )
    confirm = forms.BooleanField(label="I verified the full capacity and ticket endpoint for this tank")


def review_snapshot(mapping, observations, basis=None, independent_capacity=None):
    evidence = review_capacity(observations, mapping, confirmed_basis=basis)
    reading = evidence.reading
    capacity = independent_capacity if independent_capacity is not None else evidence.capacity
    chosen_basis = basis if independent_capacity is not None else evidence.basis
    if capacity is None or chosen_basis is None:
        return None
    if reading and not independent_capacity:
        reading_snapshot = [reading.pk, reading.batch_id, str(reading.batch.ticket_timestamp), *map(str, evidence_values(reading))]
    else:
        reading_snapshot = None
    return {
        "mapping": mapping.pk,
        "identity": [mapping.store_id, mapping.tank_index, mapping.fuel_type, mapping.tank_type_id],
        "version": mapping.profile_version,
        "capacity": str(capacity),
        "basis": str(chosen_basis),
        "basis_input": str(basis) if basis is not None else None,
        "independent": independent_capacity is not None,
        "reading": reading_snapshot,
        "source": "independent verification" if independent_capacity is not None else evidence.source,
    }


class CapacityReviewAdminMixin:
    def capacity_review_view(self, request, object_id):
        if request.method not in {"GET", "POST"}:
            return HttpResponseNotAllowed(["GET", "POST"])
        mapping = self.get_object(request, object_id)
        if mapping is None:
            raise Http404
        if not self.has_change_permission(request, mapping) or not (
            request.user.has_perm("atg.view_veederreading") or request.user.has_perm("atg.change_veederreading")
        ):
            raise PermissionDenied

        change_url = reverse(f"{self.admin_site.name}:tankgauge_storetankmapping_change", args=[mapping.pk])
        observations = CapacityResolutionService.mapping_observations(mapping)
        evidence = review_capacity(observations, mapping)
        is_apply = request.method == "POST" and "apply" in request.POST
        evidence_form = CapacityEvidenceForm(
            request.POST if request.method == "POST" and not is_apply else None,
            initial={"basis": evidence.basis},
        )
        if evidence_form.is_valid():
            preview = review_snapshot(mapping, observations, evidence_form.cleaned_data["basis"], evidence_form.cleaned_data["independent_capacity"])
            if preview is None:
                detail = review_capacity(observations, mapping, confirmed_basis=evidence_form.cleaned_data["basis"])
                evidence_form.add_error(None, detail.issue)
        else:
            preview = review_snapshot(mapping, observations) if request.method == "GET" else None

        confirmation = CapacityConfirmationForm(
            request.POST if is_apply else None,
            initial={"preview": signing.dumps({"user": request.user.pk, **preview}, salt=REVIEW_SALT)} if preview else None,
        )
        if is_apply:
            confirmed = confirmation.is_valid()
            try:
                submitted = signing.loads(request.POST.get("preview", ""), salt=REVIEW_SALT, max_age=1800)
                if submitted.pop("user") != request.user.pk or submitted["mapping"] != mapping.pk:
                    raise ValueError("This preview belongs to a different review.")
                preview = submitted
                if confirmed:
                    self._apply_capacity(request, mapping, preview, confirmation.cleaned_data["reason"])
                    self.message_user(request, "Capacity verified. This tank's estimate was marked stale and scheduled for recalculation.", messages.SUCCESS)
                    return redirect(change_url)
            except signing.BadSignature:
                confirmation.add_error(None, "This preview expired or is invalid. Review the current evidence again.")
            except ValueError as exc:
                confirmation.add_error(None, str(exc))

        return render(request, "admin/tankgauge/storetankmapping/capacity_review.html", {
            **self.admin_site.each_context(request),
            "title": "Review Veeder tank capacity",
            "mapping": mapping,
            "evidence": evidence,
            "evidence_form": evidence_form,
            "preview": preview,
            "safe_fill": Decimal(preview["capacity"]) * Decimal("0.9") if preview else None,
            "confirmation": confirmation,
            "change_url": change_url,
        })

    @transaction.atomic
    def _apply_capacity(self, request, mapping, preview, reason):
        lock_stores([mapping.store_id])
        locked = self.get_queryset(request).select_for_update().filter(pk=mapping.pk).first()
        if locked is None:
            raise ValueError("The mapping was removed. Start a new review.")
        observations = CapacityResolutionService.mapping_observations(locked)
        basis = Decimal(preview["basis_input"]) if preview["basis_input"] is not None else None
        independent = Decimal(preview["capacity"]) if preview["independent"] else None
        if review_snapshot(locked, observations, basis, independent) != preview:
            raise ValueError("The profile or source reading changed. Review the current evidence before applying.")
        reading = preview["reading"]
        source = {
            "printed full capacity": "VEEDER_EXPLICIT_SELECTED",
            "confirmed Veeder endpoint": "VEEDER_DERIVED_SELECTED",
            "verified profile": locked.capacity_source,
        }.get(preview["source"], "MANUAL_VERIFIED")
        CapacityProfileService.verify_mapping(
            mapping_id=locked.pk,
            profile_version=preview["version"],
            physical_capacity_gallons=preview["capacity"],
            ullage_endpoint_percent_exact=preview["basis"],
            reason=reason,
            user=request.user,
            source_evidence_ids=[reading[0]] if reading else [],
            capacity_source=source,
        )
