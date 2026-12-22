#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取东方财富涨停 / 跌停 / 炸板 / 涨跌分布，补全涨停原因后写入 limit.json，并按天覆盖 history。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from schedule import log_round_done, next_interval_sec, should_fetch_limit

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DATA_PATH = ROOT / "limit.json"
HISTORY_DIR = ROOT / "history"

ZT_URL = "https://push2ex.eastmoney.com/getTopicZTPool"
ZB_URL = "https://push2ex.eastmoney.com/getTopicZBPool"
DT_URL = "https://push2ex.eastmoney.com/getTopicDTPool"
ZDFB_URL = "https://push2ex.eastmoney.com/getTopicZDFenBu"
CONCEPT_URL = "https://push2.eastmoney.com/api/qt/slist/get"
DEFAULT_UT = "7eea3edcaed734bea9cbfc24409ed989"

NOISE_TAGS = {
    "昨日涨停", "昨日连板", "昨日涨停_含一字", "昨日连板_含一字", "昨日触板", "昨日涨停_含一字板",
    "近期新高", "近期新低", "最近多板", "百元股", "低价股", "次新股", "新股与次新股",
    "融资融券", "深股通", "沪股通", "标准普尔", "MSCI中国", "富时罗素", "标普道琼斯A股",
    "机构重仓", "基金重仓", "QFII重仓", "社保重仓", "养老金", "信托重仓", "券商重仓",
    "转债标的", "破净股", "AB股", "AH股", "B股", "GDR", "创业板综", "深成500", "上证50",
    "上证180", "上证380", "中证500", "沪深300", "央视50", "中证1000", "深证100R",
    "预盈预增", "预亏预减", "股权激励", "高送转", "送转预期", "深圳特区", "昨日连板_含一字板",
    "破增发价股", "连续亏损", "基金增仓", "基金减仓", "题材股", "东方财富热股", "百日新高",
    "证金持股", "QFII持股", "养老金持股", "券商持股", "保险持股", "中央汇金持股",
    "高市净率", "低市净率", "高市盈率", "低市盈率", "高股息",
}

SECTOR_FIX = {
    "旅游及景": "旅游及景区",
    "汽车零部": "汽车零部件",
    "非金属材": "非金属材料",
    "电子化学": "电子化学品",
    "摩托车及": "摩托车及其他",
    "计算机设": "计算机设备",
    "自动化设": "自动化设备",
    "电机Ⅱ": "电机",
    "电机Ⅲ": "电机",
    "中药Ⅱ": "中药",
    "炼化及贸": "炼化及贸易",
    "特钢Ⅱ": "特钢",
    "游戏Ⅱ": "游戏",
    "贸易Ⅱ": "贸易",
    "证券Ⅱ": "证券",
    "保险Ⅱ": "保险",
    "房地产服": "房地产服务",
    "房地产开": "房地产开发",
    "燃气Ⅱ": "燃气",
    "计算机应": "计算机应用",
    "互联网服": "互联网服务",
    "综合Ⅱ": "综合",
}

FENBU_BANDS = (
    {"label": "≥+9%", "dir": 1, "keys": (10, 11)},
    {"label": "5~9%", "dir": 1, "keys": (7, 8, 9)},
    {"label": "3~5%", "dir": 1, "keys": (4, 5, 6)},
    {"label": "0~3%", "dir": 1, "keys": (1, 2, 3)},
    {"label": "平盘", "dir": 0, "keys": (0,)},
    {"label": "0~-3%", "dir": -1, "keys": (-1, -2, -3)},
    {"label": "-3~-5%", "dir": -1, "keys": (-4, -5)},
    {"label": "-5~-9%", "dir": -1, "keys": (-6, -7, -8, -9)},
    {"label": "≤-9%", "dir": -1, "keys": (-10, -11)},
)


def load_config() -> dict[str, Any]:
    defaults = {
        "timeout_sec": 15,
        "refresh_sec": 300,
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "eastmoney_zt_ut": DEFAULT_UT,
        "request_interval_sec": 0.35,
    }
    if not CONFIG_PATH.exists():
        return defaults
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        user_cfg = json.load(fh)
    defaults.update({k: v for k, v in user_cfg.items() if v is not None})
    return defaults


def to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def to_int(value: Any) -> int | None:
    num = to_float(value)
    if num is None:
        return None
    return int(num)


