from __future__ import annotations

import asyncio
import unittest

from review.wardrobe import (
    clear_confirmed_wardrobe_loader,
    configure_confirmed_wardrobe_loader,
    load_confirmed_wardrobe,
    using_confirmed_wardrobe_loader,
)


def loader_for(source: str):
    def load(user_id: str):
        return [{"garment_id": source, "user_id": user_id}]

    return load


class WardrobeContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configure_confirmed_wardrobe_loader(loader_for("startup"))

    def tearDown(self):
        clear_confirmed_wardrobe_loader()

    async def test_overlapping_tasks_keep_their_own_wardrobe_and_startup_default(self):
        # A exits while B is still bound: process-global save/restore corrupts both.
        a_bound = asyncio.Event()
        b_bound = asyncio.Event()
        parent_checked = asyncio.Event()
        a_finished = asyncio.Event()

        async def first():
            try:
                with using_confirmed_wardrobe_loader(loader_for("closet_a")):
                    a_bound.set()
                    await asyncio.wait_for(b_bound.wait(), 3)
                    await asyncio.wait_for(parent_checked.wait(), 3)
                    return await load_confirmed_wardrobe("user_a")
            finally:
                a_finished.set()

        async def second():
            await asyncio.wait_for(a_bound.wait(), 3)
            with using_confirmed_wardrobe_loader(loader_for("closet_b")):
                b_bound.set()
                await asyncio.wait_for(a_finished.wait(), 3)
                return await load_confirmed_wardrobe("user_b")

        tasks = [asyncio.create_task(first()), asyncio.create_task(second())]
        try:
            await asyncio.wait_for(b_bound.wait(), 3)
            parent = await load_confirmed_wardrobe("parent")
        finally:
            parent_checked.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)

        self.assertEqual(results, [
            [{"garment_id": "closet_a", "user_id": "user_a"}],
            [{"garment_id": "closet_b", "user_id": "user_b"}],
        ])
        self.assertEqual(parent, [{"garment_id": "startup", "user_id": "parent"}])
        self.assertEqual(
            await load_confirmed_wardrobe("after"),
            [{"garment_id": "startup", "user_id": "after"}],
        )

    async def test_nested_scope_restores_outer_binding_after_exception(self):
        async def inner_loader(user_id: str):
            return [{"garment_id": "inner", "user_id": user_id}]

        with using_confirmed_wardrobe_loader(loader_for("outer")):
            with self.assertRaisesRegex(ValueError, "request failed"):
                with using_confirmed_wardrobe_loader(inner_loader):
                    self.assertEqual(
                        await load_confirmed_wardrobe("u"),
                        [{"garment_id": "inner", "user_id": "u"}],
                    )
                    raise ValueError("request failed")
            self.assertEqual(
                await load_confirmed_wardrobe("u"),
                [{"garment_id": "outer", "user_id": "u"}],
            )
        self.assertEqual(
            await load_confirmed_wardrobe("u"),
            [{"garment_id": "startup", "user_id": "u"}],
        )
        clear_confirmed_wardrobe_loader()
        with self.assertRaisesRegex(RuntimeError, "No confirmed-wardrobe loader"):
            await load_confirmed_wardrobe("u")

    async def test_cancelled_child_does_not_replace_parent_binding(self):
        child_bound = asyncio.Event()
        never_released = asyncio.Event()

        async def child():
            with using_confirmed_wardrobe_loader(loader_for("child")):
                child_bound.set()
                await never_released.wait()

        with using_confirmed_wardrobe_loader(loader_for("parent")):
            task = asyncio.create_task(child())
            try:
                await asyncio.wait_for(child_bound.wait(), 3)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(
                await load_confirmed_wardrobe("u"),
                [{"garment_id": "parent", "user_id": "u"}],
            )


if __name__ == "__main__":
    unittest.main()
