#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fill_ratio_from_ifind.py — 从 iFinD 选股结果补齐证金/养老的持股比例与股数

数据源：
  证金：search_securities 返回的落盘文件（含「流通股东名称/持股比例」列），
        筛「流通股东名称=中国证券金融股份有限公司」的行。
  养老：search_securities 导出的 CSV（含「机构本期持股数量明细/占流通股比例明细/
        持股机构名称明细」列），按股票代码+机构名去重。

口径：iFinD 比例分母=标准流通A股（已校验误差<0.03%），可靠。
用法：python src/tools/fill_ratio_from_ifind.py --dry-run
      python src/tools/fill_ratio_from_ifind.py
"""
import argparse
import glob
import json
import os

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HDIR = os.path.join(ROOT, "data", "holders")
HOLDINGS = os.path.join(HDIR, "holdings_2026Q3.json")
YANGLAO_CSV = os.path.join(HDIR, "yanglao_ratio_2026Q3_full.csv")
TOOL_RESULTS = r"C:\Users\z2698\.workbuddy\projects\d-workspace-ETF份额复盘\af61b339-f481-439d-ba9c-67cb3701cdd4\tool-results"


def parse_zhengjin():
    """从证金查询结果落盘文件提取 {code: ratio}"""
    out = {}
    pattern = os.path.join(TOOL_RESULTS, "mcp-hexin-ifind-ds-mcp-search_securities-*.txt")
    for p in glob.glob(pattern):
        s = open(p, encoding="utf-8", errors="replace").read()
        if "中国证券金融股份有限公司" not in s or "流通股东持股比例" not in s:
            continue
        try:
            d = json.loads(s)
            answer = d["data"]["answer"]
        except Exception:
            continue
        lines = [ln for ln in answer.split("\n") if not ln.strip().startswith("#") and "|" in ln]
        hdr = [x.strip() for x in lines[0].split("|") if x.strip()]
        if "流通股东名称" not in hdr or "流通股东持股比例" not in hdr:
            continue
        i_code = hdr.index("股票代码"); i_name = hdr.index("流通股东名称")
        i_ratio = hdr.index("流通股东持股比例"); i_sh = hdr.index("流通股东持股数量")
        for ln in lines[1:]:
            cells = [x.strip() for x in ln.split("|") if x.strip()]
            if len(cells) <= max(i_code, i_ratio):
                continue
            if cells[i_name] != "中国证券金融股份有限公司":
                continue
            code = cells[i_code].split(".")[0]
            try:
                ratio = float(cells[i_ratio])
                shares = float(cells[i_sh]) / 1e8 if cells[i_sh] else None
            except ValueError:
                continue
            out[code] = {"ratio": ratio, "shares": round(shares, 4) if shares else None}
    return out


def parse_yanglao():
    """从养老 CSV 提取 {code: {ratio, shares, combo}}"""
    if not os.path.exists(YANGLAO_CSV):
        return {}
    df = pd.read_csv(YANGLAO_CSV, encoding="utf-8-sig")
    c_sh = [c for c in df.columns if "机构本期持股数量明细" in c][0]
    c_ratio = [c for c in df.columns if "占流通股比例明细" in c][0]
    c_name = [c for c in df.columns if "持股机构名称明细" in c][0]
    out = {}
    for _, r in df.iterrows():
        code = str(r["股票代码"]).split(".")[0]
        try:
            ratio = float(r[c_ratio]); shares = float(r[c_sh]) / 1e8
        except (ValueError, TypeError):
            continue
        combo = str(r[c_name]).strip()
        # 优先保留比例大的（多组合时取最大）
        if code not in out or ratio > out[code]["ratio"]:
            out[code] = {"ratio": ratio, "shares": round(shares, 4), "combo": combo}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    zj = parse_zhengjin()
    yl = parse_yanglao()
    print("[ifind] 证金解析 %d 只 | 养老解析 %d 只" % (len(zj), len(yl)))

    with open(HOLDINGS, encoding="utf-8") as fp:
        data = json.load(fp)

    zfilled = ylratio = ylshares = 0
    for f in data["funds"]:
        if f["key"] == "zhengjin":
            for h in f["holdings"]:
                if h["code"] in zj:
                    h["ratio"] = zj[h["code"]]["ratio"]
                    zfilled += 1
        elif f["key"] == "yanglao":
            for h in f["holdings"]:
                if h["code"] in yl:
                    if h.get("ratio") is None:
                        h["ratio"] = yl[h["code"]]["ratio"]
                        ylratio += 1
                    if h.get("shares") is None:
                        h["shares"] = yl[h["code"]]["shares"]
                        ylshares += 1

    print("[ifind] 填入证金比例 %d | 养老比例 %d | 养老股数 %d" % (zfilled, ylratio, ylshares))
    for f in data["funds"]:
        n = sum(1 for h in f["holdings"] if h.get("shares") is not None)
        r = sum(1 for h in f["holdings"] if h.get("ratio") is not None)
        print("  %-8s 共%4d | 股数%4d | 比例%4d" % (f["name"], len(f["holdings"]), n, r))

    if not args.dry_run:
        with open(HOLDINGS, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        print("[ifind] 已写回")


if __name__ == "__main__":
    main()
