from django.contrib import admin

from ..models import VeederReadingBatch


@admin.register(VeederReadingBatch)
class VeederReadingBatchAdmin(admin.ModelAdmin):
    list_display = ("id", "store", "uploaded_by", "uploaded_at", "ticket_timestamp")
    list_filter = ("uploaded_at",)
    list_select_related = ("store", "uploaded_by")
    search_fields = ("id", "store__store_num", "store__store_name", "notes")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
