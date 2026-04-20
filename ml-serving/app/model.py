"""
GemSpot ML Serving — Backend-aware model loader and scoring.

Supports multiple inference backends so we can benchmark meaningful serving
options while keeping the request/response contract stable.
"""
from __future__ import annotations

import logging
import os
import time
from typing import List, Optional

import joblib
import numpy as np
import requests
import xgboost as xgb

from .config import (
    MLFLOW_MODEL_ALIAS,
    MLFLOW_MODEL_NAME,
    MLFLOW_URL,
    MODEL_PATH,
    ONNX_MODEL_PATH,
    SERVING_BACKEND,
    TRITON_MODEL_NAME,
    TRITON_URL,
)
from .inference_utils import ALL_FEATURE_NAMES, build_feature_matrix, build_gem_cards
from .schemas import CandidateDestination, GemCard
from .vibe_tags import NUM_VIBE_TAGS

logger = logging.getLogger("gemspot.model")

try:
    import onnxruntime as ort
except Exception:  # pragma: no cover - optional dependency at runtime
    ort = None

SUPPORTED_BACKENDS = {"xgboost", "onnx", "triton"}

MLFLOW_ARTIFACT_PATH = "exported_models/xgboost_v2.joblib"


def fetch_model_from_mlflow(dest_path: str) -> str:
    """
    Resolve the staging alias → run_id → download artifact to dest_path.
    Returns the MLflow run_id that was downloaded.
    Raises RuntimeError if MLFLOW_URL is not configured or download fails.
    """
    if not MLFLOW_URL:
        raise RuntimeError("MLFLOW_URL is not configured — cannot fetch model from registry")

    # Step 1: resolve alias → version → run_id
    alias_url = (
        f"{MLFLOW_URL}/api/2.0/mlflow/registered-models/alias"
        f"?name={MLFLOW_MODEL_NAME}&alias={MLFLOW_MODEL_ALIAS}"
    )
    resp = requests.get(alias_url, timeout=10)
    resp.raise_for_status()
    run_id = resp.json()["model_version"]["run_id"]
    logger.info("MLflow alias '%s' → run_id=%s", MLFLOW_MODEL_ALIAS, run_id)

    # Step 2: download artifact
    artifact_url = f"{MLFLOW_URL}/get-artifact?path={MLFLOW_ARTIFACT_PATH}&run_uuid={run_id}"
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    with requests.get(artifact_url, stream=True, timeout=60) as dl:
        dl.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in dl.iter_content(chunk_size=8192):
                f.write(chunk)
    logger.info("Downloaded model artifact → %s (%d bytes)", dest_path, os.path.getsize(dest_path))
    return run_id


class ModelUnavailableError(RuntimeError):
    """Raised when the configured serving backend is not available."""


