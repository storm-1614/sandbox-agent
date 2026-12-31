#!/usr/bin/env python3
"""创业沙盘 API 连通性检测。

依次检查：
  1. config.json 配置是否可用（账号密码不打印）
  2. 上游沙盘平台登录页是否可达
  3. 使用配置的账号密码能否登录成功
  4. 本地 FastAPI 服务 /api/health 是否可达（默认仅警告，--strict-local 视为失败）

用法：
    .venv/bin/python check_connectivity.py
    .venv/bin/python check_connectivity.py --strict-local
"""
from __future__ import annotations

import argparse
import sys
import time

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="创业沙盘 API 连通性检测")
    parser.add_argument("--local-url", default="http://127.0.0.1:8000", help="本地 API 地址")
    parser.add_argument(
        "--strict-local",
        action="store_true",
        help="本地 API 不可达时也返回失败",
    )
    parser.add_argument("--timeout", type=float, default=15.0, help="单次请求超时秒数")
    args = parser.parse_args()

    passed = True
    local_url = args.local_url.rstrip("/")

    print("[1/4] 检查账号配置 ...")
    try:
        import app  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        print(f"  失败: {exc}")
        return 1
    if app.CONFIG_PATH.exists():
        print(f"  通过: 已读取 {app.CONFIG_PATH}（账号密码已配置）")
    else:
        print(f"  通过: 未找到 {app.CONFIG_PATH}，使用环境变量配置")

    print("[2/4] 检查上游平台连通性 ...")
    t0 = time.monotonic()
    try:
        r = httpx.get(
            app.TARGET + "/sandbox/login/login.jhtml",
            timeout=args.timeout,
            follow_redirects=True,
        )
        ms = int((time.monotonic() - t0) * 1000)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        print(f"  通过: {app.TARGET} 可达（HTTP {r.status_code}，{ms}ms）")
    except Exception as exc:  # noqa: BLE001
        print(f"  失败: {app.TARGET} 不可达: {type(exc).__name__}: {exc}")
        passed = False

    print("[3/4] 检查账号登录 ...")
    try:
        app.sb.login()
        print("  通过: 登录成功")
    except Exception as exc:  # noqa: BLE001
        print(f"  失败: 登录失败: {exc}")
        passed = False

    print("[4/4] 检查本地 API ...")
    try:
        r = httpx.get(local_url + "/api/health", timeout=args.timeout)
        data = r.json() if r.status_code == 200 else {}
        if r.status_code == 200 and data.get("ok"):
            print(f"  通过: {local_url} 可达（logged_in={data.get('logged_in')}）")
        else:
            raise RuntimeError(f"HTTP {r.status_code}: {data or r.text[:200]}")
    except Exception as exc:  # noqa: BLE001
        if args.strict_local:
            print(f"  失败: {local_url} 不可达: {type(exc).__name__}: {exc}")
            passed = False
        else:
            print(f"  警告: {local_url} 不可达（可加 --strict-local 视为失败）: {exc}")

    print()
    if passed:
        print("连通性检测通过")
        return 0
    print("连通性检测失败")
    return 1


if __name__ == "__main__":
    sys.exit(main())
