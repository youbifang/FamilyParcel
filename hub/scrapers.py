#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三家平台的抓取器（Playwright，服务端常驻）

统一约定：
  - 每个账号 + 平台一份登录态：state/<account>_<platform>.json
  - 登录态判定只看关键 Cookie，不猜页面
  - 未登录：打开登录页 → 截图 → 通过 qq-bridge 推一条带链接的消息
  - 抓到的页面原文一律落盘到 dump/，改解析不用重新部署

平台现状：
  PDD     ✅ 已验证（桌面 UA + 包裹助手页，解析器见 parsers/pdd.py）
  淘宝    ⚠️ 待验证页面结构（先 dump，再写解析）
  京东    ⚠️ 待验证页面结构（先 dump，再写解析）
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from playwright.sync_api import BrowserContext, Page, sync_playwright

UA_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# 手机 H5 UA：协助画面「切手机验证码登录」时用 CDP 临时覆盖当前页 UA，
# 让京东渲染成手机版（手机号 + 短信验证码），而不是电脑版扫码页。
UA_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

# 协助画面「切手机验证码登录」的目标页（只允许这些固定目标，防 SSRF）。
MOBILE_LOGIN_TARGETS = {
    "jd-h5": {
        # passport.jd.com 是电脑版扫码页，即使覆盖手机 UA 也仍出 PC 二维码。
        # 手机 H5 登录页走 plugin.m.jd.com（手机号 + 短信验证码），
        # 登录后按 returnurl 回到 m.jd.com。
        "url": "https://plugin.m.jd.com/login/login?appid=300&returnurl=https%3A%2F%2Fm.jd.com%2F",
        "mobile": True,
    },
}

# Playwright 自带浏览器的可能位置（挂载卷优先，其次默认缓存目录）
_PW_BROWSER_GLOBS = (
    "/app/.pw-browsers/chromium-*/chrome-linux/chrome",
    "/app/.pw-browsers/chromium-*/chrome-linux/headless_shell",
    "/root/.cache/ms-playwright/chromium-*/chrome-linux/chrome",
    "/root/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell",
)


def _find_pw_browser() -> str | None:
    """找 Playwright 自带浏览器的可执行文件；找不到返回 None（走 Playwright 默认）。"""
    import glob
    for pat in _PW_BROWSER_GLOBS:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return None


