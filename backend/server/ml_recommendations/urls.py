from django.urls import path
from .views import (
    MLTrackClickView,
    MLTrackRateView,
    MLTrackCommentView,
    MLLocationListView,
    MLRecommendationsView,
)

urlpatterns = [
    # Event tracking — called by the frontend on user interactions
    path('ml/track/click/', MLTrackClickView.as_view(), name='ml-track-click'),
    path('ml/track/rate/', MLTrackRateView.as_view(), name='ml-track-rate'),
    path('ml/track/comment/', MLTrackCommentView.as_view(), name='ml-track-comment'),

    # Data endpoints
    path('ml/locations/', MLLocationListView.as_view(), name='ml-location-list'),
    path('ml/recommendations/', MLRecommendationsView.as_view(), name='ml-recommendations'),
]
