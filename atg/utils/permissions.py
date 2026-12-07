from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Restrict a Django view to authenticated staff users."""

    def test_func(self):
        return bool(self.request.user and self.request.user.is_staff)
