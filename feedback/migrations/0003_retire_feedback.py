from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("feedback", "0002_feedbackclickevent_feedbackreport_click_event_and_more"),
    ]

    operations = [
        migrations.DeleteModel(name="FeedbackReport"),
        migrations.DeleteModel(name="FeedbackClickEvent"),
    ]
