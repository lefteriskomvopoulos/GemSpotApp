"""
GemSpot ML — Django proxy view

Proxies recommendation requests to the GemSpot ML serving micro-service.
Stage 1 (PostGIS candidate generation) happens here; Stage 2 (XGBoost
scoring) is delegated to the FastAPI service.
"""
from __future__ import annotations

import logging
import time

import requests as http_requests
from django.conf import settings
from django.http import HttpResponse
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from adventures.gemspot_monitoring import (
    DEFAULT_TRIGGER_WINDOW_SECONDS,
    gemspot_monitoring_store,
)
from ml_recommendations.models import MLLocation, MLUser, VibeDictionary

logger = logging.getLogger(__name__)

# Vibe vocabulary loaded once from DB: {0: "scenic", 1: "cool", ...}
_VIBE_VOCAB: dict[int, str] = {}


def _get_vibe_vocab() -> dict[int, str]:
    global _VIBE_VOCAB
    if not _VIBE_VOCAB:
        _VIBE_VOCAB = {v.id: v.name for v in VibeDictionary.objects.all()}
    return _VIBE_VOCAB


def _parse_vibe_vector(vector_raw) -> list[float] | None:
    """
    Return the raw 20-float vibe vector from the stored JSONB field.
    Handles both proper JSON arrays and double-encoded strings
    (stream consumer writes json.dumps(list) into the JSONB column).
    """
    if not vector_raw:
        return None
    import json as _j
    if isinstance(vector_raw, str):
        try:
            vector_raw = _j.loads(vector_raw)
        except (ValueError, TypeError):
            return None
    if isinstance(vector_raw, str):
        try:
            vector_raw = _j.loads(vector_raw)
        except (ValueError, TypeError):
            return None
    if isinstance(vector_raw, list):
        return [float(x) for x in vector_raw]
    return None


def _vibe_tags_from_vector(vector_raw, top_k: int = 3) -> list[str]:
    """Convert a stored float-vector to the top-k vibe name strings (for display only)."""
    vec = _parse_vibe_vector(vector_raw)
    if not vec:
        return []
    vocab = _get_vibe_vocab()
    scored = sorted(enumerate(vec), key=lambda x: x[1], reverse=True)
    return [vocab[i] for i, _ in scored[:top_k] if i in vocab]


def _parse_category(raw) -> str:
    """Extract first category string from a PostgreSQL array literal e.g. {"Coffee shop","Bakery"}."""
    if not raw:
        return "general"
    s = str(raw).strip()
    if s.startswith('{') and s.endswith('}'):
        inner = s[1:-1]
        first = inner.split(',')[0].strip().strip('"')
        return first or "general"
    return s


# Sensible defaults
DEFAULT_RADIUS_KM = 10.0
DEFAULT_TOP_K = 10
ML_SERVICE_TIMEOUT = 10  # seconds


def _get_ml_url() -> str:
    """XGBoost scoring service (ml-serving)."""
    return getattr(settings, "ML_SERVING_URL", "http://localhost:8050")

def _get_ml_api_url() -> str:
    """Kafka-producer gateway (ml-api) — writes events to Redpanda."""
    return getattr(settings, "ML_API_URL", "http://localhost:8100")


def _get_ml_admin_token() -> str | None:
    return getattr(settings, "MODEL_ADMIN_TOKEN", None) or None


def _get_baseline_model_version() -> str | None:
    configured = getattr(settings, "GEMSPOT_BASELINE_MODEL_VERSION", None)
    if configured:
        return configured
    configured = getattr(settings, "BASELINE_MODEL_VERSION", None)
    return configured or None


def _extract_model_version(request, fallback: str = "unknown") -> str:
    payload_version = request.data.get("model_version") if hasattr(request, "data") else None
    header_version = request.headers.get("X-GemSpot-Model-Version")
    return payload_version or header_version or fallback


