"""采集器人工协助 - 滑块拖动执行逻辑测试。

京东 aq.jd.com 的拼图滑块需要真人式拖动（按下→分步移动→松开）。
这里用假的 Playwright page 记录鼠标事件，验证：
- 起点/终点准确落到用户拖动的位置；
- 移动是多步而非瞬移（至少 8 步）；
- 结束时一定 mouse.up，异常也会松开，不会卡住鼠标。
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "hub"))

# hub/run_scrapers.py 顶部会 import playwright；本地测试环境可能没装，注入桩模块。
if "playwright" not in sys.modules:
    pw = types.ModuleType("playwright")
    sync = types.ModuleType("playwright.sync_api")
    sync.sync_playwright = lambda: None
    sync.BrowserContext = type("BrowserContext", (), {})
    sync.Page = type("Page", (), {})
    sync.TimeoutError = type("TimeoutError", (Exception,), {})
    sync.Error = type("Error", (Exception,), {})
    pw.sync_api = sync
    sys.modules.setdefault("playwright", pw)
    sys.modules.setdefault("playwright.sync_api", sync)

from run_scrapers import _ASSIST_KINDS, _assist_drag, _assist_act  # noqa: E402


class FakeMouse:
    def __init__(self):
        self.events = []

    def move(self, x, y):
        self.events.append(("move", round(x, 1), round(y, 1)))

    def down(self):
        self.events.append(("down",))

    def up(self):
        self.events.append(("up",))


class FakePage:
    def __init__(self, fail_on_step=0):
        self.mouse = FakeMouse()
        self.fail_on_step = fail_on_step
        self.waits = []

    def wait_for_timeout(self, ms):
        self.waits.append(ms)
        if self.fail_on_step and len(self.mouse.events) >= self.fail_on_step:
            raise RuntimeError("模拟页面中断")


class AssistDragTests(unittest.TestCase):
    def test_drag_kind_is_allowed(self):
        self.assertIn("drag", _ASSIST_KINDS)

    def test_drag_moves_in_steps_and_releases(self):
        page = FakePage()
        _assist_drag(page, {"x": 100, "y": 300, "x2": 260, "y2": 300, "ms": 800})
        ev = page.mouse.events
        self.assertEqual(ev[0], ("move", 100, 300))
        self.assertEqual(ev[1], ("down",))
        self.assertEqual(ev[-1], ("up",))
        moves = [e for e in ev if e[0] == "move"][1:]  # 去掉起点
        self.assertGreaterEqual(len(moves), 8, "必须分步移动，不能瞬移")
        # 终点必须精准落到目标位置（抖动只加在中间步骤）
        self.assertEqual(moves[-1], ("move", 260.0, 300.0))

    def test_drag_releases_even_on_error(self):
        page = FakePage(fail_on_step=5)
        with self.assertRaises(RuntimeError):
            _assist_drag(page, {"x": 0, "y": 0, "x2": 200, "y2": 0, "ms": 500})
        self.assertEqual(page.mouse.events[-1], ("up",), "异常也必须松开鼠标")

    def test_assist_act_accepts_drag_and_coerces_coords(self):
        import run_scrapers as rs
        orig = dict(rs._ASSIST_SESSIONS)
        rs._ASSIST_SESSIONS.clear()
        try:
            out = rs._assist_act("u_jd", {
                "kind": "drag", "x": "100.5", "y": 200,
                "x2": 260, "y2": "300", "ms": 850,
            })
            self.assertTrue(out["ok"])
            act = rs._ASSIST_SESSIONS["u_jd"]["actions"][0]
            self.assertEqual(act["x"], 100.5)
            self.assertEqual(act["y2"], 300.0)
            self.assertEqual(act["ms"], 850.0)
            self.assertEqual(act["kind"], "drag")
        finally:
            rs._ASSIST_SESSIONS.clear()
            rs._ASSIST_SESSIONS.update(orig)


if __name__ == "__main__":
    unittest.main(verbosity=2)
