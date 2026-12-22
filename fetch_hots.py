#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取同花顺 / 东方财富 / 雪球公开人气榜，标准化后写入 data.json，并按天覆盖 history。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from schedule import log_round_done, next_interval_sec

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DATA_PATH = ROOT / "data.json"
HISTORY_DIR = ROOT / "history"

THS_STOCK_URL = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock"
THS_PLATE_URL = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/plate"
EM_RANK_URL = "https://emappdata.eastmoney.com/stockrank/getAllCurrentList"
EM_QUOTE_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
XQ_HOME_URL = "https://xueqiu.com/"
XQ_HOT_URL = "https://stock.xueqiu.com/v5/stock/hot_stock/list.json"

LIST_META = (
    {"key": "ths_h1", "name": "同花顺人气·1小时", "src": "同花顺", "weight": 0.1},
    {"key": "ths_h24", "name": "同花顺人气·24小时", "src": "同花顺", "weight": 0.4},
    {"key": "em", "name": "东方财富人气榜", "src": "东方财富", "weight": 0.4},
    {"key": "xq", "name": "雪球热股榜", "src": "雪球", "weight": 0.1},
)


def load_config() -> dict[str, Any]:
    defaults = {
        "timeout_sec": 15,
        "refresh_sec": 300,
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "xueqiu_cookie": "",
        "eastmoney_app_id": "appId01",
        "eastmoney_global_id": "786e4c21-70dc-435a-93bb-38",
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


def market_prefix(code: str, market: Any = None) -> str:
    raw = str(code or "").strip().upper()
    if raw.startswith(("SH", "SZ", "BJ")) and len(raw) >= 8:
        return raw[:2] + raw[-6:]
    digits = "".join(ch for ch in raw if ch.isdigit())[-6:].zfill(6)
    if market in (17, "17", "SH", "1"):
        return "SH" + digits
    if market in (33, "33", "SZ", "0"):
        return "SZ" + digits
    if digits.startswith(("6", "9")):
        return "SH" + digits
    if digits.startswith(("4", "8")):
        return "BJ" + digits
    return "SZ" + digits


def em_secid(prefixed: str) -> str:
    code = prefixed[2:] if prefixed[:2] in {"SH", "SZ", "BJ"} else prefixed
    if prefixed.startswith("SH"):
        return "1." + code
    return "0." + code


def request_pause(cfg: dict[str, Any]) -> None:
    delay = float(cfg.get("request_interval_sec") or 0.35)
    if delay > 0:
        time.sleep(delay)


def session_with_ua(cfg: dict[str, Any]) -> requests.Session:
    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": cfg["user_agent"],
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
    )
    return sess


def fetch_ths_stocks(sess: requests.Session, cfg: dict[str, Any], period: str) -> list[dict[str, Any]]:
    resp = sess.get(
        THS_STOCK_URL,
        params={"stock_type": "a", "type": period, "list_type": "normal"},
        headers={"Referer": "https://eq.10jqka.com.cn/", "Origin": "https://eq.10jqka.com.cn"},
        timeout=cfg["timeout_sec"],
    )
    resp.raise_for_status()
    payload = resp.json()
    if int(payload.get("status_code", -1)) != 0:
        raise RuntimeError(payload.get("status_msg") or "同花顺热榜返回异常")
    rows = ((payload.get("data") or {}).get("stock_list")) or []
    items = []
    for idx, row in enumerate(rows, start=1):
        tag = row.get("tag") or {}
        items.append(
            {
                "rank": to_int(row.get("order")) or idx,
                "code": market_prefix(row.get("code"), row.get("market")),
                "name": row.get("name") or "",
                "pct": to_float(row.get("rise_and_fall")),
                "heat": to_float(row.get("rate")),
                "chg": to_int(row.get("hot_rank_chg")) or 0,
                "concepts": list(tag.get("concept_tag") or []),
                "popularity": tag.get("popularity_tag") or "",
                "price": None,
            }
        )
    return items


