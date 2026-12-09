"""一键启动 P5 海龟量化后台管理 Web 服务（FastAPI + Vue 3 SPA）。"""

import argparse
import atexit
import os
import pathlib
import socket
import subprocess
import sys

import uvicorn

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.auth import auth_manager


def _is_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def _maybe_start_local_orderbook() -> subprocess.Popen | None:
    """本机启动后台时自动拉起独立 Rust L2 订单簿引擎（p5-orderbook, 9100 端口）。"""
    custom_url = (os.environ.get("ORDERBOOK_ENGINE_URL") or "").strip()
    if custom_url and not ("127.0.0.1" in custom_url or "localhost" in custom_url):
        return None
    if _is_port_open("127.0.0.1", 9100):
        print("已检测到本地 Rust L2 订单簿引擎正在运行: http://127.0.0.1:9100", flush=True)
        return None

    exe_name = "p5-orderbook.exe" if os.name == "nt" else "p5-orderbook"
    candidates = [
        ROOT / "orderbook" / "target" / "release" / exe_name,
        ROOT / "orderbook" / "target" / "debug" / exe_name,
    ]
    exe = next((p for p in candidates if p.is_file()), None)
    if exe is None:
        print("提示：未找到编译好的 p5-orderbook 二进制，盘口将等待外部订单簿引擎。", flush=True)
        return None

    log_path = ROOT / "user_data" / "logs" / "p5-orderbook.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("ab")
    popen_kwargs: dict = {
        "cwd": str(ROOT),
        "stdout": log_file,
        "stderr": subprocess.STDOUT,
        "env": {**os.environ, "ORDERBOOK_BIND": os.environ.get("ORDERBOOK_BIND") or "127.0.0.1:9100"},
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        popen_kwargs["startupinfo"] = si
    proc = subprocess.Popen([str(exe)], **popen_kwargs)

    def _cleanup() -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            log_file.close()
        except Exception:
            pass

    atexit.register(_cleanup)
    print(f"已自动静默启动本地 Rust L2 订单簿引擎 (PID {proc.pid}): http://127.0.0.1:9100", flush=True)
    return proc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8080, help="监听端口（默认 8080）")
    parser.add_argument("--no-orderbook", action="store_true", help="跳过自动启动本地 Rust L2 订单簿引擎")
    args = parser.parse_args()

    os.environ.setdefault("PYTHONUTF8", "1")
    if not args.no_orderbook:
        _maybe_start_local_orderbook()
    auth_manager.ensure_initialized()
    backend_label = "PostgreSQL" if auth_manager.storage_backend == "postgresql" else "SQLite"

    if auth_manager.initial_password:
        print("=" * 64)
        print(f"首次启动已初始化后台超级管理员账号（已哈希存储至 {backend_label} `dashboard_users` 表）：")
        print(f"  存储后端 : {backend_label}")
        print(f"  用户名   : {auth_manager.initial_username}")
        print(f"  初始密码 : {auth_manager.initial_password}")
        print("登录后可在【引擎控制与配置】修改密码，或在【用户与权限管理】管理多用户权限。")
        print("=" * 64, flush=True)
    elif auth_manager.migrated_from_file:
        print(
            f"已将旧版管理员账号 ({auth_manager.initial_username}) 自动迁移至 {backend_label} `dashboard_users` 表。",
            flush=True,
        )
    else:
        summary = auth_manager.list_users()
        print(
            f"已连接 {backend_label} 用户鉴权表 `dashboard_users` (共 {summary['total']} 名用户，启用 {summary['active_count']} 名)",
            flush=True,
        )

    print(f"启动 P5 量化后台管理服务: http://{args.host}:{args.port}", flush=True)
    uvicorn.run("web.app:app", host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
