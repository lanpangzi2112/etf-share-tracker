#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
merge_tdx_shares.py — 把 tdx_extract.json 的持股数（股）并入 holdings JSON

关键口径决策：
  - tdx 的持股数（股）准确，与财报一致 → 采用
  - tdx 算的 ratio 不可靠（流通股分母混搭报告期，出现 1489% 等荒谬值）→ 一律不采用
  - 汇金比例已用公开财报核实 → 保留不动
  - 证金/养老比例无可靠来源 → 留空，面板显示「—」并标注

用法：python src/tools/merge_tdx_shares.py
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HDIR = os.path.join(ROOT, "data", "holders")
HOLDINGS = os.path.join(HDIR, "holdings_2026Q3.json")
TDX = os.path.join(HDIR, "tdx_extract.json")


def main():
    with open(HOLDINGS, encoding="utf-8") as fp:
        data = json.load(fp)
    with open(TDX, encoding="utf-8") as fp:
        tdx = json.load(fp)

    # code+fund -> 持股数（亿股），同一标的同一资金多条命中取最大（避免小额组合覆盖大持仓）
    shares_map = {}
    for rec in tdx:
        code = rec.get("code")
        if not code:
            continue
        for h in rec.get("hits", []):
            if not h.get("shares"):
                continue
            key = (code, h["fund"])
            yi = round(h["shares"] / 1e8, 4)
            if key not in shares_map or yi > shares_map[key]:
                shares_map[key] = yi

    filled = 0
    for f in data["funds"]:
        key = f["key"]
        for h in f["holdings"]:
            k = (h["code"], key)
            if k in shares_map and h.get("shares") is None:
                h["shares"] = shares_map[k]
                filled += 1

    # 更新说明
    data["note"] = (
        "汇金/证金为 iFinD 完整命中列表；社保/养老为 iFinD 导出 CSV 全量明细"
        "（社保 %d 条组合持仓，养老 %d 只）。持股数来自通达信 F10 前十大流通股东（与财报一致）；"
        "比例仅汇金系已用公开财报核实，证金/养老的比例暂缺（通达信流通股分母口径混搭，算出的比例失真，"
        "故不采用）。「—」= 未取到该数值，不代表未持有。"
        % (sum(1 for f in data["funds"] if f["key"] == "shebao" for _ in f["holdings"]),
           sum(1 for f in data["funds"] if f["key"] == "yanglao" for _ in f["holdings"]))
    )

    with open(HOLDINGS, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)

    print("[merge] 新填入股数 %d 条" % filled)
    for f in data["funds"]:
        n = sum(1 for h in f["holdings"] if h.get("shares") is not None)
        r = sum(1 for h in f["holdings"] if h.get("ratio") is not None)
        print("  %-8s 共%4d | 股数%4d | 比例%4d" % (f["name"], len(f["holdings"]), n, r))


if __name__ == "__main__":
    main()
