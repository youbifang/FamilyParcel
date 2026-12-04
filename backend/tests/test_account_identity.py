"""平台账号身份提取测试：昵称从登录态 Cookie 取、手机号从 dump 兜底并做本地缓存。"""
from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from urllib.parse import quote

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


def _write_state(path: Path, cookies: dict[str, str]) -> None:
    path.write_text(json.dumps({"cookies": [
        {"name": k, "value": v} for k, v in cookies.items()
    ]}), encoding="utf-8")


class AccountIdentityTest(unittest.TestCase):
    def test_jd_nickname_url_decoded(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state, dump = root / "state", root / "dump"
            state.mkdir(); dump.mkdir()
            f = state / "alice_jd.json"
            _write_state(f, {"pin": quote("洪恩装饰"), "pt_pin": "jd_alice"})
            cfg = {"state_dir": str(state), "dump_dir": str(dump)}
            got = run_scrapers.extract_identity(cfg, "alice", "jd", f)
        self.assertEqual(got["nickname"], "洪恩装饰")

    def test_taobao_nickname_and_phone_from_dump(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state, dump = root / "state", root / "dump"
            state.mkdir(); dump.mkdir()
            f = state / "bob_taobao.json"
            _write_state(f, {"tracknick": "mgloyshi", "lid": "mgloyshi"})
            (dump / "taobao_20260101.json").write_text(
                json.dumps({"data": {"noPkgInfoResp": {"mobile": "130****9981"}}}),
                encoding="utf-8")
            cfg = {"state_dir": str(state), "dump_dir": str(dump)}
            got = run_scrapers.extract_identity(cfg, "bob", "taobao", f)
        self.assertEqual(got["nickname"], "mgloyshi")
        self.assertEqual(got["phone"], "130****9981")

    def test_pdd_uses_user_id_and_ignores_other_account_dump(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state, dump = root / "state", root / "dump"
            state.mkdir(); dump.mkdir()
            f = state / "carol_pdd.json"
            _write_state(f, {"pdd_user_id": "7377144698"})
            # 别人的 dump 里有手机号，不能串到 carol 身上。
            (dump / "dan_pdd_20260101.html").write_text(
                "phoneList 138****0000", encoding="utf-8")
            cfg = {"state_dir": str(state), "dump_dir": str(dump)}
            got = run_scrapers.extract_identity(cfg, "carol", "pdd", f)
        self.assertEqual(got["nickname"], "7377144698")
        self.assertEqual(got["phone"], "")

    def test_taobao_account_specific_dump_wins_over_global(self):
        """带账号前缀的 dump 应优先于全局 taobao_*.json，避免多人串号。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state, dump = root / "state", root / "dump"
            state.mkdir(); dump.mkdir()
            f = state / "bob_taobao.json"
            _write_state(f, {"tracknick": "mgloyshi"})
            # 全局旧 dump（别人的手机号），mtime 更新。
            (dump / "taobao_20260102.json").write_text("mobile 139****0000", encoding="utf-8")
            # bob 专属 dump（自己的手机号），mtime 更早。
            bf = dump / "bob_taobao_20260101.json"
            bf.write_text("mobile 130****9981", encoding="utf-8")
            import os
            os.utime(bf, (1, 1))
            cfg = {"state_dir": str(state), "dump_dir": str(dump)}
            got = run_scrapers.extract_identity(cfg, "bob", "taobao", f)
        self.assertEqual(got["phone"], "130****9981")

    def test_cache_keeps_old_phone_when_dump_gone(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state, dump = root / "state", root / "dump"
            state.mkdir(); dump.mkdir()
            f = state / "bob_taobao.json"
            _write_state(f, {"tracknick": "mgloyshi"})
            cfg = {"state_dir": str(state), "dump_dir": str(dump)}
            # 第一轮：有 dump，手机号入缓存。
            (dump / "taobao_1.json").write_text("mobile 130****9981", encoding="utf-8")
            run_scrapers.extract_identity(cfg, "bob", "taobao", f)
            # 第二轮：dump 被清理，手机号仍应从缓存保留。
            for p in dump.glob("*"):
                p.unlink()
            got = run_scrapers.extract_identity(cfg, "bob", "taobao", f)
        self.assertEqual(got["nickname"], "mgloyshi")
        self.assertEqual(got["phone"], "130****9981")

    def test_missing_state_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = {"state_dir": str(root / "state"), "dump_dir": str(root / "dump")}
            got = run_scrapers.extract_identity(cfg, "nobody", "jd", root / "state" / "x.json")
        self.assertEqual(got, {"nickname": "", "phone": ""})


if __name__ == "__main__":
    unittest.main()
