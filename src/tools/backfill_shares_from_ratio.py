#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backfill_shares_from_ratio.py — 用「持股比例 × 流通股」反推缺失的持股数

原理：iFinD 全量 CSV 给出的「占流通股比例」分母是标准流通A股（已校验：
中国人保反推355.0亿股 vs 东财实际354.98亿股，误差0.007%）。故：
    持股数 = 比例(%) / 100 × 流通股(股)
流通股从东方财富公开接口批量拉取，不消耗通达信 MCP 额度。

用法：
  python src/tools/backfill_shares_from_ratio.py
  python src/tools/backfill_shares_from_ratio.py --dry-run   # 只预览不写入
"""
import argparse
import json
import os
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HDIR = os.path.join(ROOT, "data", "holders")
HOLDINGS = os.path.join(HDIR, "holdings_2026Q3.json")
FLOAT_CACHE = os.path.join(HDIR, "float_shares_cache.json")
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0"})


def get_float_shares(code, cache):
    """从东财查流通A股（股），带缓存"""
    if code in cache:
        return cache[code]
    secid = ("1." if code.startswith("6") else "0.") + code
    try:
        r = S.get("https://push2.eastmoney.com/api/qt/stock/get",
                  params={"secid": secid, "fields": "f57,f58,f84,f85"}, timeout=15)
        j = (r.json() or {}).get("data") or {}
        fl = j.get("f85")
        val = float(fl) if fl else None
    except Exception:
        val = None
    cache[code] = val
    time.sleep(0.05)  # 轻微节流
    return val


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with open(HOLDINGS, encoding="utf-8") as fp:
        data = json.load(fp)
    cache = {}
    if os.path.exists(FLOAT_CACHE):
        with open(FLOAT_CACHE, encoding="utf-8") as fp:
            cache = json.load(fp)

    # 找所有「有比例、无股数」的持仓
    targets = []
    for f in data["funds"]:
        for h in f["holdings"]:
            if h.get("shares") is None and h.get("ratio") is not None:
                targets.append((f["key"], h))

    codes = sorted(set(h["code"] for _, h in targets))
    print("[backfill] 待反推 %d 条 / %d 只股票" % (len(targets), len(codes)))

    ok = miss = 0
    for i, code in enumerate(codes):
        fl = get_float_shares(code, cache)
        if fl is None:
            miss += 1
        if (i + 1) % 100 == 0:
            print("  查询进度 %d/%d" % (i + 1, len(codes)))

    with open(FLOAT_CACHE, "w", encoding="utf-8") as fp:
        json.dump(cache, fp, ensure_ascii=False, indent=2)

    filled = 0
    for fund_key, h in targets:
        fl = cache.get(h["code"])
        if not fl:
            continue
        shares_yi = round(h["ratio"] / 100 * fl / 1e8, 4)
        if shares_yi > 0:
            h["shares"] = shares_yi
            filled += 1

    print("[backfill] 流通股查到 %d/%d，反推填入 %d 条" % (len(codes) - miss, len(codes), filled))
    for f in data["funds"]:
        n = sum(1 for h in f["holdings"] if h.get("shares") is not None)
        print("  %-8s 股数 %d/%d" % (f["name"], n, len(f["holdings"])))

    if not args.dry_run and filled:
        with open(HOLDINGS, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        print("[backfill] 已写回 holdings JSON")
    else:
        print("[backfill] dry-run，未写入")


if __name__ == "__main__":
    main()
