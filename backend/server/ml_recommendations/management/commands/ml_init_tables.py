"""
Management command: ml_init_tables

Creates the ML pipeline tables (locations, users, clicks, rates, comments,
vibe_dictionary, category_dictionary) in the existing Django PostgreSQL database
if they do not already exist.

Use this when the postgres_data volume already exists (i.e. the DB was already
initialised before the ML integration was added) and therefore the
docker-entrypoint-initdb.d scripts did not run automatically.

Usage:
    python manage.py ml_init_tables
"""

import os
from django.core.management.base import BaseCommand
from django.db import connection


# Mirrors /travel_final/init_sql/00_create_app_tables.sql
ML_TABLES_SQL = """
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Dictionary tables
CREATE TABLE IF NOT EXISTS vibe_dictionary (
    id INTEGER PRIMARY KEY,
    name VARCHAR UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS category_dictionary (
    id INTEGER PRIMARY KEY,
    name VARCHAR UNIQUE NOT NULL
);

-- Static entity tables
CREATE TABLE IF NOT EXISTS users (
    id VARCHAR PRIMARY KEY,
    username VARCHAR NOT NULL,
    personal_preferences JSONB,
    visit_count INTEGER DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS locations (
    id VARCHAR PRIMARY KEY,
    name VARCHAR,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    category VARCHAR,
    category_encoded JSONB,
    price VARCHAR,
    avg_rating FLOAT DEFAULT 0.0,
    rate_count INTEGER DEFAULT 0,
    location_popularity FLOAT DEFAULT 0.0,
    vibe_tags JSONB,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Event tables
CREATE TABLE IF NOT EXISTS clicks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR NOT NULL REFERENCES users(id),
    location_id VARCHAR NOT NULL REFERENCES locations(id),
    timestamp BIGINT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS comments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR NOT NULL REFERENCES users(id),
    location_id VARCHAR NOT NULL REFERENCES locations(id),
    text TEXT NOT NULL,
    timestamp BIGINT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS rates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR NOT NULL REFERENCES users(id),
    location_id VARCHAR NOT NULL REFERENCES locations(id),
    rating INTEGER CHECK (rating >= 1 AND rating <= 5) NOT NULL,
    timestamp BIGINT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_clicks_lookup ON clicks(user_id, location_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_comments_lookup ON comments(user_id, location_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_rates_lookup ON rates(user_id, location_id, timestamp);
CREATE UNIQUE INDEX IF NOT EXISTS uq_rates_user_location ON rates(user_id, location_id);
"""


class Command(BaseCommand):
    help = (
        'Creates ML pipeline tables (locations, users, clicks, rates, comments) '
        'in the existing database. Safe to run multiple times — all statements use '
        'IF NOT EXISTS.'
    )

    def handle(self, *args, **options):
        self.stdout.write('Creating ML pipeline tables...')
        with connection.cursor() as cursor:
            cursor.execute(ML_TABLES_SQL)
        self.stdout.write(self.style.SUCCESS(
            'ML pipeline tables created (or already existed).'
        ))
