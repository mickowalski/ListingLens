import unittest
from datetime import date
from decimal import Decimal

from pydantic import ValidationError

from listinglens.preferences import CriteriaError, Criterion, Operator, SearchCriteria, validate_search_criteria


JUNE = date(2024, 6, 1)


class CriterionTests(unittest.TestCase):
    def test_numeric_and_boolean_types(self):
        area = Criterion(field="square_meters", operator="min", value=38.5)
        self.assertIs(area.operator, Operator.MIN)
        self.assertIsInstance(area.value, Decimal)
        self.assertEqual(area.value, Decimal("38.5"))
        self.assertIs(Criterion(field="has_elevator", operator="eq", value=False).value, False)
        self.assertEqual(Criterion(field="floor", operator="eq", value=-1).value, -1)

    def test_invalid_filter_values_and_operators(self):
        for field, operator, value in (
            ("city", "eq", "warszawa"),
            ("has_elevator", "min", True),
            ("has_elevator", "eq", 1),
            ("price_pln", "max", True),
            ("price_pln", "max", "400000"),
            ("price_pln", "max", -1),
            ("price_pln", "max", float("inf")),
            ("price_pln", "max", Decimal("1e131072")),
            ("centre_distance_km", "eq", Decimal("1e-16384")),
            ("property_type", "eq", " "),
        ):
            with self.subTest(field=field, operator=operator, value=value):
                with self.assertRaises(ValidationError):
                    Criterion(field=field, operator=operator, value=value)


class SearchCriteriaTests(unittest.TestCase):
    def setUp(self):
        self.options = {
            "cities_by_month": {"2024-05-01": ["gdansk"], "2024-06-01": ["lodz", "warszawa"]},
            "fields": {
                "property_type": {"kind": "text", "unit": None, "operators": (Operator.EQ,), "labels": ["block"]},
            },
            "default_limit": 10,
            "max_limit": 100,
        }

    def test_canonical_city_names_and_all_cities(self):
        proposal = SearchCriteria(observation_month=JUNE, cities=(" Łódź ", "Warszawa", "lodz"))
        validated = validate_search_criteria(proposal, self.options)
        self.assertEqual(validated.cities, ("lodz", "warszawa"))
        self.assertEqual(proposal.cities, (" Łódź ", "Warszawa", "lodz"))
        all_cities = SearchCriteria(observation_month=JUNE, cities=None)
        self.assertEqual(validate_search_criteria(all_cities, self.options), all_cities)

    def test_missing_city_in_month_is_distinct_from_unknown_city(self):
        proposal = SearchCriteria(observation_month=JUNE, cities=("Gdańsk", "Zakopane"))
        with self.assertRaisesRegex(CriteriaError, r"Outside the catalogue: Zakopane.*2024-06: gdansk"):
            validate_search_criteria(proposal, self.options)

    def test_unknown_month_and_unknown_categorical_label(self):
        with self.assertRaisesRegex(CriteriaError, r"no observations for 2026-12"):
            validate_search_criteria(SearchCriteria(observation_month=date(2026, 12, 1), cities=None), self.options)
        preference = Criterion(field="property_type", operator="eq", value="house")
        proposal = SearchCriteria(observation_month=JUNE, cities=None, preferences=(preference,))
        with self.assertRaisesRegex(CriteriaError, r"Unknown property_type label 'house'.*block"):
            validate_search_criteria(proposal, self.options)

    def test_invalid_month_shape_city_selection_and_limit(self):
        for kwargs in (
            {"observation_month": date(2024, 6, 2), "cities": None},
            {"observation_month": JUNE, "cities": ()},
            {"observation_month": JUNE, "cities": None, "limit": True},
            {"observation_month": JUNE, "cities": None, "limit": 101},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                SearchCriteria(**kwargs)

    def test_duplicate_preferences_are_rejected(self):
        preference = Criterion(field="property_type", operator="eq", value="block")
        with self.assertRaisesRegex(ValidationError, "Each preference must be distinct"):
            SearchCriteria(observation_month=JUNE, cities=None, preferences=(preference, preference))

    def test_json_round_trip_preserves_decimal_precision(self):
        distance = Criterion(field="centre_distance_km", operator="max", value=Decimal("1.234567890123456789"))
        proposal = SearchCriteria(observation_month=JUNE, cities=("lodz",), hard_requirements=(distance,))

        restored = SearchCriteria.model_validate_json(proposal.model_dump_json())
        self.assertEqual(restored, proposal)
        self.assertIsInstance(restored.hard_requirements[0].value, Decimal)
