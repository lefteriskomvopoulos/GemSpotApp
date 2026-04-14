"""
Management command: ml_seed_locations

Downloads Google Local *metadata* files (no reviews, no ML embeddings) for a
small set of US states and seeds the ML pipeline `locations` table with real
location data.  The fields that require review processing (vibe_tags,
category_encoded, avg_rating) are left at sensible defaults — the stream
consumer will enrich them incrementally as real events flow in.

Usage:
    python manage.py ml_seed_locations
    python manage.py ml_seed_locations --states California New_York --limit 500

Options:
    --states    Space-separated list of US state names (underscores for spaces).
                Default: California New_York
    --limit     Max locations to insert per state.  Default: 500
"""

import gzip
import json
import shutil
import urllib.request
from pathlib import Path
import tempfile

from django.core.management.base import BaseCommand
from django.db import connection

BASE_URL = "https://mcauleylab.ucsd.edu/public_datasets/gdrive/googlelocal"

# Default 21-element zero vector (top-20 categories + Other)
_ZERO_CAT = json.dumps([0] * 21)
# Default 20-element zero vector (vibe tags)
_ZERO_VIBE = json.dumps([0] * 20)


def _download_metadata(state: str, tmp_dir: Path) -> Path:
    url = f"{BASE_URL}/meta-{state}.json.gz"
    gz_path = tmp_dir / f"meta-{state}.json.gz"
    json_path = tmp_dir / f"meta-{state}.json"
    urllib.request.urlretrieve(url, gz_path)
    with gzip.open(gz_path, "rb") as f_in, open(json_path, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    gz_path.unlink()
    return json_path


def _parse_category(raw) -> str | None:
    """Return the first category string from whatever the metadata gives us."""
    if isinstance(raw, list) and raw:
        return str(raw[0]).strip()
    if isinstance(raw, str) and raw:
        return raw.split(",")[0].strip()
    return None


def _insert_locations(rows: list[dict], cursor) -> int:
    if not rows:
        return 0
    cursor.executemany(
        """
        INSERT INTO locations (id, name, latitude, longitude, category,
                               category_encoded, price, avg_rating,
                               rate_count, location_popularity, vibe_tags)
        VALUES (%(id)s, %(name)s, %(latitude)s, %(longitude)s, %(category)s,
                %(category_encoded)s, %(price)s, %(avg_rating)s,
                %(rate_count)s, %(location_popularity)s, %(vibe_tags)s)
        ON CONFLICT (id) DO NOTHING
        """,
        rows,
    )
    return cursor.rowcount if cursor.rowcount >= 0 else len(rows)


class Command(BaseCommand):
    help = (
        "Seeds the ML pipeline locations table from Google Local metadata. "
        "No reviews or GPU needed — vibe/category vectors start as zeros and "
        "are enriched live by the stream consumer."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--states",
            nargs="+",
            default=["California", "New_York"],
            help="State names (use underscores for spaces).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=500,
            help="Max locations to insert per state (default: 500).",
        )

    def handle(self, *args, **options):
        states = options["states"]
        limit = options["limit"]

        self.stdout.write(
            f"Seeding locations from {len(states)} state(s), up to {limit} per state…"
        )

        total_inserted = 0

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for state in states:
                self.stdout.write(f"  [{state}] downloading metadata…")
                try:
                    json_path = _download_metadata(state, tmp_dir)
                except Exception as exc:
                    self.stderr.write(f"  [{state}] download failed: {exc}")
                    continue

                rows = []
                count = 0
                with open(json_path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        if count >= limit:
                            break
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        gmap_id = rec.get("gmap_id")
                        if not gmap_id:
                            continue

                        lat = rec.get("latitude") or rec.get("lat")
                        lng = rec.get("longitude") or rec.get("lng")
                        try:
                            lat = float(lat) if lat is not None else None
                            lng = float(lng) if lng is not None else None
                        except (TypeError, ValueError):
                            lat = lng = None

                        rows.append({
                            "id": str(gmap_id),
                            "name": rec.get("name"),
                            "latitude": lat,
                            "longitude": lng,
                            "category": _parse_category(rec.get("category")),
                            "category_encoded": _ZERO_CAT,
                            "price": rec.get("price"),
                            "avg_rating": 0.0,
                            "rate_count": 0,
                            "location_popularity": 0.0,
                            "vibe_tags": _ZERO_VIBE,
                        })
                        count += 1

                json_path.unlink()

                with connection.cursor() as cursor:
                    inserted = _insert_locations(rows, cursor)

                self.stdout.write(
                    self.style.SUCCESS(
                        f"  [{state}] inserted {len(rows)} locations"
                    )
                )
                total_inserted += len(rows)

        self.stdout.write(
            self.style.SUCCESS(
                f"\nDone — {total_inserted} locations across {len(states)} state(s)."
            )
        )