def session_with_ua(cfg: dict[str, Any]) -> requests.Session:
    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": cfg["user_agent"],
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://quote.eastmoney.com/",
        }
    )
    return sess


def zt_ut(cfg: dict[str, Any]) -> str:
    return str(cfg.get("eastmoney_zt_ut") or DEFAULT_UT)


def is_noise(name: str) -> bool:
    return (not name) or name in NOISE_TAGS or name.startswith("昨日") or name.endswith("板块")


def today_str() -> str:
    return datetime.now().strftime("%Y%m%d")


def pretty_date(ds: str) -> str:
    if not ds or len(ds) != 8:
        return ds or ""
    return f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"


def history_file(date: str, name: str) -> Path:
    return HISTORY_DIR / pretty_date(date) / name


def read_latest_date() -> str:
    if not DATA_PATH.exists():
        return ""
    try:
        with DATA_PATH.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
        return str(payload.get("date") or "")
    except Exception:  # noqa: BLE001
        return ""


def request_pause(cfg: dict[str, Any]) -> None:
    delay = float(cfg.get("request_interval_sec") or 0.35)
    if delay > 0:
        time.sleep(delay)


def fetch_json(sess: requests.Session, cfg: dict[str, Any], url: str, params: dict[str, Any]) -> dict[str, Any]:
    request_pause(cfg)
    resp = sess.get(url, params=params, timeout=cfg["timeout_sec"])
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, dict):
        raise RuntimeError("接口返回非 JSON 对象")
    return payload


def fetch_pool(sess: requests.Session, cfg: dict[str, Any], url: str, date: str, sort: str, pagesize: int) -> dict[str, Any]:
    payload = fetch_json(
        sess,
        cfg,
        url,
        {
            "ut": zt_ut(cfg),
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": pagesize,
            "sort": sort,
            "date": date,
            "_": int(time.time() * 1000),
        },
    )
    data = payload.get("data")
    if not data:
        return {"tc": 0, "qdate": date, "pool": []}
    pool = data.get("pool") or []
    return {
        "tc": to_int(data.get("tc")) if data.get("tc") is not None else len(pool),
        "qdate": str(data.get("qdate") or date),
        "pool": pool,
    }


def parse_fenbu(payload: dict[str, Any]) -> dict[str, Any] | None:
    rows = ((payload.get("data") or {}).get("fenbu")) or []
    if not rows:
        return None
    up = flat = down = 0
    bands = [{"label": b["label"], "dir": b["dir"], "count": 0, "keys": set(b["keys"])} for b in FENBU_BANDS]
    for item in rows:
        if not isinstance(item, dict) or not item:
            continue
        key = next(iter(item.keys()))
        ratio = to_int(key)
        count = to_int(item.get(key)) or 0
        if ratio is None:
            continue
        if ratio > 0:
            up += count
        elif ratio < 0:
            down += count
        else:
            flat += count
        for band in bands:
            if ratio in band["keys"]:
                band["count"] += count
                break
    return {
        "up": up,
        "flat": flat,
        "down": down,
        "total": up + flat + down,
        "bands": [{"label": b["label"], "dir": b["dir"], "count": b["count"]} for b in bands],
    }


def fetch_breadth(sess: requests.Session, cfg: dict[str, Any], date: str) -> dict[str, Any] | None:
    payload = fetch_json(
        sess,
        cfg,
        ZDFB_URL,
        {"ut": zt_ut(cfg), "dpt": "wz.ztzt", "date": date, "_": int(time.time() * 1000)},
    )
    return parse_fenbu(payload)


