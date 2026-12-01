#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
parse_tdx_holders.py — 解析通达信 F10 十大流通股东接口落盘结果，提取目标机构持股

接口：mcp__tdx-connector__tdx_api_data
  entry=TdxSharePCCW.tdxf10_gg_gdyj  fixedTag=ltgd  code=纯数字
返回体落盘在 tool-results/ 目录，本脚本批量解析并合并。

用法：
  python parse_tdx_holders.py --scan DIR      # 扫描目录里所有 gdyj 结果文件
  python parse_tdx_holders.py --out JSON      # 输出提取结果
"""
import argparse
import glob
import json
import os
import re

# 目标机构关键词 → 归并到哪个资金
TARGETS = {
    "中国证券金融股份有限公司": "zhengjin",
    "中央汇金投资有限责任公司": "huijin",
    "中央汇金资产管理有限责任公司": "huijin",
    "全国社会保障基金理事会": "shebao",
    "基本养老保险基金": "yanglao",
    "社保基金": "shebao",
}


def extract_from_file(path):
    s = open(path, encoding="utf-8", errors="replace").read()
    i = s.find('{\n  "ok": true')
    if i < 0:
        return None
    try:
        d, _ = json.JSONDecoder().raw_decode(s[i:])
    except Exception:
        return None
    tables = (d.get("response", {}).get("transformed", {}) or {}).get("tables", [])
    if len(tables) < 2:
        return None
    detail = next((t for t in tables if "明细" in t.get("name", "")), None)
    overview = next((t for t in tables if "概览" in t.get("name", "")), None)
    if not detail:
        return None
    # 流通股映射（按报告期）
    float_map = {}
    if overview:
        for r in overview["rows"]:
            float_map[r.get("变动日期")] = r.get("实际流通A股")
    # 最新报告期 = 明细里最大的变动日期
    dates = sorted(set(r.get("变动日期") for r in detail["rows"] if r.get("变动日期")))
    if not dates:
        return None
    latest = dates[-1]
    # 流通股概览只到半年频，用 <= 最新日期的最近一期近似（股本通常稳定）
    fl_keys = sorted(float_map.keys())
    fl_date = next((d for d in reversed(fl_keys) if d <= latest), None)
    fl = float_map.get(fl_date) if fl_date else None
    # 提取该报告期目标机构持股
    hits = []
    for r in detail["rows"]:
        if r.get("变动日期") != latest:
            continue
        name = str(r.get("股东名称", ""))
        for kw, fund in TARGETS.items():
            if kw in name:
                shares = r.get("持股数")
                ratio = round(shares / fl * 100, 3) if (shares and fl) else None
                hits.append({"holder": name, "fund": fund, "shares": shares,
                             "ratio": ratio, "ratio_basis": fl_date,
                             "category": r.get("股东类别")})
                break
    # 从正文找 code（6位数字，通常是证券代码）
    m = re.search(r'"code"\s*:\s*"(\d{6})"', s) or re.search(r'\b(\d{6})\b', s[:3000])
    code = m.group(1) if m else None
    return {"file": os.path.basename(path), "code": code, "latest": latest,
            "float_shares": fl, "float_date": fl_date, "hits": hits}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", required=True, help="tool-results 目录")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    files = glob.glob(os.path.join(args.scan, "*gdyj*.txt"))
    results = []
    for p in files:
        r = extract_from_file(p)
        if r and r["hits"]:
            results.append(r)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print("[parse] 扫描 %d 文件，有效 %d" % (len(files), len(results)))
    for r in results:
        print("  %s %s: %s" % (r["code"], r["latest"],
              ", ".join("%s %.2f亿股/%.2f%%" % (h["fund"], (h["shares"] or 0) / 1e8, h["ratio"] or 0)
                        for h in r["hits"])))


if __name__ == "__main__":
    main()
