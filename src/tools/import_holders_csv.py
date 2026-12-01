#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
import_holders_csv.py — 把 iFinD 导出的持仓 CSV 全量合并进 holdings JSON

CSV 来源：iFinD search_securities 结果页的「下载 csv」链接（o.thsi.cn，24h 有效）。
用 https 下载，存到 data/holders/ 下。本脚本把社保/养老的全量明细转成 holdings 结构。

用法：python src/tools/import_holders_csv.py
"""
import json
import os
import re

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HDIR = os.path.join(ROOT, "data", "holders")
JSON_PATH = os.path.join(HDIR, "holdings_2026Q3.json")
REPORT = "20260930"


def code6(code):
    return str(code).split(".")[0].zfill(6)


def import_social():
    path = os.path.join(HDIR, "social_2026Q3_full.csv")
    if not os.path.exists(path):
        return None
    df = pd.read_csv(path, encoding="utf-8-sig")
    c_name = "持股社保名称明细[%s]" % REPORT
    c_ratio = "社保本期持股占流通股比例明细[%s]" % REPORT
    rows = []
    for _, r in df.iterrows():
        if pd.isna(r.get(c_name)):
            continue
        ratio = r.get(c_ratio)
        rows.append({
            "code": code6(r["股票代码"]),
            "name": str(r["股票简称"]).strip(),
            "combo": str(r[c_name]).strip(),
            "ratio": round(float(ratio), 3) if pd.notna(ratio) else None,
            "shares": None,
        })
    rows.sort(key=lambda x: -(x["ratio"] or 0))
    return rows


def import_yanglao():
    path = os.path.join(HDIR, "yanglao_2026Q3_full.csv")
    if not os.path.exists(path):
        return None
    df = pd.read_csv(path, encoding="utf-8-sig")
    c_holders = "前十大流通股东名称(报告期)[%s]" % REPORT
    rows = []
    for _, r in df.iterrows():
        s = r.get(c_holders)
        combos = re.findall(r"基本养老保险基金[^,，]+", str(s)) if pd.notna(s) else []
        combo = " / ".join(x.strip() for x in combos) if combos else "基本养老保险基金"
        rows.append({
            "code": code6(r["股票代码"]),
            "name": str(r["股票简称"]).strip(),
            "combo": combo,
            "ratio": None,
            "shares": None,
        })
    return rows


def main():
    with open(JSON_PATH, encoding="utf-8") as fp:
        data = json.load(fp)

    social = import_social()
    yanglao = import_yanglao()
    if social is None or yanglao is None:
        raise SystemExit("缺少 CSV 文件，请先用 https 下载 social/yanglao 的 full.csv")

    for f in data["funds"]:
        if f["key"] == "shebao":
            f["holdings"] = social
            f["desc"] = "全国社保基金理事会及各社保组合，长线均衡配置（全量 %d 条组合持仓）" % len(social)
        elif f["key"] == "yanglao":
            f["holdings"] = yanglao
            f["desc"] = "基本养老保险基金各组合，稳健长线配置（全量 %d 只）" % len(yanglao)

    data["note"] = ("汇金/证金为 iFinD 完整命中列表；社保/养老为 iFinD 导出 CSV 全量明细"
                    "（社保 %d 条组合持仓 / %d 只股票，养老 %d 只）。比例为该组合持股占流通股比例，"
                    "空表示查询未取到。" % (
                        len(social), len(set(h["code"] for h in social)), len(yanglao)))

    with open(JSON_PATH, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)

    print("[import] 社保 %d 条（%d 只）| 养老 %d 只" % (
        len(social), len(set(h["code"] for h in social)), len(yanglao)))
    for f in data["funds"]:
        print("  %s：%d" % (f["name"], len(f["holdings"])))


if __name__ == "__main__":
    main()