def atomic_write(path: Path, data: bytes) -> None:
    """原子写文件：先写 .tmp 再 replace。

    `/qr/<name>.png` 是边写边被浏览器读的：直接 write_bytes 会让请求恰好在写一半时
    拿到截断的 PNG，浏览器解码失败 → 画面空白，用户看到的就是「二维码消失了一会儿」。
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# 在页面（含 iframe）里找二维码：接近正方形、尺寸 80~460、带 qr/code/canvas/img 特征。
# 登录页整页截图缩到 220px 宽后二维码只剩几十像素，扫码枪都读不出来，必须裁出来。
_QR_FIND_JS = r"""
() => {
  const out = [];
  for (const el of document.querySelectorAll('img,canvas,svg,div,p')) {
    const r = el.getBoundingClientRect();
    const w = r.width, h = r.height;
    if (w < 80 || h < 80 || w > 460 || h > 460) continue;
    if (Math.abs(w - h) > Math.min(40, w * 0.25)) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) continue;
    let hint = el.tagName + ' ' + (el.id || '') + ' ' + (el.getAttribute('class') || '')
               + ' ' + (el.getAttribute('src') || '');
    // 二维码常画在 img/canvas 上，但 qr 这个词往往挂在父容器上
    // （<div class="qr-code"><canvas></div>），所以往上多看三层。
    let p = el.parentElement, up = 0;
    while (p && up < 3) {
      hint += ' ' + (p.id || '') + ' ' + (p.getAttribute('class') || '');
      p = p.parentElement; up++;
    }
    hint = hint.toLowerCase();
    if (!/qr|code|canvas|img/.test(hint)) continue;
    let score = w * h;
    if (/qr|code/.test(hint)) score *= 2;
    out.push({x: r.left + scrollX, y: r.top + scrollY, w: w, h: h,
              score: score, hint: hint.slice(0, 60)});
  }
  out.sort((a, b) => b.score - a.score);
  return out.slice(0, 3);
}
"""

# 登录判定：(必须同时存在的 cookie 名) —— 任一组合成立即视为已登录
LOGIN_COOKIES = {
    "pdd": [["pdd_user_id"], ["PDDAccessToken"]],
    "taobao": [["cookie2", "unb"]],
    # 京东 2026-12 起扫码登录走 aq.jd.com 安全验证，不再下发传统 pt_key+pt_pin，
    # 而是下发 3AB9D23F7A4B3C9B / 3AB9D23F7A4B3CSS 这类风控 cookie 名 + JSESSIONID。
    # 这些 hash 名会随风控策略变化、不能写死，所以京东主要靠「页面已跳到首页」兜底
    # （见 LOGGED_IN_URL_PARTS / login_redirect_ok）。这里保留 pt_key+pt_pin 兼容老会话，
    # 并额外接受 JSESSIONID + __jda（新版扫码落地首页的稳定组合）。
    # 保活要点：这里必须放「能写进 storage_state、重启后还在」的 cookie 组合。
    # JSESSIONID / pin 是 session cookie，关掉浏览器就没了 —— 只靠它会在每轮新建
    # context 时误判「未登录」，进而连页面都不打开、短效 token 拿不到续期。
    # 3AB9D23F7A4B3C9B / 3AB9D23F7A4B3CSS 是 2026-12 新版扫码下发的长期风控
    # cookie（线上实测到期 2027-11-30），配合 __jda 设备指纹才是稳定的登录标识。
    "jd": [["pt_key", "pt_pin"], ["JSESSIONID", "__jda"],
           ["3AB9D23F7A4B3C9B", "__jda"], ["3AB9D23F7A4B3CSS", "__jda"],
           ["pin", "__jda"]],
    # 社交电商暂不启用，配置保留在注释里，恢复时解开即可。
    # "kuaishou": [["userId", "kuaishou.server.web_st"],
    #              ["kuaishou.server.web_st"], ["passToken", "userId"]],
    # "douyin": [["sessionid", "ttwid"], ["sessionid"]],
    # "dewu": [["dewutoken"], ["token"], ["H5_SAVE_TOKEN"]],
}

# 「页面已经跳到登录后的业务页」的 URL 特征 —— cookie 名会变，但落地页稳定。
# 用于扫码等待里的兜底判定：只要浏览器已离开登录页、到达这些业务页，就算登录成功。
# 注意：登录页本身（passport/login.html/certified）绝不能列入，否则会误判。
LOGGED_IN_URL_PARTS = {
    # 手机验证码登录后落地页：m.jd.com/mycenter（我的京东）、home.m.jd.com，
    # 以及原有 PC 扫码落地页。注意 login_redirect_ok 会排除 path/netloc 含
    # login/passport 的 URL，所以这些落地页不会被误判成「还在登录页」。
    "jd": ["home.jd.com", "order.jd.com", "trade.m.jd.com",
           "m.jd.com/mycenter", "home.m.jd.com",
           # H5 登录 returnurl 是 m.jd.com/ 首页；只作为「触发真校验」的信号，
           # 真正的成功仍要 login_confirmed 去订单页核实，不会误判未登录首页。
           "m.jd.com/"],
    "pdd": ["mobile.pinduoduo.com/index.html", "mobile.pinduoduo.com/personal.html",
            "mobile.pinduoduo.com/orders.html"],
    "taobao": ["i.taobao.com/my_itaobao", "buyertrade.taobao.com"],
}

ENTRY_URLS = {
    "pdd": "https://mobile.pinduoduo.com/psnl_goods_help.html?_t_module_name=assistant_search",
    "taobao": "https://www.taobao.com/",
    "jd": "https://home.jd.com/",
    # "kuaishou": "https://www.kuaishou.com/",
    # "douyin": "https://www.douyin.com/mall",
    # "dewu": "https://www.dewu.com/",
}

# 扫码登录页 ≠ 入口页。
# 淘宝的二维码在 login.taobao.com 的登录 iframe 里，首页 www.taobao.com 只有
# 「亲，请登录」文字（2026-10-21 实测截图确认）：直接截首页会得到电脑版首页，
# 用户看不到任何二维码。京东 home.jd.com 会 302 到 passport，可沿用入口页。
#
# 拼多多必须单独配（2026-10-27 用户报障后补）：
#   会话失效后打开 psnl_goods_help.html（包裹助手）**不会**跳登录页，而是照常
#   渲染「输入快递单号查询 / 收快递 / 暂无全部的包裹」这套外壳，页面里根本没有
#   二维码。旧代码于是把这一整页业务界面截图当成二维码发给用户，怎么扫都扫不上。
#   login.html 实测可直接打开且内置扫码登录（页面数据里 qrcode_login_config.show=true）。
LOGIN_URLS = {
    "pdd": "https://mobile.pinduoduo.com/login.html",
    "taobao": "https://login.taobao.com/",
    # 京东必须走真正的扫码登录页，不能用 home.jd.com 入口页：
    # home.jd.com 未登录时也停在这个域名下，login_redirect_ok 会把它当成
    # 「已登录落地页」，于是 wait_login 第一轮就报成功（人根本没扫码）。
    # passport 登录页才会渲染二维码，扫码成功后才跳去 www/home.jd.com。
    "jd": "https://passport.jd.com/new/login.aspx",
    # "kuaishou": "https://www.kuaishou.com/",
    # "douyin": "https://www.douyin.com/",
    # "dewu": "https://www.dewu.com/",
}


class QrNotFound(RuntimeError):
    """登录页里找不到二维码：页面改版、没进到登录页、或二维码还没渲染出来。

    为什么必须显式抛：旧逻辑「找不到码区就退回整页截图」，于是把业务页截图
    当二维码发给用户 —— 手机上看着像张图，怎么扫都扫不上，还查不出原因
    （2026-10-27 用户报障，拼多多）。宁可在前端写明失败，也不发一张假码。
    """


@dataclass
class ScrapeResult:
    platform: str
    logged_in: bool
    packages: list[dict]
    text: str
    url: str
    # 快照是否「权威」：True 表示拿到了完整结构化列表，
    # 可以放心用「本次没出现」去判定某件已不在列表里。
    # False 表示只是尽力而为的文本匹配——若此时结果为 0 件，
    # 更可能是解析失败而非真的没有包裹，不能据此把老件标 stale。
    authoritative: bool = False
    # 给「登录态失效」补一句人话原因（v1.3.3）。空串表示按老文案「登录态失效」处理。
    note: str = ""


class Scraper:
    platform = ""
    display = ""

    def __init__(self, account: str, state_dir: Path, dump_dir: Path):
        self.account = account
        self.state_dir = state_dir
        self.dump_dir = dump_dir
        self.state_file = state_dir / f"{account}_{self.platform}.json"

    # ---------------------------------------------------------------- 会话
    def is_logged_in(self, ctx: BrowserContext) -> bool:
        names = {c["name"] for c in ctx.cookies()}
        return any(all(n in names for n in group) for group in LOGIN_COOKIES[self.platform])

    def login_redirect_ok(self, page) -> bool:
        """扫码/协助登录后，浏览器是否已跳到登录后的业务页（兜底判定）。

        平台改 cookie 名（京东 2026-12 已改名）或 cookie 判定时机过早时，
        is_logged_in() 会漏判；但「页面已经落到 home.jd.com / personal.html」是
        稳定的事实。这里只看当前页 URL，绝不接受登录页本身。
        """
        from urllib.parse import urlsplit
        try:
            url = (page.url or "") if page else ""
        except Exception:
            return False
        if not url:
            return False
        parts = urlsplit(url)
        # 只看 scheme+host+path，不看 query：拼多多成功页 URL 形如
        # index.html?refer_page_name=login，query 里的 login 不能当成"还在登录页"。
        base = f"{parts.scheme}://{parts.netloc}{parts.path}".lower()
        # 仍在登录/验证页，一律不算成功（判断路径，不含 query）
        for bad in ("login", "passport", "certified", "signin"):
            if bad in parts.path.lower() or bad in parts.netloc.lower():
                return False
        return any(part in base for part in LOGGED_IN_URL_PARTS.get(self.platform, []))

    @staticmethod
    def switch_mobile_login(page: Page, target: str) -> str:
        """协助画面里把当前页切到手机 H5 登录页（手机号 + 短信验证码）。

        采集器 context 是桌面 UA + 1440 宽视口，直接 goto 手机站会被识别成
        PC 访问、跳回电脑版扫码页。这里用 CDP 覆盖当前页 UA 与视口并保持
        会话存活（detach 会让覆盖立即失效），只影响这个登录页，不改动
        context 本身（抓取订单仍用桌面 UA）。
        返回实际打开的 URL，便于前端提示与日志核对。
        """
        cfg = MOBILE_LOGIN_TARGETS.get(target) or {}
        url = cfg.get("url") or ""
        if not url:
            raise ValueError(f"不支持的手机登录目标：{target}")
        cdp = None
        try:
            cdp = page.context.new_cdp_session(page)
            if cfg.get("mobile"):
                cdp.send("Network.setUserAgentOverride", {"userAgent": UA_MOBILE})
                cdp.send("Emulation.setDeviceMetricsOverride", {
                    "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True,
                })
                cdp.send("Emulation.setTouchEmulationEnabled", {
                    "enabled": True, "maxTouchPoints": 1,
                })
            page.goto(url, wait_until="domcontentloaded", timeout=120_000)
            page.wait_for_timeout(2500)
            # CDP 覆盖是「会话级」的：detach 后 Chrome 会立刻还原 UA/视口，
            # 页面就会以电脑版重渲染（用户截图里的 PC 二维码就是这么来的）。
            # 把会话挂在 page 上保活，后续协助截屏/输入都保持手机模式。
            try:
                setattr(page, "_fp_mobile_cdp", cdp)
                cdp = None
            except Exception:
                pass
            return page.url or url
        finally:
            if cdp:
                try:
                    cdp.detach()
                except Exception:
                    pass

    def open_context(self, pw, headless: bool = True,
                     fresh: bool = False) -> BrowserContext:
        # 浏览器可执行文件优先级：
        #   1) CHROMIUM_PATH 环境变量（系统 chromium）
        #   2) Playwright 自带浏览器（装在挂载卷 /app/.pw-browsers，容器重建也不丢）
        #   3) Playwright 默认（自带的 ~/.cache/ms-playwright）
        # 早先只认环境变量，容器重建后系统 chromium 没了就直接起不来。
        exe = os.getenv("CHROMIUM_PATH") or None
        if exe and not os.path.exists(exe):
            exe = None
        if not exe:
            exe = _find_pw_browser()
        browser = pw.chromium.launch(
            headless=headless,
            executable_path=exe,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                # 去掉最常见的自动化特征，否则拼多多二维码接口会直接返回失败
                "--disable-blink-features=AutomationControlled",
            ],
        )
        kwargs = {
            "viewport": {"width": 1440, "height": 900},
            "user_agent": UA_DESKTOP,
            "locale": "zh-CN",
            "timezone_id": "Asia/Shanghai",
        }
        if self.state_file.exists() and not fresh:
            kwargs["storage_state"] = str(self.state_file)
        ctx = browser.new_context(**kwargs)
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        )
        ctx._own_browser = browser  # 便于统一关闭
        return ctx

    def save_state(self, ctx: BrowserContext) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        ctx.storage_state(path=str(self.state_file))

    # ---------------------------------------------------------------- 抓取主流程
    def scrape(self, ctx: BrowserContext) -> ScrapeResult:
        """抓取 + 解析。首次加载慢或网络抖动时重试一次。

        重试的理由：容器里 chromium 刚起或页面偶发慢，一次超时就丢掉
        整轮（30 分钟一轮，丢一轮就是半小时盲区）。
        """
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return self._scrape_once(ctx)
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(5)
        raise last_exc if last_exc else RuntimeError("scrape 失败")

    def _scrape_once(self, ctx: BrowserContext) -> ScrapeResult:
        page = ctx.new_page()
        url = ENTRY_URLS[self.platform]
        page.goto(url, wait_until="domcontentloaded", timeout=120_000)
        page.wait_for_timeout(4000)

        if not self.is_logged_in(ctx):
            return ScrapeResult(self.platform, False, [], "", page.url)

        page = self.navigate_to_list(page)
        self.soft_scroll(page)
        text = page.inner_text("body")
        html = page.content()
        self.dump(page, text, html)
        packages = self.parse(text, html)
        # 会话真伪校验（v1.3.3）：cookie 名还在 ≠ 还能用。
        # 拼多多在会话过期时**不会**跳登录页，而是照常渲染「我的收件」外壳、
        # 列表返回空 —— 光看 cookie 名会一直判「已登录、当前 0 件」，
        # 用户那边早就登出了却永远收不到「请重新扫码」。所以交给各平台补一刀。
        if not self._page_session_ok(html, packages):
            return ScrapeResult(self.platform, False, [], text, page.url,
                                note=self._page_session_note)
        # 「权威」= 拿到了结构化完整列表（rawData），此时 0 件也是可信事实。
        authoritative = self._is_authoritative(html, packages)
        return ScrapeResult(self.platform, True, packages, text, page.url, authoritative)

    # 页面级会话校验：默认不额外判（cookie 名就够）。
    # 只有「页面里能看出真实身份」的平台才覆盖它。
    _page_session_note = "登录态失效"

    def _page_session_ok(self, html: str, packages: list[dict]) -> bool:
        return True

    def login_confirm_blocked(self, page) -> str:
        """页面正处于「需人工完成的验证流程」时，返回原因，暂停真校验。

        默认不拦截。京东扫码后可能被拉到 aq.jd.com 安全验证页：在用户完成
        语音/滑块验证前反复开订单页做真校验既必失败、又像高频自动化访问，
        只会加重风控。所以期间只保持页面与协助画面，等验证完成后再校验。
        """
        return ""

    def _is_authoritative(self, html: str, packages: list[dict]) -> bool:
        """判断本次快照是否可信（可用于判定「某件已不在列表里」）。"""
        return False

    def navigate_to_list(self, page: Page) -> Page:
        """默认：入口页就是列表页。子类可覆盖。"""
        return page

    def soft_scroll(self, page: Page, rounds: int = 8) -> None:
        last = 0
        for _ in range(rounds):
            h = page.evaluate("document.body.scrollHeight")
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(1000)
            if h == last:
                break
            last = h

    def dump(self, page: Page, text: str, html: str = "") -> None:
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = f"{self.account}_{self.platform}_{stamp}"
        (self.dump_dir / f"{base}.txt").write_text(text, encoding="utf-8")
        if html:
            (self.dump_dir / f"{base}.html").write_text(html, encoding="utf-8")
        # 截图用视口而非全页：包裹列表在页面顶部，排查足够；
        # 全页截图 28MB/张，dump/ 每天涨 1.3GB，会把 NAS 撑爆。
        try:
            page.screenshot(path=str(self.dump_dir / f"{base}.png"), full_page=False)
        except Exception:
            pass
        self.prune_dumps()

    def prune_dumps(self, keep_days: int = 3, keep_rounds: int = 60) -> None:
        """清理历史 dump。

        必须做：全页截图单张 28MB，每 30 分钟一轮 ≈ 1.3GB/天，
        而 dump/ 在 WebDAV 共享目录里，不清理会把 NAS 撑爆。
        策略：只保留最近 keep_rounds 轮，且不超过 keep_days 天。
        """
        try:
            files = [p for p in self.dump_dir.glob(f"{self.account}_{self.platform}_*")
                     if p.suffix in (".txt", ".html", ".png")]
        except Exception:
            return
        if not files:
            return
        by_round: dict[str, list] = {}
        for p in files:
            by_round.setdefault(p.stem.rsplit("_", 1)[-1], []).append(p)
        rounds = sorted(by_round.keys())
        expired = set(rounds[:-keep_rounds]) if len(rounds) > keep_rounds else set()
        cutoff = time.time() - keep_days * 86400
        for rnd, group in by_round.items():
            for p in group:
                if rnd in expired:
                    try:
                        p.unlink()
                    except OSError:
                        pass
                    continue
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink()
                except OSError:
                    pass

    def parse(self, text: str, html: str = "") -> list[dict]:
        return []

    # ---------------------------------------------------------------- 登录
    _login_page = None

    def _qr_clip(self, page: Page) -> dict | None:
        """算出二维码在页面里的裁剪框（含 iframe 偏移）；找不到就返回 None。"""
        best = None
        for frame in page.frames:
            try:
                cands = frame.evaluate(_QR_FIND_JS)
            except Exception:
                continue
            if not cands:
                continue
            c = dict(cands[0])
            if frame != page.main_frame:
                # 子 frame 的坐标是 frame 内的，得加上 iframe 在父页面的位置
                try:
                    box = frame.frame_element().bounding_box()
                except Exception:
                    box = None
                if not box:
                    continue
                c = dict(c, x=c["x"] + box["x"], y=c["y"] + box["y"])
            if best is None or c["score"] > best["score"]:
                best = c
        if not best:
            return None
        vp = page.viewport_size or {"width": 1440, "height": 900}
        pad = 14
        x = max(0.0, best["x"] - pad)
        y = max(0.0, best["y"] - pad)
        w = max(60.0, min(vp["width"] - x, best["w"] + pad * 2))
        h = max(60.0, min(vp["height"] - y, best["h"] + pad * 2))
        return {"x": x, "y": y, "width": w, "height": h}

    def _wait_qr_ready(self, page: Page, timeout: float = 12.0) -> dict | None:
        """等二维码真正渲染出来再算裁剪框。

        二维码是异步接口回来才画的，goto 完立刻算经常还是空的；但也不能死等，
        wait_login 每 15 秒刷一次，单次只能给很短的时间窗。
        """
        deadline = time.time() + max(0.0, timeout)
        while True:
            try:
                clip = self._qr_clip(page)
            except Exception:
                clip = None
            if clip:
                return clip
            if time.time() >= deadline:
                return None
            try:
                page.wait_for_timeout(700)
            except Exception:
                time.sleep(0.7)

    def _qr_fail_hint(self, page: Page) -> str:
        """给前端一句能看懂的话：停在哪、页面显示了什么。"""
        url = ""
        try:
            url = (page.url or "")[:120]
        except Exception:
            pass
        head = ""
        try:
            head = " ".join(page.inner_text("body").split())[:60]
        except Exception:
            pass
        msg = "登录页里没找到二维码"
        if url:
            msg += f"（当前停在 {url}）"
        if head:
            msg += f"，页面显示「{head}」"
        return msg + "。请再点一次「绑定 / 重新扫码」；若反复如此，多半是该平台登录页改版了。"

    def _shot(self, page: Page, timeout: float = 12.0) -> bytes:
        """只截二维码区域，找不到就抛 QrNotFound。

        以前找不到码区会「退回整页截图」，那等于把业务页当二维码发给用户
        （2026-10-27 拼多多就是这样：截到的是「暂无全部的包裹」）。整页图对
        扫码没有任何用处，所以这里直接失败，把原因交给前端显示。
        """
        clip = self._wait_qr_ready(page, timeout)
        if not clip:
            raise QrNotFound(self._qr_fail_hint(page))
        return page.screenshot(clip=clip)

    def login_qr(self, ctx: BrowserContext) -> bytes:
        """打开登录页 → 切到扫码登录 → 截图（先给一版，后续会持续刷新）。"""
        page = ctx.new_page()
        url = LOGIN_URLS.get(self.platform, ENTRY_URLS[self.platform])
        page.goto(url, wait_until="domcontentloaded", timeout=120_000)
        page.wait_for_timeout(4000)

        # 淘宝兜底：login.taobao.com 偶尔会被打回首页，而首页只有「亲，请登录」，
        # 直接截首页等于给用户一张电脑版首页（2026-10-21 用户实测反馈）。
        if self.platform == "taobao":
            try:
                txt = page.inner_text("body")
            except Exception:
                txt = ""
            if "扫码" not in txt and ("请登录" in txt or "免费注册" in txt):
                for sel in ("text=亲，请登录", "text=登录"):
                    try:
                        loc = page.locator(sel).first
                        if loc.count() > 0:
                            loc.click(timeout=3000)
                            page.wait_for_timeout(3500)
                            break
                    except Exception:
                        continue

        # 拼多多等平台默认给「手机登录/扫码登录」两个按钮，必须点扫码才会出二维码
        for sel in ("text=扫码登录", "text=扫码", "text=二维码登录"):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=3000)
                    page.wait_for_timeout(2000)
                    break
            except Exception:
                continue

        self._login_page = page
        # 首屏给足时间：二维码是异步拉的，太早截图只会拿到空框。
        return self._shot(page, timeout=15.0)

    @staticmethod
    def _refresh_qr_if_needed(page: Page) -> None:
        """拼多多二维码会过期或加载失败，出现提示时自动点「刷新」。"""
        try:
            txt = page.inner_text("body")
        except Exception:
            return
        if not any(w in txt for w in ("加载失败", "已失效", "二维码失效")):
            return
        for sel in ("text=刷新", "text=点击刷新", "text=重新获取"):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=2500)
                    page.wait_for_timeout(1800)
                    return
            except Exception:
                continue

    def wait_login(self, ctx: BrowserContext, page: Page, png_path: Path,
                   timeout: int = 300, interval: int = 15,
                   should_stop: Callable[[], bool] | None = None,
                   on_tick: Callable | None = None,
                   assist_tick: Callable | None = None) -> bool:
        """保持登录页打开，定期刷新二维码截图，直到登录成功或超时。

        这样做是因为二维码会过期：用户扫的时候必须看到「当前有效」的那一版。
        should_stop：被新的「绑定」点击顶掉时返回 True，这里立刻退出（浏览器由调用方关）。

        ⚠️ 判定「登录成功」不能只看 cookie 名（2026-10-26 实测踩到）：
        拼多多的会话失效后 `PDDAccessToken` 等 cookie **仍然在**，于是
        `is_logged_in()` 每一轮都是 True，扫码任务 15 秒后自己报「登录成功」——
        人根本没扫，状态却翻回「正常」，半小时后定时抓取又判失效。
        用户看到的正是「重新扫码了也没修好」。
        所以这里改成：cookie 变了（真扫了码）或距上次校验够久，才做一次
        [login_confirmed] 真校验；真校验要开一次列表页，不能每 15 秒来一遍。
        """
        deadline = time.time() + timeout
        started = time.time()
        baseline = self._cookie_fingerprint(ctx)
        last_confirm = 0.0
        confirm_every = max(30.0, float(interval) * 2)
        last_heavy = 0.0
        last_block_note = ""
        while time.time() < deadline:
            if assist_tick:
                # 人工协助：1s 一轮把容器浏览器画面/交互转发给前端（前端 1.2s 拉取）。
                # 太密会让 CDP 截屏和前端解码白耗 CPU；太疏则滑块拖不动。
                # 二维码刷新与登录真校验仍按 interval 节奏，避免频繁开列表页。
                try:
                    assist_tick(ctx, page)
                except Exception:
                    pass
                if should_stop and should_stop():
                    return False
                time.sleep(1.0)
                if time.time() - last_heavy < interval:
                    continue
            else:
                time.sleep(interval)
            if should_stop and should_stop():
                return False
            last_heavy = time.time()
            self._refresh_qr_if_needed(page)
            try:
                atomic_write(png_path, self._shot(page, timeout=1.5))
            except Exception:
                pass
            if on_tick:
                try:
                    on_tick(ctx, page)
                except Exception:
                    pass
            # 安全验证页（如京东 aq.jd.com/certified）：暂停真校验，保持页面等
            # 用户在人工协助里完成验证；否则每 30 秒开一次订单页必失败还加风控。
            blocked = ""
            try:
                blocked = self.login_confirm_blocked(page) or ""
            except Exception:
                blocked = ""
            if blocked:
                if blocked != last_block_note:
                    _diag = getattr(self, "_log_diag", None)
                    if _diag:
                        _diag(f"{self.account}_{self.platform} {blocked}，"
                              f"暂停真校验，等待完成验证")
                last_block_note = blocked
                continue
            if last_block_note:
                _diag = getattr(self, "_log_diag", None)
                if _diag:
                    _diag(f"{self.account}_{self.platform} 已离开安全验证页，恢复真校验")
                last_block_note = ""
            # cookie 判定 或「页面已跳到登录后业务页」只用来触发真校验，
            # 绝不能直接当成功信号。
            # 2026-12-04 用户实测：京东从 home.jd.com 入口出码时，未扫码就停在
            # 这个「业务页」域名下，旧逻辑 `if by_url: return True` 第一轮就报
            # 「绑定成功」，但 state 里根本没有登录 cookie。现在必须同时满足：
            #   1) cookie 指纹变了（人真的扫了码 / 在协助画面里登录了）；
            #   2) login_confirmed 真校验通过（看页面身份，不只看 cookie 名）。
            by_cookie = self.is_logged_in(ctx)
            by_url = self.login_redirect_ok(page)
            if not by_cookie and not by_url:
                continue
            scanned = self._cookie_fingerprint(ctx) != baseline
            now = time.time()
            # 2026-12-05 修复：协助登录时页面已到 orders.html/index.html 这类
            # 「登录后业务页」，但 cookie 指纹可能没变化（平台复用 token / 同名同值），
            # 旧逻辑 `if not scanned: continue` 会静默卡住、直到超时都不做真校验。
            # 兜底：页面 URL 稳定落在业务页且已过 confirm_every，也触发一次真校验。
            # 安全性由 login_confirmed 保证——它开列表页看 phoneList/包裹身份，
            # 不是只看 URL，所以京东那种「停在首页但未扫码」仍不会被误判成功。
            # 只用「深度业务页」做兜底信号：orders.html / personal.html /
            # mycenter 这类必须登录后才能到达的页面。排除 home.jd.com、
            # m.jd.com/ 这类未登录也能停的首页，否则京东未扫码会被兜底误判。
            strict_url = False
            try:
                _u = (page.url or "").lower() if page else ""
                strict_url = any(
                    k in _u for k in (
                        "orders.html", "personal.html", "mycenter",
                        "buyertrade.taobao.com", "i.taobao.com/my_itaobao",
                    )
                )
            except Exception:
                pass
            url_signal = strict_url and (now - started) >= confirm_every
            if not scanned and not url_signal:
                try:
                    _diag = getattr(self, '_log_diag', None)
                    if _diag and by_url:
                        _diag(f"{self.account}_{self.platform} 登录判定: 页面已在业务页但 cookie 未变，等待真校验窗口")
                except Exception:
                    pass
                continue
            if now - last_confirm < confirm_every:
                continue
            last_confirm = now
            # 2026-12-05：协助登录排障日志。京东/拼多多改用「cookie 变了 + 真校验」
            # 双重条件后，曾出现用户在协助画面里登录成功、页面已到 orders.html，
            # 但 wait_login 迟迟不返回 done 的情况。这里把每一步判定打出来，
            # 便于从 supervisor-scrapers.log 直接看到卡在哪个条件，而不是靠猜。
            try:
                _diag = getattr(self, '_log_diag', None)
                if _diag:
                    _diag(f"{self.account}_{self.platform} 登录判定: by_cookie={by_cookie} "
                          f"by_url={by_url} scanned={scanned} url={(page.url or '')[:80]}")
            except Exception:
                pass
            confirmed = self.login_confirmed(ctx)
            try:
                _diag = getattr(self, '_log_diag', None)
                if _diag:
                    _diag(f"{self.account}_{self.platform} 真校验结果={confirmed}")
            except Exception:
                pass
            if confirmed:
                try:
                    atomic_write(png_path, self._shot(page, timeout=1.5))
                except Exception:
                    pass
                return True
        return False

    @staticmethod
    def _cookie_fingerprint(ctx: BrowserContext) -> dict:
        """cookie 名→值。扫码成功后平台会下发新 token，值一变就说明"人真扫了"。"""
        try:
            return {c["name"]: c["value"] for c in ctx.cookies()}
        except Exception:
            return {}

    def login_confirmed(self, ctx: BrowserContext) -> bool:
        """扫码后的**真校验**。默认退回 cookie 名判断（淘宝可用这种稳定组合）。

        拼多多和京东都覆盖了它：
        - 拼多多 cookie 名在会话失效后仍然存在（phoneList 中间态）；
        - 京东新版 cookie 改名，匿名访问 home.jd.com 也会下发 JSESSIONID/__jda。
        这两家只看 cookie 名会「没扫就绑定成功」，必须看页面里的真实身份。
        """
        return self.is_logged_in(ctx)


# ---------------------------------------------------------------- PDD
class PddScraper(Scraper):
    platform = "pdd"
    display = "拼多多"

    def parse(self, text: str, html: str = "") -> list[dict]:
        from parsers.pdd import parse_page  # 延迟导入，便于单测
        return parse_page(text, html)

    def _is_authoritative(self, html: str, packages: list[dict]) -> bool:
        """页面内嵌 rawData 且「我的收件」确实渲染出来，才算权威快照。

        以前要求「list 非空」才算权威，导致包裹全部取走后永远判非权威，
        自动已取逻辑对拼多多失效。现在补一条：expressListData 存在且页面
        明确显示「暂无全部的包裹」，同样视为权威（空 = 真的没有）。
        """
        from parsers.pdd import _iter_express_items, extract_raw_data
        raw = extract_raw_data(html) if html else None
        if not raw:
            return False
        if _iter_express_items(raw):
            return True
        store = (raw or {}).get("store") or {}
        return (isinstance(store.get("expressListData"), (dict, list))
                and "暂无全部的包裹" in (html or ""))

    # ── 会话真伪（v1.3.3，2026-10-26 用户「拼多多账号确认已失效但显示正常」）
    #
    # 判定依据是**页面里的身份信息**，不是 cookie 名：
    # 拼多多登录态的原始字段在 rawData.store.phoneList（该账号绑定的手机号，
    # 形如 [{"mock_mobile": "188****1072", ...}]）。会话失效后 PDD 不跳登录页，
    # 而是返回一个匿名外壳：phoneList 变成 []、包裹列表也是 []。
    #
    # 实测对照（2026-10-26 22:42 的两份 dump）：
    #   user2_pdd：phoneList 有 1 项、list 5 条 → 真登录
    #   wo_pdd    ：phoneList 为 []、list 0 条、页面写「暂无全部的包裹」→ 假登录
    # 两者 cookie 名完全一样（PDDAccessToken / pdd_user_id / pdd_user_uin 都在），
    # 所以「按 cookie 名判登录」这件事在拼多多上根本靠不住。
    _page_session_note = "登录态已失效（页面无绑定手机号，拼多多已静默登出，请重新扫码）"

    @staticmethod
    def _looks_like_login_page(html: str) -> bool:
        """页面是不是拼多多登录页（被踢出登录后落到这里）。

        实测特征（2026-12-19 shichunfeng_pdd dump）：title=登录，正文只有
        「手机登录 / 扫码登录 / 发送验证码 / 同意服务协议与隐私政策」，
        没有 window.rawData。单独出现某个词可能误伤正常页，所以要求
        title 或「扫码登录+发送验证码+手机登录」这组组合同时出现。
        """
        if not html:
            return False
        if "<title>登录</title>" in html:
            return True
        return all(k in html for k in ("手机登录", "扫码登录", "发送验证码"))

    def _page_session_ok(self, html: str, packages: list[dict]) -> bool:
        # 有件就一定是登录态，不做多余判断（防止平台改字段后误报失效）
        if packages:
            return True
        from parsers.pdd import extract_raw_data
        raw = extract_raw_data(html) if html else None
        if raw is not None:
            store = raw.get("store") or {}
            phones = store.get("phoneList")
            # 只有「明确拿到 phoneList 且为空」才判失效；
            # 字段缺失时保持原判（宁可漏报，不要天天误报失效去扫一次码）
            if isinstance(phones, list) and not phones:
                self._page_session_note = (
                    "登录态已失效（页面无绑定手机号，拼多多已静默登出，请重新扫码）")
                return False
            return True
        # 没有 rawData：除了「静默登出的匿名壳」，还可能是被踢回了登录页。
        # 旧逻辑在 rawData/phoneList 取不到时直接放行 → 登录页被当成已登录，
        # 每轮报「已登录但未解析到包裹」还反复发恢复通知（2026-12-19 实测）。
        if self._looks_like_login_page(html):
            self._page_session_note = "页面已跳转到拼多多登录页，请重新扫码登录"
            return False
        # 拿不到 rawData 也不像登录页：保持原判（宁可漏报，不要误报）
        return True

    def login_confirmed(self, ctx: BrowserContext) -> bool:
        """扫码后开一次列表页，用页面里的 phoneList 确认身份（而不是看 cookie 名）。

        代价是每次校验多开一个页面（约 5-8 秒），所以 [wait_login] 只在
        「cookie 变了」或「距上次校验 ≥30 秒」时才调它。
        """
        page = ctx.new_page()
        try:
            page.goto(ENTRY_URLS["pdd"], wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)
            html = page.content()
            packages = self.parse(page.inner_text("body"), html)
            return self._page_session_ok(html, packages)
        except Exception:
            return False
        finally:
            try:
                page.close()
            except Exception:
                pass


# ---------------------------------------------------------------- 淘宝
class TaobaoScraper(Scraper):
    platform = "taobao"
    display = "淘宝"

    def scrape(self, ctx: BrowserContext) -> ScrapeResult:
        """淘宝走接口，不开页面：用登录态直接调菜鸟驿站多站点包裹列表。"""
        if not self.is_logged_in(ctx):
            return ScrapeResult(self.platform, False, [], "", ENTRY_URLS[self.platform])
        # 只带淘宝系的 cookie，并按名字去重（同名取后写入的）。
        # 直接把 ctx.cookies() 全拼上会出现同名不同域的多份，服务端可能取到旧值。
        jar: dict[str, str] = {}
        for c in ctx.cookies():
            dom = c.get("domain") or ""
            if not any(dom.endswith(d) for d in ("taobao.com", "tmall.com", "alicdn.com")):
                continue
            jar[c["name"]] = c["value"]
        cookies = "; ".join(f"{k}={v}" for k, v in jar.items())
        from taobao_api import LAST_STATE, query_pickups
        pkgs = query_pickups(cookies, self.dump_dir, account=self.account)
        # 接口 SUCCESS 时，「0 件」是可信事实（而不是解析失败），
        # 只有此时才允许用「本次没出现」去推进/失效老件。
        return ScrapeResult(self.platform, True, pkgs, "",
                            ENTRY_URLS[self.platform],
                            authoritative=bool(LAST_STATE.get("ret_ok")))

    ORDER_URLS = [
        "https://buyertrade.taobao.com/trade/itemlist/list_bought_items.htm",
        "https://www.taobao.com/",
    ]

    def navigate_to_list(self, page: Page) -> Page:
        for url in self.ORDER_URLS:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=120_000)
                page.wait_for_timeout(3000)
                txt = page.inner_text("body")
                if "订单" in txt or "待收货" in txt or "取件" in txt:
                    return page
            except Exception:
                continue
        return page

    def parse(self, text: str, html: str = "") -> list[dict]:
        # 页面结构未验证前，只做「有取件码就报」的保守解析，避免误报
        from parsers.generic import parse_labeled_codes
        return parse_labeled_codes(text, platform="taobao")


# ---------------------------------------------------------------- 京东
class JdScraper(Scraper):
    platform = "jd"
    display = "京东"

    # 京东短效 token：这些是「访问页面后服务端 Set-Cookie 续期」的凭证，
    # 有效期通常几小时到一天（线上实测 sdtoken / mba_sid / __jdb 当天到期）。
    # 只要每轮采集真的打开一次京东业务页，服务端就会把它们往后顺延。
    VOLATILE_COOKIES = ("sdtoken", "mba_sid", "__jdb", "lstoken", "wxa_level")

    @staticmethod
    def _is_aq_verify_url(url: str) -> bool:
        """是不是京东安全验证页（aq.jd.com/certified 等）。

        2026-12-19 实测扫码登录后被跳到这里：headless 容器无法自己完成语音/
        滑块验证；这里必须识别出来，既不能当已登录，也不该反复真校验。
        """
        u = (url or "").lower()
        return "aq.jd.com" in u

    def login_confirm_blocked(self, page) -> str:
        try:
            url = page.url or ""
        except Exception:
            return ""
        if self._is_aq_verify_url(url):
            return "页面进入京东安全验证（aq.jd.com/certified），需人工完成验证"
        return ""

    @staticmethod
    def volatile_token_ttl(ctx: BrowserContext) -> tuple[int, str]:
        """返回最短命的短效 token（剩余秒数, 名字）；无 session 到期 cookie 时返回大数。

        用于保活观测：续期成功 → ttl 明显变大；一直很小说明访问没触发续期。
        """
        now = time.time()
        best_sec = 10 ** 9
        best_name = ""
        try:
            cookies = ctx.cookies()
        except Exception:
            return best_sec, best_name
        for c in cookies:
            if c.get("name") not in JdScraper.VOLATILE_COOKIES:
                continue
            exp = c.get("expires", -1)
            if not exp or exp <= 0:  # session cookie：不受到期时间约束
                continue
            left = int(exp - now)
            if left < best_sec:
                best_sec, best_name = left, c.get("name", "")
        return best_sec, best_name

    def keep_alive(self, ctx: BrowserContext) -> tuple[bool, int, str]:
        """京东保活：轻量访问一次首页，触发服务端 Set-Cookie 续期短效 token。

        与 scrape 分开，是因为「保活」只需打开页面，不需要抓订单列表，
        更轻、更快，可以比采集更频繁地跑（独立心跳）。返回：
          (页面是否仍处登录态, 续期后最短 token 剩余秒数, token 名)
        不写 state：由调用方决定是否 save_state，避免把失效态误写回。
        """
        before, before_name = self.volatile_token_ttl(ctx)
        page = ctx.new_page()
        ok = False
        try:
            page.goto("https://home.jd.com/", wait_until="domcontentloaded",
                      timeout=60_000)
            # 拟人化：秒开秒关是最明显的机器特征。停留 4-9 秒并轻微滚动，
            # 让页面产生正常的浏览行为，降低被风控标记的概率。
            page.wait_for_timeout(random.randint(4000, 9000))
            try:
                page.mouse.wheel(0, random.randint(300, 900))
                page.wait_for_timeout(random.randint(600, 1600))
            except Exception:
                pass
            try:
                text = page.inner_text("body") or ""
            except Exception:
                text = ""
            # 未登录访问首页会 302 到 passport 登录页（body 里是「手机扫码安全登录 /
            # 账号密码登录」，并没有「请登录」三字）。所以必须同时看 URL 和页面内容：
            # 1) URL 落到 passport/login → 一定未登录；
            # 2) 出现登录表单特征词 → 未登录；
            # 3) 既没跳登录页、也没有登录表单 → 登录态有效（不依赖首页具体文案，
            #    因为首页已登录时不一定显示「我的订单」）。
            url = (page.url or "").lower()
            on_login_page = (any(bad in url for bad in ("passport.", "login", "signin"))
                             or self._is_aq_verify_url(url))
            login_form = any(k in text for k in (
                "手机扫码安全登录", "账号密码登录", "立即注册", "密码登录", "短信登录"))
            ok = (not on_login_page) and (not login_form)
        except Exception:
            ok = False
        finally:
            try:
                page.close()
            except Exception:
                pass
        after, after_name = self.volatile_token_ttl(ctx)
        diag = getattr(self, "_log_diag", None)
        if diag:
            diag(f"[jd-keepalive] {self.account} 登录态={ok} "
                 f"短效token {before_name}={before}s → {after_name}={after}s")
        return ok, after, after_name

    def login_confirmed(self, ctx: BrowserContext) -> bool:
        """京东真校验：打开订单页看是否真的登录，不只看 cookie 名。

        京东 2026-12 起扫码后不再下发 pt_key/pt_pin，而匿名访问
        home.jd.com 也会下发 JSESSIONID/__jda —— 老组合会误判「没扫也登录」。
        页面里的「你好，请登录 / 立即登录」和「我的订单 / 待收货」才是可靠信号。
        """
        if not self.is_logged_in(ctx):
            return False
        page = ctx.new_page()
        try:
            page.goto("https://trade.m.jd.com/order/orderlist_jdm.shtml",
                      wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)
            if self._is_aq_verify_url(page.url or ""):
                return False
            from urllib.parse import urlsplit
            _sp = urlsplit(page.url or "")
            url = ((_sp.netloc or "") + (_sp.path or "")).lower()
            if any(bad in url for bad in ("passport.", "login", "signin")):
                return False
            try:
                text = page.inner_text("body") or ""
            except Exception:
                return False
            if "请登录" in text and "我的订单" not in text:
                return False
            return any(k in text for k in ("我的订单", "待收货", "待付款", "待评价", "订单"))
        except Exception:
            return False
        finally:
            try:
                page.close()
            except Exception:
                pass

    def scrape(self, ctx: BrowserContext) -> ScrapeResult:
        """京东：打开订单页，监听 orderList 响应，按原项目规则解析。

        保活要点（2026-12-05）：不再用 is_logged_in 的 cookie 名硬判定提前 return。
        京东新版登录态的 JSESSIONID/pin 是 session cookie、不落 storage_state，
        每轮新建 context 都会判定「未登录」→ 连页面都不打开 → 短效 token 无法续期。
        改为「总是打开订单页」：服务端会顺带 Set-Cookie 续期短效 token，
        再按页面内容（登录/订单字样）判定登录态。这样保活和抓取合二为一。
        """
        page = ctx.new_page()
        captured: list[str] = []

        def on_response(resp):
            try:
                url = resp.url.lower()
                if "orderlist" not in url and "order/list" not in url:
                    return
                txt = resp.text()
                if "orderList" in txt and len(txt) > 200:
                    captured.append(txt)
            except Exception:
                pass

        page.on("response", on_response)
        try:
            page.goto("https://trade.m.jd.com/order/orderlist_jdm.shtml",
                      wait_until="domcontentloaded", timeout=120_000)
            page.wait_for_timeout(5000)
            self.soft_scroll(page, rounds=4)
            page.wait_for_timeout(2000)
        except Exception:
            pass

        # 页面级登录判定：cookie 名不可靠，页面内容才是事实。
        try:
            from urllib.parse import urlsplit
            _sp = urlsplit(page.url or "")
            # 只看域名+路径，不看 query：aq 页 URL 里带 o=LOGIN，按整串查 login
            # 会把「安全验证」误报成普通登录页（2026-12-19 单测踩到）。
            url = ((_sp.netloc or "") + (_sp.path or "")).lower()
            body = page.inner_text("body") if page else ""
        except Exception:
            url, body = "", ""
        if self._is_aq_verify_url(page.url or ""):
            self.dump(page, body)
            return ScrapeResult(self.platform, False, [], "", page.url,
                                note="被京东安全验证页拦截（aq.jd.com），请重新扫码验证或更新 Cookie")
        if any(bad in url for bad in ("passport.", "login", "signin")):
            self.dump(page, body)
            return ScrapeResult(self.platform, False, [], "", page.url,
                                note="登录页，登录态已失效")
        if "请登录" in body and "我的订单" not in body:
            self.dump(page, body)
            return ScrapeResult(self.platform, False, [], "", page.url,
                                note="页面显示请登录，登录态已失效")

        if not captured:
            self.dump(page, body)
            # 走到了订单页、也没跳登录页：即便没抓到列表也算登录态有效
            # （这样 run_once 会 save_state，把刚续期的 cookie 写回去）。
            return ScrapeResult(self.platform, True, [], "", page.url)

        from jd_api import parse_order_list
        pkgs = parse_order_list(max(captured, key=len))
        return ScrapeResult(self.platform, True, pkgs, "", page.url)

    ORDER_URLS = [
        "https://order.jd.com/center/list.action",
        "https://home.jd.com/",
    ]

    def navigate_to_list(self, page: Page) -> Page:
        for url in self.ORDER_URLS:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=120_000)
                page.wait_for_timeout(3000)
                txt = page.inner_text("body")
                if "订单" in txt or "待收货" in txt:
                    return page
            except Exception:
                continue
        return page

    def parse(self, text: str, html: str = "") -> list[dict]:
        from parsers.generic import parse_labeled_codes
        return parse_labeled_codes(text, platform="jd")


# ---------------------------------------------------------------- 社交电商（快手 / 抖音 / 得物）
class SocialScraper(Scraper):
    """快手、抖音、得物的通用抓取器。

    这三家没有像淘宝菜鸟那样稳定的公开接口，页面结构也会改版，统一走：
      打开订单/物流页 → 监听含取件码线索的 XHR 响应 → 连同可见文本交给
      parsers/social.py 保守解析。解析规则集中在一处，拿到真实 dump 后
      只改解析器即可，不必动抓取框架。
    """
    ORDER_URLS: tuple[str, ...] = ()
    blob_hint = re.compile(r"(取件|提货|取货|自提|pickup|驿站|快递柜|物流|express|logistic|waybill)",
                           re.I)

    def scrape(self, ctx: BrowserContext) -> ScrapeResult:
        if not self.is_logged_in(ctx):
            return ScrapeResult(self.platform, False, [], "", ENTRY_URLS[self.platform])

        page = ctx.new_page()
        captured: list[str] = []

        def on_response(resp):
            try:
                url = resp.url.lower()
                # 只看可能带物流/取件信息的请求，跳过图片/js/css/字体
                if any(url.endswith(ext) for ext in
                       (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".js",
                        ".css", ".woff", ".woff2", ".ico", ".mp4")):
                    return
                txt = resp.text()
                if len(txt) < 40 or not self.blob_hint.search(txt):
                    return
                captured.append(txt)
            except Exception:
                pass

        page.on("response", on_response)
        try:
            self.navigate_to_list(page)
            self.soft_scroll(page, rounds=5)
            page.wait_for_timeout(1500)
        except Exception:
            pass

        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
        try:
            html = page.content()
        except Exception:
            html = ""
        self.dump(page, text, html)

        from parsers.social import parse_all
        pkgs = parse_all(text, captured, self.platform)
        return ScrapeResult(self.platform, True, pkgs, text, page.url,
                            authoritative=bool(captured))

    def navigate_to_list(self, page: Page) -> Page:
        for url in self.ORDER_URLS or (ENTRY_URLS[self.platform],):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=120_000)
                page.wait_for_timeout(4000)
                return page
            except Exception:
                continue
        return page

    def parse(self, text: str, html: str = "") -> list[dict]:
        from parsers.social import parse_text
        return parse_text(text, self.platform)


class KuaishouScraper(SocialScraper):
    platform = "kuaishou"
    display = "快手"
    ORDER_URLS = (
        "https://www.kuaishou.com/?isHome=1",
        "https://www.kuaishou.com/order/list",
    )


class DouyinScraper(SocialScraper):
    platform = "douyin"
    display = "抖音"
    ORDER_URLS = (
        "https://www.douyin.com/mall",
        "https://www.douyin.com/user/self?showTab=order",
    )


class DewuScraper(SocialScraper):
    platform = "dewu"
    display = "得物"
    ORDER_URLS = (
        "https://www.dewu.com/",
        "https://www.dewu.com/user/order",
    )


SCRAPERS: dict[str, type[Scraper]] = {
    "pdd": PddScraper,
    "taobao": TaobaoScraper,
    "jd": JdScraper,
    # 快手 / 抖音 / 得物采集器暂不启用：类和 parsers/social.py 保留，
    # 页面/风控稳定后再解开下面三行，并同步恢复 config.json、
    # main.PLATFORMS、前台平台列表与图标。
    # "kuaishou": KuaishouScraper,
    # "douyin": DouyinScraper,
    # "dewu": DewuScraper,
}
