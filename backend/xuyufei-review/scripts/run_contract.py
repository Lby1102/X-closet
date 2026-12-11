"""Executable A/B contract check for the local synthetic fixture."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from review import check, configure_confirmed_wardrobe_loader  # noqa: E402


async def main() -> int:
    fixture_path = ROOT / "docs" / "contracts" / "review-check" / "review-check.v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    wardrobe = fixture["confirmed_wardrobe_by_user"]

    async def load_confirmed(user_id: str):
        return wardrobe.get(user_id, [])

    configure_confirmed_wardrobe_loader(load_confirmed)
    all_match = True
    for name, case in fixture["cases"].items():
        actual = (await check(**case["input"])).model_dump(mode="json")
        expected = case["expected"]
        matches = actual == expected
        all_match = all_match and matches
        print(json.dumps({"case": name, "actual": actual, "expected": expected, "matches": matches}, ensure_ascii=False))
    return 0 if all_match else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
