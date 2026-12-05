"""模糊搜索规则单测：与前端 src/fuzzy.ts 保持一致。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = str(ROOT / "backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.fuzzy import fuzzy_match  # noqa: E402


class FuzzyMatchTest(unittest.TestCase):
    def test_contains(self):
        self.assertTrue(fuzzy_match("弘扬", "弘扬小区菜鸟驿站"))
        self.assertTrue(fuzzy_match("弘扬", "菜鸟驿站（弘扬店）"))

    def test_normalize(self):
        self.assertTrue(fuzzy_match("弘 扬", "菜鸟驿站-弘 扬小区店"))
        self.assertTrue(fuzzy_match("5-2-301", "5 2 301"))
        self.assertTrue(fuzzy_match("ｊｄ１２３", "JD123"))

    def test_tokens_any_order(self):
        self.assertTrue(fuzzy_match("弘扬 菜鸟", "菜鸟驿站(弘扬店)"))

    def test_subsequence(self):
        self.assertTrue(fuzzy_match("弘菜", "弘扬小区菜鸟驿站"))

    def test_not_matched(self):
        self.assertFalse(fuzzy_match("弘扬", "幸福小区菜鸟驿站"))
        self.assertFalse(fuzzy_match("弘", "幸福小区"))

    def test_empty_query(self):
        self.assertTrue(fuzzy_match("", "任意内容"))


if __name__ == "__main__":
    unittest.main()
