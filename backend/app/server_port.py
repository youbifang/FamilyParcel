#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FamilyParcel 服务端口配置。

端口以「配置文件 + 数据库设置」双份保存：
  * data/server.port  —— run.sh 在 uvicorn 启动前读取，决定容器实际监听端口；
  * settings.server_port —— 后台展示与审计用，跟端口文件保持一致。

容器使用 host 网络，改端口只需要让 uvicorn 用新端口重新启动；
docker-compose 的 restart: unless-stopped 会把退出的容器拉起来并再次执行 run.sh。
"""

from __future__ import annotations

import os
import signal
import socket
import threading
from pathlib import Path

DEFAULT_PORT = 8793
MIN_PORT = 1024
MAX_PORT = 65535
# 抓取器容器在 host 网络下占用的端口，不能给 API 用。
BUILTIN_RESERVED = (8791,)


def port_managed() -> bool:
    """单镜像 / 飞牛部署：对外端口由宿主映射（docker -p / 向导）决定。

    这种部署下容器内 API 固定监听 8793，应用内再写 server.port 不会改变
    外部访问端口，还会触发无意义的重启。由镜像显式设置 FP_PORT_MANAGED=1。
    """
    raw = os.getenv("FP_PORT_MANAGED", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def external_port() -> int | None:
    """宿主映射的对外端口（飞牛向导填的值 / docker -p 左侧），未配置返回 None。"""
    raw = os.getenv("FP_EXTERNAL_PORT", "").strip()
    if raw.isdigit():
        value = int(raw)
        if MIN_PORT <= value <= MAX_PORT:
            return value
    return None


def backend_root() -> Path:
    return Path(__file__).resolve().parent.parent


def port_file() -> Path:
    """容器内用 /app/data/server.port；本机开发回退到项目内 data/server.port。"""
    raw = os.getenv("FP_PORT_FILE", "/app/data/server.port")
    p = Path(raw)
    if str(p).startswith("/app") and not Path("/app").exists():
        p = backend_root() / "data" / "server.port"
    return p


def reserved_ports() -> tuple[int, ...]:
    extra = []
    for part in os.getenv("FP_RESERVED_PORTS", "").split(","):
        part = part.strip()
        if part.isdigit():
            extra.append(int(part))
    return tuple(sorted(set(BUILTIN_RESERVED + tuple(extra))))


def normalize(value: object, *, allow_reserved: bool = False) -> int:
    """把用户输入规范成合法端口；失败时抛 ValueError，错误可直接展示给管理员。"""
    if isinstance(value, bool):
        raise ValueError("端口必须是数字，不能是开关值")
    raw = str(value if value is not None else "").strip()
    if not raw.isdigit():
        raise ValueError(f"端口「{raw or '空'}」不合法，请输入 {MIN_PORT}-{MAX_PORT} 之间的数字")
    port = int(raw)
    if not MIN_PORT <= port <= MAX_PORT:
        raise ValueError(f"端口必须在 {MIN_PORT}-{MAX_PORT} 之间，当前是 {port}")
    if not allow_reserved and port in reserved_ports():
        raise ValueError(f"端口 {port} 已被系统内其他服务占用（采集器），请换一个端口")
    return port


def read_configured(default: int = DEFAULT_PORT) -> int:
    """读取已保存端口；文件不存在或内容非法时返回默认端口。"""
    try:
        raw = port_file().read_text(encoding="utf-8").strip()
    except OSError:
        return default
    try:
        return normalize(raw)
    except ValueError:
        return default


def running_port(default: int = DEFAULT_PORT) -> int:
    """当前进程实际监听端口：run.sh 会导出 FP_RUNNING_PORT。"""
    for key in ("FP_RUNNING_PORT", "HUB_PORT"):
        raw = os.getenv(key, "").strip()
        if raw.isdigit():
            port = int(raw)
            if MIN_PORT <= port <= MAX_PORT:
                return port
    return read_configured(default)


def port_available(port: int) -> bool:
    """用一次临时 bind 判断端口是否空闲（不占用端口）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _permission_hint(path: Path) -> str:
    try:
        from .auth import permission_hint
        return permission_hint(path, "写入端口配置")
    except Exception:
        return f"写入端口配置失败：{path}"


def write_port(port: int) -> Path:
    """持久化端口；bind mount 不能 rename 时回退为原地覆写。"""
    target = port_file()
    text = f"{int(port)}\n"
    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            target.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise PermissionError(_permission_hint(target)) from exc
        try:
            tmp.unlink()
        except OSError:
            pass
    return target


def ensure_file(default: int = DEFAULT_PORT) -> tuple[Path, str]:
    """启动时补齐端口文件，返回 (路径, 错误说明)。"""
    target = port_file()
    if target.exists():
        return target, ""
    try:
        write_port(read_configured(default))
    except Exception as exc:
        return target, str(exc)
    return target, ""


def auto_restart_enabled() -> bool:
    raw = os.getenv("FP_PORT_AUTO_RESTART", "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    # 容器里默认开启；本机开发默认关闭，避免调试进程被自己重启。
    return Path("/.dockerenv").exists() or Path("/app").exists()


def schedule_restart(delay: float = 2.0) -> bool:
    """保存成功后让进程优雅退出，交给 Docker 用新端口重启；非容器环境返回 False。"""
    if not auto_restart_enabled():
        return False

    def _stop() -> None:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            pass

    timer = threading.Timer(delay, _stop)
    timer.daemon = True
    timer.start()
    return True