class GemSpotModel:
    """Wraps multiple inference backends behind one scoring interface."""

    def __init__(self) -> None:
        self._booster: Optional[xgb.Booster] = None
        self._sklearn_model = None  # joblib-loaded sklearn-wrapped model
        self._onnx_session = None
        self._triton_output_name: Optional[str] = None
        self._loaded = False
        self.backend = SERVING_BACKEND if SERVING_BACKEND in SUPPORTED_BACKENDS else "xgboost"
        self.model_version = "unknown"
        self.model_path = MODEL_PATH
        self.onnx_model_path = ONNX_MODEL_PATH
        if self.backend != SERVING_BACKEND:
            logger.warning("Unknown serving backend '%s', defaulting to xgboost", SERVING_BACKEND)

    def load(
        self,
        path: str | None = None,
        *,
        onnx_path: str | None = None,
        backend: str | None = None,
        model_version: str | None = None,
    ) -> None:
        self._booster = None
        self._sklearn_model = None
        self._onnx_session = None
        self._triton_output_name = None
        self._loaded = False
        if backend:
            self.backend = backend if backend in SUPPORTED_BACKENDS else "xgboost"
        self.model_path = path or MODEL_PATH
        self.onnx_model_path = onnx_path or ONNX_MODEL_PATH
        if model_version:
            self.model_version = model_version
        if self.backend == "triton":
            self._load_triton()
        elif self.backend == "onnx":
            self._load_onnx(self.onnx_model_path)
        else:
            self._load_xgboost(self.model_path)

    def _load_xgboost(self, path: str) -> None:
        if not os.path.exists(path) and MLFLOW_URL:
            logger.info("Model not found locally — fetching from MLflow registry (%s @ %s)…",
                        MLFLOW_MODEL_NAME, MLFLOW_MODEL_ALIAS)
            run_id = fetch_model_from_mlflow(path)
            if not self.model_version or self.model_version == "unknown":
                self.model_version = run_id[:8]

        if not os.path.exists(path):
            raise ModelUnavailableError(f"Model file not found at {path} and MLFLOW_URL is not set")

        # joblib-serialised sklearn pipeline (cloudpickle) — used by MLflow sklearn flavour
        if path.endswith(".joblib") or path.endswith(".pkl"):
            self._sklearn_model = joblib.load(path)
            self._loaded = True
            logger.info("Loaded joblib model from %s", path)
        else:
            # XGBoost native JSON/binary format (mock / legacy)
            self._booster = xgb.Booster()
            self._booster.load_model(path)
            self._loaded = True
            logger.info("Loaded XGBoost booster from %s", path)

    def _load_onnx(self, path: str) -> None:
        if ort is None:
            raise ModelUnavailableError("onnxruntime is unavailable")
        if not os.path.exists(path):
            raise ModelUnavailableError(f"ONNX model file not found at {path}")
        self._onnx_session = ort.InferenceSession(
            path,
            providers=["CPUExecutionProvider"],
        )
        self._loaded = True
        logger.info("Loaded ONNX model from %s", path)

    def _load_triton(self) -> None:
        metadata_url = f"{TRITON_URL}/v2/models/{TRITON_MODEL_NAME}"
        try:
            resp = requests.get(metadata_url, timeout=5)
            resp.raise_for_status()
            metadata = resp.json()
            float_outputs = [
                output["name"]
                for output in metadata.get("outputs", [])
                if output.get("datatype", "").startswith("FP")
            ]
            self._triton_output_name = float_outputs[0] if float_outputs else None
            self._loaded = True
            logger.info(
                "Connected to Triton model %s at %s (output=%s)",
                TRITON_MODEL_NAME,
                TRITON_URL,
                self._triton_output_name,
            )
        except Exception as exc:
            raise ModelUnavailableError(f"Triton model unavailable at {metadata_url}: {exc}") from exc

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    def _predict_scores(self, features: np.ndarray) -> list[float]:
        if self.backend == "triton" and self._loaded:
            return self._predict_scores_triton(features)
        if self.backend == "onnx" and self._onnx_session is not None:
            input_name = self._onnx_session.get_inputs()[0].name
            outputs = self._onnx_session.run(None, {input_name: features})
            primary = outputs[0]
            scores = np.asarray(primary, dtype=np.float32).reshape(-1)
            return scores.tolist()

        # joblib / sklearn-wrapped model (MLflow sklearn flavour)
        # features is a named pd.DataFrame — pipeline uses column names for validation
        if self._sklearn_model is not None:
            if hasattr(self._sklearn_model, "predict_proba"):
                proba = self._sklearn_model.predict_proba(features)
                return proba[:, 1].tolist()
            return [float(x) for x in self._sklearn_model.predict(features)]

        if self._booster is not None:
            dmat = xgb.DMatrix(features, feature_names=ALL_FEATURE_NAMES)
            return self._booster.predict(dmat).tolist()

        raise ModelUnavailableError(
            f"Model backend '{self.backend}' is not loaded for version '{self.model_version}'"
        )

    def _predict_scores_triton(self, features: np.ndarray) -> list[float]:
        infer_url = f"{TRITON_URL}/v2/models/{TRITON_MODEL_NAME}/infer"
        requested_outputs = [{"name": self._triton_output_name}] if self._triton_output_name else []
        payload = {
            "inputs": [
                {
                    "name": "input",
                    "shape": list(features.shape),
                    "datatype": "FP32",
                    "data": features.reshape(-1).tolist(),
                }
            ],
            "outputs": requested_outputs,
        }
        response = requests.post(infer_url, json=payload, timeout=30)
        response.raise_for_status()
        data = response.json()
        outputs = data.get("outputs", [])
        if not outputs:
            raise RuntimeError("Triton response contained no outputs")

        primary_output = outputs[0]
        raw = primary_output.get("data", [])
        arr = np.asarray(raw, dtype=np.float32)
        if arr.size == len(features):
            return arr.reshape(-1).tolist()
        if arr.size == len(features) * 2:
            return arr.reshape(len(features), 2)[:, 1].tolist()
        if arr.size > len(features):
            return arr.reshape(len(features), -1)[:, -1].tolist()
        return arr.reshape(-1).tolist()

    def score_candidates(
        self,
        candidates: List[CandidateDestination],
        user_lat: float,
        user_lon: float,
        user_total_visits: int = 0,
        user_personal_preferences: Optional[List[float]] = None,
    ) -> List[GemCard]:
        if not candidates:
            return []

        t0 = time.perf_counter()
        features = build_feature_matrix(
            candidates=candidates,
            user_total_visits=user_total_visits,
            user_personal_preferences=user_personal_preferences,
        )
        scores = self._predict_scores(features)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        gem_cards = build_gem_cards(
            candidates=candidates,
            scores=scores,
            user_lat=user_lat,
            user_lon=user_lon,
        )
        logger.info(
            "Scored %d candidates in %.1f ms (backend=%s loaded=%s)",
            len(candidates),
            elapsed_ms,
            self.backend,
            self._loaded,
        )
        return gem_cards


model = GemSpotModel()
