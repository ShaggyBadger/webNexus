from django.db.models import Count, Prefetch
from django.views.generic import DetailView, ListView

from ..models import VeederReading, VeederReadingBatch
from ..utils.permissions import StaffRequiredMixin


class ReadingHistoryView(StaffRequiredMixin, ListView):
    template_name = "atg/reading_history.html"
    context_object_name = "batches"
    paginate_by = 10

    def get_queryset(self):
        return (
            VeederReadingBatch.objects.select_related("store", "uploaded_by")
            .annotate(reading_count=Count("readings"))
            .filter(reading_count__gt=0)
            .order_by("-uploaded_at", "-pk")
        )


class ReadingBatchDetailView(StaffRequiredMixin, DetailView):
    template_name = "atg/reading_batch_detail.html"
    context_object_name = "batch"
    queryset = (
        VeederReadingBatch.objects.select_related("store", "uploaded_by")
        .filter(readings__isnull=False)
        .distinct()
        .prefetch_related(
            Prefetch(
                "readings",
                queryset=VeederReading.objects.select_related("fuel_type").order_by(
                    "tank_index", "pk"
                ),
            )
        )
    )
