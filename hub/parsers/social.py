#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""快手 / 抖音 / 得物 三家社交电商的通用取件码解析器。

这三家的页面结构差异大且会改版，统一采用「保守 + 双通道」策略：
  1. 通道 A：抓取时监听订单/物流页的 XHR/Fetch 响应，凡含取件码关键词的 JSON
     都交给 parse_blobs() 递归提取；
  2. 通道 B：页面可见文本走 parse_text()，只认明确标签后的码。

判定底线（与 parsers/generic.py 一致）：
  - 只认「取件码/提货码/取货码/凭码/自提码/取件号/提取码」标签后的码；
    或 JSON 里字段名就是 pickupCode / fetchCode / takeCode 之类；
  - 已取件/已签收/取消/退款的行直接跳过；
  - 存放点复用 location.extract_location，避免误把商品名当驿站。
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

try:
    from location import extract_location
except ImportError:  # 从 backend 侧直接导入时
    from app.location import extract_location

# 取件码：既有「3-1-5008」这类数字段，也有「A1234」这类字母数字。
CODE_VALUE_RE = re.compile(r"(?<![0-9A-Za-z_])(?:\d{1,4}-\d{1,4}-\d{2,5}|[A-Za-z0-9]{4,16})(?![0-9A-Za-z_])")
LABEL_RE = re.compile(
    r"(取件码|取货码|提货码|自提码|凭码|取件号|提取码|提货凭证|pickup[\s_-]?code)[\s:：=]*", re.I)
DONE_WORDS = ("已取件", "已签收", "已提取", "已收货", "已完成", "取消", "关闭", "退款", "已退款")

# JSON 里可能承载取件码的字段名（小写匹配）。
CODE_KEYS = (
    "pickupcode", "pickup_code", "pickupcode", "pickcode", "fetchcode", "fetch_code",
    "takecode", "take_code", "getcode", "get_code", "verificationcode", "verification_code",
    "pickupno", "pickup_no", "pickupnum", "colcode", "collectcode", "collect_code",
)
# 明确是「取件/物流」语境的 blob 才解析，避免订单号字段里的一串数字被误取。
BLOB_HINT_RE = re.compile(
    r"(取件|提货|取货|自提|pickup|驿站|快递柜|物流|物流单|express|logistic|waybill)", re.I)


def _clean_code(value: Any) -> str:
    if not isinstance(value, (str, int)):
        return ""
    s = str(value).strip()
    if not s or len(s) > 24:
        return ""
    # 去掉常见分隔噪声，但保留码中间的 -（如 3-1-5008）
    return s.strip("[]{}()（） \t\r\n:：=")


def _is_done(block: str) -> bool:
    return any(w in block for w in DONE_WORDS)


def _place(block: str) -> str:
    return extract_location(block) or ""


def _package(platform: str, code: str, block: str,
             tracking: str = "", goods: str = "") -> dict[str, Any]:
    return {
        "platform": platform,
        "pickup_code": code,
        "station": _place(block),
        "location": _place(block),
        "tracking": tracking,
        "goods": goods[:80],
        "status": "arrived",
    }


def parse_text(text: str, platform: str) -> list[dict[str, Any]]:
    """从页面可见文本里提取带明确标签的取件码。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    out: dict[str, dict[str, Any]] = {}
    for i, line in enumerate(lines):
        if _is_done(line):
            continue
        m = LABEL_RE.search(line)
        if not m:
            continue
        after = line[m.end():]
        cm = CODE_VALUE_RE.search(after) or CODE_VALUE_RE.search(line)
        if not cm:
            continue
        code = cm.group(0)
        ctx = " ".join(lines[max(0, i - 2): i + 3])
        track = re.search(r"\b(?:JT|SF|YT|ST|JD|ZTO|YD|EMS|DB)[A-Z0-9]{8,16}\b", ctx, re.I)
        key = f"{platform}:{track.group(0) if track else code}"
        out[key] = _package(platform, code, ctx,
                            track.group(0) if track else "")
    return list(out.values())


def _walk(obj: Any, platform: str, out: dict[str, dict[str, Any]],
          depth: int = 0) -> None:
    """递归遍历已解析的 JSON：字段名命中即取码，或用标签文案在字符串里找码。"""
    if depth > 12:
        return
    if isinstance(obj, dict):
        block_bits: list[str] = []
        for k, v in obj.items():
            lk = str(k).lower().replace("-", "_")
            if isinstance(v, (str, int)):
                if lk in CODE_KEYS or ("code" in lk and any(
                        word in lk for word in ("pick", "fetch", "take", "get", "collect"))):
                    code = _clean_code(v)
                    if code and re.fullmatch(r"[A-Za-z0-9\-]{4,24}", code):
                        block_bits.append(str(v))
                        ctx = " ".join(str(x) for x in obj.values() if isinstance(x, (str, int)))
                        if not _is_done(ctx):
                            track = re.search(
                                r"\b(?:JT|SF|YT|ST|JD|ZTO|YD|EMS|DB)[A-Z0-9]{8,16}\b", ctx, re.I)
                            key = f"{platform}:{track.group(0) if track else code}"
                            out[key] = _package(platform, code, ctx,
                                                track.group(0) if track else "",
                                                str(obj.get("goodsName") or obj.get("title") or obj.get("skuName") or ""))
                elif isinstance(v, str) and BLOB_HINT_RE.search(v):
                    block_bits.append(v)
            elif isinstance(v, (dict, list)):
                _walk(v, platform, out, depth + 1)
        # 同一对象里若有「物流文案 + 取件码标签」组合，也单独提一次。
        joined = " ".join(block_bits)
        if joined and LABEL_RE.search(joined) and not _is_done(joined):
            cm = LABEL_RE.search(joined)
            cm2 = CODE_VALUE_RE.search(joined[cm.end():]) if cm else None
            if cm2:
                code = cm2.group(0)
                key = f"{platform}:{code}"
                out.setdefault(key, _package(platform, code, joined))
    elif isinstance(obj, list):
        for item in obj[:500]:  # 防止异常大响应拖慢
            _walk(item, platform, out, depth + 1)


def parse_blobs(blobs: Iterable[str], platform: str) -> list[dict[str, Any]]:
    """解析抓取阶段捕获的 XHR 响应原文（可能是 JSON 或带标签的文本）。"""
    out: dict[str, dict[str, Any]] = {}
    for raw in blobs:
        if not raw:
            continue
        s = raw.strip()
        if s.startswith('"') and s.endswith('"'):
            try:
                s = json.loads(s)
            except Exception:
                pass
        try:
            obj = json.loads(s)
        except Exception:
            out.update({p["pickup_code"]: p for p in parse_text(s, platform)})
            continue
        _walk(obj, platform, out)
    return list(out.values())


def parse_all(text: str, blobs: Iterable[str], platform: str) -> list[dict[str, Any]]:
    """合并文本通道与 XHR 通道结果，按取件码去重。"""
    merged: dict[str, dict[str, Any]] = {}
    for p in parse_text(text, platform) + parse_blobs(blobs, platform):
        code = p.get("pickup_code") or ""
        if not code:
            continue
        prev = merged.get(code)
        if not prev or (p.get("station") and not prev.get("station")):
            merged[code] = p
    return list(merged.values())
