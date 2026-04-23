"""
GemSpot ML Serving — FastAPI Application

Endpoints:
  GET  /health       — liveness / readiness probe
  POST /recommend    — score candidates and return sorted Gem Cards
  GET  /model/info   — model metadata
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi import Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware

from .config import (
    BASELINE_MODEL_VERSION,
    DEFAULT_TOP_K,
    LOG_LEVEL,
    MODEL_ADMIN_TOKEN,
    MONITORING_WINDOW_SECONDS,
)
from .model import ALL_FEATURE_NAMES, ModelUnavailableError, model
from .model_state import get_active_spec, load_model_state, promote_active_to_stable, rollback_to_stable
from .monitoring import monitoring_store
from .schemas import (
    HealthResponse,
    ModelInfoResponse,
    RecommendRequest,
    RecommendResponse,
)
from .vibe_tags import VIBE_TAGS, NUM_VIBE_TAGS

logging.basicConfig(level=LOG_LEVEL)
logger = logging.getLogger("gemspot")


# ── Lifespan (load model on startup) ────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Loading GemSpot XGBoost model …")
    try:
        spec = get_active_spec()
        model.load(
            spec["model_path"],
            onnx_path=spec["onnx_model_path"],
            backend=spec["backend"],
            model_version=spec["model_version"],
        )
    except Exception:
        logger.exception("GemSpot model failed to load")
    monitoring_store.record_model_state(
        model_version=model.model_version,
        backend=model.backend,
        loaded=model.is_loaded,
    )

    def _periodic_summarize():
        while True:
            time.sleep(60)
            try:
                monitoring_store.summarize(
                    current_model_version=model.model_version,
                    baseline_model_version=BASELINE_MODEL_VERSION,
                    window_seconds=MONITORING_WINDOW_SECONDS,
                )
            except Exception:
                pass

    t = threading.Thread(target=_periodic_summarize, daemon=True, name="monitoring-summarizer")
    t.start()

    yield
    logger.info("Shutting down GemSpot ML service")


app = FastAPI(
    title="GemSpot ML Serving",
    description="Real-time XGBoost recommendation scoring for the GemSpot travel agent",
    version="dynamic",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Endpoints ────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse)
async def health():
    monitoring_store.record_model_state(
        model_version=model.model_version,
        backend=model.backend,
        loaded=model.is_loaded,
    )
    return HealthResponse(
        status="healthy" if model.is_loaded else "degraded",
        model_loaded=model.is_loaded,
        model_version=model.model_version if model.is_loaded else None,
    )


@app.get("/ready", response_model=HealthResponse)
async def ready():
    monitoring_store.record_model_state(
        model_version=model.model_version,
        backend=model.backend,
        loaded=model.is_loaded,
    )
    if not model.is_loaded:
        monitoring_store.record_model_unavailable(model_version=model.model_version)
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unready",
                "model_loaded": False,
                "model_version": model.model_version,
            },
        )
    return HealthResponse(
        status="ready",
        model_loaded=True,
        model_version=model.model_version,
    )


@app.get("/model/info", response_model=ModelInfoResponse)
async def model_info():
    return ModelInfoResponse(
        model_version=model.model_version,
        serving_backend=model.backend,
        model_loaded=model.is_loaded,
        feature_names=ALL_FEATURE_NAMES,
        num_vibe_tags=NUM_VIBE_TAGS,
        vibe_tag_vocabulary=VIBE_TAGS,
    )


@app.post("/recommend", response_model=RecommendResponse)
async def recommend(req: RecommendRequest):
    t0 = time.perf_counter()
    monitoring_store.record_model_state(
        model_version=model.model_version,
        backend=model.backend,
        loaded=model.is_loaded,
    )

    candidates = req.candidates or []
    if not model.is_loaded:
        elapsed = (time.perf_counter() - t0) * 1000
        monitoring_store.record_model_unavailable(model_version=model.model_version)
        monitoring_store.record_request(
            endpoint="/recommend",
            model_version=model.model_version,
            status_code=503,
            latency_ms=elapsed,
            candidates_scored=len(candidates),
            results_returned=0,
            scores=[],
            error_type="model_unavailable",
        )
        raise HTTPException(status_code=503, detail="Model is not loaded")

    try:
        # Score candidates through the XGBoost model
        gem_cards = model.score_candidates(
            candidates=candidates,
            user_lat=req.latitude,
            user_lon=req.longitude,
            user_total_visits=req.user_total_visits,
            user_personal_preferences=req.user_personal_preferences,
        )
    except ModelUnavailableError as exc:
        elapsed = (time.perf_counter() - t0) * 1000
        monitoring_store.record_model_unavailable(model_version=model.model_version)
        monitoring_store.record_request(
            endpoint="/recommend",
            model_version=model.model_version,
            status_code=503,
            latency_ms=elapsed,
            candidates_scored=len(candidates),
            results_returned=0,
            scores=[],
            error_type="model_unavailable",
        )
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        elapsed = (time.perf_counter() - t0) * 1000
        logger.exception("Inference error: %s", exc)
        monitoring_store.record_request(
            endpoint="/recommend",
            model_version=model.model_version,
            status_code=500,
            latency_ms=elapsed,
            candidates_scored=len(candidates),
            results_returned=0,
            scores=[],
            error_type="inference_failure",
        )
        raise HTTPException(status_code=500, detail="Model inference failed") from exc

    # Apply top-k limit
    top_k = min(req.top_k, DEFAULT_TOP_K, len(gem_cards)) if gem_cards else 0
    gem_cards = gem_cards[:top_k] if top_k else gem_cards[:req.top_k]

    elapsed = (time.perf_counter() - t0) * 1000
    monitoring_store.record_request(
        endpoint="/recommend",
        model_version=model.model_version,
        status_code=200,
        latency_ms=elapsed,
        candidates_scored=len(candidates),
        results_returned=len(gem_cards),
        scores=[card.score for card in gem_cards],
    )

    return RecommendResponse(
        gem_cards=gem_cards,
        model_version=model.model_version,
        inference_time_ms=round(elapsed, 2),
        candidates_scored=len(candidates),
    )


@app.get("/monitoring/summary")
async def monitoring_summary():
    return monitoring_store.summarize(
        current_model_version=model.model_version,
        baseline_model_version=BASELINE_MODEL_VERSION,
        window_seconds=MONITORING_WINDOW_SECONDS,
    )


@app.get("/metrics")
async def metrics():
    payload, content_type = monitoring_store.prometheus_payload()
    return Response(content=payload, media_type=content_type)


def _require_admin_token(provided_token: str | None) -> None:
    if MODEL_ADMIN_TOKEN and provided_token != MODEL_ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="Invalid admin token")


def _reload_from_spec(spec: dict) -> dict:
    model.load(
        spec["model_path"],
        onnx_path=spec["onnx_model_path"],
        backend=spec["backend"],
        model_version=spec["model_version"],
    )
    monitoring_store.record_model_state(
        model_version=model.model_version,
        backend=model.backend,
        loaded=model.is_loaded,
    )
    return {
        "active_version": model.model_version,
        "backend": model.backend,
        "model_loaded": model.is_loaded,
        "model_path": model.model_path,
        "onnx_model_path": model.onnx_model_path,
    }


@app.get("/admin/state")
async def admin_state(x_model_admin_token: str | None = Header(default=None)):
    _require_admin_token(x_model_admin_token)
    state = load_model_state()
    state["runtime"] = {
        "active_version": model.model_version,
        "backend": model.backend,
        "model_loaded": model.is_loaded,
    }
    return state


@app.post("/admin/rollback")
async def admin_rollback(x_model_admin_token: str | None = Header(default=None)):
    _require_admin_token(x_model_admin_token)
    rollback = rollback_to_stable()
    spec = {
        "model_version": rollback["active_version"],
        "backend": rollback["spec"].get("backend", model.backend),
        "model_path": rollback["spec"].get("model_path"),
        "onnx_model_path": rollback["spec"].get("onnx_model_path"),
    }
    try:
        runtime = _reload_from_spec(spec)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Rollback reload failed: {exc}") from exc
    return {
        "status": "rolled_back",
        "stable_version": rollback["stable_version"],
        "runtime": runtime,
    }


@app.post("/admin/promote")
async def admin_promote(x_model_admin_token: str | None = Header(default=None)):
    _require_admin_token(x_model_admin_token)
    promoted = promote_active_to_stable()
    return {
        "status": "promoted",
        "active_version": promoted["active_version"],
        "stable_version": promoted["stable_version"],
    }
