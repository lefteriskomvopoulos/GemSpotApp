"""
GemSpot ML Serving — Configuration
"""
import os


MODEL_PATH = os.getenv("MODEL_PATH", "/models/gemspot_xgb.joblib")
ONNX_MODEL_PATH = os.getenv("ONNX_MODEL_PATH", "/models/gemspot_xgb.onnx")
SERVING_BACKEND = os.getenv("SERVING_BACKEND", "xgboost").strip().lower()
MODEL_VERSION = os.getenv("MODEL_VERSION", "mock-v1.0").strip()
STABLE_MODEL_VERSION = os.getenv("STABLE_MODEL_VERSION", "").strip() or None
MODEL_STATE_PATH = os.getenv("MODEL_STATE_PATH", "/models/model_state.json")
MODEL_ADMIN_TOKEN = os.getenv("MODEL_ADMIN_TOKEN", "").strip() or None
TRITON_URL = os.getenv("TRITON_URL", "http://triton-server:8000")
TRITON_MODEL_NAME = os.getenv("TRITON_MODEL_NAME", "gemspot_onnx")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
DEFAULT_TOP_K = int(os.getenv("DEFAULT_TOP_K", "10"))
DEFAULT_RADIUS_KM = float(os.getenv("DEFAULT_RADIUS_KM", "10.0"))
BASELINE_MODEL_VERSION = os.getenv("BASELINE_MODEL_VERSION", "").strip() or None
MONITORING_WINDOW_SECONDS = int(os.getenv("MONITORING_WINDOW_SECONDS", "3600"))

# MLflow Model Registry — used to auto-download the latest promoted model at startup
MLFLOW_URL = os.getenv("MLFLOW_URL", "").strip().rstrip("/") or None
MLFLOW_MODEL_NAME = os.getenv("MLFLOW_MODEL_NAME", "proj10AdventureLogModel").strip()
MLFLOW_MODEL_ALIAS = os.getenv("MLFLOW_MODEL_ALIAS", "staging").strip()
