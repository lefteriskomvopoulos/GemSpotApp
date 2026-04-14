from django.db import models


class MLLocation(models.Model):
    """
    Read-only view of the ML pipeline's `locations` table.
    This table is created by the ML pipeline init SQL (not by Django migrations).
    Django does not manage this table — it only queries it.
    """
    id = models.CharField(max_length=255, primary_key=True)  # gmap_id
    name = models.CharField(max_length=500, null=True, blank=True)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    category = models.CharField(max_length=255, null=True, blank=True)
    category_encoded = models.JSONField(null=True, blank=True)
    price = models.CharField(max_length=50, null=True, blank=True)
    avg_rating = models.FloatField(default=0.0)
    rate_count = models.IntegerField(default=0)
    location_popularity = models.FloatField(default=0.0)
    vibe_tags = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False       # Django never creates/alters/drops this table
        db_table = 'locations'

    def __str__(self):
        return self.name or self.id
