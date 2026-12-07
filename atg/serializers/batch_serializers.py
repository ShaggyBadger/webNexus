from rest_framework import serializers

from tankgauge.models import Store

from .reading_serializers import VeederReadingSerializer


class VeederReadingBatchInputSerializer(serializers.Serializer):
    store = serializers.PrimaryKeyRelatedField(queryset=Store.objects.all())
    ticket_timestamp = serializers.DateTimeField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    readings = VeederReadingSerializer(many=True, allow_empty=False)
    preflight_tokens = serializers.ListField(
        child=serializers.CharField(max_length=26),
        allow_empty=False,
    )
    preflight_override_reasons = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        required=False,
        default=dict,
    )
