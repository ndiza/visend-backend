from rest_framework import serializers


class JournalEntrySerializer(serializers.Serializer):
    """Une ligne de l'historique (DEC-97)."""

    action = serializers.CharField()
    label = serializers.CharField()
    actor = serializers.CharField()
    at = serializers.DateTimeField()
    before = serializers.DictField()
    after = serializers.DictField()
