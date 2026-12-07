from django.db import models
from django.contrib.auth.models import User
from atg.utils.storage import generate_ulid


class VeederReadingBatch(models.Model):
    """A store observation with one or more tank readings."""

    id = models.CharField(
        primary_key=True,
        max_length=26,
        default=generate_ulid,
        editable=False,
        help_text="Globally unique ULID.",
    )
    store = models.ForeignKey(
        "tankgauge.Store",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="veeder_reading_batches",
        help_text="The store where the readings were recorded.",
    )
    notes = models.TextField(
        blank=True,
        null=True,
        help_text="Field observations from the reading session.",
    )
    ticket_timestamp = models.DateTimeField(
        null=True,
        blank=True,
        help_text="The observation time entered by staff.",
    )

    # Audit Trail
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="submitted_veeder_reading_batches",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Veeder Reading Batch"
        verbose_name_plural = "Veeder Reading Batches"
        ordering = ["-uploaded_at"]

    def __str__(self):
        store_lbl = self.store.store_num if self.store else "UNKNOWN"
        return f"Reading batch {self.id} - Store {store_lbl}"
