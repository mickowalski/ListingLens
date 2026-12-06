import json
import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from listinglens.analysis_agent import AnalysisDependencies, create_analysis_agent
from listinglens.catalogue.search import SearchResult
from listinglens.cli import AnalysisSession, run_proposal_session
from listinglens.preferences import Criterion, Operator, SearchCriteria, SearchOptions, SortOrder
from listinglens.proposal_agent import create_proposal_agent


JUNE = date(2024, 6, 1)
BUDGET = Criterion(field="price_pln", operator="max", value=700000)
PARKING = Criterion(field="has_parking_space", operator="eq", value=True)
BASELINE = SearchCriteria(observation_month=JUNE, cities=("warszawa",), hard_requirements=(BUDGET, PARKING))
OPTIONS: SearchOptions = {
    "cities_by_month": {"2024-06-01": ["warszawa"]},
    "fields": {
        "price_pln": {"kind": "integer", "unit": "PLN", "operators": tuple(Operator), "labels": None},
        "has_parking_space": {"kind": "boolean", "unit": None, "operators": (Operator.EQ,), "labels": None},
    },
    "default_limit": 10,
    "max_limit": 100,
}


def call(name, **args):
    return ToolCallPart(name, json.dumps(args))


class AnalysisAgentTests(unittest.TestCase):
    def test_out_of_scope_tool_arguments_are_retried_without_searching(self):
        searches = []
        baseline = SearchResult(criteria=BASELINE, match_count=2, shortlist=())

        def search(criteria):
            searches.append(criteria)
            return SearchResult(criteria=criteria, match_count=4, shortlist=())

        responses = iter([
            call("compare_scenario", cities=["lodz"], budget_delta_pln=50000),
            call("compare_scenario", budget_delta_pln=50000),
            call("finish_analysis"),
        ])

        def respond(messages, info):
            if searches:
                returned = next(part for part in messages[-1].parts if isinstance(part, ToolReturnPart))
                self.assertEqual(returned.content["match_delta"], 2)
            return ModelResponse(parts=[next(responses)])

        deps = AnalysisDependencies(options=OPTIONS, baseline=baseline, search=search)
        create_analysis_agent(FunctionModel(respond)).run_sync("What if I add PLN 50,000?", deps=deps)

        self.assertEqual(len(searches), 1)
        self.assertEqual(searches[0].cities, BASELINE.cities)
        self.assertEqual(searches[0].observation_month, JUNE)
        self.assertEqual(searches[0].hard_requirements[0].value, Decimal(750000))
        self.assertEqual(deps.comparisons[0].baseline.criteria, BASELINE)

    def test_cli_compares_two_alternatives_and_requires_confirmation_for_new_baseline(self):
        searches = []
        area = SortOrder(field="square_meters", direction="desc")
        school = SortOrder(field="school_distance_km", direction="asc")
        initial = BASELINE.model_copy(update={"sort": (area, school)})
        proposal_options = iter((initial, initial.model_copy(update={"hard_requirements": (BUDGET,)})))
        parking = PARKING.model_dump(mode="json")
        responses = iter([
            ModelResponse(parts=[
                call("compare_scenario", budget_delta_pln=50000),
                call("compare_scenario", remove_requirements=[parking], add_preferences=[parking],
                     sort=[key.model_dump(mode="json") for key in (school, area)]),
            ]),
            ModelResponse(parts=[call("finish_analysis")]),
            ModelResponse(parts=[call("revise_baseline", request="Remove the parking requirement for the rest of the session.")]),
        ])

        def propose(messages, info):
            return ModelResponse(parts=[ToolCallPart("propose_criteria", next(proposal_options).model_dump_json())])

        def analyse(messages, info):
            return next(responses)

        def search(criteria):
            searches.append(criteria)
            return SearchResult(criteria=criteria, match_count=len(searches), shortlist=())

        inputs = iter([
            "Warsaw, June 2024, up to PLN 700,000, parking required. Sort by largest area, then closest to a school.",
            "confirm",
            "Compare a higher budget and a scenario with optional parking sorted by school distance, then largest area.",
            "Remove the parking requirement for the rest of the session.",
            "confirm",
            "quit",
        ])
        search_counts = []

        def read(prompt):
            search_counts.append(len(searches))
            return next(inputs)

        agent = create_proposal_agent(FunctionModel(propose))
        analysis_agent = create_analysis_agent(FunctionModel(analyse))
        analysis = AnalysisSession(run=analysis_agent.run_sync, search=search)
        output = StringIO()
        with patch("builtins.input", side_effect=read), redirect_stdout(output):
            run_proposal_session(agent, OPTIONS, analysis)

        self.assertEqual(search_counts, [0, 0, 1, 3, 3, 4])
        self.assertEqual(searches[0], initial)
        self.assertEqual([criteria.sort for criteria in searches], [(area, school), (area, school), (school, area), (area, school)])
        self.assertIn(PARKING, searches[1].hard_requirements)
        self.assertEqual(searches[2].hard_requirements, (BUDGET,))
        self.assertEqual(searches[2].preferences, (PARKING,))
        self.assertEqual(searches[3].preferences, ())
        self.assertIn("Matches compared with confirmed search: +1", output.getvalue())
        self.assertIn("Matches compared with confirmed search: +2", output.getvalue())
        self.assertIn("Sort order  area (descending), then school distance (ascending)", output.getvalue())
        self.assertIn("Previous sort order  area (descending), then school distance (ascending)", output.getvalue())
        self.assertIn(
            "Sort order  preferences matched (descending), then school distance (ascending), then area (descending)",
            output.getvalue(),
        )

    def test_cli_waits_for_clarified_intent_before_comparing_or_revising(self):
        request = "Raise the budget by PLN 50,000."
        question = "Should I compare a higher budget or change the budget for the rest of the session?"
        revision_request = "Set the budget ceiling to PLN 750,000 for the rest of the session."
        start = "Warsaw, June 2024, up to PLN 700,000, parking required."
        replies = ("Just compare.", "For the rest of the session.")
        revised = BASELINE.model_copy(update={
            "hard_requirements": (Criterion(field="price_pln", operator="max", value=750000), PARKING),
        })
        proposals = iter((BASELINE, revised))
        proposal_requests = []
        responses = iter([
            call("ask_clarification", question=question),
            call("compare_scenario", budget_delta_pln=50000),
            call("finish_analysis"),
            call("ask_clarification", question=question),
            call("revise_baseline", request=revision_request),
        ])

        def propose(messages, info):
            proposal_requests.extend(part.content for part in messages[-1].parts if isinstance(part, UserPromptPart))
            return ModelResponse(parts=[ToolCallPart("propose_criteria", next(proposals).model_dump_json())])

        def analyse(messages, info):
            prompts = [part.content for message in messages for part in message.parts if isinstance(part, UserPromptPart)]
            if prompts[-1] in replies:
                self.assertEqual(prompts[-2], request)
            return ModelResponse(parts=[next(responses)])

        searches = []

        def search(criteria):
            searches.append(criteria)
            return SearchResult(criteria=criteria, match_count=len(searches), shortlist=())

        inputs = iter((start, "confirm", request, replies[0], request, replies[1], "confirm", "exit"))
        search_counts = []

        def read(prompt):
            search_counts.append(len(searches))
            return next(inputs)

        agent = create_proposal_agent(FunctionModel(propose))
        analysis = AnalysisSession(run=create_analysis_agent(FunctionModel(analyse)).run_sync, search=search)
        output = StringIO()
        with patch("builtins.input", side_effect=read), redirect_stdout(output):
            run_proposal_session(agent, OPTIONS, analysis)

        self.assertEqual(output.getvalue().count(question), 2)
        self.assertEqual(search_counts, [0, 0, 1, 1, 2, 2, 2, 3])
        self.assertEqual(searches, [BASELINE, revised, revised])
        self.assertEqual(proposal_requests, [start, revision_request])

    def test_cli_sessions_do_not_share_comparison_history(self):
        question = "Which city and month should I use for the new search?"
        proposals = iter([
            ToolCallPart("propose_criteria", BASELINE.model_dump_json()),
            call("ask_clarification", question=question),
        ])
        responses = iter([
            call("compare_scenario", budget_delta_pln=50000),
            call("finish_analysis"),
        ])

        def analyse(messages, info):
            response = next(responses, None)
            self.assertIsNotNone(response, "A new search must be confirmed before running comparisons.")
            return ModelResponse(parts=[response])

        agent = create_proposal_agent(FunctionModel(lambda messages, info: ModelResponse(parts=[next(proposals)])))
        analysis_agent = create_analysis_agent(FunctionModel(analyse))
        analysis = AnalysisSession(
            run=analysis_agent.run_sync,
            search=lambda criteria: SearchResult(criteria=criteria, match_count=1, shortlist=()),
        )
        first, second = StringIO(), StringIO()
        first_inputs = ["Warsaw, June 2024", "confirm", "Compare a budget PLN 50,000 higher.", "exit"]
        second_inputs = ["Show the previous scenario.", "confirm", "exit"]
        with patch("builtins.input", side_effect=first_inputs), redirect_stdout(first):
            run_proposal_session(agent, OPTIONS, analysis)
        with patch("builtins.input", side_effect=second_inputs), redirect_stdout(second):
            run_proposal_session(agent, OPTIONS, analysis)

        self.assertIn("Final report\nScenario 1", first.getvalue())
        self.assertIn(question, second.getvalue())
        self.assertIn("No confirmed search to report.", second.getvalue())
        self.assertNotIn("Scenario 1", second.getvalue())
