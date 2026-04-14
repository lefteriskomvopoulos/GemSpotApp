import time
import logging
import threading
import requests
import os

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated

from .models import MLLocation
from .serializers import (
    MLLocationSerializer,
    ClickEventSerializer,
    RateEventSerializer,
    CommentEventSerializer,
)

logger = logging.getLogger(__name__)

ML_API_URL = os.getenv('ML_API_URL', 'http://ml-api:8000')


def _forward_event(endpoint: str, payload: dict):
    """Fire-and-forget: forward an event to the ML API in a background thread."""
    def _send():
        try:
            resp = requests.post(
                f"{ML_API_URL}/{endpoint}/",
                json=payload,
                timeout=5,
            )
            resp.raise_for_status()
        except Exception as exc:
            logger.warning("ML event forward failed (%s): %s", endpoint, exc)

    threading.Thread(target=_send, daemon=True).start()


class MLTrackClickView(APIView):
    """
    POST /api/ml/track/click/
    Body: { "location_id": "<gmap_id>" }
    Records that the authenticated user viewed/clicked an ML location.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = ClickEventSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)

        _forward_event('clicks', {
            'user_id': str(request.user.uuid),
            'location_id': ser.validated_data['location_id'],
            'timestamp': int(time.time() * 1000),
        })
        return Response({'status': 'queued'})


class MLTrackRateView(APIView):
    """
    POST /api/ml/track/rate/
    Body: { "location_id": "<gmap_id>", "rating": 1-5 }
    Records an explicit rating from the authenticated user.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = RateEventSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)

        _forward_event('rates', {
            'user_id': str(request.user.uuid),
            'location_id': ser.validated_data['location_id'],
            'rating': ser.validated_data['rating'],
            'timestamp': int(time.time() * 1000),
        })
        return Response({'status': 'queued'})


class MLTrackCommentView(APIView):
    """
    POST /api/ml/track/comment/
    Body: { "location_id": "<gmap_id>", "text": "..." }
    Records a text comment from the authenticated user.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = CommentEventSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)

        _forward_event('comments', {
            'user_id': str(request.user.uuid),
            'location_id': ser.validated_data['location_id'],
            'text': ser.validated_data['text'],
            'timestamp': int(time.time() * 1000),
        })
        return Response({'status': 'queued'})


class MLLocationListView(APIView):
    """
    GET /api/ml/locations/?page=1&page_size=20&category=<cat>
    Returns paginated ML locations ordered by popularity descending.
    These are the fixed dataset locations (not user-created adventures).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            page = max(1, int(request.query_params.get('page', 1)))
            page_size = min(100, max(1, int(request.query_params.get('page_size', 20))))
        except (ValueError, TypeError):
            page, page_size = 1, 20

        qs = MLLocation.objects.order_by('-location_popularity', '-avg_rating')

        category = request.query_params.get('category')
        if category:
            qs = qs.filter(category__icontains=category)

        total = qs.count()
        offset = (page - 1) * page_size
        locations = qs[offset: offset + page_size]

        return Response({
            'count': total,
            'page': page,
            'page_size': page_size,
            'results': MLLocationSerializer(locations, many=True).data,
        })


class MLRecommendationsView(APIView):
    """
    GET /api/ml/recommendations/?page_size=20
    Returns ML locations ranked by (location_popularity + avg_rating) as a
    simple baseline. Personalization will be layered in once Redis feature
    vectors are populated by the stream consumer.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            page_size = min(50, max(1, int(request.query_params.get('page_size', 20))))
        except (ValueError, TypeError):
            page_size = 20

        locations = MLLocation.objects.order_by(
            '-location_popularity', '-avg_rating'
        )[:page_size]

        return Response(MLLocationSerializer(locations, many=True).data)
