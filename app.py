#!/usr/bin/env python3
"""X-Mail 聚合邮箱 Web 服务入口。

用法：
    python app.py                 # 读取 .env / 环境变量，默认 http://127.0.0.1:8790
    python app.py --demo          # 使用 data-demo 目录并写入演示数据
    python app.py --host 0.0.0.0 --port 8790
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from xmail.config import ROOT, Config, is_loopback
from xmail.demo import seed_demo
from xmail.server import create_server


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="X-Mail 聚合邮箱 Web 服务")
    parser.add_argument("--host", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, help="监听端口（默认 8790）")
    parser.add_argument("--data-dir", help="数据目录（默认 ./data；演示模式默认 ./data-demo）")
    parser.add_argument("--demo", action="store_true", help="演示模式：使用独立数据目录并预置演示邮件")
    parser.add_argument("--no-sync", action="store_true", help="不启动后台定时同步")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = Config.from_env()
    explicit_data = bool(args.data_dir or os.environ.get("XMAIL_DATA_DIR", "").strip())
    if args.demo:
        config.demo = True
        if not explicit_data:
            config.data_dir = ROOT / "data-demo"
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser().resolve()
    if args.host:
        config.host = args.host
    if args.port:
        config.port = args.port
    if args.no_sync:
        config.sync_on_start = False
        config.sync_interval = 10 ** 9

    if not is_loopback(config.host) and not config.auth_required:
        print("拒绝启动：监听非本机地址时必须设置环境变量 XMAIL_PASSWORD（访问密码）。", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=os.environ.get("XMAIL_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("xmail.http").setLevel(logging.WARNING)

    server, app = create_server(config, start_sync=False)
    if config.demo:
        try:
            seeded = seed_demo(app.service)
            if seeded:
                print("已写入演示邮箱与演示邮件（仅保存在本地演示数据目录）。")
        except Exception as exc:  # noqa: BLE001
            print(f"写入演示数据失败：{exc}", file=sys.stderr)
            server.server_close()
            return 1
    if not args.no_sync:
        app.start_sync()

    shown_host = "127.0.0.1" if config.host in ("0.0.0.0", "::") else config.host
    print(f"X-Mail 已启动： http://{shown_host}:{config.port}")
    print(f"数据目录： {config.data_dir}")
    if config.demo:
        print("演示模式：已加载演示邮件；演示账户不会连接网络，可在设置中添加真实邮箱。")
    if config.auth_required:
        print("访问保护：已启用 XMAIL_PASSWORD 登录")
    else:
        print("访问保护：未设置 XMAIL_PASSWORD，仅建议在本机回环地址使用")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n正在关闭…")
    finally:
        app.stop()
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
