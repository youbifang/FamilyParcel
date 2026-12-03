"""快手/抖音/得物 三平台解析与注册测试。

解析器 social.py 位于 hub/parsers，这里把 hub 加进 sys.path 后直接导入验证。
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
HUB = ROOT / "hub"
for p in (str(BACKEND), str(HUB)):
    if p not in sys.path:
        sys.path.insert(0, p)


class SocialParserTest(unittest.TestCase):
    def test_text_labeled_code(self):
        from parsers.social import parse_text
        text = "\n".join([
            "您的快手小店订单已到货",
            "取件码：3-1-5008",
            "取件地址：XX菜鸟驿站(幸福路店)",
        ])
        rows = parse_text(text, "kuaishou")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["platform"], "kuaishou")
        self.assertEqual(rows[0]["pickup_code"], "3-1-5008")
        self.assertTrue(rows[0]["station"])

    def test_text_skips_done_and_unlabeled(self):
        from parsers.social import parse_text
        text = "\n".join([
            "商品型号 1234-5678-90",   # 无标签，不取
            "取件码：2-2-8899（已取件）",  # 已完成，跳过
        ])
        self.assertEqual(parse_text(text, "douyin"), [])

    def test_json_field_pickup_code(self):
        from parsers.social import parse_blobs
        blob = json.dumps({
            "orderId": "123456789",
            "logistics": {"pickupCode": "A1B2C3D4", "stationName": "丰巢快递柜"},
            "goodsName": "运动鞋",
            "status": "运输中",
        }, ensure_ascii=False)
        rows = parse_blobs([blob], "dewu")
        self.assertTrue(any(r["pickup_code"] == "A1B2C3D4" for r in rows))

    def test_json_label_in_text(self):
        from parsers.social import parse_blobs
        blob = json.dumps({
            "logisticsDesc": "包裹已到达驿站，提货码 8-8-1234，请尽快领取",
        }, ensure_ascii=False)
        rows = parse_blobs([blob], "kuaishou")
        self.assertTrue(any(r["pickup_code"] == "8-8-1234" for r in rows))

    def test_parse_all_dedupes(self):
        from parsers.social import parse_all
        text = "取件码：5-5-4321\nXX驿站"
        blob = json.dumps({"pickupCode": "5-5-4321"})
        rows = parse_all(text, [blob], "douyin")
        self.assertEqual(len(rows), 1)


class PlatformRegistrationTest(unittest.TestCase):
    """三家平台暂不启用：解析器保留测试，入口与注册项以注释形式保留。"""
    NEW = ("kuaishou", "douyin", "dewu")

    def test_backend_platforms_disabled(self):
        # 只导入常量模块，避免 main 的副作用
        txt = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
        line = next(l for l in txt.splitlines() if l.startswith("PLATFORMS ="))
        self.assertEqual(line.strip(), 'PLATFORMS = ("taobao", "pdd", "jd")')
        for p in self.NEW:
            self.assertNotIn(f'"{p}"', line)

    def test_scrapers_registration_commented(self):
        txt = (HUB / "scrapers.py").read_text(encoding="utf-8")
        classes = {"kuaishou": "KuaishouScraper", "douyin": "DouyinScraper",
                   "dewu": "DewuScraper"}
        for p, cls in classes.items():
            self.assertIn(f'# "{p}": {cls},', txt)
            self.assertNotIn(f'\n    "{p}": {cls},', txt)
        for needle in ("LOGIN_COOKIES", "ENTRY_URLS", "LOGIN_URLS"):
            self.assertIn(needle, txt)

    def test_frontend_labels_disabled(self):
        def active(path: Path) -> str:
            return "\n".join(l for l in path.read_text(encoding="utf-8").splitlines()
                             if not l.lstrip().startswith("//"))
        api = active(ROOT / "frontend" / "src" / "lib" / "api.ts")
        mark = active(ROOT / "frontend" / "src" / "components" / "PlatformMark.tsx")
        for p in self.NEW:
            self.assertNotIn(f"{p}:", api)
            self.assertNotIn(f"{p}:", mark)

    def test_hub_config_defaults_disabled(self):
        txt = (HUB / "run_scrapers.py").read_text(encoding="utf-8")
        # 仓库默认只带模板；部署后会有真实 config.json。优先读真实配置，否则用模板。
        cfg_path = ROOT / "config.json"
        if not cfg_path.exists():
            cfg_path = ROOT / "config.example.json"
        cfg = cfg_path.read_text(encoding="utf-8")
        for line in txt.splitlines():
            if line.strip().startswith('"platforms":'):
                self.assertEqual(line.strip(), '"platforms": ["pdd", "taobao", "jd"],')
                break
        else:
            self.fail("run_scrapers.py 缺少 platforms 默认值")
        for p in self.NEW:
            self.assertNotIn(f'"{p}"', cfg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
