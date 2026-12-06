import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from listinglens.analysis_agent import create_analysis_agent
from listinglens.catalogue.search import Listing, ScenarioComparison, SearchResult
from listinglens.cli import AnalysisSession, run_proposal_session
from listinglens.preferences import SEARCH_FIELDS, Criterion, SearchCriteria, SearchOptions
from listinglens.proposal_agent import create_proposal_agent
from listinglens.reporting import ReportEvidence, render_report
from listinglens.reporting_agent import ReportNotes, create_reporting_agent, render_explanations


MONTH = date(2024, 6, 1)
BUDGET = Criterion(field="price_pln", operator="max", value=700000)
PARKING = Criterion(field="has_parking_space", operator="eq", value=True)
BALCONY = Criterion(field="has_balcony", operator="eq", value=True)
OPTIONS: SearchOptions = {
    "cities_by_month": {MONTH.isoformat(): ["warszawa"]},
    "fields": {
        criterion.field: {"kind": field.kind, "unit": field.unit, "operators": field.operators, "labels": None}
        for criterion in (BUDGET, PARKING, BALCONY)
        for field in (SEARCH_FIELDS[criterion.field],)
    },
    "default_limit": 10,
    "max_limit": 100,
}
CRITERIA = SearchCriteria(
    observation_month=MONTH, cities=("warszawa",), hard_requirements=(BUDGET, PARKING), preferences=(BALCONY,)
)


def listing(number, price, area, rooms, parking, balcony):
    return Listing(
        observation_id=number,
        source_listing_id=f"offer-{number}",
        observation_month=MONTH,
        city="warszawa",
        fields={"price_pln": price, "square_meters": Decimal(area), "rooms": rooms,
                "has_parking_space": parking, "has_balcony": balcony},
        price_per_square_meter_pln=round(Decimal(price) / area, 2),
        preference_matches=(balcony,),
        preference_score=int(balcony is True),
    )


FIRST = listing(1, 640000, 48, 2, True, None)
SECOND = listing(2, 685000, 56, 3, True, False)
BUDGET_OFFER = listing(3, 715000, 60, 3, True, True)
PARKING_OFFER = listing(4, 610000, 54, 2, False, True)
BASELINE = SearchResult(criteria=CRITERIA, match_count=10, shortlist=(FIRST, SECOND))


def search_result(criteria):
    if criteria == CRITERIA:
        return BASELINE
    if PARKING in criteria.preferences:
        shortlist = tuple(
            offer.model_copy(update={
                "preference_matches": (*offer.preference_matches, offer.fields["has_parking_space"]),
                "preference_score": 1,
            })
            for offer in (PARKING_OFFER, FIRST, SECOND)
        )
        return SearchResult(criteria=criteria, match_count=14, shortlist=shortlist)
    return SearchResult(criteria=criteria, match_count=12, shortlist=(BUDGET_OFFER, FIRST, SECOND))


WITH_BUDGET = search_result(CRITERIA.model_copy(update={
    "hard_requirements": (Criterion(field="price_pln", operator="max", value=750000), PARKING)
}))
WITH_OPTIONAL_PARKING = search_result(CRITERIA.model_copy(update={
    "hard_requirements": (BUDGET,), "preferences": (BALCONY, PARKING)
}))
COMPARISONS = (ScenarioComparison(baseline=BASELINE, scenario=WITH_BUDGET),
               ScenarioComparison(baseline=BASELINE, scenario=WITH_OPTIONAL_PARKING))


def call(name, **args):
    return ToolCallPart(name, json.dumps(args))


def preference_note(**changes):
    return {"kind": "criterion", "section": 0, "observation_id": 1,
            "group": "preference", "criterion_index": 0, "outcome": "unknown", **changes}


