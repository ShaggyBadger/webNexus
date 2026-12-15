from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from ..models import VeederReadingBatch


@admin.register(VeederReadingBatch)
class VeederReadingBatchAdmin(admin.ModelAdmin):
    list_display = ("id", "store", "uploaded_by", "uploaded_at", "ticket_timestamp", "reading_link")
    list_filter = ("ticket_timestamp", "uploaded_at")
    list_select_related = ("store", "uploaded_by")
    search_fields = ("id", "store__store_num", "store__store_name", "notes")
    readonly_fields = ("reading_link",)

    @admin.display(description="Readings")
    def reading_link(self, obj):
        url = reverse(f"{self.admin_site.name}:atg_veederreading_changelist")
        return format_html('<a href="{}?q={}">Inspect batch readings</a>', url, obj.pk)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
