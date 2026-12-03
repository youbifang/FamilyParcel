#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""快递存放点识别。

目标：解析取件码时顺手把「东西放在哪」也识别出来，例如：

    菜鸟驿站(幸福小区店) / 菜鸟裹裹·王记超市 / 兔喜生活(东门)
    XX 便利店代收点 / 示例小区 1 栋 101 室快递代收点 / 丰巢快递柜

设计原则：
  1. 只认存放地点特征词或明确的「地址/取件地点」标签，不把商品名里的
     「超市」当成存放点；
  2. 结构化字段（stationName/siteName/address 等）优先于自由文本；
  3. 宁可返回空，也不要猜错——猜错的地点比没有地点更误导人；
  4. 纯函数、零第三方依赖，采集器与 API 各持一份相同实现。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# 明确的存放点类型词。长词在前，正则里按长度排序避免「驿站」截断「菜鸟驿站」。
STRONG_WORDS = (
    "菜鸟驿站", "菜鸟裹裹", "裹裹驿站", "裹裹", "兔喜生活", "兔喜快递超市", "兔喜",
    "妈妈驿站", "熊猫快收", "丰巢快递柜", "丰巢", "快递超市", "快递驿站",
    "驿站", "取件点", "取货点", "代收点", "自提点", "自提柜", "快递柜",
    "服务点", "服务站", "快递点", "收件点", "存放点",
)
WEAK_WORDS = ("超市", "便利店", "小卖部", "门卫", "传达室", "商店")
ADDRESS_HINTS = (
    "小区", "花园", "苑", "园", "村", "路", "街", "巷", "栋", "幢", "号",
    "室", "层", "单元", "店", "校区", "厂区", "市场", "中心",
)
NOISE_WORDS = (
    "电话", "快递员", "客服", "投诉", "取件码", "运单", "签收", "已取",
    "手机号", "联系", "短信", "http", "www", "请及时", "请勿",
)
# 结构化字段里可能是存放点的键名（含常见英文变体）。
PLACE_KEYS = (
    "station", "site", "store", "location", "place", "address", "addr",
    "point", "pickupplace", "takeplace", "depot", "outlet",
    "驿站", "网点", "站点", "存放", "取件点", "地址", "地点", "门店",
)
# 这些键虽然不在 PLACE_KEYS 里，但内容就是自由文本，可以从中找地点。
TEXT_KEYS = (
    "track_raw", "track_desc", "content", "tip", "desc", "description",
    "remark", "note", "trace", "progress", "detail", "logistics",
)

_LABEL_RE = re.compile(
    r"(?:存放地点|存放位置|存放点|取件地点|取件位置|取件点|自提点|代收点|"
    r"驿站|网点|站点|服务点|地址|地点)[：:\s]*([^\n，,；;。】\]）)]{2,60})"
)
_BRACKET_RE = re.compile(r"[【\[（(]([^】\]）)]{2,60})[】\]）)]")
_WORD_ALT = "|".join(re.escape(w) for w in sorted(
    STRONG_WORDS + WEAK_WORDS, key=len, reverse=True))
_PHRASE_RE = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9·・\-_]{0,24}(?:" + _WORD_ALT
    + r")(?:[（(][^）)]{1,30}[）)])?"
)
_PREFIX_RE = re.compile(
    r"^(?:您的?快件|您的?快递|您的?包裹|快件|包裹|物品|已到达|已到货|已到|到达|"
    r"已送达|送达|已暂存至|暂存至|已暂存|暂存|已存放于|存放于|已存放|存放到|"
    r"已放至|放至|已放入|放入|暂放|现已|目前|请您前往|请您到|请到|请前往|前往|位于|在|至|到|代收)+"
)


def _clean(text: str) -> str:
    s = (text or "").strip().lstrip("】］）)]")
    # 正则会向左多吞几个字（「您的快件已暂存至王记超市」），逐层剥掉这些前缀。
    for _ in range(6):
        n = _PREFIX_RE.sub("", s)
        if n == s or not n:
            break
        s = n
    s = re.sub(r"\s+", " ", s).strip("、,.;:：，。；;|/\\")
    return s[:80]


def _score(text: str, source: str) -> int:
    s = text or ""
    if not s or len(s) < 2:
        return -10
    if re.fullmatch(r"[\d\-:.\s]+", s):
        return -10
    if any(w in s for w in NOISE_WORDS):
        return -5
    score = 0
    if any(w in s for w in STRONG_WORDS):
        score += 6
    elif any(w in s for w in WEAK_WORDS):
        # 「超市购物袋」这类商品名里单独一个「超市」不算地点；有店名/门牌号的才算。
        if source == "phrase" and len(s) < 3 and not any(h in s for h in ADDRESS_HINTS):
            return -10
        score += 3
    else:
        return -10
    if any(h in s for h in ADDRESS_HINTS):
        score += 2
    if len(s) >= 6:
        score += 1
    if source == "field":
        score += 4
    elif source == "label":
        score += 3
    elif source == "bracket":
        score += 2
    return score


def _from_text(text: str, out: list[tuple[str, str]]) -> None:
    if not isinstance(text, str) or not text.strip():
        return
    for m in _LABEL_RE.finditer(text):
        out.append((m.group(1).strip(), "label"))
    for m in _BRACKET_RE.finditer(text):
        out.append((m.group(1).strip(), "bracket"))
    for m in _PHRASE_RE.finditer(text):
        out.append((m.group(0).strip(), "phrase"))


def _walk(node: Any, out: list[tuple[str, str]], depth: int = 0) -> None:
    if depth > 8:
        return
    if isinstance(node, str):
        _from_text(node, out)
    elif isinstance(node, dict):
        for key, value in node.items():
            k = str(key).lower()
            if any(h in k for h in PLACE_KEYS):
                if isinstance(value, str) and value.strip():
                    out.append((value.strip(), "field"))
                    _from_text(value, out)
                else:
                    _walk(value, out, depth + 1)
            elif any(h in k for h in TEXT_KEYS):
                _from_text(value, out)
            elif isinstance(value, (dict, list, tuple)):
                # 继续往里找嵌套的 station 对象，但不收集商品名等无关标量。
                _walk(value, out, depth + 1)
    elif isinstance(node, (list, tuple, set)):
        for value in node:
            _walk(value, out, depth + 1)


def extract_location(*sources: Any) -> str:
    """从文本 / 结构化数据里识别存放地点，识别不出来返回空串。"""
    candidates: list[tuple[str, str]] = []
    for src in sources:
        _walk(src, candidates)
    best, best_score = "", 0
    for raw, source in candidates:
        cleaned = _clean(raw)
        score = _score(cleaned, source)
        if score > best_score or (score == best_score and len(cleaned) > len(best)):
            best, best_score = cleaned, score
    return best


def normalize_package(package: dict) -> dict:
    """把采集器上报的一件包裹补齐 station / location。

    识别不到时保留原值，不破坏历史数据；识别到时用同一结果覆盖两个字段，
    这样老卡片只认 station、新卡片优先认 location 都能显示。
    """
    p = dict(package or {})
    station = str(p.get("station") or "").strip()
    location = str(p.get("location") or "").strip()
    texts = [p.get(k) for k in TEXT_KEYS if k in p]
    found = extract_location(location, station, *texts)
    if found:
        p["station"] = found
        p["location"] = found
    else:
        p["station"] = station or location
        p["location"] = location or station
    return p
