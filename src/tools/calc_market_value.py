#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
calc_market_value.py — 用公开股价给持仓估算市值（零 MCP 消耗）

公式：持仓市值（亿元）= 持股数（亿股）× 当前股价（元）
股价来源：东方财富公开接口 push2（f43，放大100倍需÷100），沪深/科创板通用。

口径提醒：持股数是报告期末（2026-09-30）的时点值，股价是当前（查询日）价格，
两者时点不同，结果是「按当前价重估的持仓市值」，非报告期末市值。

用法：
  python src/tools/calc_market_value.py
  python src/tools/calc_market_value.py --dry-run
"""
import argparse
import json
import os
import time
from datetime import datetime

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HDIR = os.path.join(ROOT, "data", "holders")
HOLDINGS = os.path.join(HDIR, "holdings_2026Q3.json")
PRICE_CACHE = os.path.join(HDIR, "price_cache.json")
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0"})


def load_all_prices():
    """用东财批量行情接口一次分页拉全A股价（比逐只查省几百倍请求）"""
    prices = {}
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    for pn in range(1, 70):
        try:
            r = S.get(url, params={
                "pn": pn, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                "fid": "f12", "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
                "fields": "f12,f14,f2",
            }, timeout=20)
            diff = ((r.json() or {}).get("data") or {}).get("diff") or []
        except Exception:
            break
        if not diff:
            break
        for x in diff:
            code = str(x.get("f12", ""))
            raw = x.get("f2")
            if code and raw not in (None, "-"):
                try:
                    prices[code] = float(raw)
                except ValueError:
                    pass
        if pn % 10 == 0:
            print("  行情进度 %d 页，累计 %d 只" % (pn, len(prices)))
        time.sleep(0.05)
    return prices


def get_price(code, cache):
    return cache.get(code)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with open(HOLDINGS, encoding="utf-8") as fp:
        data = json.load(fp)
    cache = {}
    if os.path.exists(PRICE_CACHE):
        with open(PRICE_CACHE, encoding="utf-8") as fp:
            cache = json.load(fp)

    codes = sorted(set(h["code"] for f in data["funds"] for h in f["holdings"]
                       if h.get("shares") is not None))
    print("[mv] 需查股价 %d 只" % len(codes))
    if not all(c in cache for c in codes):
        batch = load_all_prices()
        cache.update(batch)
    print("[mv] 股价缓存 %d 只，命中待查 %d/%d" % (
        len(cache), sum(1 for c in codes if c in cache), len(codes)))

    with open(PRICE_CACHE, "w", encoding="utf-8") as fp:
        json.dump(cache, fp, ensure_ascii=False, indent=2)

    ok = 0
    for f in data["funds"]:
        total = 0.0
        for h in f["holdings"]:
            sh = h.get("shares")
            p = cache.get(h["code"])
            if sh and p:
                h["price"] = p
                h["value_yi"] = round(sh * p, 2)   # 亿股 × 元 = 亿元
                total += h["value_yi"]
                ok += 1
        f["total_value_yi"] = round(total, 1)

    print("[mv] 算出市值 %d 条；查询时间 %s" % (ok, datetime.now().strftime("%Y-%m-%d %H:%M")))
    for f in data["funds"]:
        top = sorted((h for h in f["holdings"] if h.get("value_yi")),
                     key=lambda x: -x["value_yi"])[:3]
        print("  %-8s 合计 %s 亿元 | TOP3: %s" % (
            f["name"], "{:,.0f}".format(f["total_value_yi"]),
            ", ".join("%s %.0f亿" % (h["name"], h["value_yi"]) for h in top)))

    if not args.dry_run:
        with open(HOLDINGS, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        print("[mv] 已写回 holdings JSON")
    else:
        print("[mv] dry-run，未写入")


if __name__ == "__main__":
    main()
