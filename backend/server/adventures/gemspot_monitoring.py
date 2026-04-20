from __future__ import annotations

import os
import statistics
import threading
import time
from collections import defaultdict, deque
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest


DEFAULT_TRIGGER_WINDOW_SECONDS = int(os.getenv("GEMSPOT_TRIGGER_WINDOW_SECONDS", "3600"))
DEFAULT_MIN_REQUESTS = int(os.getenv("GEMSPOT_TRIGGER_MIN_REQUESTS", "50"))
PROMOTION_MAX_P95_MS = float(os.getenv("GEMSPOT_PROMOTION_MAX_P95_MS", "250"))
PROMOTION_MAX_ERROR_RATE = float(os.getenv("GEMSPOT_PROMOTION_MAX_ERROR_RATE", "0.02"))
PROMOTION_MIN_CTR = float(os.getenv("GEMSPOT_PROMOTION_MIN_CTR", "0.03"))
PROMOTION_MIN_AVG_RATING = float(os.getenv("GEMSPOT_PROMOTION_MIN_AVG_RATING", "4.0"))
ROLLBACK_MAX_P95_MS = float(os.getenv("GEMSPOT_ROLLBACK_MAX_P95_MS", "500"))
ROLLBACK_MAX_ERROR_RATE = float(os.getenv("GEMSPOT_ROLLBACK_MAX_ERROR_RATE", "0.05"))
ROLLBACK_MAX_FALLBACK_RATE = float(os.getenv("GEMSPOT_ROLLBACK_MAX_FALLBACK_RATE", "0.05"))
ROLLBACK_MIN_CTR = float(os.getenv("GEMSPOT_ROLLBACK_MIN_CTR", "0.01"))
ROLLBACK_MAX_NEGATIVE_FEEDBACK_RATE = float(
    os.getenv("GEMSPOT_ROLLBACK_MAX_NEGATIVE_FEEDBACK_RATE", "0.35")
)
ROLLBACK_MAX_SCORE_DRIFT_DELTA = float(os.getenv("GEMSPOT_ROLLBACK_MAX_SCORE_DRIFT_DELTA", "0.15"))
MAX_RECENT_EVENTS = int(os.getenv("GEMSPOT_MONITORING_MAX_RECENT_EVENTS", "40000"))

SERVE_REQUESTS_TOTAL = Counter(
    "gemspot_proxy_requests_total",
    "GemSpot recommendation requests issued by the Django app.",
    ("model_version", "fallback_used", "status"),
)
SERVE_IMPRESSIONS_TOTAL = Counter(
    "gemspot_impressions_total",
    "GemSpot result impressions served to users.",
    ("model_version",),
)
SERVE_FALLBACK_TOTAL = Counter(
    "gemspot_fallback_total",
    "GemSpot fallback responses served.",
    ("model_version", "reason"),
)
SERVE_LATENCY_SECONDS = Histogram(
    "gemspot_proxy_latency_seconds",
    "Latency for the Django proxy recommendation flow.",
    ("model_version", "fallback_used"),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0),
)
CLICKS_TOTAL = Counter(
    "gemspot_feedback_clicks_total",
    "GemSpot clicks attributed to a model version.",
    ("model_version",),
)
RATINGS_TOTAL = Counter(
    "gemspot_feedback_ratings_total",
    "GemSpot ratings attributed to a model version.",
    ("model_version", "rating"),
)
NEGATIVE_RATINGS_TOTAL = Counter(
    "gemspot_feedback_negative_ratings_total",
    "GemSpot ratings at or below 2 stars.",
    ("model_version",),
)
COMMENTS_TOTAL = Counter(
    "gemspot_feedback_comments_total",
    "GemSpot comments attributed to a model version.",
    ("model_version",),
)
CTR_GAUGE = Gauge(
    "gemspot_ctr_recent",
    "Recent click-through rate by model version.",
    ("model_version",),
)
NEGATIVE_FEEDBACK_RATE_GAUGE = Gauge(
    "gemspot_negative_feedback_rate_recent",
    "Recent negative-feedback rate by model version.",
    ("model_version",),
)
COMMENT_VOLUME_GAUGE = Gauge(
    "gemspot_comment_volume_recent",
    "Recent comment volume by model version.",
    ("model_version",),
)
FALLBACK_RATE_GAUGE = Gauge(
    "gemspot_fallback_rate_recent",
    "Recent fallback rate by model version.",
    ("model_version",),
)


class GemSpotMonitoringStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_RECENT_EVENTS)

    def record_recommendation(
        self,
        *,
        model_version: str,
        status: str,
        latency_ms: float,
        impressions: int,
        fallback_used: bool,
        stage1_candidates: int,
        candidates_scored: int,
    ) -> None:
        version = model_version or "unknown"
        SERVE_REQUESTS_TOTAL.labels(
            model_version=version,
            fallback_used=str(fallback_used).lower(),
            status=status,
        ).inc()
        SERVE_LATENCY_SECONDS.labels(
            model_version=version,
            fallback_used=str(fallback_used).lower(),
        ).observe(max(latency_ms, 0.0) / 1000.0)
        if impressions:
            SERVE_IMPRESSIONS_TOTAL.labels(model_version=version).inc(impressions)
        if fallback_used:
            SERVE_FALLBACK_TOTAL.labels(model_version=version, reason=status).inc()

        with self._lock:
            self._events.append(
                {
                    "ts": time.time(),
                    "type": "recommendation",
                    "model_version": version,
                    "status": status,
                    "latency_ms": latency_ms,
                    "impressions": impressions,
                    "fallback_used": fallback_used,
                    "stage1_candidates": stage1_candidates,
                    "candidates_scored": candidates_scored,
                }
            )

    def record_click(self, *, model_version: str) -> None:
        version = model_version or "unknown"
        CLICKS_TOTAL.labels(model_version=version).inc()
        with self._lock:
            self._events.append({"ts": time.time(), "type": "click", "model_version": version})

    def record_rating(self, *, model_version: str, rating: int) -> None:
        version = model_version or "unknown"
        RATINGS_TOTAL.labels(model_version=version, rating=str(rating)).inc()
        if rating <= 2:
            NEGATIVE_RATINGS_TOTAL.labels(model_version=version).inc()
        with self._lock:
            self._events.append(
                {
                    "ts": time.time(),
                    "type": "rating",
                    "model_version": version,
                    "rating": rating,
                }
            )

    def record_comment(self, *, model_version: str) -> None:
        version = model_version or "unknown"
        COMMENTS_TOTAL.labels(model_version=version).inc()
        with self._lock:
            self._events.append({"ts": time.time(), "type": "comment", "model_version": version})

    def _recent_events(self, *, window_seconds: int) -> list[dict[str, Any]]:
        threshold = time.time() - window_seconds
        with self._lock:
            return [event for event in self._events if event["ts"] >= threshold]

    def summarize(
        self,
        *,
        current_model_version: str,
        baseline_model_version: str | None = None,
        window_seconds: int = DEFAULT_TRIGGER_WINDOW_SECONDS,
    ) -> dict[str, Any]:
        events = self._recent_events(window_seconds=window_seconds)
        by_version: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for event in events:
            by_version[event["model_version"]].append(event)

        def build_summary(version: str) -> dict[str, Any]:
            version_events = by_version.get(version, [])
            recs = [event for event in version_events if event["type"] == "recommendation"]
            clicks = [event for event in version_events if event["type"] == "click"]
            ratings = [event for event in version_events if event["type"] == "rating"]
            comments = [event for event in version_events if event["type"] == "comment"]

            impressions = sum(event["impressions"] for event in recs)
            rating_values = [event["rating"] for event in ratings]
            negative_ratings = [value for value in rating_values if value <= 2]
            fallback_count = sum(1 for event in recs if event["fallback_used"])

            summary = {
                "model_version": version,
                "recommendation_requests": len(recs),
                "impressions": impressions,
                "clicks": len(clicks),
                "ctr": (len(clicks) / impressions) if impressions else 0.0,
                "rating_count": len(ratings),
                "rating_average": statistics.fmean(rating_values) if rating_values else None,
                "negative_feedback_rate": (
                    len(negative_ratings) / len(rating_values) if rating_values else 0.0
                ),
                "comment_volume": len(comments),
                "fallback_count": fallback_count,
                "fallback_rate": (fallback_count / len(recs)) if recs else 0.0,
            }
            CTR_GAUGE.labels(model_version=version).set(summary["ctr"])
            NEGATIVE_FEEDBACK_RATE_GAUGE.labels(model_version=version).set(
                summary["negative_feedback_rate"]
            )
            COMMENT_VOLUME_GAUGE.labels(model_version=version).set(summary["comment_volume"])
            FALLBACK_RATE_GAUGE.labels(model_version=version).set(summary["fallback_rate"])
            return summary

        current = build_summary(current_model_version)
        baseline = build_summary(baseline_model_version) if baseline_model_version else None
        comparison = None
        if baseline and baseline["recommendation_requests"] > 0 and current["recommendation_requests"] > 0:
            comparison = {
                "current_model_version": current_model_version,
                "baseline_model_version": baseline_model_version,
                "ctr_delta": current["ctr"] - baseline["ctr"],
                "rating_average_delta": (
                    (current["rating_average"] or 0.0) - (baseline["rating_average"] or 0.0)
                ),
                "negative_feedback_rate_delta": (
                    current["negative_feedback_rate"] - baseline["negative_feedback_rate"]
                ),
                "comment_volume_delta": current["comment_volume"] - baseline["comment_volume"],
            }

        return {
            "window_seconds": window_seconds,
            "current": current,
            "baseline": baseline,
            "comparison": comparison,
        }

    def evaluate_triggers(
        self,
        *,
        current_model_version: str,
        serving_summary: dict[str, Any],
        baseline_model_version: str | None = None,
        window_seconds: int = DEFAULT_TRIGGER_WINDOW_SECONDS,
    ) -> dict[str, Any]:
        feedback_summary = self.summarize(
            current_model_version=current_model_version,
            baseline_model_version=baseline_model_version,
            window_seconds=window_seconds,
        )
        current_feedback = feedback_summary["current"]
        current_serving = serving_summary.get("current", {})
        comparison = {
            "serving": serving_summary.get("comparison"),
            "feedback": feedback_summary.get("comparison"),
        }

        promote_checks = {
            "min_requests_met": current_serving.get("request_count", 0) >= DEFAULT_MIN_REQUESTS,
            "p95_latency_ok": current_serving.get("latency_p95_ms", 0.0) <= PROMOTION_MAX_P95_MS,
            "error_rate_ok": current_serving.get("error_rate", 0.0) <= PROMOTION_MAX_ERROR_RATE,
            "ctr_ok": current_feedback.get("ctr", 0.0) >= PROMOTION_MIN_CTR,
            "avg_rating_ok": (
                current_feedback.get("rating_average") is not None
                and current_feedback.get("rating_average", 0.0) >= PROMOTION_MIN_AVG_RATING
            ),
        }

        rollback_checks = {
            "p95_latency_exceeded": current_serving.get("latency_p95_ms", 0.0) > ROLLBACK_MAX_P95_MS,
            "error_rate_exceeded": current_serving.get("error_rate", 0.0) > ROLLBACK_MAX_ERROR_RATE,
            "fallback_rate_exceeded": current_feedback.get("fallback_rate", 0.0)
            > ROLLBACK_MAX_FALLBACK_RATE,
            "ctr_too_low": current_feedback.get("ctr", 0.0) < ROLLBACK_MIN_CTR,
            "negative_feedback_rate_exceeded": current_feedback.get("negative_feedback_rate", 0.0)
            > ROLLBACK_MAX_NEGATIVE_FEEDBACK_RATE,
            "score_drift_exceeded": abs(
                (serving_summary.get("comparison") or {}).get("score_mean_delta", 0.0)
            )
            > ROLLBACK_MAX_SCORE_DRIFT_DELTA,
        }

        decision = "hold"
        reasons: list[str] = []
        if any(rollback_checks.values()):
            decision = "rollback"
            reasons = [name for name, passed in rollback_checks.items() if passed]
        elif all(promote_checks.values()):
            decision = "promote"
            reasons = [name for name, passed in promote_checks.items() if passed]
        else:
            reasons = [name for name, passed in promote_checks.items() if not passed]

        return {
            "decision": decision,
            "window_seconds": window_seconds,
            "current_model_version": current_model_version,
            "baseline_model_version": baseline_model_version,
            "promote_checks": promote_checks,
            "rollback_checks": rollback_checks,
            "reasons": reasons,
            "feedback_summary": feedback_summary,
            "serving_summary": serving_summary,
            "comparison": comparison,
        }

    @staticmethod
    def prometheus_payload() -> tuple[bytes, str]:
        return generate_latest(), CONTENT_TYPE_LATEST


gemspot_monitoring_store = GemSpotMonitoringStore()
