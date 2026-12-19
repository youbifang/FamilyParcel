#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三家平台定时抓取 → 上报 parcel-hub（服务端常驻，替代手机 App）

运行：
    python run_scrapers.py --config config.json

工作方式：
    for 每个账号 × 每个平台：
        打开浏览器（复用登录态）→ 判断是否登录
          已登录：抓列表页 → 解析取件码 → POST /api/v1/report
          未登录：截二维码 → 落盘 → qq-bridge 推「点开链接扫码」
    每轮间隔 interval_min 分钟，重启容器不丢登录态（state/*.json）

改解析逻辑只需改 parsers/ 并重启容器，不用重新打包 App。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error, request
from urllib.parse import unquote

from playwright.sync_api import sync_playwright

from scrapers import SCRAPERS, atomic_write, QrNotFound
import alerting

HERE = Path(__file__).resolve().parent
DEFAULTS = {
    # 默认不带任何账号：账号只能由管理员 / 组长在后台创建后同步进来。
    "accounts": [],
    # 快手 / 抖音 / 得物暂不启用：抓取器与解析器代码保留，成熟后再放开。
    "platforms": ["pdd", "taobao", "jd"],
    "interval_min": 30,
    # 京东单独降频（分钟）。京东风控对自动化访问极敏感：实测「每 15 分钟采集
    # + 每 5 分钟保活」= 每天约 400 次访问，账号绑定不到 19 小时 pt_key 就被
    # 强制吊销（正常应 7-30 天）。这里给京东单独设更长的最小间隔，淘宝/拼多多
    # 仍按 interval_min。0 或负数表示不限制。
    "jd_interval_min": 120,
    # 京东独立保活心跳（分钟）：0 = 关闭（默认）。京东每轮采集本身就会打开业务页
    # 触发 Set-Cookie 续期，独立心跳只在「采集长期失败」时才有意义；默认关闭，
    # 避免额外访问叠加风控。需要时再调成 240 之类的大值。
    "jd_keepalive_min": 0,
    # 访问间隔随机抖动比例（0.2 = ±20%）。固定节奏是最容易被识别的机器特征，
    # 抖动后每次实际间隔在 [base*(1-r), base*(1+r)] 内随机。
    "jd_jitter": 0.2,
    "dry_run": True,
    "hub": {"url": "http://127.0.0.1:8790", "token": ""},
    "qq": {"url": "http://127.0.0.1:8787/notify", "token": "", "target": "group"},
    "qr": {"port": 8791, "token": "", "base": ""},
    "login_wait_sec": 300,
    # 定时任务是否在未登录时就地等扫码。
    # 默认 False：未绑定/掉登录态的平台直接跳过，等 Web 端「绑定」处理，
    # 避免几个平台串行等待把一轮拖到远超 interval_min。
    "wait_on_login": False,
    "state_dir": str(HERE / "state"),
    "dump_dir": str(HERE / "dump"),
}

QR_DIR = HERE / "state" / "qr"


def bind_time(cfg: dict, key: str) -> str:
    """登记并返回「首次绑定时间」。

    以前页面上的「绑定时间」取的是 state/<key>.json 的 mtime，而定时任务每轮
    成功都会重写该文件 → 绑定时间等于最近一轮抓取时间，完全不是绑定时间。
    现在首次保存登录态时登记一次，之后不再变化。
    """
    d = Path(cfg.get("state_dir") or (HERE / "state"))
    f = d / "bind_times.json"
    try:
        st = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except Exception:
        st = {}
    if key not in st:
        st[key] = time.strftime("%Y-%m-%d %H:%M")
        try:
            d.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(f)
        except Exception:
            pass
    return st.get(key, "")


def set_status(cfg: dict, key: str, ok: bool, note: str = "") -> None:
    """记录某账号×平台「最近一轮登录态是否有效」，供 Web 端展示真实状态。

    只靠 state/<key>.json 是否存在判断「已绑定」是不够的：cookie 过期后文件还在，
    页面仍显示已绑定，用户就不知道为什么抓不到件。
    """
    try:
        d = Path(cfg.get("state_dir") or (HERE / "state"))
        f = d / "last_status.json"
        st = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        st[key] = {"ok": bool(ok), "ts": time.time(), "note": note}
        d.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)
    except Exception:
        pass
def bind_age_hours(cfg: dict, key: str) -> float | None:
    """返回该账号×平台「距绑定过去了多少小时」；没有记录时返回 None。

    用于识别风控吊销：京东 pt_key 正常能活 7-30 天，若绑定后一两天内就失效，
    基本可以确定是自动化访问触发风控被强制吊销，而不是自然过期。
    """
    d = Path(cfg.get("state_dir") or (HERE / "state"))
    f = d / "bind_times.json"
    try:
        st = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        raw = st.get(key)
        if not raw:
            return None
        ts = time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M"))
        return max(0.0, (time.time() - ts) / 3600.0)
    except Exception:
        return None


def risk_control_suspect(cfg: dict, key: str, platform: str) -> bool:
    """绑定后 48 小时内就失效，判定为疑似风控吊销（仅京东这类有长效凭证的平台）。"""
    if platform != "jd":
        return False
    age = bind_age_hours(cfg, key)
    return age is not None and age < 48


# 秒：任务等待超过这个时长后再点「绑定」，视为二维码已过期，换一个新 worker 重新出码。
QR_REFRESH_AFTER = 150
_recent_notice: dict[str, float] = {}


LOG_FILE = Path(os.getenv("SCRAPER_LOG", str(HERE / "dump" / "run.log")))


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# 把 run.log 的 logger 注入淘宝接口，抓不到件时能看到 ret / HTTP 状态
try:
    import taobao_api as _taobao_api
    _taobao_api.set_logger(log)
except Exception:
    pass


# ---------------------------------------------------------------- 按需登录（Web 端触发）
_LOGIN_LOCK = threading.RLock()
_LOGIN_TASKS: dict[str, dict] = {}

# 人工协助：把容器里那台浏览器的实时画面发给前端，用户自己点/输入，
# 用来过京东 aq.jd.com/certified 语音验证、滑块、短信码这类机器过不去的关。
# 会话随登录任务创建，任务结束即失效；操作只作用于当前任务的 page。
_ASSIST_SESSIONS: dict[str, dict] = {}
_ASSIST_KINDS = ("click", "drag", "type", "press", "scroll", "wait", "navigate")


def _assist_session(key: str, **kw) -> dict:
    with _LOGIN_LOCK:
        sess = _ASSIST_SESSIONS.setdefault(
            key, {"key": key, "actions": [], "state": "connecting"})
        sess.update(kw)
        sess["ts"] = time.time()
        return dict(sess)


def _assist_view(key: str, since: float = 0) -> dict:
    """只返回前端需要的字段；未变化的画面不再重复传大段 base64。"""
    with _LOGIN_LOCK:
        sess = _ASSIST_SESSIONS.get(key)
        if not sess:
            return {"state": "connecting",
                    "message": "正在等待采集器打开浏览器…"}
        view = {k: sess.get(k) for k in
                ("state", "mime", "url", "error", "message", "ts", "vw", "vh")}
        try:
            fresh = float(sess.get("ts") or 0) > float(since or 0)
        except (TypeError, ValueError):
            fresh = True
        if fresh and sess.get("shot"):
            view["shot"] = sess["shot"]
        view["pending"] = len(sess.get("actions") or [])
        return view


def _assist_shot(key: str, page) -> None:
    """把当前页面截图（JPEG/base64）写入会话，供前端实时查看。

    旧实现用 page.screenshot(timeout=3)：京东登录页字体/脚本加载慢时，
    Playwright 会一直等页面稳定，3 秒必超时，异常又被吞掉 —— 前端就永远停在
    「正在连接采集器画面…」。现在优先走 CDP 截屏（不等字体/动画），
    失败再退回 Playwright 并用更宽松的 8 秒；任何失败都会把原因写进 view，
    不再让前端猜。
    """
    import base64
    url = ""
    try:
        url = (page.url or "")[:200]
    except Exception:
        pass
    try:
        data = ""
        cdp = None
        try:
            cdp = page.context.new_cdp_session(page)
            shot = cdp.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": 65,
                "fromSurface": True, "captureBeyondViewport": False,
            })
            data = shot.get("data") or ""
        except Exception:
            data = ""
        finally:
            if cdp:
                try:
                    cdp.detach()
                except Exception:
                    pass
        if not data:
            jpg = page.screenshot(type="jpeg", quality=65, full_page=False,
                                  timeout=8000, animations="disabled")
            data = base64.b64encode(jpg).decode("ascii")
        vw = vh = 0
        try:
            size = page.viewport_size or {}
            vw, vh = int(size.get("width") or 0), int(size.get("height") or 0)
        except Exception:
            pass
        _assist_session(key, state="live", shot=data, mime="image/jpeg",
                        url=url, error="", message="", vw=vw, vh=vh)
    except Exception as exc:
        _assist_session(key, state="error", url=url,
                        error=f"{type(exc).__name__}: {str(exc)[:120]}")


def _assist_end(key: str, state: str = "closed") -> None:
    """登录任务结束：停止画面轮询，清掉未执行的操作，避免串到下一次。"""
    with _LOGIN_LOCK:
        sess = _ASSIST_SESSIONS.get(key)
        if sess:
            sess["state"] = state
            sess["actions"] = []
            sess["ts"] = time.time()


def _assist_drag(page, act: dict) -> None:
    """在采集器浏览器里模拟真人拖动滑块：按下 → 分步移动 → 松开。

    前端把用户在画面上按住拖动的【起点、终点、耗时】传进来。我们不能瞬间把
    鼠标从起点跳到终点（滑块/拼图验证会判定为机器），所以：
      - 步数按拖动距离估算（约 8px 一步，至少 8 步）；
      - 每步之间按总耗时均摊一个短停顿（上限 30ms/步，避免拖太久）；
      - y 轴加 ±1px 的极小抖动，更像真人手抖，但仍能精准落到目标缺口。
    京东 aq.jd.com 的拼图滑块对直线匀速瞬移敏感，这样处理通过率明显更高。
    """
    x1 = float(act.get("x") or 0)
    y1 = float(act.get("y") or 0)
    x2 = float(act.get("x2") or 0)
    y2 = float(act.get("y2") or 0)
    ms = float(act.get("ms") or 0)
    distance = max(abs(x2 - x1), abs(y2 - y1))
    steps = max(8, min(int(distance / 8) + 1, 60))
    # 让每步停顿贴近用户实际拖动速度，但限制在 4~30ms，避免一次操作卡太久。
    pause = 0.0
    if ms > 0:
        pause = max(0.004, min(ms / 1000.0 / steps, 0.03))

    page.mouse.move(x1, y1)
    page.mouse.down()
    try:
        for i in range(1, steps + 1):
            ratio = i / steps
            nx = x1 + (x2 - x1) * ratio
            ny = y1 + (y2 - y1) * ratio
            if 0 < i < steps:
                ny += 1 if i % 2 else -1  # ±1px 手抖
            page.mouse.move(nx, ny)
            if pause:
                page.wait_for_timeout(max(1, int(pause * 1000)))
    finally:
        page.mouse.up()


def _assist_act(key: str, action: dict) -> dict:
    """前端把点击/输入放进队列，登录 worker 在浏览器线程里执行。"""
    kind = str(action.get("kind") or "")
    if kind not in _ASSIST_KINDS:
        return {"ok": False, "error": "不支持的操作类型"}
    with _LOGIN_LOCK:
        sess = _ASSIST_SESSIONS.setdefault(
            key, {"key": key, "actions": [], "state": "connecting"})
        acts = sess.setdefault("actions", [])
        if len(acts) >= 20:
            return {"ok": False, "error": "操作队列已满，请稍后再试"}
        act = dict(action)
        if kind == "type":
            act["text"] = str(act.get("text") or "")[:200]
        if kind == "navigate":
            # 目标必须是白名单键名（如 jd-h5），不是 URL —— 防 SSRF。
            act["target"] = str(act.get("target") or "")[:40]
        for field in ("x", "y", "x2", "y2", "dy", "ms"):
            if field in act:
                try:
                    act[field] = float(act[field])
                except (TypeError, ValueError):
                    act[field] = 0
        acts.append(act)
        sess["ts"] = time.time()
    return {"ok": True}


def _task_key(account: str, platform: str) -> str:
    return f"{account}_{platform}"


def _set_task(key: str, **kw) -> dict:
    with _LOGIN_LOCK:
        t = _LOGIN_TASKS.setdefault(key, {"key": key, "state": "idle"})
        t.update(kw)
        if kw.get("state") in ("done", "error", "timeout"):
            _assist_end(key)
        return dict(t)


def start_login_task(cfg: dict, account: str, platform: str, force: bool = False) -> dict:
    """Web 端点「绑定账号」用：按需触发某账号某平台的扫码登录。

    复用定时任务里那套 open_context/login_qr/wait_login 逻辑，
    区别只是由人按需触发，而不是等定时轮询发现未登录。

    重要：二维码 2 分钟左右就过期。如果任务已经等待超过 QR_REFRESH_AFTER 秒，
    再点「绑定」必须换一个新的 worker（旧 worker 会被 gen 校验劝退），
    否则会把几分钟前那张早已失效的二维码又显示一遍，用户怎么扫都扫不上。
    """
    key = _task_key(account, platform)
    gen = uuid.uuid4().hex
    with _LOGIN_LOCK:
        cur = _LOGIN_TASKS.get(key)
        if cur and cur.get("state") in ("running", "waiting"):
            if not force and time.time() - float(cur.get("started") or 0) < QR_REFRESH_AFTER:
                return dict(cur)   # 刚开过，直接把当前二维码给前端
            cur["message"] = "二维码已过期，正在重新打开…"
            cur["gen"] = gen        # 旧 worker 下一轮轮询会自行退出并关浏览器
    # 新一轮任务：丢掉上一轮残留的协助画面和操作队列，避免点到旧页面。
    with _LOGIN_LOCK:
        _ASSIST_SESSIONS.pop(key, None)
    # 必须先落 running 再起线程：未知平台 worker 会瞬间写 error，
    # 若反过来启动线程，主线程的 running 会把 error 覆盖掉，任务永远卡在「正在打开浏览器」。
    task = _set_task(key, state="running", account=account, platform=platform,
                     message="正在打开浏览器…", started=time.time(), gen=gen)
    threading.Thread(target=_login_worker, args=(cfg, account, platform, gen, force),
                     daemon=True).start()
    return task


def _login_worker(cfg: dict, account: str, platform: str, gen: str = "",
                  force: bool = False) -> None:
    key = _task_key(account, platform)

    def stale() -> bool:
        """被新的「绑定」点击顶掉了吗？顶掉了就安静退出，别覆盖新任务的状态。"""
        if not gen:
            return False
        with _LOGIN_LOCK:
            cur = _LOGIN_TASKS.get(key) or {}
        return cur.get("gen") != gen

    try:
        from scrapers import SCRAPERS, atomic_write, QrNotFound
        cls = SCRAPERS.get(platform)
        if not cls:
            _set_task(key, state="error", message=f"未知平台 {platform}")
            return
        state_dir = Path(cfg.get("state_dir") or (HERE / "state"))
        dump_dir = Path(cfg.get("dump_dir") or (HERE / "dump"))
        with sync_playwright() as pw:
            s = cls(account, state_dir, dump_dir)
            # 让 wait_login 的排障判定写进统一日志（2026-12-05 协助登录卡住排查）。
            s._log_diag = log
            # force=True（用户点「重新扫码」）用**干净会话**打开登录页：
            # 带着残留的 storage_state 时，平台会直接跳业务页/自动登录，
            # 登录页根本不出现，自然也就没有二维码可截（2026-10-27 实测）。
            ctx = s.open_context(pw, fresh=force)
            try:
                # force=True：用户主动点「重新扫码」，即使 cookie 看起来还行也重新出码。
                # 否则 cookie 半失效时永远给「已是登录态」，用户永远扫不到新码。
                if s.is_logged_in(ctx) and not force:
                    set_status(cfg, key, True, "")
                    _set_task(key, state="done", message="已是登录态，无需扫码")
                    return
                qr_ok = True
                try:
                    png = s.login_qr(ctx)
                except QrNotFound as exc:
                    # 找不到二维码：绝不发假码（会把业务页当二维码）。
                    # 但新版快手/抖音/得物只给账号密码或短信登录，直接判 error
                    # 用户就没法绑了；这里保持任务存活，转人工协助画面自行登录。
                    qr_ok = False
                    log(f"{key} 出码失败，转入人工协助：{exc}")
                    if not stale():
                        _set_task(key, state="waiting", assist=True, qr="", url="",
                                  message=str(exc) + "。可打开「人工协助验证」自己登录")
                if stale():
                    return
                name = f"{key}.png"
                if qr_ok:
                    QR_DIR.mkdir(parents=True, exist_ok=True)
                    atomic_write(QR_DIR / name, png)
                    base = cfg.get("qr", {}).get("base", "")
                    token = cfg.get("qr", {}).get("token", "")
                    url = f"{base}/qr/{name}?t={token}" if base else ""
                    _set_task(key, state="waiting", message="等待扫码", assist=True,
                              qr=name, url=url)
                timeout = int(cfg.get("login_wait_sec") or 900)
                last_url = {"v": ""}

                def tick(c, p):
                    # 把「当前页面 + cookie 名」暴露到 status 里：
                    # 扫码后到底跳没跳、pt_key/unb 有没有下发，一眼就能看出来。
                    try:
                        cur_url = p.url or ""
                    except Exception:
                        return
                    try:
                        names = sorted({x["name"] for x in c.cookies()})
                    except Exception:
                        names = []
                    _set_task(key, page_url=cur_url[:140],
                              cookie_names=",".join(names[:14]))
                    if cur_url != last_url["v"]:
                        last_url["v"] = cur_url
                        log(f"{key} 页面 → {cur_url[:120]}｜cookie {len(names)} 个")

                def assist_tick(c, p):
                    _assist_shot(key, p)
                    with _LOGIN_LOCK:
                        sess = _ASSIST_SESSIONS.get(key)
                        actions = list(sess.get("actions") or []) if sess else []
                        if sess:
                            sess["actions"] = []
                    for act in actions:
                        try:
                            kind = act.get("kind")
                            if kind == "click":
                                p.mouse.click(float(act.get("x") or 0), float(act.get("y") or 0))
                            elif kind == "drag":
                                # 滑块验证：按下→分步移动→松开。步数按用户实际拖动
                                # 距离/耗时估算，中间带短停顿，模拟真人轨迹而不是瞬间瞬移。
                                _assist_drag(p, act)
                            elif kind == "type":
                                p.keyboard.type(str(act.get("text") or ""))
                            elif kind == "press":
                                p.keyboard.press(str(act.get("key") or "Enter"))
                            elif kind == "scroll":
                                p.mouse.wheel(0, float(act.get("dy") or 0))
                            elif kind == "navigate":
                                # 一键切手机 H5 登录页：CDP 覆盖 UA/视口 + goto。
                                _nav_to = s.switch_mobile_login(p, str(act.get("target") or ""))
                                log(f"{key} 协助切到手机登录页 → {str(_nav_to)[:100]}")
                                _assist_session(key, message="已切到手机验证码登录页，请输手机号获取验证码")
                            elif kind == "wait":
                                p.wait_for_timeout(int(act.get("ms") or 500))
                        except Exception as exc:
                            log(f"{key} 协助操作失败 {act.get('kind')}: {exc}")

                login_page = s._login_page or (ctx.pages[0] if ctx.pages else None)
                entered = s.wait_login(ctx, login_page, QR_DIR / name,
                                       timeout=timeout, should_stop=stale,
                                       on_tick=tick, assist_tick=assist_tick)
                if stale():
                    return
                if entered:
                    # 最后一道真校验：wait_login 已判成功，这里再确认一次页面身份。
                    # 绝不把没扫过码 / 已失效的会话写成「绑定成功」（2026-12-04 京东误判）。
                    try:
                        really_in = s.login_confirmed(ctx)
                    except Exception as exc:
                        really_in = False
                        log(f"{key} 绑定前真校验异常：{type(exc).__name__}: {exc}")
                    if not really_in:
                        log(f"{key} 登录真校验未通过，拒绝保存登录态")
                        _set_task(key, state="error",
                                  message="登录校验未通过，请重新扫码或改用 Cookie 导入")
                        return
                    s.save_state(ctx)
                    bind_time(cfg, key)
                    # 扫码成功的瞬间就把「登录态正常」写进状态文件，
                    # 否则页面要等到下一轮定时抓取（最多 30 分钟）才变回正常。
                    set_status(cfg, key, True, "")
                    _set_task(key, state="done", message="登录成功，正在拉取最新数据…")

                    # 绑定成功立刻拉一次（2026-10-27 用户要求）：
                    # 以前要等下一轮定时抓取（默认 30 分钟），扫完码页面上还是老数据，
                    # 看着像没生效。这里直接复用刚登录好的 ctx 抓一轮并上报。
                    total = arr = -1
                    try:
                        res = s.scrape(ctx)
                        if res.logged_in:
                            record_unmatched(cfg, platform, res.packages)
                            report(cfg, account, res.packages, platform, res.authoritative)
                            total = len(res.packages)
                            arr = sum(1 for p in res.packages
                                      if p.get("status") == "arrived")
                            log(f"{key} 绑定后即时抓取：共 {total} 件（待取 {arr}）")
                        else:
                            log(f"{key} 绑定后即时抓取仍判未登录：{res.note or '未说明'}")
                    except Exception as exc:
                        log(f"{key} 绑定后即时抓取失败：{type(exc).__name__}: {exc}")

                    # 一条推送说清「已重新登录 + 拉到几件」，别让用户猜有没有生效。
                    # 同时把告警状态记回 ok：不重置的话，下次真失效会被 12h 冷却压掉。
                    label = next((a.get("label") or a.get("id")
                                  for a in (cfg.get("accounts") or [])
                                  if a.get("id") == account), account)
                    notify_state = (Path(cfg.get("state_dir") or (HERE / "state"))
                                    / "login_notify.json")
                    try:
                        alerting.should_notify(notify_state, key, "ok")
                    except Exception:
                        pass
                    # 清掉后端「当日已提醒」标记：下次再过期还要能收到留言+渠道通知。
                    report_login_expired(cfg, account, platform, s.display,
                                         recovered=True)
                    if arr > 0:
                        tail = f"，已拉取 {arr} 件待取"
                    elif total >= 0:
                        tail = "，当前没有待取件"
                    else:
                        tail = "，最新数据稍后自动抓取"
                    # 走 hub 推送而不是直连 qq-bridge：
                    # 推送目标（私聊/群聊）统一由 hub 的 config.hub.json 决定，
                    # 这样"绑定成功"和其他提醒（新到件/失效/已恢复）落在同一个会话里，
                    # 不会一半发群里一半发私聊。
                    hub_alert(cfg, f"✅ {label} 的{s.display}已重新登录{tail}")
                    _set_task(key, state="done",
                              message=f"登录成功，登录态已保存{tail}")
                else:
                    _set_task(key, state="timeout", message="二维码已过期，请重新点「绑定」")
            finally:
                try:
                    ctx._own_browser.close()
                except Exception:
                    pass
    except Exception as exc:
        if not stale():
            _set_task(key, state="error", message=f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 账号增删（Web 端）
_CONFIG_LOCK = threading.Lock()
CONFIG_PATH = ""


def set_config_path(p: str) -> None:
    global CONFIG_PATH
    CONFIG_PATH = p


def _save_config(cfg: dict) -> None:
    """把账号变更写回 config.json（保留其他字段）。

    Docker 常把单个 config.json 以 bind mount 挂进容器，此时 rename(tmp, 目标)
    会报 EBUSY（挂载点不能被替换）。先试原子替换，失败则原地覆写。
    """
    if not CONFIG_PATH or not Path(CONFIG_PATH).exists():
        return
    user = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
    user["accounts"] = cfg["accounts"]
    text = json.dumps(user, ensure_ascii=False, indent=2)
    target = Path(CONFIG_PATH)
    tmp = target.with_suffix(".json.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)
    except OSError:
        # bind-mounted 单文件：只能原地写，不能 rename。
        target.write_text(text, encoding="utf-8")
        try:
            tmp.unlink()
        except OSError:
            pass


def add_account(cfg: dict, aid: str, label: str, cfg_path: str = "") -> dict:
    """新增账号。id 限 2-24 位小写字母/数字/下划线，避免生成非法文件名。"""
    set_config_path(cfg_path or CONFIG_PATH)
    aid = (aid or "").strip().lower()
    label = (label or "").strip() or aid
    if not aid:
        return {"ok": False, "error": "账号 id 不能为空"}
    if not re.fullmatch(r"[a-z0-9_]{2,24}", aid):
        return {"ok": False, "error": "账号 id 只能用 2-24 位小写字母、数字或下划线"}
    with _CONFIG_LOCK:
        accounts = list(cfg.get("accounts") or [])
        if any(a.get("id") == aid for a in accounts):
            return {"ok": False, "error": f"账号 {aid} 已存在"}
        accounts.append({"id": aid, "label": label})
        cfg["accounts"] = accounts
        try:
            _save_config(cfg)
        except Exception as exc:
            return {"ok": False, "error": f"写配置失败：{exc}"}
    log(f"新增账号 {aid}（{label}）")
    return {"ok": True, "account": {"id": aid, "label": label}}


def remove_account(cfg: dict, aid: str, cfg_path: str = "") -> dict:
    """删除账号。账号完全由管理员 / 组长创建，允许删到空。"""
    set_config_path(cfg_path or CONFIG_PATH)
    aid = (aid or "").strip()
    with _CONFIG_LOCK:
        accounts = list(cfg.get("accounts") or [])
        new = [a for a in accounts if a.get("id") != aid]
        if len(new) == len(accounts):
            return {"ok": False, "error": f"账号 {aid} 不存在"}
        cfg["accounts"] = new
        try:
            _save_config(cfg)
        except Exception as exc:
            return {"ok": False, "error": f"写配置失败：{exc}"}
    log(f"删除账号 {aid}")
    return {"ok": True, "removed": aid}


# ---------------------------------------------------------------- Cookie 导入
# 京东扫码会被 aq.jd.com/certified 认证魔方要求「本人语音验证码」，无头容器过不了。
# 让用户在自己浏览器登录后把 Cookie 粘进来，直接写 Playwright storage_state，
# 绕开扫码风控。Cookie 会过期，失效后重新粘一次即可。
_COOKIE_DOMAIN = {
    "jd": ".jd.com",
    "taobao": ".taobao.com",
    "pdd": ".pinduoduo.com",
    # 暂不启用的三平台，恢复时一并解开注释：
    # "kuaishou": ".kuaishou.com",
    # "douyin": ".douyin.com",
    # "dewu": ".dewu.com",
}


def _parse_cookie_text(text: str) -> dict[str, str]:
    """把浏览器复制来的 Cookie 文本解析成 {name: value}。

    兼容三种常见复制格式：
      1) pt_key=xxx; pt_pin=yyy; other=zzz
      2) Cookie: pt_key=xxx; pt_pin=yyy
      3) 每行一个 name=value
    """
    out: dict[str, str] = {}
    raw = (text or "").strip()
    if raw.lower().startswith("cookie:"):
        raw = raw.split(":", 1)[1].strip()
    for part in re.split(r"[;\n\r]", raw):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        if k and v:
            out[k] = v
    return out


def import_cookie_state(cfg: dict, account: str, platform: str,
                        cookie_text: str, check: bool = True) -> dict:
    """把用户粘贴的 Cookie 保存为该账号该平台的登录态。

    写的是 Playwright storage_state 标准格式，与扫码成功后 ctx.storage_state()
    落盘的结构一致，后续抓取/判定完全复用现有逻辑。
    check=True 时会开一次浏览器访问入口页，确认关键 Cookie 真的生效。
    """
    from scrapers import SCRAPERS, LOGIN_COOKIES, ENTRY_URLS, atomic_write

    if platform not in SCRAPERS:
        return {"ok": False, "error": f"不支持的平台：{platform}"}
    valid_ids = {a.get("id") for a in (cfg.get("accounts") or [])}
    if account not in valid_ids:
        return {"ok": False, "error": f"账号 {account} 不存在"}

    kv = _parse_cookie_text(cookie_text)
    if not kv:
        return {"ok": False,
                "error": "没解析出 Cookie。请从已登录浏览器的开发者工具里复制完整 Cookie 再粘贴。"}

    # 关键 Cookie 必须齐：京东 pt_key + pt_pin，淘宝 cookie2 + unb，拼多多 pdd_user_id / PDDAccessToken。
    groups = LOGIN_COOKIES.get(platform, [])
    if groups and not any(all(n in kv for n in g) for g in groups):
        need = " 或 ".join(" + ".join(g) for g in groups)
        got = ", ".join(list(kv)[:12])
        return {"ok": False,
                "error": f"缺少关键 Cookie。需要 {need}；你给的是 {got}。请确认复制的是该平台登录后的完整 Cookie。"}

    domain = _COOKIE_DOMAIN.get(platform, "")
    cookies = []
    for name, value in kv.items():
        c = {"name": name, "value": value, "path": "/", "expires": -1,
             "httpOnly": False, "secure": True, "sameSite": "Lax"}
        if domain:
            c["domain"] = domain
        cookies.append(c)

    key = f"{account}_{platform}"
    state_dir = Path(cfg.get("state_dir") or (HERE / "state"))
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / f"{key}.json"
    try:
        atomic_write(state_file, json.dumps(
            {"cookies": cookies, "origins": []}, ensure_ascii=False).encode("utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"保存登录态失败：{exc}"}

    bind_time(cfg, key)
    set_status(cfg, key, True, "Cookie 导入")

    # 清掉这个键上可能残留的旧扫码任务，避免前端还显示旧二维码。
    with _LOGIN_LOCK:
        cur = _LOGIN_TASKS.get(key)
        if cur and cur.get("state") in ("running", "waiting"):
            cur["gen"] = ""
            _set_task(key, state="idle", message="")

    verified = None
    if check:
        try:
            s = SCRAPERS[platform](account, state_dir,
                                   Path(cfg.get("dump_dir") or (HERE / "dump")))
            with sync_playwright() as pw:
                ctx = s.open_context(pw, headless=True)
                try:
                    page = ctx.new_page()
                    page.goto(ENTRY_URLS[platform], wait_until="domcontentloaded",
                              timeout=60_000)
                    page.wait_for_timeout(3000)
                    verified = s.is_logged_in(ctx)
                    # 京东只看 cookie 名不够（匿名访问也会下发 __jda/pin），
                    # 必须打开订单页确认真的登录，否则会把「粘贴了假/过期 cookie」
                    # 也报成导入成功，用户要等到下一轮采集才知道是假的。
                    if verified and platform == "jd":
                        try:
                            verified = s.login_confirmed(ctx)
                        except Exception:
                            pass
                    set_status(cfg, key, verified,
                               "" if verified else "Cookie 已保存但未生效，可能已过期")
                finally:
                    try:
                        ctx._own_browser.close()
                    except Exception:
                        pass
        except Exception as exc:
            verified = None
            log(f"{key} Cookie 校验失败：{type(exc).__name__}: {exc}")

    # 刚绑定的账号必须尽快跑一次真实抓取验证，不能被京东降频逻辑挡住：
    # 清掉上次抓取时间戳（内存+磁盘），让下一轮立即抓取，否则用户要等 2 小时。
    if platform == "jd":
        jd_last_run_clear(cfg, key)

    # 导入成功等价于恢复登录：清掉后端「当日已提醒」标记，下次过期还能再提醒。
    report_login_expired(cfg, account, platform,
                         getattr(SCRAPERS[platform], "display", platform),
                         recovered=True)
    log(f"{key} Cookie 导入成功：{len(cookies)} 项，校验={verified}")
    return {"ok": True, "account": account, "platform": platform,
            "count": len(cookies), "verified": verified,
            "message": ("已导入并验证登录态" if verified else
                        "Cookie 已保存，登录态将在下一轮同步时验证")}


def unbind_state(cfg: dict, account: str, platform: str, cfg_path: str = "") -> dict:
    """解除某账号某平台的登录态绑定。

    只清登录态相关文件，不动取件记录——历史数据要保留。
    一并清理绑定时间 / 最近状态 / 通知去重 / 正在进行的扫码任务，
    避免解绑后前端还显示旧状态、旧二维码或收不到新提醒。
    """
    from scrapers import SCRAPERS, atomic_write
    set_config_path(cfg_path or CONFIG_PATH)
    account = (account or "").strip()
    platform = (platform or "").strip()
    if platform not in SCRAPERS:
        return {"ok": False, "error": f"不支持的平台：{platform}"}
    valid_ids = {a.get("id") for a in (cfg.get("accounts") or [])}
    if account not in valid_ids:
        return {"ok": False, "error": f"账号 {account} 不存在"}

    state_dir = Path(cfg.get("state_dir") or (HERE / "state"))
    key = f"{account}_{platform}"
    removed = []

    # 1) 登录态文件
    sf = state_dir / f"{key}.json"
    try:
        if sf.exists():
            sf.unlink()
            removed.append("登录态")
    except Exception as exc:
        return {"ok": False, "error": f"删除登录态失败：{exc}"}

    # 2) 三个辅助台账里关于该键的记录
    def _drop(fname: str, label: str) -> None:
        f = state_dir / fname
        try:
            if not f.exists():
                return
            st = json.loads(f.read_text(encoding="utf-8"))
            if key in st:
                st.pop(key)
                atomic_write(f, json.dumps(st, ensure_ascii=False, indent=1).encode("utf-8"))
                removed.append(label)
        except Exception:
            pass

    _drop("bind_times.json", "绑定时间")
    _drop("last_status.json", "登录状态")
    _drop("login_notify.json", "通知记录")
    # 后端「当日已提醒」标记一并清掉，避免重新绑定后当天再过期收不到提醒。
    report_login_expired(cfg, account, platform,
                         getattr(SCRAPERS[platform], "display", platform),
                         recovered=True)

    # 3) 终止正在进行的扫码任务，避免旧 worker 把登录态又写回来
    with _LOGIN_LOCK:
        cur = _LOGIN_TASKS.get(key)
        if cur:
            cur["gen"] = ""           # 旧 worker 下一轮自检退出
            _LOGIN_TASKS.pop(key, None)

    log(f"{key} 已解绑（清理：{'、'.join(removed) or '无需清理'}）")
    return {"ok": True, "account": account, "platform": platform,
            "removed": removed, "message": "已解绑，历史取件记录保留"}


def _cookie_preview(state_file: Path, platform: str) -> tuple[list[str], str, str]:
    """从 storage_state 里读出已识别的 Cookie，仅回传名字 + 脱敏前缀。

    不回传完整值：Cookie 等同于登录凭证，前端只用来确认「确实绑定了哪些 Cookie」。
    """
    if not state_file.exists():
        return [], "", ""
    try:
        data = json.loads(state_file.read_text(encoding="utf-8")) or {}
        cookies = data.get("cookies") or []
    except Exception:
        return [], "", ""
    found: dict[str, str] = {}
    for c in cookies:
        name = str(c.get("name") or "")
        value = str(c.get("value") or "")
        if not name or name in found:
            continue
        # 只露前 4 位，剩下的用 … 代替；短值全部打码。
        mask = (value[:4] + "…") if len(value) > 4 else "••••"
        found[name] = mask
    names = list(found)[:24]
    preview = "; ".join(f"{n}={found[n]}" for n in names[:8])
    try:
        from scrapers import LOGIN_COOKIES
        groups = LOGIN_COOKIES.get(platform, [])
        hit = next((g for g in groups if all(n in found for n in g)), [])
        key_text = " + ".join(hit) if hit else ""
    except Exception:
        key_text = ""
    return names, preview, key_text


# 平台账号自身身份信息（昵称 + 绑定手机号）的来源字段。
# 均为登录态 Cookie 名，值可直接取到；手机号多为脱敏格式（如 130****9981）。
_IDENTITY_COOKIE_KEYS: dict[str, tuple[str, ...]] = {
    # 淘宝会员名：tracknick / lid（同一个值），来自登录态。
    "taobao": ("tracknick", "lid"),
    # 京东：pin 是 URL 编码的账号昵称（如 %E6%B4%AA%E6%81%A9...），
    # pt_pin 是明文账号名（如 jd_xxx / 手机号）。二者取其一展示。
    "jd": ("pin", "pt_pin"),
    # 拼多多没有可读昵称 Cookie；用数字用户 ID 作为账号标识。
    "pdd": ("pdd_user_id",),
}
# 脱敏手机号：130****9981 / 188****1234 等，用于从页面 dump 里兜底捞手机号。
_MASKED_MOBILE_RE = re.compile(r"1\d{2}\*{2,4}\d{3,4}")


def _read_cookie_map(state_file: Path) -> dict[str, str]:
    """读 storage_state 里的 Cookie 名→值（明文，仅内部使用，不回传前端）。"""
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    out: dict[str, str] = {}
    for c in data.get("cookies") or []:
        name = str(c.get("name") or "")
        value = str(c.get("value") or "")
        if name and name not in out:
            out[name] = value
    return out


def _load_identity(state_dir: Path, key: str) -> dict[str, str]:
    """读账号身份缓存文件 state/<key>_identity.json。"""
    try:
        f = state_dir / f"{key}_identity.json"
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        return {"nickname": str(data.get("nickname") or ""),
                "phone": str(data.get("phone") or "")}
    except Exception:
        return {"nickname": "", "phone": ""}


def _save_identity(state_dir: Path, key: str, nickname: str, phone: str) -> None:
    """把账号身份写回缓存；只更新非空字段，避免某轮抓取没捞到就把旧值清空。"""
    old = _load_identity(state_dir, key)
    merged = {
        "nickname": (nickname or "").strip() or old["nickname"],
        "phone": (phone or "").strip() or old["phone"],
    }
    if merged == old:
        return
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        f = state_dir / f"{key}_identity.json"
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)
    except Exception:
        pass


def extract_identity(cfg: dict, aid: str, pname: str,
                     state_file: Path) -> dict[str, str]:
    """提取平台账号的昵称与绑定手机号，结果缓存到 state 目录。

    - 昵称：优先登录态 Cookie（京东 pin 需 URL 解码）；拼多多用 pdd_user_id。
    - 手机号：登录态里通常没有，从该账号最近几份 dump 里正则捞脱敏手机号
      （拼多多 rawData.phoneList / 淘宝 api noPkgInfoResp.mobile 都是这个格式）。
    - 抓不到时返回缓存里的旧值，保证列表页不会一会儿有一会儿没。
    """
    state_dir = Path(cfg.get("state_dir") or (HERE / "state"))
    dump_dir = Path(cfg.get("dump_dir") or (HERE / "dump"))
    key = f"{aid}_{pname}"
    cached = _load_identity(state_dir, key)

    cookies = _read_cookie_map(state_file)
    nickname = ""
    for k in _IDENTITY_COOKIE_KEYS.get(pname, ()):
        val = cookies.get(k, "")
        if not val:
            continue
        # 京东 pin 是 URL 编码的中文昵称，解码后再展示。
        if pname == "jd" and k == "pin":
            val = unquote(val)
        nickname = val
        break

    phone = ""
    # 只扫这个账号、这个平台最近的 dump，避免串到别人的手机号。
    # 淘宝 dump 文件名不带账号前缀（taobao_*.json），单账号场景够用；
    # 拼多多/京东 dump 是 <aid>_<pname>_*。
    # 淘宝新 dump 已带账号前缀（<aid>_taobao_*）；账号专属的排前面，
    # 旧的全局 taobao_*.json 只作为兜底，避免多人串号。
    pats = (f"{aid}_{pname}_*",) if pname != "taobao" else (f"{aid}_taobao_*", "taobao_*")
    try:
        files: list[Path] = []
        seen_paths: set[Path] = set()
        for pri, pat in enumerate(pats):
            hits = sorted(dump_dir.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
            for p in hits:
                if p not in seen_paths:
                    seen_paths.add(p)
                    # (优先级, mtime) —— 账号专属(pri=0)优先于全局兜底(pri=1)。
                    files.append(p)
        files = files[:8]
        for f in files:
            if f.suffix.lower() not in (".html", ".txt", ".json"):
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            m = _MASKED_MOBILE_RE.search(text)
            if m:
                phone = m.group(0)
                break
    except Exception:
        pass

    _save_identity(state_dir, key, nickname, phone)
    merged = _load_identity(state_dir, key)
    return merged


def list_accounts(cfg: dict) -> list[dict]:
    """列出各账号在各平台的登录态，供 Web 端展示。"""
    from scrapers import SCRAPERS, atomic_write
    state_dir = Path(cfg.get("state_dir") or (HERE / "state"))
    try:
        _sf = state_dir / "last_status.json"
        _status = json.loads(_sf.read_text(encoding="utf-8")) if _sf.exists() else {}
    except Exception:
        _status = {}
    out = []
    for acct in cfg.get("accounts") or []:
        aid = acct.get("id", "")
        label = acct.get("label", aid)
        for pname in cfg.get("platforms") or list(SCRAPERS):
            f = state_dir / f"{aid}_{pname}.json"
            exists = f.exists()
            mtime = ""
            if exists:
                try:
                    mtime = time.strftime("%Y-%m-%d %H:%M",
                                          time.localtime(f.stat().st_mtime))
                except OSError:
                    pass
            _rec = _status.get(f"{aid}_{pname}") or {}
            cookie_names, cookie_preview, key_cookies = _cookie_preview(f, pname)
            identity = extract_identity(cfg, aid, pname, f)
            try:
                _bf = state_dir / "bind_times.json"
                _bt = (json.loads(_bf.read_text(encoding="utf-8"))
                       if _bf.exists() else {}).get(f"{aid}_{pname}", "")
            except Exception:
                _bt = ""
            out.append({
                "account": aid,
                "label": label,
                "platform": pname,
                "display": getattr(SCRAPERS.get(pname), "display", pname),
                "bound": exists,
                "bound_at": _bt or mtime,
                "state_saved_at": mtime,
                "valid": _rec.get("ok"),
                "checked_at": (time.strftime("%Y-%m-%d %H:%M",
                                             time.localtime(_rec["ts"])) if _rec.get("ts") else ""),
                "note": _rec.get("note", ""),
                "cookie_count": len(cookie_names),
                "cookie_names": cookie_names,
                "cookie_preview": cookie_preview,
                "key_cookies": key_cookies,
                "nickname": identity.get("nickname", ""),
                "phone": identity.get("phone", ""),
            })
    return out


# ---------------------------------------------------------------- HTTP（二维码）
class QrHandler(BaseHTTPRequestHandler):
    token = ""
    hub_token = ""
    cfg: dict = None  # type: ignore
    config_path: str = ""

    def log_message(self, *a):
        pass

    def _json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _api_authed(self) -> bool:
        """Web 端调用的接口需要 hub token 鉴权。"""
        tok = self.hub_token or ""
        if not tok:
            return True
        return self.headers.get("X-Hub-Token", "") == tok

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_POST(self):
        path, _, query = self.path.partition("?")
        body = self._body()
        if path == "/api/login/start":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            account = unquote(q.get("account", ""))
            platform = unquote(q.get("platform", ""))
            force = unquote(q.get("force", "")) in ("1", "true", "yes")
            if not account or not platform:
                self._json(400, {"ok": False, "error": "缺少 account 或 platform"})
                return
            if platform not in (self.cfg or {}).get("platforms", []):
                self._json(400, {"ok": False, "error": f"平台 {platform} 暂未启用"})
                return
            task = start_login_task(self.cfg or {}, account, platform, force=force)
            self._json(200, {"ok": True, "task": task})
            return
        if path == "/api/login/cookie":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            if str(body.get("platform") or "") not in (self.cfg or {}).get("platforms", []):
                self._json(400, {"ok": False, "error": "该平台暂未启用"})
                return
            self._json(200, import_cookie_state(
                self.cfg or {}, body.get("account", ""), body.get("platform", ""),
                body.get("cookie", ""), check=body.get("check", True)))
            return
        if path == "/api/login/assist/action":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            account = str(body.get("account") or "").strip()
            platform = str(body.get("platform") or "").strip()
            if not account or not platform:
                self._json(400, {"ok": False, "error": "缺少 account 或 platform"})
                return
            self._json(200, _assist_act(_task_key(account, platform),
                                        body.get("action") or {}))
            return
        if path == "/api/login/unbind":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            self._json(200, unbind_state(
                self.cfg or {}, body.get("account", ""), body.get("platform", ""),
                self.config_path))
            return
        if path == "/api/accounts/add":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            self._json(200, add_account(self.cfg or {}, body.get("id", ""),
                                         body.get("label", ""), self.config_path))
            return
        if path == "/api/accounts/remove":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            self._json(200, remove_account(self.cfg or {}, body.get("id", ""),
                                           self.config_path))
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/health":
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/accounts":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            self._json(200, {"ok": True, "accounts": list_accounts(self.cfg or {})})
            return
        if path == "/api/login/assist":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            key = _task_key(unquote(q.get("account", "")), unquote(q.get("platform", "")))
            try:
                since = float(unquote(q.get("since", "0") or 0))
            except (TypeError, ValueError):
                since = 0
            with _LOGIN_LOCK:
                task = dict(_LOGIN_TASKS.get(key) or {"state": "idle"})
            self._json(200, {"ok": True, "view": _assist_view(key, since), "task": task})
            return
        if path == "/api/login/status":
            if not self._api_authed():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            key = f"{unquote(q.get('account', ''))}_{unquote(q.get('platform', ''))}"
            with _LOGIN_LOCK:
                task = dict(_LOGIN_TASKS.get(key) or {"state": "idle"})
            # 带上二维码版本号：wait_login 每 15s 重截一次图，mtime 变化即代表二维码换了。
            # 前端靠它决定是否重新拉图，避免每 3s 无条件重建 <img> 导致画面闪烁/回退。
            if task.get("qr"):
                try:
                    task["qr_ts"] = int((QR_DIR / task["qr"]).stat().st_mtime)
                except OSError:
                    pass
            self._json(200, {"ok": True, "task": task})
            return
        if path == "/qr/import-cookie":
            # Cookie 导入：借 hub 的 /qr/ GET 代理透传（含 X-Hub-Token 校验），
            # 无需改 hub 镜像。参数都做 URL 编码，cookie 可能较长，BaseHTTPRequestHandler
            # 默认请求行上限 65536，京东完整 Cookie 通常 2KB 以内，安全。
            from urllib.parse import unquote_plus
            q = {}
            for kv in query.split("&"):
                k, _, v = kv.partition("=")
                q[k] = unquote_plus(v)
            if self.token and q.get("t", "") != self.token:
                self._json(403, {"ok": False, "error": "forbidden"})
                return
            result = import_cookie_state(
                self.cfg or {}, q.get("account", ""), q.get("platform", ""),
                q.get("cookie", ""), check=q.get("check", "1") != "0")
            # 永远回 200，把失败放 JSON body：走 hub 的 /qr/ GET 代理时，
            # 非 2xx 会被代理的 urlopen 抛成 HTTPError，响应体被丢掉，
            # 前端只看到「scrapers 不可达」，就不知道到底缺哪个 Cookie 了。
            self._json(200, result)
            return
        if path.startswith("/qr/"):
            t = ""
            for kv in query.split("&"):
                k, _, v = kv.partition("=")
                if k == "t":
                    t = v
            if self.token and t != self.token:
                self.send_response(403)
                self.end_headers()
                return
            f = QR_DIR / path[len("/qr/"):]
            if not f.exists() or f.suffix != ".png":
                self.send_response(404)
                self.end_headers()
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(404)
        self.end_headers()


def start_qr_server(port: int, token: str, hub_token: str = "", cfg: dict | None = None,
                    config_path: str = "") -> None:
    QrHandler.token = token
    QrHandler.hub_token = hub_token
    QrHandler.cfg = cfg
    QrHandler.config_path = config_path
    set_config_path(config_path)
    srv = ThreadingHTTPServer(("0.0.0.0", port), QrHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"二维码服务 :{port}")


# ---------------------------------------------------------------- 推送 / 上报
def notify(cfg: dict, content: str) -> None:
    qq = cfg["qq"]
    if not qq.get("url"):
        log("[notify] 未配置 qq-bridge")
        return
    body = json.dumps({"target": qq.get("target", "group"), "content": content}).encode()
    req = request.Request(qq["url"], data=body, method="POST",
                          headers={"Content-Type": "application/json",
                                   "X-Bridge-Token": qq.get("token", "")})
    try:
        with request.urlopen(req, timeout=10):
            pass
    except Exception as exc:
        log(f"[notify] 失败：{exc}")


def record_unmatched(cfg: dict, platform: str, packages: list[dict]) -> None:
    """把「已到站、但驿站没解析出来」的件登记下来，攒着人工确认。

    用户的说法是「积累无法识别的询问我」（2026-10-27）。所以这里不猜：
    记下运单号/取件码/快递公司 + 原始轨迹文案 + 出现次数，等确认了某个格式
    再往 parsers 里补一条规则。落盘 state/unmatched_station.json，容器重启不丢。

    只登记「有取件码的到站件」：没码的件本来就还没到驿站，驿站空是正常的。
    """
    rows = [p for p in (packages or [])
            if p.get("status") == "arrived"
            and not p.get("station") and p.get("code")]
    if not rows:
        return
    path = Path(cfg.get("state_dir") or (HERE / "state")) / "unmatched_station.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    ts = time.strftime("%Y-%m-%d %H:%M")
    for p in rows:
        key = f"{platform}:{p.get('tracking') or p.get('code')}"
        rec = data.get(key) or {
            "platform": platform,
            "courier": p.get("courier") or "",
            "code": p.get("code") or "",
            "seen": 0,
        }
        rec["seen"] = int(rec.get("seen") or 0) + 1
        rec["last_seen"] = ts
        raw = p.get("track_raw") or rec.get("track_raw") or ""
        rec["track_raw"] = raw[:400]
        data[key] = rec
    if len(data) > 300:
        keep = sorted(data.items(),
                      key=lambda kv: (kv[1] or {}).get("last_seen") or "")[-300:]
        data = dict(keep)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        log(f"{platform} 未识别驿站 {len(rows)} 件已登记（待确认累计 {len(data)} 条）")
    except Exception as exc:
        log(f"{platform} 登记未识别驿站失败：{type(exc).__name__}: {exc}")


def report(cfg: dict, account: str, packages: list[dict], platform: str = "",
           authoritative: bool = False) -> None:
    hub = cfg["hub"]
    payload = {
        "device": account,
        "snapshot": True,
        "packages": packages,
    }
    # 带上平台范围：即使本轮 0 件，hub 也知道这次快照覆盖了哪个平台，
    # 可以把该平台上「本次没出现」的老件标 stale，而不会误伤别的平台。
    # 但只有「权威快照」才允许这么判——解析失败导致的 0 件不能当成真的清空了。
    if platform and authoritative:
        payload["platforms"] = [platform]
    if cfg.get("dry_run"):
        log(f"[dry-run] {account} 上报 {len(packages)} 件："
            + ", ".join(p.get("pickup_code", "?") for p in packages[:5]))
        return
    req = request.Request(f"{hub['url']}/api/v1/report",
                          data=json.dumps(payload).encode(), method="POST",
                          headers={"Content-Type": "application/json",
                                   "X-Hub-Token": hub.get("token", "")})
    try:
        with request.urlopen(req, timeout=15) as r:
            log(f"[hub] {account} {r.status}")
    except Exception as exc:
        log(f"[hub] 上报失败：{exc}")


WEB_URL = "https://parcel.example.com/"


def hub_alert(cfg: dict, text: str, title: str = "账号提醒") -> None:
    """把提醒交给 hub 推送：目标（私聊/群聊）由 hub 的配置统一决定。"""
    hub = cfg.get("hub") or {}
    url = (hub.get("url") or "").rstrip("/")
    if not url:
        return
    req = request.Request(
        f"{url}/api/v1/alert",
        data=json.dumps({"text": text, "title": title}).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 "X-Hub-Token": hub.get("token", "")},
    )
    try:
        with request.urlopen(req, timeout=10) as r:
            log(f"[alert] 已推送提醒（hub {r.status}）：{text.splitlines()[0]}")
    except Exception as exc:
        log(f"[alert] 提醒推送失败：{exc}")


def report_login_expired(cfg: dict, account: str, platform: str, display: str,
                         note: str = "", recovered: bool = False) -> None:
    """把登录态失效/恢复同步给后端：写系统留言 + 走用户自己的通知渠道。

    后端按「账号+平台+当天」去重，所以这里每轮都可以放心调用；
    扫码成功后带 recovered=1 再调一次，清掉标记，下次失效还能再提醒。
    """
    hub = cfg.get("hub") or {}
    url = (hub.get("url") or "").rstrip("/")
    if not url:
        return
    req = request.Request(
        f"{url}/api/v1/login-expired",
        data=json.dumps({"account": account, "platform": platform,
                         "display": display, "note": note,
                         "recovered": bool(recovered)}).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 "X-Hub-Token": hub.get("token", "")},
    )
    try:
        with request.urlopen(req, timeout=10) as r:
            log(f"[login-expired] {account}_{platform} "
                f"{'恢复' if recovered else '失效'} → hub {r.status}")
    except Exception as exc:
        log(f"[login-expired] 同步失败：{exc}")


def login_alert(cfg: dict, key: str, label: str, display: str, ok: bool,
                account: str = "", platform: str = "", note: str = "") -> None:
    """登录态变化时提醒一次；持续失效按 12h 冷却重复提醒。"""
    state_path = Path(cfg.get("state_dir") or (HERE / "state")) / "login_notify.json"
    state = "ok" if ok else "lost"
    changed = alerting.should_notify(state_path, key, state)
    if changed:
        web = (cfg.get("web_url") or WEB_URL).rstrip("/")
        if ok:
            text = f"✅ {label} 的{display}登录已恢复，抓取继续。"
        else:
            text = (f"⚠️ {label} 的{display}已过期，请重新扫码登录，该平台抓取暂停。\n"
                    f"打开 {web} → 平台账号 → 点「{display}」重新扫码。")
        hub_alert(cfg, text)
    # 个人渠道 + 站内留言：不受 12h 冷却限制，由后端按天去重。
    if account and platform:
        report_login_expired(cfg, account, platform, display, note,
                             recovered=ok)


def ask_login(cfg: dict, key: str, account_label: str, platform_display: str,
              png: bytes, name: str) -> None:
    """把二维码落盘并推送链接（同一 key 30 分钟内不重复提醒）"""
    QR_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write(QR_DIR / name, png)
    last = _recent_notice.get(key, 0)
    if time.time() - last < 1800:
        return
    _recent_notice[key] = time.time()

    base = cfg["qr"].get("base", "")
    token = cfg["qr"].get("token", "")
    if base:
        url = f"{base}/qr/{name}?t={token}"
        notify(cfg, f"🔑 {account_label} 的{platform_display}登录已失效\n"
                    f"请用电脑打开下面的链接，再用手机对应 App 扫码：\n{url}")
    else:
        notify(cfg, f"🔑 {account_label} 的{platform_display}登录已失效，"
                    f"二维码已保存到 NAS：state/qr/{name}")


# ---------------------------------------------------------------- 主循环
# ---------------------------------------------------------------- 京东登录态保活
# 京东短效 token（sdtoken/mba_sid/__jdb）有效期只有几小时到一天，靠「访问页面时
# 服务端 Set-Cookie」滚动续期。2026-12-05 排查发现：新版扫码不下发 pt_key/pt_pin，
# 登录判定依赖的 JSESSIONID 又是 session cookie 不落盘，导致每轮误判未登录、
# 连页面都不打开 → token 彻底过期要重新扫码。
# 保活策略：每 keepalive_min 分钟轻量访问一次京东首页（不抓订单），把续期后的
# cookie 写回 state。节流阈值防止和正常抓取轮次重复开浏览器。
KEEPALIVE_LAST: dict[str, float] = {}
# 京东上次实际抓取时间（每账号），用于 jd_interval_min 独立降频。
# 仅存内存会在容器重启后丢失，导致重启后立刻又抓一次；同步落盘 state/jd_last_run.json。
JD_LAST_RUN: dict[str, float] = {}


def _jd_last_run_file(cfg: dict) -> Path:
    return Path(cfg.get("state_dir") or (HERE / "state")) / "jd_last_run.json"


def _jd_last_run_read(cfg: dict) -> dict:
    f = _jd_last_run_file(cfg)
    try:
        raw = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        return ({k: float(v) for k, v in raw.items()} if isinstance(raw, dict) else {})
    except Exception:
        return {}


def _jd_last_run_write(cfg: dict, data: dict) -> None:
    try:
        f = _jd_last_run_file(cfg)
        f.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(f, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    except Exception:
        pass


def jd_last_run_get(cfg: dict, key: str) -> float:
    """读取该键上次京东抓取时间戳（秒）。以磁盘为准，重启不丢。"""
    val = float(_jd_last_run_read(cfg).get(key, 0.0) or 0.0)
    if val:
        JD_LAST_RUN[key] = val
    return val


def jd_last_run_set(cfg: dict, key: str, ts: float | None = None) -> None:
    ts = time.time() if ts is None else float(ts)
    JD_LAST_RUN[key] = ts
    data = _jd_last_run_read(cfg)
    data[key] = ts
    _jd_last_run_write(cfg, data)


def jd_last_run_clear(cfg: dict, key: str) -> None:
    JD_LAST_RUN.pop(key, None)
    data = _jd_last_run_read(cfg)
    if key in data:
        data.pop(key, None)
        _jd_last_run_write(cfg, data)


def jd_keepalive_once(cfg: dict) -> None:
    """京东保活心跳：对已绑定京东的账号访问首页触发 Set-Cookie 续期并回写 state。

    独立于此轮抓取，用一个短间隔在主循环里穿插调用。只处理「state 文件存在」
    的账号（已绑定），未绑定的跳过。失败只记日志、不误写 state、不发过期通知
    （真正的失效判定仍交给 run_once 的订单页真校验）。
    """
    if "jd" not in cfg.get("platforms", []):
        return
    cls = SCRAPERS.get("jd")
    if not cls:
        return
    state_dir = Path(cfg["state_dir"])
    dump_dir = Path(cfg["dump_dir"])
    # 0 = 关闭（默认）。独立心跳是额外访问，会叠加京东风控；
    # 采集本身已能续期，只有采集长期失败时才需要它。
    keep_raw = int(cfg.get("jd_keepalive_min", 0) or 0)
    if keep_raw <= 0:
        return
    keep_min = max(30, keep_raw)
    for account in cfg["accounts"]:
        aid = account["id"]
        key = f"{aid}_jd"
        s = cls(aid, state_dir, dump_dir)
        if not s.state_file.exists():
            continue  # 未绑定
        if time.time() - KEEPALIVE_LAST.get(key, 0) < keep_min * 60:
            continue  # 节流：距上次保活不足间隔
        try:
            with sync_playwright() as pw:
                ctx = s.open_context(pw)
                try:
                    ok, ttl, name = s.keep_alive(ctx)
                    if ok:
                        # 只在页面确认仍登录时回写，避免把失效态写回 state
                        s.save_state(ctx)
                        KEEPALIVE_LAST[key] = time.time()
                        log(f"[jd-keepalive] {key} 续期成功，"
                            f"短效token {name} 剩余 {ttl // 60} 分钟")
                    else:
                        # 页面显示请登录：本轮抓取会做真校验并通知，这里不重复处理
                        log(f"[jd-keepalive] {key} 页面显示未登录，"
                            f"等待本轮抓取真校验")
                finally:
                    try:
                        ctx._own_browser.close()
                    except Exception:
                        pass
        except Exception as exc:
            log(f"[jd-keepalive] {key} 异常：{type(exc).__name__}: {exc}")


def run_once(cfg: dict) -> None:
    state_dir = Path(cfg["state_dir"])
    dump_dir = Path(cfg["dump_dir"])
    # 只有「已经登录过、只是这次掉了登录态」的平台才值得在定时任务里等扫码。
    # 首次接入的平台（还没绑定）若也等 login_wait_sec（默认 900s），
    # 几个平台串行下来一轮远超抓取间隔，反而把已跑通的平台饿死。
    # 这类平台一律交给 Web 端「绑定」按钮处理，定时任务里只留日志。
    wait_on_login = bool(cfg.get("wait_on_login", False))
    # 京东独立节流：京东风控对自动化访问敏感，高频会把 pt_key 直接吊销。
    # 用 jd_interval_min（默认 120 分钟）限制同一账号的京东抓取最小间隔，
    # 并叠加 ±jd_jitter 随机抖动，避免固定节奏被识别。
    jd_gap = max(0, int(cfg.get("jd_interval_min", 120) or 0)) * 60
    jitter = min(0.5, max(0.0, float(cfg.get("jd_jitter", 0.2) or 0)))
    with sync_playwright() as pw:
        for account in cfg["accounts"]:
            aid, label = account["id"], account.get("label", account["id"])
            for pname in cfg["platforms"]:
                cls = SCRAPERS.get(pname)
                if not cls:
                    continue
                s = cls(aid, state_dir, dump_dir)
                key = f"{aid}_{pname}"
                # 先判未绑定再走京东降频：否则降频的「距上次不足」日志会把
                # 「未绑定」吞掉，日志看起来时而在降频、时而在未绑定（2026-12-19 排查）。
                if not s.state_file.exists() and not wait_on_login:
                    log(f"{key} 未绑定，跳过（Web 端「账号绑定」扫码后自动纳入）")
                    continue
                if pname == "jd" and jd_gap > 0:
                    last = jd_last_run_get(cfg, key)
                    if last:
                        elapsed = time.time() - last
                        effective = jd_gap * (1 + random.uniform(-jitter, jitter))
                        if elapsed < effective:
                            log(f"{key} 距上次京东抓取 {int(elapsed // 60)}min"
                                f"（需 ≥{int(effective // 60)}min），"
                                f"本轮跳过（降频防风控）")
                            continue
                ctx = None
                try:
                    ctx = s.open_context(pw)
                    res = s.scrape(ctx)
                    # res.note：平台自己给的失效原因（v1.3.3，拼多多会写
                    # 「页面无绑定手机号，已静默登出」），没有就用通用文案。
                    # 前端「平台账号」卡片直接展示这条 note，所以要写成用户看得懂的
                    # 「XX已过期，请重新扫码登录」，而不是「登录态失效」这种黑话。
                    raw_note = (res.note or "").strip()
                    lost_note = f"{s.display}已过期，请重新扫码登录"
                    if raw_note and raw_note != "登录态失效":
                        lost_note += f"（{raw_note[:80]}）"
                    # 绑定后很短时间内就失效 → 几乎一定是被风控强制吊销，
                    # 而不是自然到期。把判断结果写进文案，用户才知道该降频。
                    if not res.logged_in and risk_control_suspect(cfg, key, pname):
                        age = bind_age_hours(cfg, key) or 0
                        lost_note = (f"{s.display}登录态被风控吊销（绑定后 "
                                     f"{age:.0f} 小时即失效，正常可用 7-30 天）。"
                                     f"已自动降低采集频率，请重新扫码；"
                                     f"若反复出现，建议把京东采集间隔调到 2 小时以上")
                    set_status(cfg, key, res.logged_in,
                               "" if res.logged_in else lost_note)
                    if not res.logged_in:
                        # 无论是否就地等扫码，都要把失效同步给后端（站内留言+个人渠道）。
                        # 后端按天去重，每 15 分钟一轮不会刷屏。
                        report_login_expired(cfg, aid, pname, s.display,
                                             note=raw_note or lost_note)
                        if not wait_on_login:
                            log(f"{key} 登录态失效（{raw_note or '未说明'}），"
                                f"出码待扫码（Web/APP 端点「重新扫码」）")
                            login_alert(cfg, key, label, s.display, ok=False)
                            continue
                        try:
                            png = s.login_qr(ctx)
                        except QrNotFound as exc:
                            # 定时轮询里出不了码只记日志：人不在场，扫码本来也扫不了，
                            # 真正的修复动作是用户看到「失效」后到网页点「重新扫码」。
                            log(f"{key} 出码失败：{exc}")
                            continue
                        name = f"{key}.png"
                        ask_login(cfg, key, label, s.display, png, name)
                        log(f"{key} 未登录，已出码，等待扫码（{cfg['login_wait_sec']}s）")
                        if s.wait_login(ctx, s._login_page,
                                        QR_DIR / name,
                                        timeout=int(cfg["login_wait_sec"])):
                            s.save_state(ctx)
                            notify(cfg, f"✅ {label} 的{s.display}已登录")
                            log(f"{key} 扫码成功，登录态已保存")
                        else:
                            log(f"{key} 等待扫码超时")
                        continue
                    if ctx:
                        s.save_state(ctx)
                        bind_time(cfg, key)
                    login_alert(cfg, key, label, s.display, ok=True,
                                account=aid, platform=pname)
                    # 无论是否命中都上报全量快照。
                    # 原因：平台把已取走的件从「待取件」列表移走后，页面里就查不到取件码了。
                    # 若只在命中时上报，那件会永远停在 hub 的 arrived 状态，
                    # 每天 17:00 汇总都会推一个早就取走的件。
                    record_unmatched(cfg, pname, res.packages)
                    report(cfg, aid, res.packages, pname, res.authoritative)
                    if res.packages:
                        arrived = [p for p in res.packages if p.get("status") == "arrived"]
                        picked = [p for p in res.packages if p.get("status") == "picked"]
                        log(f"{key} 命中 {len(arrived)} 件待取 / {len(picked)} 件已签收")
                    else:
                        if res.authoritative:
                            log(f"{key} 已登录，接口正常，当前 0 件（快照权威）")
                        else:
                            log(f"{key} 已登录但未解析到包裹"
                                f"（页面 {len(res.text)} 字，快照非权威）")
                except Exception as exc:
                    log(f"{key} 异常：{type(exc).__name__}: {exc}")
                    set_status(cfg, key, False, f"{type(exc).__name__}")
                finally:
                    # 只对实际进入抓取的账号记录时间：未绑定/被降频跳过的不能写，
                    # 否则会把「未绑定」账号反复续期成永远在降频（2026-12-19 修复）。
                    if pname == "jd":
                        jd_last_run_set(cfg, key)
                    if ctx is not None:
                        try:
                            ctx._own_browser.close()
                        except Exception:
                            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.getenv("SCRAPER_CONFIG", str(HERE / "config.json")))
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(json.dumps(DEFAULTS))
    if Path(args.config).exists():
        user = json.loads(Path(args.config).read_text(encoding="utf-8"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v

    start_qr_server(int(cfg["qr"].get("port", 8791)), cfg["qr"].get("token", ""),
                    cfg["hub"].get("token", ""), cfg, args.config)
    log(f"启动：账号 {[a['id'] for a in cfg['accounts']]}，平台 {cfg['platforms']}，"
        f"间隔 {cfg['interval_min']}min，dry_run={cfg['dry_run']}")

    while True:
        t0 = time.time()
        run_once(cfg)
        if args.once:
            return 0
        wait = max(60, int(cfg["interval_min"] * 60 - (time.time() - t0)))
        log(f"本轮结束，{wait}s 后再跑")
        # 京东独立保活默认关闭（jd_keepalive_min=0）：采集本身就会打开业务页
        # 触发续期，额外心跳只是增加风控暴露面。只有显式开启时才按分段检查。
        if int(cfg.get("jd_keepalive_min", 0) or 0) > 0:
            deadline = time.time() + wait
            while time.time() < deadline:
                try:
                    jd_keepalive_once(cfg)
                except Exception as exc:
                    log(f"[jd-keepalive] 心跳异常：{exc}")
                time.sleep(min(60, max(0, deadline - time.time())))
        else:
            time.sleep(wait)


if __name__ == "__main__":
    raise SystemExit(main())
