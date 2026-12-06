import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from listinglens.cli import run_proposal_session
from listinglens.preferences import Operator, SearchOptions
from listinglens.proposal_agent import Clarification, create_proposal_agent


OPTIONS: SearchOptions = {
    "cities_by_month": {"2024-06-01": ["lodz", "warszawa"]},
    "fields": {
        "price_pln": {"kind": "integer", "unit": "PLN", "operators": tuple(Operator), "labels": None},
        "has_balcony": {"kind": "boolean", "unit": None, "operators": (Operator.EQ,), "labels": None},
    },
    "default_limit": 10,
    "max_limit": 100,
}


def proposal(*, city="Łódź", budget=700000):
    return ModelResponse(parts=[ToolCallPart("propose_criteria", json.dumps({
        "observation_month": "2024-06-01",
        "cities": [city],
        "hard_requirements": [{"field": "price_pln", "operator": "max", "value": budget}],
        "preferences": [{"field": "has_balcony", "operator": "eq", "value": True}],
    }))])


def clarification(question):
    return ModelResponse(parts=[ToolCallPart("ask_clarification", json.dumps({"question": question}))])


class ProposalAgentTests(unittest.TestCase):
    def test_retries_out_of_catalogue_cities_as_a_clarification(self):
        def respond(messages, info):
            self.assertIn('"2024-06-01": ["lodz", "warszawa"]', info.instructions)
            self.assertEqual(info.function_tools, [])
            if isinstance(messages[-1].parts[0], UserPromptPart):
                return proposal(city="Zakopane")
            retry = messages[-1].parts[0]
            self.assertIsInstance(retry, ToolReturnPart)
            self.assertIn("Outside the catalogue: Zakopane", retry.content)
            return clarification("Czy zamiast tego wybierasz Łódź lub Warszawę?")

        result = create_proposal_agent(FunctionModel(respond)).run_sync("Szukam w Zakopanem", deps=OPTIONS)

        self.assertIsInstance(result.output, Clarification)
        self.assertEqual(result.output.question, "Czy zamiast tego wybierasz Łódź lub Warszawę?")

    def test_rejects_malformed_structured_output_after_bounded_retries(self):
        def respond(messages, info):
            return proposal(budget=True)

        agent = create_proposal_agent(FunctionModel(respond))
        with self.assertRaises(UnexpectedModelBehavior):
            agent.run_sync("W Łodzi z czerwca 2024 do 700 000 zł", deps=OPTIONS)

    def test_canonicalizes_valid_criteria(self):
        def respond(messages, info):
            return proposal()

        result = create_proposal_agent(FunctionModel(respond)).run_sync("Szukam w Łodzi", deps=OPTIONS)

        self.assertEqual(result.output.cities, ("lodz",))
        self.assertEqual(result.output.hard_requirements[0].value, Decimal(700000))
        self.assertIs(result.output.preferences[0].value, True)


class ProposalSessionTests(unittest.TestCase):
    def test_clarifies_revises_and_confirms_only_the_latest_valid_draft(self):
        output, errors = StringIO(), StringIO()
        responses = iter([
            clarification("Który miesiąc wybrać?"),
            proposal(),
            ModelHTTPError(401, "test-model", {"detail": "private provider response"}),
            proposal(budget=750000),
            proposal(budget=800000),
        ])
        requests = []

        def respond(messages, info):
            buyer_messages = [
                part.content for message in messages for part in message.parts if isinstance(part, UserPromptPart)
            ]
            requests.append((buyer_messages, info.instructions))
            response = next(responses)
            if isinstance(response, ModelHTTPError):
                raise response
            return response

        inputs = [
            "Szukam w Łodzi", "confirm", "Czerwiec 2024", "Zmień budżet", "confirm",
            "Do 750 000 zł", "potwierdź", "Do 800 000 zł", "quit",
        ]
        agent = create_proposal_agent(FunctionModel(respond))
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output), redirect_stderr(errors):
            run_proposal_session(agent, OPTIONS)

        transcript = output.getvalue()
        self.assertIn("Który miesiąc wybrać?", transcript)
        self.assertEqual(transcript.count("There is no proposal ready to confirm."), 2)
        self.assertEqual(transcript.count("Criteria confirmed for this session."), 1)
        self.assertIn("Cities  lodz", transcript)
        self.assertIn("price ≤ 750000 PLN", transcript)
        self.assertIn("has balcony = true", transcript)
        self.assertIn("Model access was denied", errors.getvalue())
        self.assertNotIn("private provider response", errors.getvalue())
        self.assertEqual(requests[1][0], ["Szukam w Łodzi", "Czerwiec 2024"])
        self.assertIn('"value":"750000"', requests[-1][1])
