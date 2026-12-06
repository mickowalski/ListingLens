"""Load the fixed monthly sales snapshots as one atomic catalogue."""

import csv
import json
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict


# Source names are kept here to make the mapping to SQL columns explicit.
COLUMNS = {
    "id": ("source_listing_id", "text"),
    "city": ("city", "text"),
    "type": ("type", "text"),
    "squareMeters": ("square_meters", "decimal"),
    "rooms": ("rooms", "integer"),
    "floor": ("floor", "integer"),
    "floorCount": ("floor_count", "integer"),
    "buildYear": ("build_year", "integer"),
    "latitude": ("latitude", "decimal"),
    "longitude": ("longitude", "decimal"),
    "centreDistance": ("centre_distance", "decimal"),
    "poiCount": ("poi_count", "integer"),
    "schoolDistance": ("school_distance", "decimal"),
    "clinicDistance": ("clinic_distance", "decimal"),
    "postOfficeDistance": ("post_office_distance", "decimal"),
    "kindergartenDistance": ("kindergarten_distance", "decimal"),
    "restaurantDistance": ("restaurant_distance", "decimal"),
    "collegeDistance": ("college_distance", "decimal"),
    "pharmacyDistance": ("pharmacy_distance", "decimal"),
    "ownership": ("ownership", "text"),
    "buildingMaterial": ("building_material", "text"),
    "condition": ("condition", "text"),
    "hasParkingSpace": ("has_parking_space", "boolean"),
    "hasBalcony": ("has_balcony", "boolean"),
    "hasElevator": ("has_elevator", "boolean"),
    "hasSecurity": ("has_security", "boolean"),
    "hasStorageRoom": ("has_storage_room", "boolean"),
    "price": ("price", "integer"),
}
REQUIRED = {"id", "city", "squareMeters", "rooms", "price"}
NUMERIC_MAX_INTEGER_DIGITS = 131_072
NUMERIC_MAX_SCALE = 16_383
MONTHS = [date(2023, month, 1) for month in range(8, 13)] + [
    date(2024, month, 1) for month in range(1, 7)
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS listing_observations (
    observation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    observation_month date NOT NULL,
    source_listing_id text NOT NULL,
    city text NOT NULL,
    type text,
    square_meters numeric NOT NULL,
    rooms integer NOT NULL,
    floor integer,
    floor_count integer,
    build_year integer,
    latitude numeric,
    longitude numeric,
    centre_distance numeric,
    poi_count integer,
    school_distance numeric,
    clinic_distance numeric,
    post_office_distance numeric,
    kindergarten_distance numeric,
    restaurant_distance numeric,
    college_distance numeric,
    pharmacy_distance numeric,
    ownership text,
    building_material text,
    condition text,
    has_parking_space boolean,
    has_balcony boolean,
    has_elevator boolean,
    has_security boolean,
    has_storage_room boolean,
    price bigint NOT NULL,
    UNIQUE (observation_month, city, source_listing_id)
);
CREATE TABLE IF NOT EXISTS catalogue_import (
    id smallint PRIMARY KEY CHECK (id = 1),
    completed_at timestamptz NOT NULL DEFAULT now(),
    imported integer NOT NULL,
    duplicates integer NOT NULL,
    rejected integer NOT NULL,
    stats jsonb NOT NULL
);
"""


class ImportResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    already_initialized: bool
    imported: int
    duplicates: int
    rejected: int
    stats: list[dict]


def _convert(name, kind, value):
    value = value.strip()
    if not value:
        if name in REQUIRED:
            raise ValueError(f"missing {name}")
        return None
    if kind == "text":
        if "\x00" in value:
            raise ValueError(f"invalid {name}: contains a NUL character")
        return value
    if kind == "boolean":
        if value not in ("yes", "no"):
            raise ValueError(f"invalid {name}")
        return value == "yes"
    try:
        number = Decimal(value)
        if not number.is_finite():
            raise ValueError(f"invalid {name}")
        if kind == "integer":
            # PostgreSQL integer columns and bigint price have finite ranges.
            limit = 2**63 if name == "price" else 2**31
            if not -limit <= number < limit:
                raise ValueError(f"out of range {name}")
            if number != number.to_integral_value():
                raise ValueError(f"invalid {name}")
            number = int(number)
        else:
            exponent = number.as_tuple().exponent
            if exponent < -NUMERIC_MAX_SCALE:
                raise ValueError(f"too many fractional digits in {name}")
            if number.is_zero() and exponent > 0:
                number = Decimal(0)
            if number.adjusted() >= NUMERIC_MAX_INTEGER_DIGITS:
                raise ValueError(f"out of range {name}")
        if name in ("squareMeters", "rooms", "price") and number <= 0:
            raise ValueError(f"invalid {name}")
        return number
    except (InvalidOperation, OverflowError):
        raise ValueError(f"invalid {name}") from None


def _files(csv_dir):
    files = []
    for month in MONTHS:
        path = csv_dir / f"apartments_pl_{month:%Y_%m}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"Required CSV file is missing: {path}")
        files.append((month, path))
    return files


def initialize_catalogue(connection, csv_dir):
    """Initialize once, serializing concurrent starts and rolling back failures.

    Pass a fresh psycopg connection with autocommit disabled. The returned stats
    contain imported, duplicate and rejected counts by month and city.
    """
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (7592346837261,))
            cursor.execute(SCHEMA)
            cursor.execute("SELECT imported, duplicates, rejected, stats FROM catalogue_import WHERE id = 1")
            existing = cursor.fetchone()
            if existing:
                imported, duplicates, rejected, stats = existing
                if isinstance(stats, str):
                    stats = json.loads(stats)
                return ImportResult(
                    already_initialized=True,
                    imported=imported,
                    duplicates=duplicates,
                    rejected=rejected,
                    stats=stats,
                )

            files = _files(Path(csv_dir))
            totals = Counter()
            details = defaultdict(Counter)
            sql_columns = [column for column, _ in COLUMNS.values()]
            copy_sql = f"COPY listing_observations (observation_month, {', '.join(sql_columns)}) FROM STDIN"
            for month, path in files:
                month_label = month.isoformat()
                identities = set()
                with path.open(encoding="utf-8-sig", newline="") as source:
                    reader = csv.DictReader(source, strict=True)
                    if reader.fieldnames != list(COLUMNS):
                        raise ValueError(f"Invalid CSV header in {path}")
                    with cursor.copy(copy_sql) as copy:
                        for row in reader:
                            city = (row.get("city") or "").strip()
                            stats_city = city if city and "\x00" not in city else "(unknown)"
                            key = (month_label, stats_city)
                            try:
                                if None in row or None in row.values():
                                    raise ValueError("invalid number of fields")
                                values = [_convert(name, kind, row[name]) for name, (_, kind) in COLUMNS.items()]
                            except ValueError as error:
                                totals["rejected"] += 1
                                details[key]["rejected"] += 1
                                details[key][f"reason: {error}"] += 1
                                continue
                            identity = (city, values[0])
                            if identity in identities:
                                totals["duplicates"] += 1
                                details[key]["duplicates"] += 1
                                continue
                            identities.add(identity)
                            copy.write_row((month, *values))
                            totals["imported"] += 1
                            details[key]["imported"] += 1
                if not identities:
                    raise ValueError(f"No valid observations in {path}")
            stats = [
                {"month": month, "city": city, "imported": counts["imported"],
                 "duplicates": counts["duplicates"], "rejected": counts["rejected"],
                 "reasons": {name.removeprefix("reason: "): count for name, count in counts.items() if name.startswith("reason: ")}}
                for (month, city), counts in sorted(details.items())
            ]
            result = ImportResult(
                already_initialized=False,
                imported=totals["imported"],
                duplicates=totals["duplicates"],
                rejected=totals["rejected"],
                stats=stats,
            )
            cursor.execute(
                "INSERT INTO catalogue_import (id, imported, duplicates, rejected, stats) VALUES (1, %s, %s, %s, %s)",
                (result.imported, result.duplicates, result.rejected, Jsonb(stats)),
            )
            return result
