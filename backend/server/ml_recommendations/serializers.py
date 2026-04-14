from rest_framework import serializers
from .models import MLLocation


class MLLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = MLLocation
        fields = [
            'id', 'name', 'latitude', 'longitude',
            'category', 'price', 'avg_rating', 'rate_count',
            'location_popularity', 'vibe_tags',
        ]


class ClickEventSerializer(serializers.Serializer):
    location_id = serializers.CharField(max_length=255)


class RateEventSerializer(serializers.Serializer):
    location_id = serializers.CharField(max_length=255)
    rating = serializers.IntegerField(min_value=1, max_value=5)


class CommentEventSerializer(serializers.Serializer):
    location_id = serializers.CharField(max_length=255)
    text = serializers.CharField()
