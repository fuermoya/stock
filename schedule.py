#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""循环抓取的交易时段判断、随机间隔，以及收盘后涨停定稿跳过。"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
LIMIT_PATH = ROOT / "limit.json"

SESSION_START_MIN = 9 * 60 + 15
SESSION_END_MIN = 15 * 60 + 5
DEFAULTS = {
    "refresh_intraday_min_sec": 5 * 60,
    "refresh_intraday_max_sec": 10 * 60,
    "refresh_closed_min_sec": 10 * 60,
    "refresh_closed_max_sec": 30 * 60,
}


def load_schedule_config() -> dict[str, int]:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            user_cfg = {}
        for key in DEFAULTS:
            if user_cfg.get(key) is not None:
                cfg[key] = int(user_cfg[key])
    for low, high in (
        ("refresh_intraday_min_sec", "refresh_intraday_max_sec"),
        ("refresh_closed_min_sec", "refresh_closed_max_sec"),
    ):
        cfg[low] = max(30, cfg[low])
        cfg[high] = max(cfg[low], cfg[high])
    return cfg


def is_intraday(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return SESSION_START_MIN <= minutes <= SESSION_END_MIN


def _session_dt(day: datetime, minutes: int) -> datetime:
    return day.replace(hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0)


def next_boundary(now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    start = _session_dt(now, SESSION_START_MIN)
    end = _session_dt(now, SESSION_END_MIN)
    if now.weekday() < 5 and now < start:
        return start
    if now.weekday() < 5 and now <= end:
        return end + timedelta(seconds=1)
    day = now + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return _session_dt(day, SESSION_START_MIN)


def next_interval_sec(now: datetime | None = None, cfg: dict[str, Any] | None = None) -> int:
    now = now or datetime.now()
    sched = load_schedule_config()
    if cfg:
        for key in DEFAULTS:
            if cfg.get(key) is not None:
                sched[key] = int(cfg[key])
    if is_intraday(now):
        low, high = sched["refresh_intraday_min_sec"], sched["refresh_intraday_max_sec"]
    else:
        low, high = sched["refresh_closed_min_sec"], sched["refresh_closed_max_sec"]
    interval = random.randint(max(30, low), max(low, high))
    until_boundary = int((next_boundary(now) - now).total_seconds())
    if until_boundary > 0:
        interval = min(interval, until_boundary)
    return max(1, interval)


def _parse_generated(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def expected_closed_session_date(now: datetime | None = None) -> str:
    now = now or datetime.now()
    if now.weekday() < 5 and (now.hour * 60 + now.minute) > SESSION_END_MIN:
        return now.strftime("%Y%m%d")
    day = now.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.strftime("%Y%m%d")


def has_final_limit_snapshot(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    if is_intraday(now) or not LIMIT_PATH.exists():
        return False
    try:
        payload = json.loads(LIMIT_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    generated = _parse_generated(payload.get("generated"))
    date = str(payload.get("date") or "")
    if not generated or not date:
        return False
    expected = expected_closed_session_date(now)
    close_dt = datetime.strptime(expected, "%Y%m%d").replace(hour=15, minute=5)
    if date == expected:
        return generated >= close_dt
    # 节假日当天无涨停池时，脚本会回退到上一交易日；收盘后抓过一次即可视为定稿。
    if now.weekday() < 5 and (now.hour * 60 + now.minute) > SESSION_END_MIN:
        today_close = now.replace(hour=15, minute=5, second=0, microsecond=0)
        return generated >= today_close
    return False


def should_fetch_limit(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    if is_intraday(now):
        return True
    return not has_final_limit_snapshot(now)


def format_interval(seconds: int) -> str:
    minutes, sec = divmod(max(0, seconds), 60)
    if minutes and sec:
        return f"{minutes} 分 {sec} 秒"
    if minutes:
        return f"{minutes} 分钟"
    return f"{sec} 秒"


def log_round_done(prefix: str, interval: int | None = None) -> None:
    now = datetime.now()
    end_text = now.strftime("%Y-%m-%d %H:%M:%S")
    if interval is None:
        print(f"{prefix} 结束时间 {end_text}", flush=True)
        return
    next_text = (now + timedelta(seconds=interval)).strftime("%Y-%m-%d %H:%M:%S")
    print(
        f"{prefix} 结束时间 {end_text}，下次执行时间 {next_text}（{format_interval(interval)}后）",
        flush=True,
    )
