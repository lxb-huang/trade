"""一键启动 P5 海龟量化后台管理 Web 服务（FastAPI + Vue 3 SPA）。"""

import argparse
import os
import pathlib
import sys

import uvicorn

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.auth import AUTH_FILE, auth_manager


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8080, help="监听端口（默认 8080）")
    args = parser.parse_args()

    os.environ.setdefault("PYTHONUTF8", "1")
    if auth_manager.initial_password:
        print("=" * 64)
        print("首次启动已自动生成后台管理员账号（已哈希保存至本地忽略文件）：")
        print(f"  配置文件 : {AUTH_FILE}")
        print(f"  用户名   : {auth_manager._state['username']}")
        print(f"  初始密码 : {auth_manager.initial_password}")
        print("登录后可在【系统与配置】中随时修改密码。")
        print("=" * 64, flush=True)
    else:
        print(f"已加载本地管理员配置: {AUTH_FILE} (用户: {auth_manager._state['username']})", flush=True)

    print(f"启动 P5 量化后台管理服务: http://{args.host}:{args.port}", flush=True)
    uvicorn.run("web.app:app", host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