def normalize_zt(row: dict[str, Any]) -> dict[str, Any]:
    sector_raw = str(row.get("hybk") or "")
    sector = SECTOR_FIX.get(sector_raw, sector_raw)
    lbc = to_int(row.get("lbc")) or 0
    zttj = row.get("zttj") or {}
    days = to_int(zttj.get("days"))
    ct = to_int(zttj.get("ct"))
    if days and ct:
        high_days = f"{days}天{ct}板"
    elif lbc > 1:
        high_days = f"{lbc}连板"
    else:
        high_days = "首板"
    fbt = to_int(row.get("fbt"))
    lbt = to_int(row.get("lbt"))
    zbc = to_int(row.get("zbc")) or 0
    price_raw = to_float(row.get("p"))
    return {
        "code": str(row.get("c") or ""),
        "name": str(row.get("n") or ""),
        "m": 1 if row.get("m") == 1 else 0,
        "zdp": to_float(row.get("zdp")) or 0.0,
        "price": (price_raw / 1000.0) if price_raw is not None else None,
        "tshare": to_float(row.get("tshare")) or 0.0,
        "ltsz": to_float(row.get("ltsz")) or 0.0,
        "industry": sector or "—",
        "sector_raw": sector_raw,
        "fbt": fbt,
        "lbt": lbt,
        "fund": to_float(row.get("fund")) or 0.0,
        "lbc": lbc,
        "high_days": high_days,
        "zbc": zbc,
        "is_one_word": fbt is not None and fbt <= 92500 and zbc == 0,
        "reopen": (fbt is not None and lbt is not None and lbt > fbt) or zbc > 0,
        "concepts": [],
        "reason": sector or "—",
    }


def normalize_side(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": str(row.get("c") or ""),
        "name": str(row.get("n") or ""),
        "zdp": to_float(row.get("zdp")) or 0.0,
        "zbc": to_int(row.get("zbc")) or 0,
        "fbt": to_int(row.get("fbt")),
        "lbt": to_int(row.get("lbt")),
    }


def fetch_concepts(sess: requests.Session, cfg: dict[str, Any], code: str, market: int) -> list[dict[str, Any]]:
    payload = fetch_json(
        sess,
        cfg,
        CONCEPT_URL,
        {
            "spt": 3,
            "fltt": 1,
            "invt": 2,
            "fields": "f12,f13,f14,f3",
            "secid": f"{1 if market == 1 else 0}.{code}",
            "pn": 1,
            "pz": 40,
            "po": 1,
            "fid": "f3",
            "_": int(time.time() * 1000),
        },
    )
    diff = ((payload.get("data") or {}).get("diff")) or {}
    if isinstance(diff, dict):
        rows = list(diff.values())
    else:
        rows = list(diff)
    boxes = []
    for item in rows:
        name = str(item.get("f14") or "")
        if is_noise(name):
            continue
        pct_raw = to_float(item.get("f3")) or 0.0
        boxes.append({"n": name, "p": pct_raw / 100.0})
    boxes.sort(key=lambda x: x["p"], reverse=True)
    return boxes


def apply_reason(row: dict[str, Any], boxes: list[dict[str, Any]]) -> None:
    row["concepts"] = boxes
    if not boxes:
        return
    top = [b["n"] for b in boxes[:3]]
    more = f" 等{len(boxes)}个" if len(boxes) > 3 else ""
    row["reason"] = " · ".join(top) + more


