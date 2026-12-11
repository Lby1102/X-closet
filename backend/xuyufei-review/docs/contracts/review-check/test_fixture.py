"""Check the two contract examples and their expected relationship."""

import json
import unittest
from copy import deepcopy
from pathlib import Path


class ReviewFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name("review-check.v1.json")
        cls.fixture = json.loads(path.read_text(encoding="utf-8"))
        cls.a = cls.fixture["cases"]["A_pass"]
        cls.b = cls.fixture["cases"]["B_reject"]

    def test_internal_call_and_result_shapes(self):
        for case in (self.a, self.b):
            args, result = case["input"], case["expected"]
            self.assertEqual(set(args), {"user_id", "draft", "weather", "profile"})
            self.assertEqual(set(args["draft"]), {"outfits"})
            self.assertEqual(len(args["draft"]["outfits"]), 1)
            self.assertEqual(set(args["draft"]["outfits"][0]), {"garment_ids", "reason"})
            self.assertEqual(set(args["weather"]), {"apparent_temp_c", "rain_probability", "wind_kph", "fetched_at"})
            self.assertEqual(set(args["profile"]), {"explicit", "learned_weights", "inspiration_image_urls", "version"})
            self.assertEqual(set(args["profile"]["explicit"]), {"liked_styles", "avoid_tags"})
            self.assertEqual(set(result), {"passed", "issues"})

    def test_a_uses_only_confirmed_items(self):
        args = self.a["input"]
        closet = self.fixture["confirmed_wardrobe_by_user"][args["user_id"]]
        by_id = {item["garment_id"]: item["tags"] for item in closet}
        ids = args["draft"]["outfits"][0]["garment_ids"]
        self.assertTrue(set(ids).issubset(by_id))
        tags = [by_id[g] for g in ids]
        self.assertCountEqual([tag["category"] for tag in tags], ["top", "bottom", "shoes"])
        # Facts of this fixture only, not general weather or preference rules.
        self.assertEqual((args["weather"]["apparent_temp_c"], args["weather"]["rain_probability"]), (26, 0))
        self.assertEqual(args["profile"]["explicit"]["avoid_tags"], ["plaid"])
        self.assertTrue(all((tag["warmth"], tag["pattern"]) == ("light", "solid") for tag in tags))
        self.assertEqual(self.a["expected"]["issues"], [])
        self.assertIs(self.a["expected"]["passed"], True)

    def test_restoring_one_id_reproduces_all_of_a(self):
        restored = deepcopy(self.b["input"])
        ids = restored["draft"]["outfits"][0]["garment_ids"]
        self.assertEqual(ids[2], "g_fx_missing")
        ids[2] = "g_fx_shoes"
        self.assertEqual(restored, self.a["input"])

    def test_b_issue_identifies_the_only_missing_item(self):
        args = self.b["input"]
        closet = self.fixture["confirmed_wardrobe_by_user"][args["user_id"]]
        confirmed = {item["garment_id"] for item in closet}
        missing = [g for g in args["draft"]["outfits"][0]["garment_ids"] if g not in confirmed]
        self.assertEqual(missing, ["g_fx_missing"])
        self.assertIs(self.b["expected"]["passed"], False)
        issues = self.b["expected"]["issues"]
        self.assertEqual([issue["garment_id"] for issue in issues], missing)
        self.assertEqual(set(issues[0]), {"garment_id", "reason"})
        self.assertTrue(issues[0]["reason"].strip())


if __name__ == "__main__":
    unittest.main()
