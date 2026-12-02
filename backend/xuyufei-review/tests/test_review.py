from __future__ import annotations

import asyncio
import inspect
import json
import unittest
from copy import deepcopy
from pathlib import Path

from review import (
    check,
    clear_confirmed_wardrobe_loader,
    configure_confirmed_wardrobe_loader,
)


class ReviewCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_path = Path(__file__).parents[1] / "docs" / "contracts" / "review-check" / "review-check.v1.json"
        cls.fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

    def setUp(self):
        self.calls: list[str] = []

        async def load_confirmed(user_id: str):
            self.calls.append(user_id)
            return self.fixture["confirmed_wardrobe_by_user"].get(user_id, [])

        configure_confirmed_wardrobe_loader(load_confirmed)

    def tearDown(self):
        clear_confirmed_wardrobe_loader()

    def run_check(self, case_name: str):
        case = self.fixture["cases"][case_name]
        return asyncio.run(check(**case["input"])), case

    def test_public_signature_is_the_four_argument_contract(self):
        self.assertEqual(list(inspect.signature(check).parameters), ["user_id", "draft", "weather", "profile"])

    def test_a_passes_and_queries_the_user_scoped_confirmed_wardrobe(self):
        result, case = self.run_check("A_pass")
        self.assertEqual(result.model_dump(mode="json"), case["expected"])
        self.assertEqual(self.calls, ["u_fx_review"])

    def test_b_rejects_only_the_missing_garment(self):
        result, case = self.run_check("B_reject")
        self.assertEqual(result.model_dump(mode="json"), case["expected"])

    def test_single_string_style_tags_are_accepted(self):
        case = deepcopy(self.fixture["cases"]["A_pass"])
        for garment in self.fixture["confirmed_wardrobe_by_user"]["u_fx_review"]:
            garment["tags"]["style_tags"] = "minimal"
        try:
            result = asyncio.run(check(**case["input"]))
        finally:
            self.fixture["confirmed_wardrobe_by_user"]["u_fx_review"][0]["tags"]["style_tags"] = ["minimal"]
            self.fixture["confirmed_wardrobe_by_user"]["u_fx_review"][1]["tags"]["style_tags"] = ["minimal"]
            self.fixture["confirmed_wardrobe_by_user"]["u_fx_review"][2]["tags"]["style_tags"] = ["minimal"]
        self.assertEqual(result.model_dump(mode="json"), {"passed": True, "issues": []})

    def test_b_repairing_the_one_id_reaches_the_pass_result(self):
        case = deepcopy(self.fixture["cases"]["B_reject"])
        case["input"]["draft"]["outfits"][0]["garment_ids"][2] = "g_fx_shoes"
        result = asyncio.run(check(**case["input"]))
        self.assertEqual(result.model_dump(mode="json"), self.fixture["cases"]["A_pass"]["expected"])
    def test_explicit_avoid_tag_is_reported_on_the_matching_garment(self):
        case = deepcopy(self.fixture["cases"]["A_pass"])
        case["input"]["profile"]["explicit"]["avoid_tags"] = ["blue"]
        result = asyncio.run(check(**case["input"]))
        self.assertFalse(result.passed)
        self.assertEqual([issue.garment_id for issue in result.issues], ["g_fx_top"])
        self.assertIn("blue", result.issues[0].reason)

    def test_hot_weather_conflict_is_reported_without_rejecting_missing_facts(self):
        case = deepcopy(self.fixture["cases"]["A_pass"])
        case["input"]["weather"]["apparent_temp_c"] = 30
        self.fixture["confirmed_wardrobe_by_user"]["u_fx_review"][0]["tags"]["warmth"] = "warm"
        try:
            result = asyncio.run(check(**case["input"]))
        finally:
            self.fixture["confirmed_wardrobe_by_user"]["u_fx_review"][0]["tags"]["warmth"] = "light"
        self.assertFalse(result.passed)
        self.assertEqual([issue.garment_id for issue in result.issues], ["g_fx_top"])
        self.assertIn("晴热", result.issues[0].reason)


if __name__ == "__main__":
    unittest.main()