def fill_reasons(rows: list[dict[str, Any]], sess: requests.Session, cfg: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not rows:
        return errors
    for row in rows:
        try:
            boxes = fetch_concepts(sess, cfg, row["code"], row["m"])
            if boxes:
                apply_reason(row, boxes)
        except Exception as exc:  # noqa: BLE001
            errors[row["code"]] = str(exc)
    return errors


def find_latest_trading_day(sess: requests.Session, cfg: dict[str, Any], start: str) -> tuple[str, dict[str, Any]] | None:
    day = datetime.strptime(start, "%Y%m%d")
    for _ in range(14):
        day -= timedelta(days=1)
        if day.weekday() >= 5:
            continue
        ds = day.strftime("%Y%m%d")
        try:
            data = fetch_pool(sess, cfg, ZT_URL, ds, "fbt:asc", 300)
        except Exception:  # noqa: BLE001
            continue
        if data.get("pool"):
            return ds, data
    return None


def atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def build_payload(cfg: dict[str, Any], date: str | None = None) -> dict[str, Any]:
    sess = session_with_ua(cfg)
    errors: dict[str, str] = {}
    pick = date or today_str()
    note = ""
    view_date = pick

    try:
        zt = fetch_pool(sess, cfg, ZT_URL, pick, "fbt:asc", 300)
    except Exception as exc:  # noqa: BLE001
        zt = {"tc": 0, "qdate": pick, "pool": []}
        errors["zt"] = str(exc)

    if (not zt.get("pool")) and pick == today_str() and not date:
        fallback = find_latest_trading_day(sess, cfg, pick)
        if fallback:
            view_date, zt = fallback
            note = f"今日暂无涨停数据，已展示最近交易日 {pretty_date(view_date)}"

    zb: dict[str, Any] = {"tc": None, "pool": []}
    dt: dict[str, Any] = {"tc": None, "pool": []}
    breadth = None
    try:
        zb = fetch_pool(sess, cfg, ZB_URL, view_date, "zdp:desc", 300)
    except Exception as exc:  # noqa: BLE001
        errors["zb"] = str(exc)
    try:
        dt = fetch_pool(sess, cfg, DT_URL, view_date, "fund:asc", 200)
    except Exception as exc:  # noqa: BLE001
        errors["dt"] = str(exc)
    try:
        breadth = fetch_breadth(sess, cfg, view_date)
        if breadth is None:
            errors["breadth"] = "涨跌分布为空"
    except Exception as exc:  # noqa: BLE001
        errors["breadth"] = str(exc)

    rows = [normalize_zt(item) for item in (zt.get("pool") or [])]
    concept_errors = fill_reasons(rows, sess, cfg)
    if concept_errors:
        errors["concepts"] = f"{len(concept_errors)} 只涨停原因补全失败"

    if not rows and errors.get("zt"):
        raise RuntimeError("涨停池抓取失败: " + errors["zt"])

    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date": view_date,
        "pick_date": pick,
        "note": note,
        "zt": rows,
        "dt": {
            "count": dt.get("tc") if dt.get("tc") is not None else len(dt.get("pool") or []),
            "list": [normalize_side(item) for item in (dt.get("pool") or [])],
        },
        "zb": {
            "count": zb.get("tc") if zb.get("tc") is not None else len(zb.get("pool") or []),
            "list": [normalize_side(item) for item in (zb.get("pool") or [])],
        },
        "breadth": breadth,
        "errors": errors,
    }


def should_update_latest(payload_date: str, requested_date: str | None) -> bool:
    if not requested_date:
        return True
    latest = read_latest_date()
    if not latest:
        return payload_date == today_str() or requested_date == today_str()
    return payload_date == latest or requested_date == latest


def run_once(cfg: dict[str, Any], date: str | None = None) -> None:
    payload = build_payload(cfg, date=date)
    hist_path = history_file(str(payload["date"]), "limit.json")
    atomic_write(hist_path, payload)
    print(
        f"[OK] {payload['date']} 涨停 {len(payload['zt'])} / "
        f"跌停 {payload['dt']['count']} / 炸板 {payload['zb']['count']}"
    )
    print(f"[OK] 已覆盖 {hist_path}")
    if should_update_latest(str(payload["date"]), date):
        atomic_write(DATA_PATH, payload)
        print(f"[OK] 已写入 {DATA_PATH}")
    else:
        print(f"[OK] 历史日 {pretty_date(str(payload['date']))} 仅写入历史目录，未改动 {DATA_PATH.name}")


def parse_date(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.replace("-", "").strip()
    if len(raw) != 8 or not raw.isdigit():
        raise argparse.ArgumentTypeError("日期格式应为 YYYYMMDD 或 YYYY-MM-DD")
    datetime.strptime(raw, "%Y%m%d")
    return raw


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取 A 股涨停监控数据并写入 limit.json")
    parser.add_argument("--loop", action="store_true", help="按盘中/收盘后随机间隔循环抓取；收盘定稿后跳过重复请求")
    parser.add_argument("--date", type=parse_date, help="指定交易日，格式 YYYYMMDD 或 YYYY-MM-DD")
    args = parser.parse_args()
    cfg = load_config()
    fetched_fixed_date = False

    while True:
        try:
            if args.loop and args.date and fetched_fixed_date:
                print(f"[INFO] 历史日 {pretty_date(args.date)} 数据已固定，跳过抓取")
            elif args.loop and not args.date and not should_fetch_limit():
                print("[INFO] 收盘后涨停数据已定稿，跳过抓取")
            else:
                run_once(cfg, date=args.date)
                if args.date:
                    fetched_fixed_date = True
        except Exception as exc:  # noqa: BLE001
            print(f"[ERROR] {exc}", file=sys.stderr)
            if not args.loop:
                log_round_done("[INFO]")
                return 1
        if not args.loop:
            log_round_done("[INFO]")
            return 0
        interval = next_interval_sec(cfg=cfg)
        log_round_done("[INFO]", interval)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
