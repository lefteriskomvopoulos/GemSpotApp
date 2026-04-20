from __future__ import annotations

import os
import statistics
import threading
import time
from collections import defaultdict, deque
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest


DEFAULT_TRIGGER_WINDOW_SECONDS = int(os.getenv("MONITORING_WINDOW_SECONDS", "3600"))
MAX_RECENT_EVENTS = int(os.getenv("MONITORING_MAX_RECENT_EVENTS", "20000"))

REQUESTS_TOTAL = Counter(
    "gemspot_requests_total",
    "Total GemSpot serving requests.",
    ("endpoint", "status_code", "model_version"),
)
REQUEST_ERRORS_TOTAL = Counter(
    "gemspot_request_errors_total",
    "Total GemSpot serving request errors.",
    ("endpoint", "error_type", "model_version"),
)
REQUEST_LATENCY_SECONDS = Histogram(
    "gemspot_request_latency_seconds",
    "Latency of GemSpot serving endpoints.",
    ("endpoint", "model_version"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0),
)
MODEL_LOADED = Gauge(
    "gemspot_model_loaded",
    "Whether the configured model is loaded.",
    ("model_version", "backend"),
)
MODEL_TRAFFIC_TOTAL = Counter(
    "gemspot_model_traffic_total",
    "Traffic routed to a model version.",
    ("model_version",),
)
CANDIDATES_SCORED = Histogram(
    "gemspot_candidates_scored",
    "Number of candidates scored per request.",
    ("model_version",),
    buckets=(1, 5, 10, 25, 50, 100, 200, 500),
)
TOPK_RATIO = Histogram(
    "gemspot_topk_ratio",
    "Returned top-k size divided by candidates scored.",
    ("model_version",),
    buckets=(0.0, 0.05, 0.1, 0.2, 0.5, 0.75, 1.0),
)
SCORE_DISTRIBUTION = Histogram(
    "gemspot_score_distribution",
    "Distribution of model scores for monitoring drift.",
    ("model_version",),
    buckets=(0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
)
MODEL_UNAVAILABLE_TOTAL = Counter(
    "gemspot_model_unavailable_total",
    "Requests rejected because the model was unavailable.",
    ("model_version",),
)
SCORE_MEAN_GAUGE = Gauge(
    "gemspot_score_mean_recent",
    "Recent rolling mean score by model version.",
    ("model_version",),
)
TOPK_RATIO_MEAN_GAUGE = Gauge(
    "gemspot_topk_ratio_mean_recent",
    "Recent rolling mean top-k ratio by model version.",
    ("model_version",),
)
ERROR_RATE_GAUGE = Gauge(
    "gemspot_error_rate_recent",
    "Recent rolling error rate by model version.",
    ("model_version",),
)
P95_LATENCY_GAUGE = Gauge(
    "gemspot_latency_p95_ms_recent",
    "Recent rolling P95 latency in milliseconds by model version.",
    ("model_version",),
)


class MonitoringStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_RECENT_EVENTS)

    def record_model_state(self, *, model_version: str, backend: str, loaded: bool) -> None:
        MODEL_LOADED.labels(model_version=model_version, backend=backend).set(1 if loaded else 0)

    def record_request(
        self,
        *,
        endpoint: str,
        model_version: str,
        status_code: int,
        latency_ms: float,
        candidates_scored: int = 0,
        results_returned: int = 0,
        scores: list[float] | None = None,
        error_type: str | None = None,
    ) -> None:
        version = model_version or "unknown"
        REQUESTS_TOTAL.labels(
            endpoint=endpoint,
            status_code=str(status_code),
            model_version=version,
        ).inc()
        REQUEST_LATENCY_SECONDS.labels(endpoint=endpoint, model_version=version).observe(
            max(latency_ms, 0.0) / 1000.0
        )
        MODEL_TRAFFIC_TOTAL.labels(model_version=version).inc()
        CANDIDATES_SCORED.labels(model_version=version).observe(max(candidates_scored, 0))

        ratio = 0.0
        if candidates_scored > 0:
            ratio = min(max(results_returned / candidates_scored, 0.0), 1.0)
            TOPK_RATIO.labels(model_version=version).observe(ratio)

        for score in scores or []:
            SCORE_DISTRIBUTION.labels(model_version=version).observe(score)

        if error_type:
            REQUEST_ERRORS_TOTAL.labels(
                endpoint=endpoint,
                error_type=error_type,
                model_version=version,
            ).inc()

        with self._lock:
            self._events.append(
                {
                    "ts": time.time(),
                    "endpoint": endpoint,
                    "model_version": version,
                    "status_code": status_code,
                    "latency_ms": latency_ms,
                    "error": error_type,
                    "candidates_scored": candidates_scored,
                    "results_returned": results_returned,
                    "score_mean": statistics.fmean(scores) if scores else None,
                    "topk_ratio": ratio if candidates_scored else None,
                }
            )

    def record_model_unavailable(self, *, model_version: str) -> None:
        MODEL_UNAVAILABLE_TOTAL.labels(model_version=model_version or "unknown").inc()

    def _recent_events(self, *, window_seconds: int) -> list[dict[str, Any]]:
        threshold = time.time() - window_seconds
        with self._lock:
            return [event for event in self._events if event["ts"] >= threshold]

    @staticmethod
    def _p95(latencies: list[float]) -> float:
        if not latencies:
            return 0.0
        if len(latencies) == 1:
            return latencies[0]
        data = sorted(latencies)
        idx = int(round(0.95 * (len(data) - 1)))
        return data[idx]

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
            request_events = [event for event in version_events if event["endpoint"] == "/recommend"]
            latencies = [event["latency_ms"] for event in request_events]
            score_means = [event["score_mean"] for event in request_events if event["score_mean"] is not None]
            topk_ratios = [event["topk_ratio"] for event in request_events if event["topk_ratio"] is not None]
            error_count = sum(1 for event in request_events if event["status_code"] >= 500)
            request_count = len(request_events)
            summary = {
                "model_version": version,
                "request_count": request_count,
                "error_count": error_count,
                "error_rate": (error_count / request_count) if request_count else 0.0,
                "latency_p95_ms": self._p95(latencies),
                "latency_mean_ms": statistics.fmean(latencies) if latencies else 0.0,
                "score_mean": statistics.fmean(score_means) if score_means else None,
                "topk_ratio_mean": statistics.fmean(topk_ratios) if topk_ratios else None,
                "avg_candidates_scored": (
                    statistics.fmean([event["candidates_scored"] for event in request_events])
                    if request_events
                    else 0.0
                ),
            }
            SCORE_MEAN_GAUGE.labels(model_version=version).set(summary["score_mean"] or 0.0)
            TOPK_RATIO_MEAN_GAUGE.labels(model_version=version).set(summary["topk_ratio_mean"] or 0.0)
            ERROR_RATE_GAUGE.labels(model_version=version).set(summary["error_rate"])
            P95_LATENCY_GAUGE.labels(model_version=version).set(summary["latency_p95_ms"])
            return summary

        current = build_summary(current_model_version)
        baseline = build_summary(baseline_model_version) if baseline_model_version else None
        comparison = None
        if baseline and baseline["request_count"] > 0 and current["request_count"] > 0:
            comparison = {
                "current_model_version": current_model_version,
                "baseline_model_version": baseline_model_version,
                "latency_p95_ms_delta": current["latency_p95_ms"] - baseline["latency_p95_ms"],
                "error_rate_delta": current["error_rate"] - baseline["error_rate"],
                "score_mean_delta": (
                    (current["score_mean"] or 0.0) - (baseline["score_mean"] or 0.0)
                ),
                "topk_ratio_mean_delta": (
                    (current["topk_ratio_mean"] or 0.0) - (baseline["topk_ratio_mean"] or 0.0)
                ),
            }

        return {
            "window_seconds": window_seconds,
            "current": current,
            "baseline": baseline,
            "comparison": comparison,
        }

    @staticmethod
    def prometheus_payload() -> tuple[bytes, str]:
        return generate_latest(), CONTENT_TYPE_LATEST


monitoring_store = MonitoringStore()
