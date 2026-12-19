"""京东风控降频测试：覆盖 jd_interval_min 独立节流、抖动、保活默认关闭、
以及「绑定后短时间失效 = 疑似风控」的判定。

2026-12-05 报障「京东还是经常过期」根因：
- 采集 15 分钟一轮 + 保活 5 分钟一次 = 每天约 400 次访问京东；
- 京东风控对高频自动化访问敏感，pt_key 会被强制吊销（实测绑定 19 小时即失效，
  正常应 7-30 天）。
修复：
- 京东单独降频 jd_interval_min（默认 120 分钟）+ ±20% 随机抖动；
- 独立保活默认关闭（jd_keepalive_min=0），采集本身即可续期；
- 绑定后 48 小时内失效标记为「疑似风控吊销」并给出降频建议。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

try:
    import playwright.sync_api  # noqa: F401
except ImportError:
    _pw = types.ModuleType("playwright")
    _sync = types.ModuleType("playwright.sync_api")
    for _n in ("BrowserContext", "Page", "Browser", "Locator", "Frame"):
        setattr(_sync, _n, type(_n, (), {}))
    _sync.sync_playwright = lambda: None
    _pw.sync_api = _sync
    sys.modules["playwright"] = _pw
    sys.modules["playwright.sync_api"] = _sync

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "backend"), str(ROOT / "hub")):
    if p not in sys.path:
        sys.path.insert(0, p)


class JdThrottleTest(unittest.TestCase):
    def test_default_keepalive_disabled(self):
        """独立保活默认必须关闭：额外访问会叠加风控。"""
        import run_scrapers
        self.assertEqual(run_scrapers.DEFAULTS["jd_keepalive_min"], 0)

    def test_jd_interval_default_at_least_one_hour(self):
        """京东独立间隔默认应足够长（>=60 分钟），否则等于没降频。"""
        import run_scrapers
        self.assertGreaterEqual(run_scrapers.DEFAULTS["jd_interval_min"], 60)

    def test_jd_jitter_is_reasonable(self):
        """抖动比例应在 (0, 0.5]，太小没有随机性、太大间隔不可控。"""
        import run_scrapers
        j = run_scrapers.DEFAULTS["jd_jitter"]
        self.assertGreater(j, 0)
        self.assertLessEqual(j, 0.5)

    def test_keepalive_once_returns_immediately_when_disabled(self):
        """jd_keepalive_min=0 时不应启动浏览器（直接 return）。"""
        import run_scrapers
        called = {"n": 0}

        class _Boom:
            def __init__(self, *a, **k):
                called["n"] += 1
                raise AssertionError("关闭保活时不应构造抓取器/开浏览器")

        orig = run_scrapers.SCRAPERS.get("jd")
        try:
            run_scrapers.SCRAPERS["jd"] = _Boom
            run_scrapers.jd_keepalive_once({
                "platforms": ["jd"], "accounts": [{"id": "u"}],
                "state_dir": "/tmp", "dump_dir": "/tmp", "jd_keepalive_min": 0,
            })
        finally:
            if orig is not None:
                run_scrapers.SCRAPERS["jd"] = orig
        self.assertEqual(called["n"], 0)

    def test_bind_age_hours(self):
        """能正确算出距绑定过去的小时数。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            past = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(time.time() - 5 * 3600))
            Path(td, "bind_times.json").write_text(
                json.dumps({"u_jd": past}), encoding="utf-8")
            age = run_scrapers.bind_age_hours({"state_dir": td}, "u_jd")
            self.assertIsNotNone(age)
            self.assertAlmostEqual(age, 5.0, delta=0.2)

    def test_bind_age_missing_returns_none(self):
        """没有绑定记录时返回 None，不能误判成 0 小时。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(run_scrapers.bind_age_hours({"state_dir": td}, "nope_jd"))

    def test_jd_last_run_persists_to_disk_across_calls(self):
        """京东降频时间戳必须落盘：容器重启后不能忘掉而上来就抓。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            cfg = {"state_dir": td}
            run_scrapers.jd_last_run_set(cfg, "u_jd", 1700000000.0)
            self.assertTrue((Path(td) / "jd_last_run.json").exists())
            # 清掉内存缓存，模拟进程重启后重新读盘
            run_scrapers.JD_LAST_RUN.clear()
            self.assertEqual(run_scrapers.jd_last_run_get(cfg, "u_jd"), 1700000000.0)

    def test_jd_last_run_clear_removes_disk_entry(self):
        """Cookie 导入后清掉降频时间戳（磁盘），下一轮立即抓取验证。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            cfg = {"state_dir": td}
            run_scrapers.jd_last_run_set(cfg, "u_jd", 1700000000.0)
            run_scrapers.jd_last_run_clear(cfg, "u_jd")
            self.assertEqual(run_scrapers.jd_last_run_get(cfg, "u_jd"), 0.0)
            self.assertNotIn("u_jd", run_scrapers._jd_last_run_read(cfg))

    def test_risk_control_suspect_short_lived(self):
        """绑定 19 小时内失效 → 判定疑似风控吊销。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            past = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(time.time() - 19 * 3600))
            Path(td, "bind_times.json").write_text(
                json.dumps({"u_jd": past}), encoding="utf-8")
            self.assertTrue(run_scrapers.risk_control_suspect(
                {"state_dir": td}, "u_jd", "jd"))

    def test_risk_control_suspect_long_lived_is_normal(self):
        """绑定 10 天后失效属自然过期，不算风控。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            past = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(time.time() - 10 * 24 * 3600))
            Path(td, "bind_times.json").write_text(
                json.dumps({"u_jd": past}), encoding="utf-8")
            self.assertFalse(run_scrapers.risk_control_suspect(
                {"state_dir": td}, "u_jd", "jd"))

    def test_risk_control_only_for_jd(self):
        """淘宝/拼多多不走这个判定（它们的失效机制不同）。"""
        import run_scrapers
        with tempfile.TemporaryDirectory() as td:
            past = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(time.time() - 2 * 3600))
            Path(td, "bind_times.json").write_text(
                json.dumps({"u_taobao": past}), encoding="utf-8")
            self.assertFalse(run_scrapers.risk_control_suspect(
                {"state_dir": td}, "u_taobao", "taobao"))


if __name__ == "__main__":
    unittest.main()