def fetch_ths_plates(sess: requests.Session, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    resp = sess.get(
        THS_PLATE_URL,
        params={"type": "concept"},
        headers={"Referer": "https://eq.10jqka.com.cn/"},
        timeout=cfg["timeout_sec"],
    )
    resp.raise_for_status()
    payload = resp.json()
    if int(payload.get("status_code", -1)) != 0:
        raise RuntimeError(payload.get("status_msg") or "同花顺概念热榜返回异常")
    rows = ((payload.get("data") or {}).get("plate_list")) or []
    plates = []
    for idx, row in enumerate(rows, start=1):
        plates.append(
            {
                "rank": to_int(row.get("order")) or idx,
                "code": str(row.get("code") or ""),
                "name": row.get("name") or "",
                "pct": to_float(row.get("rise_and_fall")),
                "hot_tag": row.get("hot_tag") or "",
                "tag": row.get("tag") or "",
                "heat": to_float(row.get("rate")),
            }
        )
    return plates


def fetch_eastmoney(sess: requests.Session, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    body = {
        "appId": cfg.get("eastmoney_app_id") or "appId01",
        "globalId": cfg.get("eastmoney_global_id") or "786e4c21-70dc-435a-93bb-38",
        "marketType": "",
        "pageNo": 1,
        "pageSize": 100,
    }
    request_pause(cfg)
    resp = sess.post(
        EM_RANK_URL,
        json=body,
        headers={
            "Content-Type": "application/json",
            "Referer": "https://guba.eastmoney.com/",
            "Origin": "https://guba.eastmoney.com",
        },
        timeout=cfg["timeout_sec"],
    )
    resp.raise_for_status()
    payload = resp.json()
    rows = payload.get("data") or []
    if not rows:
        raise RuntimeError(payload.get("message") or "东方财富人气榜为空")

    prefixed = []
    for row in rows:
        sc = str(row.get("sc") or "").upper()
        prefixed.append(sc)

    quotes: dict[str, tuple[str, float | None, float | None]] = {}
    secids = ",".join(em_secid(code) for code in prefixed if code)
    if secids:
        request_pause(cfg)
        q = sess.get(
            EM_QUOTE_URL,
            params={
                "ut": "f057cbcbce2a86e2866ab8877db1d059",
                "fltt": "2",
                "invt": "2",
                "fields": "f14,f3,f12,f2",
                "secids": secids,
            },
            headers={"Referer": "https://quote.eastmoney.com/"},
            timeout=cfg["timeout_sec"],
        )
        q.raise_for_status()
        diff = ((q.json().get("data") or {}).get("diff")) or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        for item in diff:
            code6 = str(item.get("f12") or "")
            quotes[code6] = (
                item.get("f14") or "",
                to_float(item.get("f2")),
                to_float(item.get("f3")),
            )

    items = []
    for idx, row in enumerate(rows, start=1):
        sc = str(row.get("sc") or "").upper()
        code6 = sc[2:] if len(sc) >= 8 else sc
        name, price, pct = quotes.get(code6, ("", None, None))
        items.append(
            {
                "rank": to_int(row.get("rk")) or idx,
                "code": market_prefix(sc),
                "name": name,
                "pct": pct,
                "heat": None,
                "chg": to_int(row.get("rc")) or 0,
                "concepts": [],
                "popularity": "",
                "price": price,
            }
        )
    return items


def urllib_open(opener: urllib.request.OpenerDirector, url: str, cfg: dict[str, Any], headers: dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(req, timeout=cfg["timeout_sec"]) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from exc


def fetch_xueqiu(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    # 雪球会对 requests 的 TLS 指纹弹出验证页，改用标准库请求拿匿名 Cookie。
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    headers = {
        "User-Agent": cfg["user_agent"],
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": XQ_HOME_URL,
    }
    cookie = str(cfg.get("xueqiu_cookie") or "").strip()
    if cookie:
        headers["Cookie"] = cookie
    else:
        urllib_open(opener, XQ_HOME_URL, cfg, headers)
        names = {c.name for c in jar}
        if "xq_a_token" not in names:
            raise RuntimeError("雪球首页未下发匿名 Cookie，可在 config.json 填写 xueqiu_cookie")

    api_headers = dict(headers)
    api_headers["Accept"] = "application/json, text/plain, */*"
    query = urlencode({"size": 8, "type": 12})
    raw = urllib_open(opener, f"{XQ_HOT_URL}?{query}", cfg, api_headers)
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("error_code") not in (0, None):
        raise RuntimeError(payload.get("error_description") or "雪球热股榜返回异常")
    rows = ((payload.get("data") or {}).get("items")) or []
    items = []
    rank = 0
    for row in rows:
        symbol = str(row.get("symbol") or row.get("code") or "").upper()
        if not symbol.startswith(("SH", "SZ", "BJ")):
            continue
        rank += 1
        items.append(
            {
                "rank": rank,
                "code": market_prefix(symbol),
                "name": row.get("name") or "",
                "pct": to_float(row.get("percent")),
                "heat": to_float(row.get("value")),
                "chg": to_int(row.get("rank_change")) or 0,
                "concepts": [],
                "popularity": "",
                "price": to_float(row.get("current")),
            }
        )
    return items


def fill_missing_quotes(lists: list[dict[str, Any]], sess: requests.Session, cfg: dict[str, Any]) -> None:
    missing = []
    for lst in lists:
        for item in lst.get("items") or []:
            if item.get("price") is None or not item.get("name"):
                missing.append(item["code"])
    codes = list(dict.fromkeys(missing))
    if not codes:
        return
    quotes: dict[str, tuple[str, float | None, float | None]] = {}
    for i in range(0, len(codes), 80):
        chunk = codes[i : i + 80]
        secids = ",".join(em_secid(code) for code in chunk)
        try:
            request_pause(cfg)
            resp = sess.get(
                EM_QUOTE_URL,
                params={
                    "ut": "f057cbcbce2a86e2866ab8877db1d059",
                    "fltt": "2",
                    "invt": "2",
                    "fields": "f14,f3,f12,f2",
                    "secids": secids,
                },
                headers={"Referer": "https://quote.eastmoney.com/"},
                timeout=cfg["timeout_sec"],
            )
            resp.raise_for_status()
            diff = ((resp.json().get("data") or {}).get("diff")) or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            for item in diff:
                quotes[str(item.get("f12") or "")] = (
                    item.get("f14") or "",
                    to_float(item.get("f2")),
                    to_float(item.get("f3")),
                )
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 补齐行情失败: {exc}")
            return
    for lst in lists:
        for item in lst.get("items") or []:
            code6 = item["code"][2:]
            name, price, pct = quotes.get(code6, ("", None, None))
            if not item.get("name") and name:
                item["name"] = name
            if item.get("price") is None and price is not None:
                item["price"] = price
            if item.get("pct") is None and pct is not None:
                item["pct"] = pct


def today_str() -> str:
    return datetime.now().strftime("%Y%m%d")


def pretty_date(ds: str) -> str:
    if not ds or len(ds) != 8:
        return ds or ""
    return f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"


def history_file(date: str, name: str) -> Path:
    return HISTORY_DIR / pretty_date(date) / name


def atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)


def build_payload(cfg: dict[str, Any]) -> dict[str, Any]:
    sess = session_with_ua(cfg)
    errors: dict[str, str] = {}
    collected: dict[str, list[dict[str, Any]]] = {}

    jobs = (
        ("ths_h1", lambda: fetch_ths_stocks(sess, cfg, "hour")),
        ("ths_h24", lambda: fetch_ths_stocks(sess, cfg, "day")),
        ("em", lambda: fetch_eastmoney(sess, cfg)),
        ("xq", lambda: fetch_xueqiu(cfg)),
    )
    for key, fn in jobs:
        try:
            collected[key] = fn()
            print(f"[OK] {key}: {len(collected[key])} 条")
        except Exception as exc:  # noqa: BLE001
            collected[key] = []
            errors[key] = str(exc)
            print(f"[WARN] {key} 失败: {exc}")

    plates: list[dict[str, Any]] = []
    try:
        plates = fetch_ths_plates(sess, cfg)
        print(f"[OK] plates: {len(plates)} 条")
    except Exception as exc:  # noqa: BLE001
        errors["plates"] = str(exc)
        print(f"[WARN] plates 失败: {exc}")

    lists = []
    for meta in LIST_META:
        lists.append({**meta, "items": collected.get(meta["key"]) or []})

    fill_missing_quotes(lists, sess, cfg)

    if not any(lst["items"] for lst in lists):
        raise RuntimeError("全部榜单抓取失败: " + json.dumps(errors, ensure_ascii=False))

    now = datetime.now()
    return {
        "generated": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y%m%d"),
        "lists": lists,
        "plates": plates,
        "errors": errors,
    }


def run_once(cfg: dict[str, Any]) -> None:
    payload = build_payload(cfg)
    atomic_write(DATA_PATH, payload)
    hist_path = history_file(str(payload.get("date") or today_str()), "data.json")
    atomic_write(hist_path, payload)
    print(f"[OK] 已写入 {DATA_PATH}")
    print(f"[OK] 已覆盖 {hist_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取 A 股人气榜并写入 data.json")
    parser.add_argument("--loop", action="store_true", help="按盘中/收盘后随机间隔循环抓取")
    args = parser.parse_args()
    cfg = load_config()

    while True:
        try:
            run_once(cfg)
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
