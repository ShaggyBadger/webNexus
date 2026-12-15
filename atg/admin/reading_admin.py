from django import forms
from django.contrib import admin, messages
from django.core import signing
from django.shortcuts import render
from django.urls import reverse

from ..models import VeederReading, VeederReadingReview
from ..services.reading_review import REVIEW_TRANSITIONS, readings_for_review, review_readings, review_snapshot


class ReadingReviewForm(forms.Form):
    preview = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(min_length=12, max_length=2000, widget=forms.Textarea(attrs={"rows": 4}))
    confirm = forms.BooleanField(label="I verified these are the readings I intend to update")


class ReadingReviewInline(admin.TabularInline):
    model = VeederReadingReview
    fields = readonly_fields = ("previous_status", "new_status", "reason", "changed_by", "created_at")
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(VeederReading)
class VeederReadingAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "get_store",
        "batch",
        "ticket_time",
        "upload_time",
        "tank_index",
        "fuel_type",
        "volume",
        "ullage",
        "height",
        "acceptance_status",
    )
    list_filter = ("batch__ticket_timestamp", "batch__uploaded_at", "tank_index", "fuel_type", "acceptance_status")
    list_select_related = ("batch__store", "fuel_type")
    search_fields = ("batch__id", "batch__store__store_num")
    ordering = ("-batch__ticket_timestamp", "-batch__uploaded_at", "tank_index")
    actions = ("reject_selected_readings", "restore_selected_readings")
    inlines = (ReadingReviewInline,)

    @admin.display(description="Store", ordering="batch__store__store_num")
    def get_store(self, obj):
        return obj.batch.store

    @admin.display(description="Ticket time", ordering="batch__ticket_timestamp")
    def ticket_time(self, obj):
        return obj.batch.ticket_timestamp

    @admin.display(description="Upload time", ordering="batch__uploaded_at")
    def upload_time(self, obj):
        return obj.batch.uploaded_at

    def has_review_permission(self, request):
        return request.user.has_perm("atg.change_veederreading") and self.has_view_permission(request)

    @admin.action(permissions=["review"], description="Review rejection of selected accepted readings")
    def reject_selected_readings(self, request, queryset):
        return self._review(request, queryset, "reject")

    @admin.action(permissions=["review"], description="Review restoration of selected rejected readings")
    def restore_selected_readings(self, request, queryset):
        return self._review(request, queryset, "restore")

    def _review(self, request, queryset, action):
        if request.POST.get("select_across") == "1":
            self.message_user(request, "Select specific reading rows on this page.", messages.ERROR)
            return None
        readings = list(readings_for_review(queryset))
        previous, next_status = REVIEW_TRANSITIONS[action]
        if not readings or any(reading.acceptance_status != previous for reading in readings):
            self.message_user(request, f"Select only readings with status {previous.lower()}.", messages.ERROR)
            return None

        snapshot = review_snapshot(readings)
        preview = {"user": request.user.pk, "action": action, "readings": snapshot}
        sign_salt = "atg.reading-review"
        form = ReadingReviewForm(
            request.POST if "preview" in request.POST else None,
            initial={"preview": signing.dumps(preview, salt=sign_salt)},
        )
        if form.is_valid():
            try:
                if signing.loads(form.cleaned_data["preview"], salt=sign_salt, max_age=1800) != preview:
                    raise ValueError("The selection changed. Select the readings again.")
                count = review_readings(snapshot=snapshot, action=action, reason=form.cleaned_data["reason"], user=request.user)
            except signing.BadSignature:
                form.add_error(None, "This preview expired or is invalid. Select the readings again.")
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                self.message_user(request, f"Updated {count} reading(s) to {next_status.lower()}. Estimates for the affected tanks were marked stale and scheduled for recalculation.", messages.SUCCESS)
                return None

        return render(request, "admin/atg/veederreading/review.html", {
            **self.admin_site.each_context(request),
            "title": f"{action.capitalize()} {len(readings)} Veeder reading(s)",
            "readings": readings,
            "form": form,
            "next_status": next_status,
            "action_name": f"{action}_selected_readings",
            "cancel_url": reverse(f"{self.admin_site.name}:atg_veederreading_changelist"),
        })

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
