from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .config import (
    MODEL_PATH,
    MODEL_STATE_PATH,
    MODEL_VERSION,
    ONNX_MODEL_PATH,
    SERVING_BACKEND,
    STABLE_MODEL_VERSION,
)


def _bootstrap_state() -> dict[str, Any]:
    active_version = MODEL_VERSION
    stable_version = STABLE_MODEL_VERSION or MODEL_VERSION
    return {
        "active_version": active_version,
        "stable_version": stable_version,
        "versions": {
            active_version: {
                "model_path": MODEL_PATH,
                "onnx_model_path": ONNX_MODEL_PATH,
                "backend": SERVING_BACKEND,
            }
        },
    }


def load_model_state() -> dict[str, Any]:
    path = Path(MODEL_STATE_PATH)
    if not path.exists():
        state = _bootstrap_state()
        save_model_state(state)
        return state

    payload = json.loads(path.read_text())
    if "versions" not in payload or "active_version" not in payload:
        payload = _bootstrap_state()
        save_model_state(payload)
        return payload
    return payload


def save_model_state(state: dict[str, Any]) -> None:
    path = Path(MODEL_STATE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n")


def get_active_spec() -> dict[str, Any]:
    state = load_model_state()
    active_version = state["active_version"]
    versions = state.get("versions", {})
    spec = versions.get(active_version)
    if spec is None:
        raise KeyError(f"Active model version '{active_version}' not found in {MODEL_STATE_PATH}")
    return {
        "model_version": active_version,
        "backend": spec.get("backend", SERVING_BACKEND),
        "model_path": spec.get("model_path", MODEL_PATH),
        "onnx_model_path": spec.get("onnx_model_path", ONNX_MODEL_PATH),
        "stable_version": state.get("stable_version"),
    }


def rollback_to_stable() -> dict[str, Any]:
    state = load_model_state()
    stable_version = state.get("stable_version")
    if not stable_version:
        raise ValueError("No stable model version configured")
    versions = state.get("versions", {})
    if stable_version not in versions:
        raise KeyError(f"Stable model version '{stable_version}' not found in model state")
    state["active_version"] = stable_version
    save_model_state(state)
    return {
        "active_version": stable_version,
        "stable_version": stable_version,
        "spec": versions[stable_version],
    }


def promote_active_to_stable() -> dict[str, Any]:
    state = load_model_state()
    active_version = state["active_version"]
    state["stable_version"] = active_version
    save_model_state(state)
    return {
        "active_version": active_version,
        "stable_version": active_version,
        "spec": state["versions"][active_version],
    }

