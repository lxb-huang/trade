"""一键启动 P5 海龟量化后台管理 Web 服务（FastAPI + Vue 3 SPA）。"""

import argparse
import os
import pathlib
import sys

import uvicorn

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.auth import auth_manager


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8080, help="监听端口（默认 8080）")
    args = parser.parse_args()

    os.environ.setdefault("PYTHONUTF8", "1")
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
