from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views.api_views import (
    StoreTankProfileAPIView,
    StoreViewSet,
    VeederReadingBatchCreateAPIView,
    VeederReadingsPreflightAPIView,
    VeederReadingViewSet,
    VeederStatsView,
    VerifyTankCapacityAPIView,
)
from .views.dashboard_views import ReadingBatchDetailView, ReadingHistoryView
from .views.manual_entry_views import ManualReadingEntryView

app_name = "atg"

router = DefaultRouter()
router.register(r"readings", VeederReadingViewSet, basename="reading")
router.register(r"stores", StoreViewSet, basename="store")

urlpatterns = [
    path(
        "api/v1/readings/validate-preflight/",
        VeederReadingsPreflightAPIView.as_view(),
        name="readings_preflight",
    ),
    path(
        "api/v1/reading-batches/",
        VeederReadingBatchCreateAPIView.as_view(),
        name="reading_batch_create",
    ),
    path("api/v1/", include(router.urls)),
    path("api/v1/stats/", VeederStatsView.as_view(), name="veeder_stats"),
    path(
        "api/v1/stores/<int:store_num>/tank-profile/",
        StoreTankProfileAPIView.as_view(),
        name="store_tank_profile_api",
    ),
    path(
        "api/v1/tank-profile/verify/",
        VerifyTankCapacityAPIView.as_view(),
        name="verify_tank_capacity",
    ),
    path("entry/", ManualReadingEntryView.as_view(), name="manual_entry"),
    path("history/", ReadingHistoryView.as_view(), name="reading_history"),
    path(
        "history/<str:pk>/",
        ReadingBatchDetailView.as_view(),
        name="reading_batch_detail",
    ),
]
