import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("atg", "0008_veederreading_acceptance_status_and_more"),
    ]

    operations = [
        migrations.RenameModel("VeederTicket", "VeederReadingBatch"),
        migrations.RenameField("veederreading", "ticket", "batch"),
        migrations.RenameField(
            "veederreadingpreflighttoken", "consumed_by_ticket", "consumed_by_batch"
        ),
        migrations.RemoveField("veederreadingbatch", "image"),
        migrations.RemoveField("veederreadingbatch", "ocr_text"),
        migrations.RemoveField("veederreadingbatch", "ocr_status"),
        migrations.RemoveField("veederreadingbatch", "parsed_json"),
        migrations.RemoveField("veederreadingbatch", "ocr_completed_at"),
        migrations.RemoveField("veederreading", "raw_line_text"),
        migrations.RemoveField("veederreading", "confidence_score"),
        migrations.AlterField(
            model_name="veederreadingbatch",
            name="store",
            field=models.ForeignKey(
                blank=True,
                help_text="The store where the readings were recorded.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="veeder_reading_batches",
                to="tankgauge.store",
            ),
        ),
        migrations.AlterField(
            model_name="veederreadingbatch",
            name="notes",
            field=models.TextField(
                blank=True,
                help_text="Field observations from the reading session.",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="veederreadingbatch",
            name="ticket_timestamp",
            field=models.DateTimeField(
                blank=True,
                help_text="The observation time entered by staff.",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="veederreadingbatch",
            name="uploaded_by",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="submitted_veeder_reading_batches",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="veederreading",
            name="batch",
            field=models.ForeignKey(
                help_text="Parent reading batch.",
                on_delete=django.db.models.deletion.CASCADE,
                related_name="readings",
                to="atg.veederreadingbatch",
            ),
        ),
        migrations.AlterModelOptions(
            name="veederreadingbatch",
            options={
                "ordering": ["-uploaded_at"],
                "verbose_name": "Veeder Reading Batch",
                "verbose_name_plural": "Veeder Reading Batches",
            },
        ),
        migrations.AlterModelOptions(
            name="veederreading",
            options={
                "ordering": ["batch", "tank_index"],
                "verbose_name": "Veeder Reading",
                "verbose_name_plural": "Veeder Readings",
            },
        ),
    ]
