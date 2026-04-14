from django.contrib import admin
from .models import MLLocation


@admin.register(MLLocation)
class MLLocationAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'category', 'avg_rating', 'location_popularity')
    search_fields = ('name', 'category')
    list_filter = ('category',)
    readonly_fields = [f.name for f in MLLocation._meta.get_fields()]
