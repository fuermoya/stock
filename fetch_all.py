#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按顺序抓取人气榜和涨停监控，避免两路同时请求东方财富。"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from schedule import log_round_done, next_interval_sec, should_fetch_limit

ROOT = Path(__file__).resolve().parent
JOBS = (
    ("hots", ROOT / "fetch_hots.py"),
    ("limit", ROOT / "fetch_limit.py"),
)


def enable_unbuffered_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:
            pass


def python_exe() -> str:
    return sys.executable or "py"


def child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def start_job(name: str, script: Path) -> subprocess.Popen[str]:
    cmd = [python_exe(), str(script)]
    kwargs: dict = {
        "cwd": str(ROOT),
        "env": child_env(),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(cmd, **kwargs)
    thread = threading.Thread(target=pump_output, args=(name, proc), daemon=True)
    thread.start()
    print(f"[all] 已启动 {script.name}  pid={proc.pid}", flush=True)
    return proc


def pump_output(name: str, proc: subprocess.Popen[str]) -> None:
    if proc.stdout is None:
        return
    for line in proc.stdout:
        print(f"[{name}] {line}", end="", flush=True)


def stop_job(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def run_jobs(current: dict[str, subprocess.Popen[str] | None], skip_final_limit: bool = False) -> list[str]:
    failed: list[str] = []
    jobs = []
    for name, script in JOBS:
        if skip_final_limit and name == "limit" and not should_fetch_limit():
            print("[all] 收盘后涨停数据已定稿，跳过 fetch_limit.py", flush=True)
            continue
        jobs.append((name, script))
    for idx, (name, script) in enumerate(jobs):
        proc = start_job(name, script)
        current["proc"] = proc
        code = proc.wait()
        current["proc"] = None
        if code != 0:
            failed.append(name)
        if idx + 1 < len(jobs):
            time.sleep(1)
    return failed


def run_once() -> int:
    current: dict[str, subprocess.Popen[str] | None] = {"proc": None}
    failed = run_jobs(current)
    if failed:
        print("[all] 失败: " + ", ".join(failed), file=sys.stderr)
        log_round_done("[all]")
        return 1
    print("[all] 两路抓取都已完成")
    log_round_done("[all]")
    return 0


def run_loop() -> int:
    current: dict[str, subprocess.Popen[str] | None] = {"proc": None}
    stopping = False

    def shutdown(*_args: object) -> None:
        nonlocal stopping
        if stopping:
            return
        stopping = True
        print("\n[all] 正在停止抓取…")
        stop_job(current.get("proc"))

    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, shutdown)
    if os.name == "nt" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shutdown)

    print("[all] 循环抓取已启动，按顺序执行，按 Ctrl+C 停止")
    try:
        while not stopping:
            failed = run_jobs(current, skip_final_limit=True)
            if stopping:
                break
            if failed:
                print("[all] 本轮失败: " + ", ".join(failed))
            interval = next_interval_sec()
            log_round_done("[all]", interval)
            waited = 0.0
            while not stopping and waited < interval:
                time.sleep(0.5)
                waited += 0.5
    except KeyboardInterrupt:
        shutdown()
    return 0


def main() -> int:
    enable_unbuffered_stdio()
    parser = argparse.ArgumentParser(description="按顺序抓取人气榜和涨停监控")
    parser.add_argument("--loop", action="store_true", help="按盘中/收盘后随机间隔循环抓取")
    args = parser.parse_args()
    missing = [str(script.name) for _, script in JOBS if not script.exists()]
    if missing:
        print("[all] 缺少文件: " + ", ".join(missing), file=sys.stderr)
        return 1
    if args.loop:
        return run_loop()
    return run_once()


if __name__ == "__main__":
    raise SystemExit(main())
