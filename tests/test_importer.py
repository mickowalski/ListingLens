import csv
import json
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import sql

from listinglens.catalogue import initialize_catalogue
from listinglens.catalogue.importer import COLUMNS, MONTHS, _convert
from listinglens.catalogue.search import ScenarioComparison, search_catalogue
from listinglens.preferences import (
    SORT_FIELDS,
    Criterion,
    SearchCriteria,
    SortOrder,
    get_search_options,
    validate_search_criteria,
)
from listinglens.reporting import ReportEvidence, render_report


class ConversionTests(unittest.TestCase):
    def test_numeric_boolean_and_missing_values(self):
        self.assertEqual(_convert("rooms", "integer", "2.0"), 2)
        self.assertIsNone(_convert("floor", "integer", ""))
        self.assertIs(_convert("hasElevator", "boolean", "no"), False)
        for name, kind, value in [("rooms", "integer", "2.5"),
                                  ("price", "integer", "NaN"),
                                  ("city", "text", ""),
                                  ("hasBalcony", "boolean", "unknown")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                _convert(name, kind, value)

    def test_numeric_type_boundaries(self):
        valid_values = [
            ("floor", "integer", "-2147483648", -2147483648),
            ("price", "integer", "9223372036854775807", 9223372036854775807),
            ("latitude", "decimal", "1e131071", Decimal("1e131071")),
            ("latitude", "decimal", "1e-16383", Decimal("1e-16383")),
            ("latitude", "decimal", "0e200000", Decimal(0)),
        ]
        for name, kind, value, expected in valid_values:
            with self.subTest(name=name, value=value):
                self.assertEqual(_convert(name, kind, value), expected)

        invalid_values = [
            ("floor", "-2147483649"),
            ("rooms", "2147483648"),
            ("price", "9223372036854775808"),
            ("price", "1e1000000000"),
        ]
        for name, value in invalid_values:
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(ValueError, f"out of range {name}"):
                    _convert(name, "integer", value)


class ImportIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.environ.get("TEST_DATABASE_URL")
        if not database_url:
            from testcontainers.community.postgres import PostgresContainer

            postgres = cls.enterClassContext(PostgresContainer("postgres:18", driver=None))
            database_url = postgres.get_connection_url()
        cls.database_url = database_url

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.connection = psycopg.connect(self.database_url)
        self.schema = "test_listinglens_" + uuid.uuid4().hex
        with self.connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE SCHEMA {} ").format(sql.Identifier(self.schema)))
            cursor.execute(sql.SQL("SET search_path TO {} ").format(sql.Identifier(self.schema)))
        self.connection.commit()
        row = dict.fromkeys(COLUMNS, "")
        row.update(id="one", city="warszawa", squareMeters="40.0", rooms="2.0", price="400000", hasElevator="yes")
        for month in MONTHS:
            path = self.path / f"apartments_pl_{month:%Y_%m}.csv"
            with path.open("w", encoding="utf-8", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerow(row)
        self.row = row

    def tearDown(self):
        self.connection.rollback()
        with self.connection.cursor() as cursor:
            cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.connection.commit()
        self.connection.close()
        self.directory.cleanup()

    def test_search_filters_and_ranks_imported_observations(self):
        month = MONTHS[-1]
        path = self.path / f"apartments_pl_{month:%Y_%m}.csv"
        with path.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows([
                {**self.row, "id": "z-tie", "price": "450000", "hasBalcony": "yes"},
                {**self.row, "id": "a-tie", "price": "450000", "hasBalcony": "yes"},
                {**self.row, "id": "unknown", "price": "400000"},
                {**self.row, "id": "no-balcony", "price": "420000", "hasBalcony": "no"},
                {**self.row, "id": "unknown-elevator", "hasElevator": "", "hasBalcony": "yes"},
                {**self.row, "id": "above-budget", "price": "500000", "hasBalcony": "yes"},
                {**self.row, "id": "other-city", "city": "lodz"},
            ])
        initialize_catalogue(self.connection, self.path)
        budget = Criterion(field="price_pln", operator="max", value=450000)
        elevator = Criterion(field="has_elevator", operator="eq", value=True)
        balcony = Criterion(field="has_balcony", operator="eq", value=True)
        criteria = SearchCriteria(
            observation_month=month, cities=("warszawa",), hard_requirements=(budget, elevator),
            preferences=(balcony,), limit=3,
        )
        baseline = search_catalogue(self.connection, criteria)
        self.assertEqual(baseline.match_count, 4)
        self.assertEqual([row.source_listing_id for row in baseline.shortlist], ["a-tie", "z-tie", "unknown"])
        self.assertEqual(baseline.shortlist[-1].preference_matches, (None,))
        self.assertEqual(baseline.shortlist[-1].preference_score, 0)
        self.assertEqual(baseline.shortlist[-1].price_per_square_meter_pln, Decimal("10000.00"))

        new_budget = Criterion(field="price_pln", operator="max", value=500000)
        scenario = search_catalogue(self.connection, criteria.model_copy(update={"hard_requirements": (new_budget, elevator)}))
        comparison = ScenarioComparison(baseline=baseline, scenario=scenario)
        self.assertEqual(comparison.match_delta, 1)
        self.assertEqual([row.source_listing_id for row in comparison.added], ["above-budget"])
        self.assertEqual([row.source_listing_id for row in comparison.removed], ["unknown"])
        self.assertFalse(ScenarioComparison(baseline=baseline, scenario=baseline).shortlist_changed)

        all_cities = search_catalogue(self.connection, criteria.model_copy(update={"cities": ("warszawa", "lodz")}))
        self.assertEqual(all_cities.match_count, 5)
        empty = search_catalogue(self.connection, criteria.model_copy(update={
            "hard_requirements": (Criterion(field="price_pln", operator="max", value=1),),
        }))
        self.assertEqual((empty.match_count, empty.shortlist), (0, ()))

    def test_search_sorts_all_matches_before_applying_the_limit(self):
        month = MONTHS[-1]
        path = self.path / f"apartments_pl_{month:%Y_%m}.csv"
        with path.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows([
                {**self.row, "id": "near", "schoolDistance": "0.2", "hasParkingSpace": "yes"},
                {**self.row, "id": "near-balcony", "schoolDistance": "0.2", "hasBalcony": "yes", "hasParkingSpace": "yes"},
                {**self.row, "id": "larger-near", "schoolDistance": "0.2", "squareMeters": "65", "price": "440000",
                 "hasBalcony": "yes", "hasParkingSpace": "yes"},
                {**self.row, "id": "far-balcony", "schoolDistance": "1.5", "squareMeters": "80",
                 "hasBalcony": "yes", "hasParkingSpace": "yes"},
                {**self.row, "id": "large", "schoolDistance": "0.1", "squareMeters": "90"},
                {**self.row, "id": "no-distance", "squareMeters": "60", "hasBalcony": "yes", "hasParkingSpace": "yes"},
                {**self.row, "id": "over-budget", "squareMeters": "95", "price": "500000", "schoolDistance": "0.1"},
            ])
        initialize_catalogue(self.connection, self.path)
        criteria = SearchCriteria(
            observation_month=month,
            cities=("warszawa",),
            hard_requirements=(Criterion(field="price_pln", operator="max", value=450000),),
            preferences=(
                Criterion(field="has_balcony", operator="eq", value=True),
                Criterion(field="has_parking_space", operator="eq", value=True),
            ),
            sort=(SortOrder(field="school_distance_km", direction="asc"), SortOrder(field="square_meters", direction="desc")),
            limit=2,
        )

        for field in SORT_FIELDS:
            with self.subTest(field=field):
                result = search_catalogue(self.connection, criteria.model_copy(update={
                    "sort": (SortOrder(field=field, direction="asc"),),
                }))
                self.assertEqual(result.match_count, 6)
                self.assertEqual([row.preference_score for row in result.shortlist], [2, 2])

        limited = search_catalogue(self.connection, criteria)
        self.assertEqual([row.source_listing_id for row in limited.shortlist], ["larger-near", "near-balcony"])

        orders = {
            "asc": ["larger-near", "near-balcony", "far-balcony", "no-distance", "near", "large"],
            "desc": ["far-balcony", "larger-near", "near-balcony", "no-distance", "near", "large"],
        }
        for direction, expected in orders.items():
            with self.subTest(direction=direction):
                result = search_catalogue(self.connection, criteria.model_copy(update={
                    "sort": (SortOrder(field="school_distance_km", direction=direction), criteria.sort[1]),
                    "limit": 6,
                }))
                self.assertEqual([row.source_listing_id for row in result.shortlist], expected)
                report = render_report(ReportEvidence(result))
                self.assertIn("School distance (km)", report)
                order_label = "ascending" if direction == "asc" else "descending"
                self.assertIn(
                    f"Sort order  preferences matched (descending), then school distance ({order_label}), then area (descending)",
                    report,
                )

        without_preferences = search_catalogue(self.connection, criteria.model_copy(update={"preferences": ()}))
        self.assertEqual([row.source_listing_id for row in without_preferences.shortlist], ["large", "larger-near"])

    def test_atomic_import_statistics_and_restart_without_files(self):
        path = self.path / "apartments_pl_2023_08.csv"
        with path.open("a", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=COLUMNS)
            writer.writerow(self.row)
            writer.writerow({**self.row, "id": "invalid", "rooms": "2.5"})
        result = initialize_catalogue(self.connection, self.path)
        self.assertEqual((result.imported, result.duplicates, result.rejected), (11, 1, 1))
        self.assertEqual(result.stats[0]["reasons"], {"invalid rooms": 1})
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*), count(floor), count(*) FILTER (WHERE has_elevator) FROM listing_observations")
            self.assertEqual(cursor.fetchone(), (11, 0, 11))
        self.connection.commit()
        path.unlink()
        repeated = initialize_catalogue(self.connection, self.path)
        self.assertTrue(repeated.already_initialized)
        self.assertEqual(repeated.imported, 11)

    def test_missing_file_rolls_back_schema_and_retry_succeeds(self):
        path = self.path / "apartments_pl_2024_06.csv"
        contents = path.read_text(encoding="utf-8")
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            initialize_catalogue(self.connection, self.path)
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('listing_observations')")
            self.assertIsNone(cursor.fetchone()[0])
        self.connection.commit()
        path.write_text(contents, encoding="utf-8")
        self.assertEqual(initialize_catalogue(self.connection, self.path).imported, 11)

    def test_month_without_valid_observations_rolls_back_and_can_be_retried(self):
        path = self.path / "apartments_pl_2024_06.csv"
        contents = path.read_text(encoding="utf-8")
        for rows in ([], [{**self.row, "rooms": "2.5"}]):
            with self.subTest(header_only=not rows):
                with path.open("w", encoding="utf-8", newline="") as output:
                    writer = csv.DictWriter(output, fieldnames=COLUMNS)
                    writer.writeheader()
                    writer.writerows(rows)

                with self.assertRaisesRegex(ValueError, r"No valid observations in .*apartments_pl_2024_06\.csv"):
                    initialize_catalogue(self.connection, self.path)
                tables = self.connection.execute(
                    "SELECT to_regclass('listing_observations'), to_regclass('catalogue_import')"
                ).fetchone()
                self.assertEqual(tables, (None, None))
                self.connection.commit()

        path.write_text(contents, encoding="utf-8")
        result = initialize_catalogue(self.connection, self.path)
        self.assertFalse(result.already_initialized)
        self.assertEqual(result.imported, 11)

    def test_invalid_database_values_are_rejected_before_copy(self):
        path = self.path / "apartments_pl_2023_08.csv"
        invalid_rows = [
            {**self.row, "id": "too-large", "squareMeters": "1e131072"},
            {**self.row, "id": "too-precise", "centreDistance": "1e-16384"},
            {**self.row, "id": "invalid-type", "type": "block\x00of flats"},
            {**self.row, "id": "invalid-city", "city": "war\x00szawa"},
        ]
        with path.open("a", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=COLUMNS)
            writer.writerows(invalid_rows)

        result = initialize_catalogue(self.connection, self.path)
        self.assertEqual((result.imported, result.duplicates, result.rejected), (11, 0, 4))
        august_stats = {stat["city"]: stat for stat in result.stats if stat["month"] == "2023-08-01"}
        self.assertEqual(august_stats["warszawa"]["reasons"], {
            "out of range squareMeters": 1,
            "too many fractional digits in centreDistance": 1,
            "invalid type: contains a NUL character": 1,
        })
        self.assertEqual(august_stats["(unknown)"]["reasons"], {"invalid city: contains a NUL character": 1})
        repeated = initialize_catalogue(self.connection, self.path)
        self.assertTrue(repeated.already_initialized)
        self.assertEqual(repeated.stats, result.stats)

    def test_search_options_reflect_imported_cities_months_and_labels(self):
        month = MONTHS[-1]
        path = self.path / f"apartments_pl_{month:%Y_%m}.csv"
        with path.open("a", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=COLUMNS)
            writer.writerow({**self.row, "city": "lodz", "type": "block"})
        initialize_catalogue(self.connection, self.path)

        options = get_search_options(self.connection)
        self.assertEqual(list(options["cities_by_month"]), [month.isoformat() for month in MONTHS])
        self.assertEqual(options["cities_by_month"][month.isoformat()], ["lodz", "warszawa"])
        self.assertEqual(options["cities_by_month"][MONTHS[0].isoformat()], ["warszawa"])
        self.assertEqual(options["fields"]["property_type"]["labels"], ["block"])
        self.assertEqual(options["fields"]["condition"]["labels"], [])
        self.assertEqual(options["fields"]["price_pln"]["unit"], "PLN")
        self.assertEqual(options["fields"]["school_distance_km"]["unit"], "km")
        self.assertEqual(json.loads(json.dumps(options))["fields"]["has_elevator"]["operators"], ["eq"])

        preference = Criterion(field="property_type", operator="eq", value="block")
        proposal = SearchCriteria(observation_month=month, cities=("Łódź",), preferences=(preference,))
        self.assertEqual(validate_search_criteria(proposal, options).cities, ("lodz",))

    def test_concurrent_initialization_imports_once(self):
        def initialize():
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
                connection.commit()
                return initialize_catalogue(connection, self.path)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: initialize(), range(2)))

        self.assertEqual(sorted(result.already_initialized for result in results), [False, True])
        self.assertEqual([result.imported for result in results], [11, 11])
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM listing_observations")
            self.assertEqual(cursor.fetchone()[0], 11)
