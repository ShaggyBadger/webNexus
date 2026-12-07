from django.contrib import admin

from ..models import VeederReading


@admin.register(VeederReading)
class VeederReadingAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "get_store",
        "batch",
        "tank_index",
        "fuel_type",
        "volume",
        "height",
        "acceptance_status",
    )
    list_filter = ("fuel_type", "acceptance_status")
    list_select_related = ("batch__store", "fuel_type")
    search_fields = ("batch_id", "batch__store__store_num")

    @admin.display(description="Store", ordering="batch__store__store_num")
    def get_store(self, obj):
        return obj.batch.store

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