class GemSpotViewSet(viewsets.ViewSet):
    """
    GemSpot AI-powered recommendations.

    GET  /api/gemspot/           → list (proximity + ML scoring)
    GET  /api/gemspot/health/    → ML service health
    POST /api/gemspot/rate/      → feedback for retraining
    """

    permission_classes = [IsAuthenticated]

    # ── helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _build_candidate_payload(locations):
        """Convert MLLocation queryset into ML candidate dicts."""
        candidates = []
        for loc in locations:
            candidates.append(
                {
                    "gmap_id": str(loc.id),
                    "name": loc.name,
                    "latitude": float(loc.latitude),
                    "longitude": float(loc.longitude),
                    "category": _parse_category(loc.category),
                    "avg_rating": float(loc.avg_rating or 0),
                    "num_reviews": int(loc.rate_count or 0),
                    "location_popularity": float(loc.location_popularity or 0),
                    "category_encoded": loc.category_encoded if isinstance(loc.category_encoded, list) else None,
                    "price": 0,
                    "vibe_vector": _parse_vibe_vector(loc.vibe_tags),
                    "vibe_tags": _vibe_tags_from_vector(loc.vibe_tags),
                }
            )
        return candidates

    # ── endpoints ────────────────────────────────────────────────────────

    def list(self, request):
        """
        Two-stage recommendation pipeline:
          Stage 1 — PostGIS spatial filter (this view)
          Stage 2 — XGBoost scoring (ML micro-service)

        Query params:
            lat       (required)  User latitude
            lon       (required)  User longitude
            radius_km (optional)  Search radius, default 10
            top_k     (optional)  Max results, default 10
            category  (optional)  Filter by category name
        """
        lat = request.query_params.get("lat")
        lon = request.query_params.get("lon")
        radius_km = float(request.query_params.get("radius_km", DEFAULT_RADIUS_KM))
        top_k = int(request.query_params.get("top_k", DEFAULT_TOP_K))
        category_filter = request.query_params.get("category")

        if not lat or not lon:
            return Response(
                {"error": "lat and lon query parameters are required."}, status=400
            )

        try:
            lat, lon = float(lat), float(lon)
        except ValueError:
            return Response({"error": "Invalid lat/lon values."}, status=400)

        # ── Stage 1: Bounding-box candidate generation from ETL pool ─────
        lat_delta = radius_km / 111.0
        lon_delta = radius_km / (111.0 * max(abs(lat) * 0.017453, 0.01))

        candidates_qs = MLLocation.objects.filter(
            latitude__range=(lat - lat_delta, lat + lat_delta),
            longitude__range=(lon - lon_delta, lon + lon_delta),
            latitude__isnull=False,
            longitude__isnull=False,
        )

        if category_filter:
            candidates_qs = candidates_qs.filter(category=category_filter)

        candidates_qs = candidates_qs[:200]
        candidates = list(candidates_qs)

        if not candidates:
            gemspot_monitoring_store.record_recommendation(
                model_version="n/a",
                status="no_candidates",
                latency_ms=0.0,
                impressions=0,
                fallback_used=False,
                stage1_candidates=0,
                candidates_scored=0,
            )
            return Response(
                {
                    "gem_cards": [],
                    "model_version": "n/a",
                    "inference_time_ms": 0,
                    "candidates_scored": 0,
                    "stage1_candidates": 0,
                    "message": "No nearby public locations found. Try increasing the search radius.",
                }
            )

        candidate_payload = self._build_candidate_payload(candidates)

        # ── Stage 2: ML scoring ──────────────────────────────────────────
        # ── Look up real user profile from ML pipeline ───────────────────
        user_id = str(request.user.uuid)
        user_total_visits = 0
        user_personal_preferences = None
        try:
            ml_user = MLUser.objects.get(id=user_id)
            user_total_visits = ml_user.visit_count or 0
            user_personal_preferences = ml_user.personal_preferences
        except MLUser.DoesNotExist:
            pass  # Cold-start user — XGBoost uses population priors

        ml_url = f"{_get_ml_url()}/recommend"
        payload = {
            "user_id": user_id,
            "latitude": lat,
            "longitude": lon,
            "radius_km": radius_km,
            "top_k": top_k,
            "category_filter": category_filter,
            "candidates": candidate_payload,
            "user_total_visits": user_total_visits,
            "user_personal_preferences": user_personal_preferences,
        }

        t0 = time.perf_counter()
        try:
            resp = http_requests.post(ml_url, json=payload, timeout=ML_SERVICE_TIMEOUT)
            resp.raise_for_status()
            ml_data = resp.json()
        except http_requests.exceptions.ConnectionError:
            logger.warning("ML service unreachable at %s — returning unsorted candidates", ml_url)
            # Graceful fallback: return candidates without ML scoring
            fallback_cards = [
                {
                    "gmap_id": c["gmap_id"],
                    "name": c["name"],
                    "latitude": c["latitude"],
                    "longitude": c["longitude"],
                    "score": 0.5,
                    "confidence_pct": "N/A",
                    "vibe_tags": c.get("vibe_tags", []),
                    "category": c.get("category", "general"),
                    "distance_km": 0,
                    "avg_rating": c.get("avg_rating", 0),
                    "num_reviews": c.get("num_reviews", 0),
                }
                for c in candidate_payload[:top_k]
            ]
            gemspot_monitoring_store.record_recommendation(
                model_version="fallback",
                status="service_unreachable",
                latency_ms=0.0,
                impressions=len(fallback_cards),
                fallback_used=True,
                stage1_candidates=len(candidates),
                candidates_scored=len(candidate_payload),
            )
            return Response(
                {
                    "gem_cards": fallback_cards,
                    "model_version": "fallback",
                    "inference_time_ms": 0,
                    "candidates_scored": len(candidate_payload),
                    "stage1_candidates": len(candidates),
                    "warning": "ML service unavailable — results are unranked.",
                }
            )
        except Exception as e:
            logger.error("ML service error: %s", e)
            gemspot_monitoring_store.record_recommendation(
                model_version="error",
                status="scoring_failed",
                latency_ms=(time.perf_counter() - t0) * 1000,
                impressions=0,
                fallback_used=False,
                stage1_candidates=len(candidates),
                candidates_scored=len(candidate_payload),
            )
            return Response({"error": "ML scoring failed. Please try again later."}, status=502)

        elapsed = (time.perf_counter() - t0) * 1000
        ml_data["stage1_candidates"] = len(candidates)
        ml_data["total_time_ms"] = round(elapsed, 2)
        gemspot_monitoring_store.record_recommendation(
            model_version=ml_data.get("model_version", "unknown"),
            status="served",
            latency_ms=elapsed,
            impressions=len(ml_data.get("gem_cards", [])),
            fallback_used=False,
            stage1_candidates=len(candidates),
            candidates_scored=ml_data.get("candidates_scored", len(candidate_payload)),
        )

        return Response(ml_data)

    @action(detail=False, methods=["get"])
    def health(self, request):
        """Check if the ML serving micro-service is reachable."""
        try:
            resp = http_requests.get(
                f"{_get_ml_url()}/health", timeout=5
            )
            return Response(resp.json())
        except Exception as e:
            return Response(
                {"status": "unreachable", "error": str(e)}, status=503
            )

    @action(detail=False, methods=["post"])
    def rate(self, request):
        """
        Persist a 1-5 star rating.

        Flow:
          1. Duplicate check (SELECT) — one rating per (user, location)
          2. Delegate to ml-api /rates/ which: inserts to `rates` table + publishes
             to Redpanda topic `adventurelog.rates`
          3. stream_consumer picks up the event and updates avg_rating,
             rate_count, location_popularity, user preference vector in both
             PostgreSQL and Redis.

        Body:
            gmap_id  (str)   Destination ID
            rating   (int)   1-5
        """
        from django.db import connection

        gmap_id = request.data.get("gmap_id")
        rating = request.data.get("rating")
        if not gmap_id or rating is None:
            return Response({"error": "gmap_id and rating are required."}, status=400)

        rating = int(rating)
        if not 1 <= rating <= 5:
            return Response({"error": "rating must be between 1 and 5."}, status=400)

        user_id = str(request.user.uuid)
        timestamp = int(time.time() * 1000)

        # Ensure user row exists in the ML pipeline users table
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO users (id, username, personal_preferences, visit_count) "
                    "VALUES (%s, %s, NULL, 0) ON CONFLICT (id) DO NOTHING",
                    [user_id, request.user.username],
                )
        except Exception:
            pass

        # Duplicate check — UNIQUE(user_id, location_id) on `rates`
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM rates WHERE user_id = %s AND location_id = %s LIMIT 1",
                    [user_id, gmap_id],
                )
                if cursor.fetchone():
                    return Response({"status": "already_rated"})
        except Exception as e:
            logger.error("GemSpot rate check failed: %s", e)
            return Response({"error": "Failed to check rating."}, status=500)

        # Delegate insert + Kafka publish to ml-api
        # ml-api writes to `rates` table and fires the event onto Redpanda.
        # stream_consumer then updates avg_rating, rate_count, location_popularity,
        # and the user preference vector in both PostgreSQL and Redis.
        try:
            resp = http_requests.post(
                f"{_get_ml_api_url()}/rates/",
                json={"user_id": user_id, "location_id": gmap_id,
                      "rating": rating, "timestamp": timestamp},
                timeout=5,
            )
            resp.raise_for_status()
        except Exception as e:
            logger.error("ml-api rate publish failed: %s", e)
            return Response({"error": "Failed to record rating."}, status=502)

        will_visit = 1 if rating >= 4 else 0
        gemspot_monitoring_store.record_rating(
            model_version=_extract_model_version(request),
            rating=rating,
        )
        logger.info("GemSpot rate: user=%s gmap_id=%s rating=%s", user_id, gmap_id, rating)
        return Response({"status": "recorded", "will_visit": will_visit})

    @action(detail=False, methods=["post"])
    def click(self, request):
        """
        Record that the user opened a gem card in Google Maps.

        Publishes to Redpanda → stream_consumer:
          - location_popularity +0.2
          - user preference vector nudged toward this location's vibe (CLICK_WEIGHT=0.2)

        Body:
            gmap_id  (str)  Destination ID
        """
        from django.db import connection

        gmap_id = request.data.get("gmap_id")
        if not gmap_id:
            return Response({"error": "gmap_id is required."}, status=400)

        user_id = str(request.user.uuid)
        timestamp = int(time.time() * 1000)

        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO users (id, username, personal_preferences, visit_count) "
                    "VALUES (%s, %s, NULL, 0) ON CONFLICT (id) DO NOTHING",
                    [user_id, request.user.username],
                )
        except Exception:
            pass

        try:
            resp = http_requests.post(
                f"{_get_ml_api_url()}/clicks/",
                json={"user_id": user_id, "location_id": gmap_id, "timestamp": timestamp},
                timeout=5,
            )
            resp.raise_for_status()
        except Exception as e:
            logger.warning("ml-api click publish failed (non-fatal): %s", e)

        gemspot_monitoring_store.record_click(model_version=_extract_model_version(request))
        return Response({"status": "recorded"})

    @action(detail=False, methods=["post"])
    def comment(self, request):
        """
        Submit a free-text comment on a gem card location.

        Publishes to Redpanda → stream_consumer:
          - Runs sentence-transformers to embed the text as a 20-dim vibe vector
          - Updates location vibe_tags via incremental mean (weighted by popularity)
          - location_popularity +1.0
          Both PostgreSQL and Redis are updated.

        Body:
            gmap_id  (str)   Destination ID
            text     (str)   Free-text comment (max 1000 chars)
        """
        from django.db import connection

        gmap_id = request.data.get("gmap_id")
        text = (request.data.get("text") or "").strip()
        if not gmap_id or not text:
            return Response({"error": "gmap_id and text are required."}, status=400)
        if len(text) > 1000:
            return Response({"error": "Comment must be 1000 characters or fewer."}, status=400)

        user_id = str(request.user.uuid)
        timestamp = int(time.time() * 1000)

        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO users (id, username, personal_preferences, visit_count) "
                    "VALUES (%s, %s, NULL, 0) ON CONFLICT (id) DO NOTHING",
                    [user_id, request.user.username],
                )
        except Exception:
            pass

        try:
            resp = http_requests.post(
                f"{_get_ml_api_url()}/comments/",
                json={"user_id": user_id, "location_id": gmap_id,
                      "text": text, "timestamp": timestamp},
                timeout=10,
            )
            resp.raise_for_status()
        except Exception as e:
            logger.error("ml-api comment publish failed: %s", e)
            return Response({"error": "Failed to submit comment."}, status=502)

        gemspot_monitoring_store.record_comment(model_version=_extract_model_version(request))
        logger.info("GemSpot comment: user=%s gmap_id=%s", user_id, gmap_id)
        return Response({"status": "recorded"})

    @action(detail=False, methods=["get"], url_path="monitoring/feedback-summary")
    def feedback_summary(self, request):
        current_model_version = request.query_params.get("model_version") or "unknown"
        baseline_model_version = (
            request.query_params.get("baseline_model_version") or _get_baseline_model_version()
        )
        window_seconds = int(
            request.query_params.get("window_seconds", DEFAULT_TRIGGER_WINDOW_SECONDS)
        )
        return Response(
            gemspot_monitoring_store.summarize(
                current_model_version=current_model_version,
                baseline_model_version=baseline_model_version,
                window_seconds=window_seconds,
            )
        )

    @action(detail=False, methods=["get"], url_path="monitoring/triggers")
    def monitoring_triggers(self, request):
        current_model_version = request.query_params.get("model_version") or "unknown"
        baseline_model_version = (
            request.query_params.get("baseline_model_version") or _get_baseline_model_version()
        )
        window_seconds = int(
            request.query_params.get("window_seconds", DEFAULT_TRIGGER_WINDOW_SECONDS)
        )
        serving_summary = {}
        try:
            serving_response = http_requests.get(
                f"{_get_ml_url()}/monitoring/summary",
                timeout=5,
            )
            serving_response.raise_for_status()
            serving_summary = serving_response.json()
        except Exception as exc:
            serving_summary = {
                "current": {
                    "model_version": current_model_version,
                    "request_count": 0,
                    "error_rate": 1.0,
                    "latency_p95_ms": 0.0,
                    "score_mean": None,
                    "topk_ratio_mean": None,
                },
                "comparison": None,
                "error": str(exc),
            }

        return Response(
            gemspot_monitoring_store.evaluate_triggers(
                current_model_version=current_model_version,
                baseline_model_version=baseline_model_version,
                window_seconds=window_seconds,
                serving_summary=serving_summary,
            )
        )

    @action(detail=False, methods=["post"], url_path="monitoring/actuate")
    def monitoring_actuate(self, request):
        current_model_version = request.data.get("model_version") or "unknown"
        baseline_model_version = request.data.get("baseline_model_version") or _get_baseline_model_version()
        window_seconds = int(
            request.data.get("window_seconds", DEFAULT_TRIGGER_WINDOW_SECONDS)
        )
        serving_summary = {}
        try:
            serving_response = http_requests.get(
                f"{_get_ml_url()}/monitoring/summary",
                timeout=5,
            )
            serving_response.raise_for_status()
            serving_summary = serving_response.json()
        except Exception as exc:
            serving_summary = {
                "current": {
                    "model_version": current_model_version,
                    "request_count": 0,
                    "error_rate": 1.0,
                    "latency_p95_ms": 0.0,
                    "score_mean": None,
                    "topk_ratio_mean": None,
                },
                "comparison": None,
                "error": str(exc),
            }

        decision = gemspot_monitoring_store.evaluate_triggers(
            current_model_version=current_model_version,
            baseline_model_version=baseline_model_version,
            window_seconds=window_seconds,
            serving_summary=serving_summary,
        )

        action_taken = "none"
        actuator_response = None
        headers = {}
        admin_token = _get_ml_admin_token()
        if admin_token:
            headers["X-Model-Admin-Token"] = admin_token

        try:
            if decision["decision"] == "rollback":
                actuator = http_requests.post(
                    f"{_get_ml_url()}/admin/rollback",
                    headers=headers,
                    timeout=10,
                )
                actuator.raise_for_status()
                actuator_response = actuator.json()
                action_taken = "rollback_executed"
            elif decision["decision"] == "promote":
                actuator = http_requests.post(
                    f"{_get_ml_url()}/admin/promote",
                    headers=headers,
                    timeout=10,
                )
                actuator.raise_for_status()
                actuator_response = actuator.json()
                action_taken = "promote_executed"
        except Exception as exc:
            return Response(
                {
                    "status": "actuation_failed",
                    "decision": decision,
                    "error": str(exc),
                },
                status=502,
            )

        return Response(
            {
                "status": "actuated",
                "action_taken": action_taken,
                "decision": decision,
                "actuator_response": actuator_response,
            }
        )

    @action(
        detail=False,
        methods=["get"],
        url_path="metrics",
        permission_classes=[AllowAny],
    )
    def metrics(self, request):
        payload, content_type = gemspot_monitoring_store.prometheus_payload()
        return HttpResponse(payload, content_type=content_type)
