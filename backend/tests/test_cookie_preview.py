"""Cookie 识别展示测试：只回传 cookie 名 + 脱敏前缀，不泄露完整凭证。"""
from __future__ import annotations

import json
import sys
import tempfile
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

import run_scrapers  # noqa: E402


class CookiePreviewTest(unittest.TestCase):
    def test_masked_preview_and_key_cookie(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "alice_jd.json"
            state.write_text(json.dumps({"cookies": [
                {"name": "JSESSIONID", "value": "ABCDEFG123456"},
                {"name": "__jda", "value": "1234567890"},
                {"name": "JSESSIONID", "value": "duplicated"},
                {"name": "pt_key", "value": "abcd"},
            ]}), encoding="utf-8")
            names, preview, key = run_scrapers._cookie_preview(state, "jd")
        self.assertEqual(names, ["JSESSIONID", "__jda", "pt_key"])
        self.assertIn("JSESSIONID=ABCD…", preview)
        self.assertNotIn("ABCDEFG123456", preview)
        # 京东新组合命中：JSESSIONID + __jda
        self.assertEqual(key, "JSESSIONID + __jda")

    def test_missing_state_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            names, preview, key = run_scrapers._cookie_preview(
                Path(d) / "missing.json", "pdd")
        self.assertEqual((names, preview, key), ([], "", ""))


if __name__ == "__main__":
    unittest.main()