class ReportingAgentTests(unittest.TestCase):
    def test_selects_grounded_highlights_and_retries_an_invalid_reference(self):
        evidence = ReportEvidence(BASELINE, COMPARISONS)
        notes = [
            preference_note(),
            preference_note(observation_id=2, outcome="unsatisfied"),
            preference_note(group="requirement", outcome="satisfied"),
            {"kind": "tradeoff", "section": 0, "observation_id": 1, "compared_to_id": 2,
             "advantage": "price_pln", "drawback": "square_meters"},
            {"kind": "scenario", "section": 1, "change": "added", "observation_id": 3},
            {"kind": "scenario", "section": 2, "change": "match_count"},
        ]
        requests = []

        def respond(messages, info):
            self.assertEqual(info.function_tools, [])
            instructions = json.loads(info.instructions.split("Computed report evidence\n", 1)[1])
            self.assertEqual([scenario["match_delta"] for scenario in instructions["scenarios"]], [2, 4])
            requests.append(messages)
            if len(requests) == 1:
                return ModelResponse(parts=[call("report_highlights", notes=[preference_note(observation_id=99)])])
            return ModelResponse(parts=[call("report_highlights", notes=notes)])

        result = create_reporting_agent(FunctionModel(respond)).run_sync("Select highlights.", deps=evidence)
        lines = render_explanations(evidence, result.output)
        self.assertEqual(len(requests), 2)
        self.assertIn("unknown data", lines[0])
        self.assertIn("recorded value no", lines[1])
        self.assertIn("recorded value 640,000 PLN", lines[2])
        self.assertIn("lower asking price (640,000 vs 685,000 PLN) and a smaller area (48 vs 56 m²)", lines[3])
        self.assertIn("Scenario 1: New offer on the shortlist (warszawa · 715,000 PLN · 60 m² · 3 rooms)", lines[4])
        self.assertEqual(lines[5], "Scenario 2: Match count changes by +4, from 10 to 14.")

    def test_rejects_mismatched_facts_and_sections(self):
        evidence = ReportEvidence(BASELINE, COMPARISONS)
        for note in (
            preference_note(section=2, observation_id=3),
            preference_note(observation_id=1, outcome="unsatisfied"),
            preference_note(criterion_index=5),
            preference_note(group="requirement", outcome="unknown"),
            {"kind": "tradeoff", "section": 0, "observation_id": 2, "compared_to_id": 1,
             "advantage": "price_pln", "drawback": "square_meters"},
            {"kind": "scenario", "section": 2, "change": "added", "observation_id": 3},
            {"kind": "scenario", "section": 1, "change": "reordered"},
        ):
            with self.subTest(note=note), self.assertRaises(ValueError):
                render_explanations(evidence, ReportNotes.model_validate({"notes": [note]}))

    def test_renderer_shows_missing_features_and_scenario_changes(self):
        evidence = ReportEvidence(BASELINE, COMPARISONS, show_baseline=False)
        table = render_report(evidence)
        self.assertIn("Historical listings · 2024-06 · warszawa", table)
        self.assertIn("Asking price (PLN)", table)
        first_row = next(line for line in table.splitlines() if "| offer-1 " in line)
        second_row = next(line for line in table.splitlines() if "| offer-2 " in line)
        self.assertIn("unknown", first_row)
        self.assertIn("| no", second_row)
        self.assertIn("+2 (10 → 12)", table)
        self.assertIn("+4 (10 → 14)", table)
        self.assertIn("Added to shortlist (1)\n  - warszawa · 610,000 PLN · 54 m² · 2 rooms", table)
        self.assertNotRegex(table, r"#\d+")
        self.assertIn("Removed requirement: has parking space = true", table)
        notes = ReportNotes.model_validate({"notes": [preference_note()]})
        with self.assertRaisesRegex(ValueError, "unavailable"):
            render_explanations(evidence, notes)

    def test_renders_order_only_changes_removals_and_empty_results(self):
        reordered = BASELINE.model_copy(update={"shortlist": (SECOND, FIRST)})
        empty = SearchResult(criteria=CRITERIA, match_count=0, shortlist=())
        evidence = ReportEvidence(BASELINE, (
            ScenarioComparison(baseline=BASELINE, scenario=reordered),
            ScenarioComparison(baseline=BASELINE, scenario=BASELINE),
            ScenarioComparison(baseline=BASELINE, scenario=empty),
        ))
        report = render_report(evidence)
        self.assertIn("Shortlist order changed.", report)
        self.assertIn("Shortlist unchanged.", report)
        self.assertIn("Removed from shortlist (2)\n  - warszawa · 640,000 PLN · 48 m² · 2 rooms", report)
        self.assertIn("No matching listings.", report)
        notes = ReportNotes.model_validate({"notes": [{
            "kind": "scenario", "section": 3, "change": "removed", "observation_id": 2
        }]})
        self.assertIn("Offer removed from the shortlist (warszawa · 685,000 PLN · 56 m² · 3 rooms)",
                      render_explanations(evidence, notes)[0])

    def test_cli_keeps_results_and_continues_after_reporting_failures(self):
        for failure in (TimeoutError(), ModelHTTPError(503, "test", "private error detail"), None):
            with self.subTest(failure=failure):
                self._exercise_cli(failure)

    def test_cli_renders_polish_reports_with_grounded_offer_details(self):
        proposal = call("propose_criteria", report_language="pl", **CRITERIA.model_dump(mode="json"))
        proposals = iter([ModelHTTPError(401, "test", "private error detail"), ModelResponse(parts=[proposal])])
        analyses = iter([
            ModelResponse(parts=[call("search_confirmed"), call("compare_scenario", budget_delta_pln=50000)]),
            ModelResponse(parts=[call("finish_analysis", report_language="pl")]),
        ])

        def propose(messages, info):
            self.assertIn("Current report language: pl.", info.instructions)
            response = next(proposals)
            if isinstance(response, ModelHTTPError):
                raise response
            return response

        def report(messages, info):
            data = json.loads(info.instructions.split("Computed report evidence\n", 1)[1])
            notes = [
                preference_note(),
                {"kind": "tradeoff", "section": 0, "observation_id": 1, "compared_to_id": 2,
                 "advantage": "price_pln", "drawback": "square_meters"},
            ]
            if data["scenarios"]:
                notes.append({"kind": "scenario", "section": 1, "change": "added", "observation_id": 3})
            return ModelResponse(parts=[call("report_highlights", notes=notes)])

        agent = create_proposal_agent(FunctionModel(propose))
        analyse = create_analysis_agent(FunctionModel(lambda messages, info: next(analyses)))
        reporter = create_reporting_agent(FunctionModel(report))
        output, errors = StringIO(), StringIO()
        request = "Szukam mieszkania w Warszawie z czerwca 2024"
        inputs = ["nowy scenariusz", request, request, "potwierdź", "Porównaj wyższy budżet", "wyjdź"]
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output), redirect_stderr(errors):
            run_proposal_session(agent, OPTIONS, AnalysisSession(run=analyse.run_sync, search=search_result), reporter)

        self.assertIn("Odmówiono dostępu do modelu.", errors.getvalue())
        self.assertNotIn("private error detail", errors.getvalue())
        transcript, heading, final_report = output.getvalue().partition("\nRaport końcowy\n")
        self.assertTrue(heading)
        self.assertEqual(transcript.count("Oferty archiwalne"), 3)
        self.assertIn("Zatwierdzono kryteria", transcript)
        self.assertIn("Cena ofertowa (PLN)", final_report)
        self.assertIn("brak danych", final_report)
        self.assertIn("niższą cenę (640 000 wobec 685 000 PLN) i mniejszą powierzchnię (48 wobec 56 m²)", final_report)
        self.assertIn("Wariant 1: Nowa oferta na liście (warszawa · 715 000 PLN · 60 m² · 3 pok.)", final_report)
        self.assertNotRegex(final_report, r"#\d+|Historical listings|Report highlights")

    def test_new_scenario_clears_report_criteria_and_model_history(self):
        for confirm_new_search in (False, True):
            with self.subTest(confirm_new_search=confirm_new_search):
                second_criteria = WITH_OPTIONAL_PARKING.criteria
                first, second = "First search", "Drugie wyszukiwanie"
                revision = "Change the first search permanently"
                prompts = []
                searched = []
                proposals = iter((CRITERIA, WITH_BUDGET.criteria, second_criteria))
                analyses = iter([
                    ModelResponse(parts=[call("compare_scenario", budget_delta_pln=50000)]),
                    ModelResponse(parts=[call("finish_analysis")]),
                    ModelResponse(parts=[call("revise_baseline", request=revision)]),
                ])

                def propose(messages, info):
                    prompts.append([
                        part.content
                        for message in messages for part in message.parts
                        if isinstance(part, UserPromptPart)
                    ])
                    if prompts[-1][-1] == second:
                        self.assertNotIn("buyer's confirmed criteria", info.instructions)
                    return ModelResponse(parts=[call("propose_criteria", **next(proposals).model_dump(mode="json"))])

                def search(criteria):
                    searched.append(criteria)
                    return search_result(criteria)

                inputs = [first, "confirm", "Compare a higher budget", revision, "nowy scenariusz", "confirm"]
                if confirm_new_search:
                    inputs.extend((second, "potwierdź"))
                inputs.append(EOFError())
                output = StringIO()
                agent = create_proposal_agent(FunctionModel(propose))
                analyse = create_analysis_agent(FunctionModel(lambda messages, info: next(analyses)))
                with patch("builtins.input", side_effect=inputs), redirect_stdout(output):
                    run_proposal_session(agent, OPTIONS, AnalysisSession(run=analyse.run_sync, search=search))

                _, reset, new_scenario = output.getvalue().partition("Rozpoczęto nowy scenariusz.")
                self.assertTrue(reset)
                self.assertIn("Brak propozycji do zatwierdzenia.", new_scenario)
                self.assertNotIn("715,000", new_scenario)
                self.assertNotIn("715 000", new_scenario)
                self.assertNotIn("Wariant 1", new_scenario)
                self.assertNotIn("Scenario 1", new_scenario)
                if confirm_new_search:
                    self.assertEqual(prompts[-1], [second])
                    self.assertEqual(searched, [CRITERIA, WITH_BUDGET.criteria, second_criteria])
                    self.assertEqual(new_scenario.count("Raport końcowy"), 1)
                    self.assertIn("610 000", new_scenario.partition("Raport końcowy")[2])
                else:
                    self.assertEqual(searched, [CRITERIA, WITH_BUDGET.criteria])
                    self.assertNotIn("Raport końcowy", new_scenario)
                    self.assertTrue(new_scenario.endswith("Brak zatwierdzonego wyszukiwania do podsumowania.\n"))

    def _exercise_cli(self, failure):
        searches = []

        def search(criteria):
            searches.append(criteria)
            return search_result(criteria)

        def propose(messages, info):
            return ModelResponse(parts=[ToolCallPart("propose_criteria", CRITERIA.model_dump_json())])

        analysis_responses = iter([
            ModelResponse(parts=[
                call("compare_scenario", budget_delta_pln=50000),
                call("compare_scenario", remove_requirements=[PARKING.model_dump(mode="json")],
                     add_preferences=[PARKING.model_dump(mode="json")]),
            ]),
            ModelResponse(parts=[call("finish_analysis")]),
        ])
        analysis_agent = create_analysis_agent(FunctionModel(lambda messages, info: next(analysis_responses)))
        output, errors = StringIO(), StringIO()
        reports = []

        def report(messages, info):
            self.assertIn("Historical listings", output.getvalue())
            data = json.loads(info.instructions.split("Computed report evidence\n", 1)[1])
            reports.append(data)
            if not data["scenarios"]:
                if failure is not None:
                    raise failure
                return ModelResponse(parts=[call("report_highlights", notes=[preference_note(observation_id=999)])])
            return ModelResponse(parts=[call("report_highlights", notes=[{
                "kind": "scenario", "section": 2, "change": "added", "observation_id": 4
            }])])

        session = AnalysisSession(run=analysis_agent.run_sync, search=search)
        inputs = iter(["Warsaw, June 2024", "confirm", "Compare a higher budget and optional parking.", "quit"])
        search_counts = []

        def read(prompt):
            search_counts.append(len(searches))
            return next(inputs)

        with patch("builtins.input", side_effect=read), redirect_stdout(output), redirect_stderr(errors):
            run_proposal_session(create_proposal_agent(FunctionModel(propose)), OPTIONS, session,
                                 reporter=create_reporting_agent(FunctionModel(report)))

        self.assertEqual(search_counts, [0, 0, 1, 3])
        self.assertEqual(searches, [CRITERIA, WITH_BUDGET.criteria, WITH_OPTIONAL_PARKING.criteria])
        self.assertEqual(len(reports), 3 if failure is None else 2)
        self.assertEqual(reports[-1]["confirmed_criteria"], CRITERIA.model_dump(mode="json"))
        self.assertEqual([section["section"] for section in reports[-1]["sections"]], [1, 2])
        transcript, heading, final_report = output.getvalue().partition("\nFinal report\n")
        self.assertEqual(heading, "\nFinal report\n")
        self.assertEqual(transcript.count("Historical listings"), 3)
        self.assertEqual(final_report.count("Historical listings"), 2)
        self.assertNotIn("#999", transcript)
        self.assertIn("Scenario 2: New offer on the shortlist (warszawa · 610,000 PLN · 54 m² · 2 rooms)", final_report)
        self.assertTrue(transcript.endswith(final_report))
        self.assertEqual(errors.getvalue().count("Report explanations are unavailable."), 1)
        self.assertNotIn("private error detail", errors.getvalue())

    def test_cli_skips_explanations_when_no_offers_match(self):
        def propose(messages, info):
            return ModelResponse(parts=[ToolCallPart("propose_criteria", CRITERIA.model_dump_json())])

        def must_not_run(messages, info):
            self.fail("An empty baseline needs no generated highlights.")

        for close in ("exit", EOFError(), KeyboardInterrupt()):
            with self.subTest(close=close):
                session = AnalysisSession(
                    run=must_not_run,
                    search=lambda criteria: SearchResult(criteria=criteria, match_count=0, shortlist=()),
                )
                output = StringIO()
                with patch("builtins.input", side_effect=["Warsaw", "confirm", close]), redirect_stdout(output):
                    run_proposal_session(create_proposal_agent(FunctionModel(propose)), OPTIONS, session,
                                         reporter=create_reporting_agent(FunctionModel(must_not_run)))
                self.assertIn("Final report\nHistorical listings", output.getvalue())
                self.assertTrue(output.getvalue().endswith("No matching listings.\n"))

    def test_cli_exits_with_an_explanation_when_criteria_were_never_confirmed(self):
        def propose(messages, info):
            return ModelResponse(parts=[ToolCallPart("propose_criteria", CRITERIA.model_dump_json())])

        def must_not_run(*args):
            self.fail("An unconfirmed search cannot produce a report.")

        output = StringIO()
        session = AnalysisSession(run=must_not_run, search=must_not_run)
        with patch("builtins.input", side_effect=["Warsaw", "exit"]), redirect_stdout(output):
            run_proposal_session(create_proposal_agent(FunctionModel(propose)), OPTIONS, session,
                                 reporter=create_reporting_agent(FunctionModel(must_not_run)))

        self.assertIn("Proposed search criteria", output.getvalue())
        self.assertTrue(output.getvalue().endswith("No confirmed search to report.\n"))
