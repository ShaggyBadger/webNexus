from django.views.generic import TemplateView

from missionlog.models import FuelType

from ..utils.permissions import StaffRequiredMixin


class ManualReadingEntryView(StaffRequiredMixin, TemplateView):
    template_name = "atg/manual_entry.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["fuel_types"] = list(
            FuelType.objects.order_by("name").values("id", "name")
        )
        return context
