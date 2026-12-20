#!/usr/bin/env python3
"""`pixi run slots` 的判定逻辑单测（不碰网络、不碰 docker）。

要守住的一条：`--max-context` 是**每槽**的上下文，`--parallel 4` 不会把它切成 32768。
所以 4 路 × 128K 的期望是「4 个 slot、每槽 131072」，写成 4 × 32768 就是错的。
"""

from __future__ import annotations

import os
import unittest

import slots


class ParseContextTest(unittest.TestCase):
    def test_units(self) -> None:
        self.assertEqual(slots.parse_context("128k"), 131072)
        self.assertEqual(slots.parse_context("128K"), 131072)
        self.assertEqual(slots.parse_context("32k"), 32768)
        self.assertEqual(slots.parse_context("131072"), 131072)
        self.assertEqual(slots.parse_context("1m"), 1048576)

    def test_empty_means_no_expectation(self) -> None:
        self.assertIsNone(slots.parse_context(""))
        self.assertIsNone(slots.parse_context("auto"))

    def test_garbage_is_no_expectation(self) -> None:
        self.assertIsNone(slots.parse_context("128kk"))


class ProblemsTest(unittest.TestCase):
    def slots(self, count: int, ctx: int) -> list[dict]:
        return [{"id": i, "n_ctx": ctx, "is_processing": False} for i in range(count)]

    def test_four_slots_of_131072_pass(self) -> None:
        self.assertEqual(slots.problems(self.slots(4, 131072), 4, 131072), [])

    def test_two_slots_of_131072_is_not_four(self) -> None:
        found = slots.problems(self.slots(2, 131072), 4, 131072)
        self.assertTrue(any("slot 数" in line for line in found), found)

    def test_split_context_is_reported(self) -> None:
        # 旧引擎的 -c 被 N 等分时会是 32768：这里必须报出来，不能当成「4 路 × 128K」
        found = slots.problems(self.slots(4, 32768), 4, 131072)
        self.assertTrue(any("n_ctx" in line for line in found), found)

    def test_unloaded_engine_is_explained(self) -> None:
        found = slots.problems([], 4, 131072)
        self.assertEqual(len(found), 1)
        self.assertIn("pixi run smoke", found[0])

    def test_no_expectation_only_reports_emptiness(self) -> None:
        self.assertEqual(slots.problems(self.slots(3, 65536), None, None), [])


class SlotReportTest(unittest.TestCase):
    def test_skips_non_dict_entries(self) -> None:
        self.assertEqual(slots.slot_report([{"id": 0, "n_ctx": 1024}, "x", None]), [(0, 1024)])

    def test_missing_n_ctx_counts_as_zero(self) -> None:
        self.assertEqual(slots.slot_report([{"id": 1}]), [(1, 0)])


if __name__ == "__main__":
    os.environ.pop("STRATA_NO_DOCKER_KEY", None)
    unittest.main(verbosity=2)
