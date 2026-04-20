"""
Shared feature-building and response-formatting helpers for GemSpot serving.

Feature vector (84 dims, named — must match training pipeline exactly):
  [0]     avg_rating
  [1]     location_popularity
  [2]     user_total_visits
  [3-23]  cat_enc_0..20       one-hot category (21 dims, index 20 = other/unknown)
  [24-43] vibe_0..19          location vibe tag vector (20 dims)
  [44-63] user_pref_0..19     user preference vector (20 dims)
  [64-83] pref_x_vibe_0..19  cross features: user_pref[i] * vibe[i]
"""
from __future__ import annotations

from math import radians, cos, sin, asin, sqrt
from typing import List, Optional

import numpy as np
import pandas as pd

from .schemas import CandidateDestination, GemCard
from .vibe_tags import VIBE_TAGS, NUM_VIBE_TAGS, encode_vibe_tags, get_mock_vibe_tags

NUM_CATEGORIES = 21  # cat_enc_0..20, index 20 = unknown/other

_CATEGORY_CODES: dict[str, int] = {
    "general": 0,
    "park": 1,
    "museum": 2,
    "restaurant": 3,
    "cafe": 4,
    "bar": 5,
    "hotel": 6,
    "hostel": 7,
    "attraction": 8,
    "beach": 9,
    "hiking_trail": 10,
    "nightclub": 11,
    "gallery": 12,
    "temple": 13,
    "market": 14,
    "tourist_attraction": 8,
    "art_gallery": 12,
    "lodging": 6,
    "food": 3,
    "tourism": 8,
}

SCALAR_FEATURES      = ["avg_rating", "location_popularity", "user_total_visits"]
CAT_FEATURE_NAMES    = [f"cat_enc_{i}" for i in range(NUM_CATEGORIES)]
VIBE_FEATURE_NAMES   = [f"vibe_{i}" for i in range(NUM_VIBE_TAGS)]
PREF_FEATURE_NAMES   = [f"user_pref_{i}" for i in range(NUM_VIBE_TAGS)]
CROSS_FEATURE_NAMES  = [f"pref_x_vibe_{i}" for i in range(NUM_VIBE_TAGS)]
ALL_FEATURE_NAMES    = (
    SCALAR_FEATURES + CAT_FEATURE_NAMES +
    VIBE_FEATURE_NAMES + PREF_FEATURE_NAMES + CROSS_FEATURE_NAMES
)  # 3 + 21 + 20 + 20 + 20 = 84


def encode_category_onehot(category: str) -> list[float]:
    """Map category string → 21-dim one-hot vector (index 20 = unknown)."""
    idx = _CATEGORY_CODES.get(category.lower().strip(), 20)
    if idx >= NUM_CATEGORIES:
        idx = 20
    vec = [0.0] * NUM_CATEGORIES
    vec[idx] = 1.0
    return vec


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * 6371 * asin(sqrt(a))


def build_feature_matrix(
    candidates: List[CandidateDestination],
    user_total_visits: int = 0,
    user_personal_preferences: Optional[List[float]] = None,
) -> pd.DataFrame:
    prefs: list[float]
    if user_personal_preferences is None:
        prefs = [0.0] * NUM_VIBE_TAGS
    else:
        prefs = [float(x) for x in user_personal_preferences[:NUM_VIBE_TAGS]]
    while len(prefs) < NUM_VIBE_TAGS:
        prefs.append(0.0)

    rows: list[dict] = []
    for candidate in candidates:
        if candidate.vibe_vector and len(candidate.vibe_vector) == NUM_VIBE_TAGS:
            vibe_vec = [float(v) for v in candidate.vibe_vector]
        else:
            vibe = candidate.vibe_tags if candidate.vibe_tags else get_mock_vibe_tags(candidate.category)
            vibe_vec = [float(v) for v in encode_vibe_tags(vibe)]
        cross = [float(prefs[i]) * float(vibe_vec[i]) for i in range(NUM_VIBE_TAGS)]
        if candidate.category_encoded and len(candidate.category_encoded) == NUM_CATEGORIES:
            cat_onehot = [float(v) for v in candidate.category_encoded]
        else:
            cat_onehot = encode_category_onehot(candidate.category)

        row: dict = {
            "avg_rating":          candidate.avg_rating,
            "location_popularity": float(candidate.location_popularity),
            "user_total_visits":   float(user_total_visits),
        }
        for i, v in enumerate(cat_onehot):
            row[f"cat_enc_{i}"] = v
        for i, v in enumerate(vibe_vec):
            row[f"vibe_{i}"] = float(v)
        for i, v in enumerate(prefs):
            row[f"user_pref_{i}"] = v
        for i, v in enumerate(cross):
            row[f"pref_x_vibe_{i}"] = v

        rows.append(row)

    return pd.DataFrame(rows, columns=ALL_FEATURE_NAMES)


def build_gem_cards(
    candidates: List[CandidateDestination],
    scores: List[float],
    user_lat: float,
    user_lon: float,
) -> List[GemCard]:
    gem_cards: list[GemCard] = []
    for candidate, raw_score in zip(candidates, scores):
        score = float(raw_score)
        vibe = candidate.vibe_tags if candidate.vibe_tags else get_mock_vibe_tags(candidate.category)
        distance = float(haversine_km(user_lat, user_lon, candidate.latitude, candidate.longitude))
        gem_cards.append(
            GemCard(
                gmap_id=candidate.gmap_id,
                name=candidate.name,
                latitude=candidate.latitude,
                longitude=candidate.longitude,
                score=round(score, 4),
                confidence_pct=f"{int(score * 100)}%",
                vibe_tags=list(vibe[:3]),
                category=candidate.category,
                distance_km=round(distance, 2),
                avg_rating=candidate.avg_rating,
                num_reviews=candidate.num_reviews,
            )
        )

    gem_cards.sort(key=lambda card: card.score, reverse=True)
    return gem_cards
