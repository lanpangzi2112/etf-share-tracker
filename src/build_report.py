#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_report.py — 从 data/share_*.parquet + src/etf_map.csv 生成 N-Tab HTML 看板

用法：
  python build_report.py                # 月频视图（每月最后一个交易日截面）
  python build_report.py --freq daily   # 日频视图
输出：
  docs/index.html   ECharts 内联单文件，可直接部署 GitHub Pages / 发手机
  docs/meta.json    生成信息（数据范围、ETF 数等）
"""
import argparse
import glob
import json
import math
import os

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
MAP_CSV = os.path.join(ROOT, "src", "etf_map.csv")
VENDOR_JS = os.path.join(ROOT, "vendor", "echarts.min.js")
OUT_HTML = os.path.join(ROOT, "docs", "index.html")
OUT_META = os.path.join(ROOT, "docs", "meta.json")

PALETTE = ["#5b9bd5", "#e8963c", "#4caf50", "#e6c33c", "#9b59b6", "#26a69a",
           "#b5651d", "#666666", "#d4a017", "#8d6e63", "#7fb3e0", "#2e5b8f",
           "#e8836b", "#8fc98f", "#a3a02e", "#555555"]

# 归一化基准的最低规模（亿份）。主题序列起点低于此值时，百分比会被小基数拉爆
# （历史案例：短中期利率债起点 0.0168 亿份 → +76653%），故把起点推到首次达到该规模处
# 注意：裁剪只作用于图②基准与有效区间，图①始终展示全量原始份额序列
MIN_BASE = 100.0
# 峰值不足 MIN_BASE 的主题（债券/中药/主动管理等整体小规模类别）若沿用绝对门槛，
# 会整组判为"图②不展示"（债表二全空即此因）。改用相对门槛：峰值 2% 与 0.5 亿取大，
# 既跳过极小基数起点，又让小规模主题有可比的归一化序列。
MIN_BASE_RATIO = 0.02
MIN_BASE_FLOOR = 0.5

# 图①（累计份额）/ 图②（长期变化率）的横轴起点。2023-01-01 起算：
# 裁全局轴即可让两图起点前移，图②的 100% 基准也随之改为各主题 2023 年
# 首个有效值；图③用全量 DAILY_AXIS 的近 N 日窗口，不受影响。
PLOT_START = pd.Timestamp("2023-01-01")

# 图③（调仓动向）的可用窗口：交易日数。每个窗口回答的问题不同：
#   5   短线异动（一周内的申赎脉冲）
#   20  月度调仓（一个月内主力进出）
#   60  季度趋势（一个季度的主线切换）
#   120 半年主线（跨越半年的板块轮动）
WINDOWS = (5, 20, 60, 120)
DEFAULT_WIN = 20


def log(msg):
    print("[build] %s" % msg, flush=True)


def nice_axis(peak, n, pad=1.0, floor_at=None):
    """轴上限与刻度步长都取整：返回 (max, step)，满足 max = step * n >= peak * pad。
    step 优先取整数（份额/百分比轴刻度可读性）；债券等小额轴允许 1 位小数。"""
    v = float(peak) * pad
    if floor_at is not None:
        v = max(v, float(floor_at))
    if v <= 0:
        return 1.0, 1.0
    e = math.floor(math.log10(v / n))
    for m in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        step = m * (10 ** e)
        if step * n >= v:
            if step >= 1 and step != int(step):
                step = float(math.ceil(step))  # 步长向上取整
            return step * n, step
    step = float(10 ** (e + 1))
    return step * n, step


def load_share_df():
    files = sorted(glob.glob(os.path.join(DATA_DIR, "daily", "share_*.parquet")))
    if not files:
        raise SystemExit("data/daily/ 下没有 parquet，先运行 collect.py")
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df["code"] = df["code"].astype(str).str.zfill(6)
    return df


# 单日份额变动超过该倍数即视为"折算候选"（拆分/合并）。
# 注意：真实大额申购同样会造成跳变，仅凭阈值无法区分，因此只对
# src/splits.csv 白名单里登记过的事件复权，其余候选只告警不改数。
SPLIT_HI = 1.9
SPLIT_LO = 1.0 / 1.9
# 新基金/小基数基金的份额跳变几乎都是真实申购，不按"疑似折算"告警——
# 单一份额倍率无法区分申购与拆分，必须用净值确认（见 check_splits.py）。
# 实例：158037 上市第 6 个交易日单日 +394.6%，实为建仓期大额申购（净值无反向跳变）。
NEW_ETF_DAYS = 60      # 首次有数据起 60 个自然日内视为新基金
SMALL_BASE = 3.0       # 跳变前份额低于 3 亿份视为小基数
SPLITS_CSV = os.path.join(ROOT, "src", "splits.csv")


def load_splits():
    """读取已核对的份额异动事件表 → (折算表, 申购表)，均为 {code: {日期: 比例}}。

    折算表：确认是份额拆分/合并，需要复权；
    申购表：确认是真实大额申赎，不复权也不告警。
    旧格式（无 verdict 列）一律视为折算，保持向后兼容。
    """
    if not os.path.exists(SPLITS_CSV):
        log("警告：未找到 src/splits.csv，不做份额折算复权")
        return {}, {}
    conf = pd.read_csv(SPLITS_CSV, dtype=str)
    cols = {c.strip().lower(): c for c in conf.columns}
    ver_col = cols.get("verdict")
    adj, flow = {}, {}
    for _, r in conf.iterrows():
        code = str(r["code"]).zfill(6)
        d = pd.Timestamp(str(r["date"])).strftime("%Y-%m-%d")
        verdict = (str(r[ver_col]).strip() if ver_col else "") or "折算"
        (adj if verdict == "折算" else flow).setdefault(code, {})[d] = float(r["ratio"])
    log("折算白名单：复权 %d 起，已确认真实申购 %d 起"
        % (sum(len(v) for v in adj.values()), sum(len(v) for v in flow.values())))
    return adj, flow


def adjust_splits(df, splits, watch_codes=None, known_flows=None):
    """份额折算前复权（白名单制）。

    只有 src/splits.csv 里 verdict=折算 的事件才复权：把折算日之前的份额
    按精确折算因子乘回去，使序列在"当前份额单位"下连续。未登记的跳变一律
    不改动——因为真实大额申购与拆分在份额序列上无法区分，必须先用净值
    确认再登记。已登记为"申购"的事件静默跳过（不再告警）。

    watch_codes 内的代码若出现未登记候选，会逐条告警（其余代码只计数），
    避免日志被非映射标的刷屏。但新基金（首次有数据 < 60 天）与跳变前份额
    < 3 亿份的小基数基金不告警——这两类的倍数跳变几乎都是真实申购，
    单一份额倍率无法区分二者，须用净值确认（见 check_splits.py）。

    原始 parquet 不改动，复权只发生在生成报告时。
    """
    df = df.sort_values(["code", "trade_date"]).copy()
    df["share"] = df["share"].astype(float)
    factor = pd.Series(1.0, index=df.index)
    applied, pending = [], []
    known_flows = known_flows or {}
    watch = set(watch_codes or ())

    for code, g in df.groupby("code", sort=False):
        if len(g) < 3:
            continue
        s = g["share"]
        ratio = (s / s.shift(1)).to_numpy()
        idx = g.index.to_numpy()
        dates = g["trade_date"].to_numpy()
        first_day = pd.Timestamp(dates[0])   # 该 code 首次有数据的日期
        conf = splits.get(code, {})
        flows = known_flows.get(code, {})
        for k in range(1, len(g)):
            r = ratio[k]
            if r <= SPLIT_HI and r >= SPLIT_LO:
                continue
            d = pd.Timestamp(dates[k]).strftime("%Y-%m-%d")
            if d in conf:
                # 用白名单里的精确折算因子（净值推导），而非观测倍率——
                # 折算当日可能同时有真实申赎，用观测倍率会把它一并抹掉
                factor.loc[idx[:k]] *= conf[d]
                applied.append((code, d, conf[d]))
                if abs(r / conf[d] - 1) > 0.01:
                    log("  提示：%s %s 折算日另有约 %+.1f%% 真实申赎（已保留）"
                        % (code, d, (r / conf[d] - 1) * 100))
            elif d in flows:
                continue  # 已核对是真实申购，不动也不告警
            elif code in watch:
                # 新基金建仓期、小基数基金的倍数跳变几乎都是申购，不是折算。
                # 份额倍率单独无法区分二者（须净值确认），对这两类直接不告警，
                # 免得每次构建都刷一条无法处理的误报。
                age_days = (pd.Timestamp(dates[k]) - first_day).days
                prev_share = s.iloc[k - 1]
                if age_days < NEW_ETF_DAYS:
                    log("  [跳过告警] %s %s 倍率 %.4f：新基金（仅有数据第 %d 天），"
                        "建仓期申购波动，不按折算处理" % (code, d, r, age_days))
                    continue
                if prev_share < SMALL_BASE:
                    log("  [跳过告警] %s %s 倍率 %.4f：跳变前仅 %.2f 亿份（小基数），"
                        "申购波动天然放大，不按折算处理" % (code, d, r, prev_share))
                    continue
                pending.append((code, d, r))

    if applied:
        df["share"] = df["share"] * factor
        for code, d, r in applied:
            log("  折算复权 %s %s 因子 %.4f" % (code, d, r))
    log("份额折算复权：已按白名单复权 %d 起" % len(applied))
    for code, d, r in pending:
        log("  [警告] 疑似折算未确认 %s %s 倍率 %.4f，未复权"
            "（确认后登记到 src/splits.csv）" % (code, d, r))
    if pending:
        log("共 %d 起未登记候选，建议运行 python src/check_splits.py 核对" % len(pending))
    return df


def month_end_sample(s_daily):
    """日频序列 → 每月最后一个交易日截面"""
    return s_daily.groupby(s_daily.index.to_period("M")).last().sort_index()


def theme_series(df_daily, codes, all_codes, grace=20):
    """主题内 ETF 份额合计（日频，固定队列 + 晚上市标的静默并入）。

    队列锚定“序列首日已上市”的同题基金（保证跨年可比，起点即真实市场
    存量）；之后上市的同题基金从**上市满 grace 个交易日**起并入序列——
    首发募集期份额暴烈波动，上市即入会制造一次假跳升，等募集稳定后再
    计入。个别交易日缺失用前值填充（最多 5 天）；连续缺失（清盘/停止
    披露）则该基金退出合计。返回 (Series, 缺失代码列表)。
    """
    codes = [c for c in codes if c in set(all_codes)]
    missing = sorted(set(codes) - set(all_codes))
    if not codes:
        return None, missing
    sub = df_daily[df_daily["code"].isin(codes)]
    if sub.empty:
        return None, missing
    start = sub["trade_date"].min()
    cohort = sub[sub["trade_date"] == start]["code"].unique().tolist()
    late = sorted(set(codes) - set(cohort))
    piv = (sub.pivot_table(index="trade_date", columns="code", values="share",
                           aggfunc="last")
           .sort_index())
    # 晚上市标的：上市满 grace 个交易日后才计入（之前的值置 NaN 后由 sum 跳过）
    dates = piv.index
    pos = {d: i for i, d in enumerate(dates)}
    first = sub.groupby("code")["trade_date"].min()
    for c in late:
        if c not in piv.columns:
            continue
        i0 = pos[first[c]]
        for d in dates[i0:min(i0 + grace, len(dates))]:
            piv.loc[d, c] = float("nan")
    if late:
        log("  晚上市标的 %d 只，自上市满 %d 交易日起并入: %s"
            % (len(late), grace, ",".join(late[:8]) + ("..." if len(late) > 8 else "")))
    piv = piv.ffill(limit=5)
    s = piv.sum(axis=1, min_count=1).dropna()
    if len(s) < 3:
        return None, missing
    return s, missing


def fmt_top3(pairs):
    return "  ".join("%s(%+.1f%%)" % (n, c) for n, c in pairs[:3])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--freq", choices=["month", "daily"], default="month")
    args = ap.parse_args()

    df = load_share_df()
    log("数据范围 %s ~ %s，共 %d 行，%d 只 ETF"
        % (df["trade_date"].min().date(), df["trade_date"].max().date(), len(df), df["code"].nunique()))

    emap = pd.read_csv(MAP_CSV, dtype=str)
    emap["code"] = emap["code"].str.zfill(6)
    # 份额折算前复权：只认 src/splits.csv 白名单（原始数据不动）
    splits, flows = load_splits()
    df = adjust_splits(df, splits, set(emap["code"]), flows)
    all_codes = set(df["code"])

    # 复合主题「父级/子主题」：主视图按父级聚合（保持上一级总览口径），
    # 子视图按子主题展开（点父级按钮下钻）。
    parent_codes = {}
    for _, r in emap.iterrows():
        if "/" in r["theme"]:
            parent_codes.setdefault(r["theme"].split("/", 1)[0], []).append(r["code"])

    def _build_cat(cat, theme_groups):
        themes, colors, order = [], {}, []
        for theme, codes in theme_groups:
            s_t, missing = theme_series(df, codes, all_codes)
            if missing:
                log("警告：%s-%s 以下代码在数据中不存在（请核对 etf_map.csv）: %s"
                    % (cat, theme, ",".join(missing)))
            if s_t is None or len(s_t) < 2:
                log("跳过 %s-%s：有效数据点不足 2 个" % (cat, theme))
                continue
            themes.append((theme, s_t))
            colors[theme] = PALETTE[len(order) % len(PALETTE)]
            order.append(theme)
        return {"name": cat, "themes": themes, "colors": colors, "order": order}

    cats, sub_cats = [], []
    for cat, g in emap.groupby("category", sort=False):
        main_groups, seen = [], set()
        for theme, tg in g.groupby("theme", sort=False):
            parent = theme.split("/", 1)[0] if "/" in theme else None
            if parent:
                if parent in seen:
                    continue
                seen.add(parent)
                main_groups.append((parent, parent_codes[parent]))
            else:
                main_groups.append((theme, tg["code"].tolist()))
        c = _build_cat(cat, main_groups)
        if c["themes"]:
            cats.append(c)
            log("%s：%d 个主题（%s）" % (cat, len(c["order"]), "/".join(c["order"])))
        if any("/" in t for t in g["theme"]):
            sc = _build_cat(cat, [(t, tg["code"].tolist())
                                  for t, tg in g.groupby("theme", sort=False)])
            if sc["themes"]:
                sub_cats.append(sc)

    if not cats:
        raise SystemExit("没有任何类别生成成功，请检查 etf_map.csv 与数据")

    # ---------- 全局对齐轴 ----------
    # 各主题起点不同（补采 2021-2024 后尤其明显：晚上市的基金主题起点晚），
    # 月份/日期轴取所有主题的并集，序列 reindex 对齐、缺失填 None（前端断点）。
    def _union_axis(freq):
        idx = set()
        for c in cats:
            for _, s in c["themes"]:
                sm = month_end_sample(s) if freq == "month" else s
                idx |= set(sm.index)
        return sorted(idx)

    def _align(s, axis, freq):
        sm = month_end_sample(s) if freq == "month" else s
        return sm.reindex(axis)

    def _num(v):
        return None if v is None or pd.isna(v) else round(float(v), 2)

    def _valid(v):
        return [x for x in v if x is not None]

    def _first_valid(v):
        vv = _valid(v)
        return vv[0] if vv else None

    def _last_valid(v):
        vv = _valid(v)
        return vv[-1] if vv else None

    def _trim_base(p1, min_base):
        """图②归一化基准的小基数起点裁剪（只用于图②，不动图①全量序列）。

        序列首日若不足 min_base 亿份（如短中期利率债起点只有 0.0168 亿份——
        511360 当时是 168 万份的迷你基金），归一化百分比会被基数拉爆
        （+76653%），毫无解读价值。此处把图②起点推到「首次达到 min_base」的
        位置，之前留断点；全程未达标的主题不在图②展示（基准返回 None）。
        min_base 由调用方按主题峰值选定（大主题 100 亿绝对门槛，小规模主题相对门槛）。
        返回 (裁剪后的序列, 归一化基准, 裁剪掉的月数)。
        """
        b0 = _first_valid(p1)
        if b0 is None:
            return p1, None, 0
        if b0 >= min_base:
            return p1, b0, 0
        i = next((i for i, v in enumerate(p1)
                  if v is not None and v >= min_base), None)
        if i is None:
            return p1, None, 0   # 全程未达标 → 图②不展示该主题
        return [None] * i + p1[i:], p1[i], i

    # 月频轴元素是 Period，日频是 Timestamp，统一成 Timestamp 再比较
    def _as_ts(d):
        return d.to_timestamp() if isinstance(d, pd.Period) else pd.Timestamp(d)

    GLOBAL_AXIS = [d for d in _union_axis(args.freq)
                   if _as_ts(d) >= PLOT_START]
    if not GLOBAL_AXIS:
        raise SystemExit("图①/图②起点 %s 之后无有效数据，请检查 PLOT_START"
                         % PLOT_START.date())
    log("图①/图②横轴起点 %s，共 %d 个横轴点"
        % (GLOBAL_AXIS[0].strftime("%Y-%m"), len(GLOBAL_AXIS)))

    # ---------- 每类面板 ----------
    # 图③的日频公共轴：所有主题都用同一串交易日定位窗口，保证同期可比。
    # 若各主题各用 s.tail(N)，缺日或晚上市会让窗口起止日错位，60/120 日尤其明显。
    DAILY_AXIS = pd.DatetimeIndex(sorted(df["trade_date"].unique()))
    def calc_cat(c):
            # 图③：调仓动向。对每个窗口 N，取「当期 N 日」与「上期 N 日」的份额
            # 变化率，构成四象限（X=上期，Y=当期），净增份额决定气泡大小。
            flow, flow_lbl = {}, {}
            for N in WINDOWS:
                pts = {}
                for theme, s in c["themes"]:
                    al = s.reindex(DAILY_AXIS)
                    cur_i, base_i, prev_i = len(DAILY_AXIS) - 1, len(DAILY_AXIS) - 1 - N, len(DAILY_AXIS) - 1 - 2 * N
                    if prev_i < 0:
                        continue
                    cur, mid, prv = al.iloc[cur_i], al.iloc[base_i], al.iloc[prev_i]
                    if pd.isna(cur) or pd.isna(mid) or pd.isna(prv) or not cur or not mid or not prv:
                        continue
                    pts[theme] = {
                        "y": round((float(cur) / float(mid) - 1) * 100, 2),   # 当期变化率
                        "x": round((float(mid) / float(prv) - 1) * 100, 2),   # 上期变化率
                        "net": round(float(cur) - float(mid), 2),            # 当期净增（亿份）
                        "now": round(float(cur), 1),
                    }
                flow[N] = pts
                flow_lbl[N] = {
                    "prev": DAILY_AXIS[prev_i].strftime("%Y-%m-%d") if prev_i >= 0 else "-",
                    "mid": DAILY_AXIS[len(DAILY_AXIS) - 1 - N].strftime("%Y-%m-%d"),
                    "cur": DAILY_AXIS[-1].strftime("%Y-%m-%d"),
                }
            c["flow"] = flow
            c["flowLabel"] = flow_lbl

            xs, p1s, p2s = [], {}, {}
            for theme, s in c["themes"]:
                al = _align(s, GLOBAL_AXIS, args.freq)
                xs = [d.strftime("%Y-%m") if args.freq == "month" else d.strftime("%Y-%m-%d")
                      for d in GLOBAL_AXIS]
                raw1 = [_num(v) for v in al.values]
                # 峰值够大用绝对门槛；小规模主题（债/中药/主动管理等）用相对门槛，
                # 否则整组被判死、图②全空。
                peak_all = max((v for v in raw1 if v is not None), default=0)
                thr = MIN_BASE if peak_all >= MIN_BASE else max(MIN_BASE_FLOOR, peak_all * MIN_BASE_RATIO)
                p1_trim, b, cut = _trim_base(raw1, thr)
                if cut:
                    log("  基准裁剪 %s-%s：起点 %.4g 亿份 < %.2f，图②基准自 %s 起"
                        % (c["name"], theme, _first_valid(raw1), thr,
                           GLOBAL_AXIS[cut].strftime("%Y-%m")))
                # 图①保留全量序列；裁剪只作用于图②的基准与有效区间
                p1s[theme] = raw1
                p2s[theme] = [None if v is None else round(v / b * 100, 1)
                              for v in p1_trim] if b else [None] * len(p1_trim)
            c["months"] = xs
            c["panel1"] = p1s
            c["panel2"] = p2s

            # 图③轴：四象限必须对称。长窗口会出现小基数主题的极端爆发
            # （如 120 日窗口卫星互联网上期 +610%、电网设备 +935%），若按 max 定轴，
            # 其余主题会全部挤在原点。这里按分位数定轴，超界点由前端「贴边 + 三角标记」
            # 呈现，数值不变、tooltip 仍给真实值。
            def _flow_axis(N):
                vals = sorted(abs(p[k]) for p in flow[N].values() for k in ("x", "y"))
                if not vals:
                    return [-1, 1], 1
                mx = vals[-1]
                second = vals[-2] if len(vals) > 1 else mx
                # 只有「最大值远超次大值」才算极端离群；正常波动一律按 max 定轴，不贴边
                ref = second * 1.6 if mx > second * 2.5 else mx
                lim, step = nice_axis(max(ref, 0.5), 4, 1.15)
                return [-max(lim, 1), max(lim, 1)], step

            c["flowAxis"] = {N: _flow_axis(N) for N in WINDOWS}
            c["flowNetMax"] = {N: max([abs(p["net"]) for p in flow[N].values()] or [1]) for N in WINDOWS}

            # 轴范围（上限与刻度步长都取整：max = step × n，刻度全是整数）
            peak1 = max(max(_valid(v)) for v in p1s.values())
            valid2 = [_valid(v) for v in p2s.values()]
            peak2 = max(max(v) for v in valid2 if v) if any(valid2) else 110
            c["y1max"], c["y1int"] = nice_axis(peak1, 7, 1.12)
            c["y2max"], c["y2int"] = nice_axis(peak2, 5, 1.06, floor_at=110)

            # TOP3（按变化幅度绝对值排序，与原看板口径一致；取各序列最后有效值）
            # 图②全空的主题（全程未达 MIN_BASE）不参与排名
            c["top3_p2"] = fmt_top3(sorted(((n, _last_valid(v) - 100) for n, v in p2s.items()
                                            if _last_valid(v) is not None),
                                           key=lambda x: -abs(x[1])))
            # 图③各窗口的 TOP3（按当期变化率绝对值）
            c["top3_flow"] = {N: fmt_top3(sorted(((n, p["y"]) for n, p in flow[N].items()),
                                                key=lambda x: -abs(x[1]))) for N in WINDOWS}

            # 分析要素
            # 长期冠军/失血王按「绝对增量」排序（亿份）——5 年窗口下百分比会被
            # 小基数主题绑架（0.02→7.97 亿份 = +79600%），绝对增量才反映真实吸金
            def _delta(n):
                p = p1s[n]
                a, b = _first_valid(p), _last_valid(p)
                return (b - a) if (a is not None and b is not None) else 0.0

            def _delta_pct(n):
                p = p1s[n]
                a, b = _first_valid(p), _last_valid(p)
                return (b / a * 100 - 100) if (a and b is not None) else 0.0

            chg2 = sorted(((n, _delta(n)) for n in p1s), key=lambda x: -x[1])
            chg5 = sorted(((n, p["y"]) for n, p in flow[5].items()), key=lambda x: -abs(x[1]))
            c["leader"], c["leader_chg"] = chg2[0]
            c["leader_pct"] = _delta_pct(c["leader"])
            c["laggard"], c["laggard_chg"] = chg2[-1]
            c["laggard_pct"] = _delta_pct(c["laggard"])
            c["d5_leader"], c["d5_chg"] = chg5[0] if chg5 else ("-", 0.0)
            c["d5_laggard"], c["d5_lchg"] = chg5[-1] if chg5 else ("-", 0.0)
            lead_p1 = p1s[c["leader"]]
            peak_i = max((i for i, v in enumerate(lead_p1) if v is not None),
                         key=lambda i: lead_p1[i], default=0)
            c["leader_peak"] = xs[peak_i] if xs else "-"
            c["leader_end"] = _last_valid(lead_p1)
            c["n_series"] = len(c["themes"])
            peak_v = lead_p1[peak_i] if peak_i < len(lead_p1) else None
            c["drawdown"] = (c["leader_end"] - peak_v) / peak_v * 100 if peak_v else 0.0

            start_lbl = xs[0] if xs else "-"
            d5_dir = "流入" if c["d5_chg"] >= 0 else "流出"
            shape = ""
            if c["drawdown"] <= -30:
                shape = "，较峰值 %s 回撤 %.0f%%" % (c["leader_peak"], -c["drawdown"])
            c["analysis"] = (
                "<b>结构：</b>共 %d 个板块。<b>%s</b>是长期吸金主线，自 %s 以来累计份额净增 "
                "<span class='%s'>%+.1f 亿份</span>（%+.1f%%）%s，当前合计 %s 亿份；"
                "失血最多的是 <b>%s</b>（<span class='%s'>%+.1f 亿份</span>，%+.1f%%）。<br>"
                "<b>近5个交易日：</b><b>%s</b>资金%s最明显（<span class='%s'>%+.1f%%</span>），"
                "<b>%s</b>相对走弱（<span class='%s'>%+.1f%%</span>）。<br>"
                "<b>读法：</b>图①看累计规模（亿份），图②看相对成立起点的长期成长，图③看调仓动向"
                "（X=上期、Y=当期份额变化率；右上持续吸金，左上转为流入，右下转为流出，左下持续失血），"
                "窗口可切 5/20/60/120 日。长期排名按净增份额（亿份）计，避免小基数主题百分比失真。"
            ) % (c["n_series"], c["leader"], start_lbl,
                 "up" if c["leader_chg"] >= 0 else "down", c["leader_chg"], c["leader_pct"], shape,
                 "{:,.1f}".format(c["leader_end"] if c["leader_end"] else 0),
                 c["laggard"], "up" if c["laggard_chg"] >= 0 else "down", c["laggard_chg"], c["laggard_pct"],
                 c["d5_leader"], d5_dir, "up" if c["d5_chg"] >= 0 else "down", c["d5_chg"],
                 c["d5_laggard"], "up" if c["d5_lchg"] >= 0 else "down", c["d5_lchg"])


    for c in cats:
        calc_cat(c)
    for c in sub_cats:
        calc_cat(c)

    # ---------- 汇总 ----------
    summary = [{"name": c["name"], "n": c["n_series"], "leader": c["leader"],
                "leader_chg": round(c["leader_chg"], 1), "d5": c["d5_leader"],
                "d5_chg": round(c["d5_chg"], 1)} for c in cats]

    ranked = sorted(cats, key=lambda c: -c["leader_chg"])
    ranked5 = sorted(cats, key=lambda c: -abs(c["d5_chg"]))
    last_date = df["trade_date"].max().strftime("%Y-%m-%d")
    lines = ["<b>1. 数据概况。</b>数据截至 %s，覆盖 %d 只 ETF、%d 个类别；"
             "长期吸金冠军为<b>%s</b>的<b>%s</b>（净增 %+.1f 亿份，%+.1f%%），"
             "近5日动能最强的是<b>%s</b>的<b>%s</b>（%+.1f%%）。长期排名按净增份额计，避免小基数主题百分比失真。"
             % (last_date, int(df["code"].nunique()), len(cats),
                ranked[0]["name"], ranked[0]["leader"], ranked[0]["leader_chg"], ranked[0]["leader_pct"],
                ranked5[0]["name"], ranked5[0]["d5_leader"], ranked5[0]["d5_chg"])]
    for i, c in enumerate(cats, 2):
        extra = ""
        if c["drawdown"] <= -30:
            extra = "，较峰值回撤 %.0f%%" % (-c["drawdown"])
        lines.append("<b>%d. %s。</b>长期吸金主线 %s（净增 %+.1f 亿份，%+.1f%%）%s；失血最多 %s（%+.1f 亿份）；"
                     "近5日 %s %+.1f%%。"
                     % (i, c["name"], c["leader"], c["leader_chg"], c["leader_pct"], extra,
                        c["laggard"], c["laggard_chg"], c["d5_leader"], c["d5_chg"]))
    sumAna = "<br>".join(lines)

    # ---------- 父级/子主题两级视图 ----------
    # 主视图已是上一级总览（大盘 / 中小盘 各一条线）；groups 提供下钻的子主题视图。
    def _short(t):
        return t.split("/", 1)[1] if "/" in t else t

    def _flow_axis_for(flow_map, N):
        vals = sorted(abs(p[k]) for p in flow_map[N].values() for k in ("x", "y"))
        if not vals:
            return [-1, 1], 1
        mx, second = vals[-1], (vals[-2] if len(vals) > 1 else vals[-1])
        ref = second * 1.6 if mx > second * 2.5 else mx
        lim, step = nice_axis(max(ref, 0.5), 4, 1.15)
        return [-max(lim, 1), max(lim, 1)], step

    def _analysis_for(v, group):
        chg2 = sorted(((n, (_last_valid(v["panel1"][n]) or 0) - (_first_valid(v["panel1"][n]) or 0))
                       for n in v["order"]), key=lambda x: -x[1])
        chg5 = sorted(((n, p["y"]) for n, p in v["flow"][5].items()), key=lambda x: -abs(x[1]))
        return ("<b>结构：</b>「%s」共 %d 个子主题。<b>%s</b>是长期吸金主线（净增 %+.1f 亿份），"
                "失血最多 <b>%s</b>（%+.1f 亿份）。<br>"
                "<b>近5个交易日：</b><b>%s</b>资金%s最明显（%+.1f%%），<b>%s</b>相对走弱（%+.1f%%）。"
                "<br><b>读法：</b>点上方父级按钮可在「全部 / 大盘 / 中小盘」间切换；其余读法与各板块一致。"
                % (group, len(v["order"]), chg2[0][0], chg2[0][1], chg2[-1][0], chg2[-1][1],
                   chg5[0][0], "流入" if chg5[0][1] >= 0 else "流出", chg5[0][1],
                   chg5[-1][0], chg5[-1][1]))

    for sc in sub_cats:
        target = next((c for c in cats if c["name"] == sc["name"]), None)
        if target is None:
            continue
        parents = list(dict.fromkeys(t.split("/", 1)[0] for t in sc["order"] if "/" in t))
        for g in parents:
            keys = [t for t in sc["order"] if "/" in t and t.split("/", 1)[0] == g]
            v = dict(sc)
            v["name"] = g
            v["order"] = [_short(t) for t in keys]
            v["colors"] = {_short(t): sc["colors"][t] for t in keys}
            v["panel1"] = {_short(t): sc["panel1"][t] for t in keys}
            v["panel2"] = {_short(t): sc["panel2"][t] for t in keys}
            v["flow"] = {N: {_short(t): p for t, p in sc["flow"][N].items() if t in keys}
                         for N in WINDOWS}
            v["flowAxis"] = {N: _flow_axis_for(v["flow"], N) for N in WINDOWS}
            v["flowNetMax"] = {N: max([abs(p["net"]) for p in v["flow"][N].values()] or [1])
                               for N in WINDOWS}
            p1 = max(max(_valid(x)) for x in v["panel1"].values())
            v2 = [_valid(x) for x in v["panel2"].values()]
            p2 = max(max(x) for x in v2 if x) if any(v2) else 110
            v["y1max"], v["y1int"] = nice_axis(p1, 7, 1.12)
            v["y2max"], v["y2int"] = nice_axis(p2, 5, 1.06, floor_at=110)
            v["top3_p2"] = fmt_top3(sorted(((_short(n), _last_valid(val) - 100)
                                            for n, val in sc["panel2"].items()
                                            if n in keys and _last_valid(val) is not None),
                                           key=lambda x: -abs(x[1])))
            v["top3_flow"] = {N: fmt_top3(sorted(((_short(n), p["y"])
                                                  for n, p in sc["flow"][N].items() if n in keys),
                                                 key=lambda x: -abs(x[1]))) for N in WINDOWS}
            v["analysis"] = _analysis_for(v, g)
            target.setdefault("groups", {})[g] = v

    def _cat_data(c):
        return {"key": c["name"], "name": c["name"], "y1max": c["y1max"],
                "y1int": c["y1int"], "y2max": c["y2max"], "y2int": c["y2int"],
                "top3_p2": c["top3_p2"], "top3_flow": c["top3_flow"],
                "panel1": c["panel1"], "panel2": c["panel2"],
                "flow": c["flow"], "flowAxis": c["flowAxis"],
                "flowNetMax": c["flowNetMax"], "flowLabel": c["flowLabel"],
                "colors": c["colors"], "order": c["order"],
                "analysis": c["analysis"],
                "groups": {g: _cat_data(v) for g, v in c.get("groups", {}).items()}}

    # ---------- 组装 DATA（与页面 JS 约定一致） ----------
    DATA = {
        "months": cats[0]["months"],
        "windows": list(WINDOWS), "defaultWin": DEFAULT_WIN,
        "cats": [_cat_data(c) for c in cats],
        "summary": summary, "sumAna": sumAna,
    }

    with open(VENDOR_JS, "r", encoding="utf-8") as f:
        echarts_lib = f.read()
    assert "</script" not in echarts_lib
    emit(DATA, echarts_lib, cats, df, args.freq, last_date)


def emit(DATA, echarts_lib, cats, df, freq, last_date):
    import datetime as dt
    html = HTML_TEMPLATE
    html = html.replace("__ECHARTS__", echarts_lib)
    html = html.replace("__DATA__", json.dumps(DATA, ensure_ascii=False))
    n_cats = len(cats)
    html = html.replace("（8大类）", "（%d大类）" % n_cats)
    html = html.replace("8 大类 × 3 张图", "%d 大类 × 3 张图" % n_cats)
    html = html.replace("鼠标或手指滑动查看数值",
                        "鼠标或手指滑动查看数值 · 数据截至 %s" % last_date)
    os.makedirs(os.path.dirname(OUT_HTML), exist_ok=True)
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    with open(OUT_META, "w", encoding="utf-8") as f:
        # 显式用北京时间：CI runner 是 UTC，直接 now() 会让看板时间比实际早 8 小时
        _bj = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        json.dump({"generated_at": _bj.strftime("%Y-%m-%d %H:%M:%S"),
                   "freq": freq, "data_until": last_date,
                   "n_etf": int(df["code"].nunique()), "n_cats": n_cats,
                   "summary": DATA["summary"]}, f, ensure_ascii=False, indent=2)
    log("已生成 %s（%.1f KB）" % (OUT_HTML, os.path.getsize(OUT_HTML) / 1024))


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ETF份额变化全景分析（8大类）</title>
<style>
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body { background: #fff; font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; color: #333; }
  .wrap { width: 100%; max-width: 1000px; margin: 0 auto; padding: 18px 14px 60px; }
  h1 { font-size: 20px; text-align: center; margin: 0 0 4px; }
  .sub { text-align: center; color: #999; font-size: 12px; margin-bottom: 14px; }
  .tab-bar { display: flex; flex-wrap: wrap; gap: 6px; justify-content: center; margin-bottom: 14px;
             position: sticky; top: 0; background: #fff; z-index: 10; padding: 8px 0;
             border-bottom: 1px solid #f0f0f0; }
  .tab-bar button { border: 1px solid #ddd; background: #fafafa; color: #555; font-size: 13px;
                    padding: 6px 14px; border-radius: 16px; cursor: pointer; }
  .tab-bar button.active { background: #5b9bd5; border-color: #5b9bd5; color: #fff; font-weight: 600; }
  .win-bar { display: flex; flex-wrap: wrap; gap: 6px; margin: 2px 0 6px; align-items: center; }
  .win-bar .win-label { font-size: 12px; color: #888; margin-right: 2px; }
  .win-bar button { border: 1px solid #ddd; background: #fafafa; color: #555; font-size: 12px;
                    padding: 3px 11px; border-radius: 12px; cursor: pointer; }
  .win-bar button.active { background: #5b9bd5; border-color: #5b9bd5; color: #fff; font-weight: 600; }
  .win-bar .win-hint { font-size: 12px; color: #aaa; margin-left: 6px; }
  .grp-bar { display: flex; flex-wrap: wrap; gap: 6px; margin: 12px 0 2px; align-items: center;
             padding: 8px 10px; background: #f7f9fc; border: 1px solid #e9eef5; border-radius: 8px; }
  .grp-bar .win-label { font-size: 12px; color: #888; margin-right: 2px; }
  .grp-bar button { border: 1px solid #d8e2ee; background: #fff; color: #456; font-size: 13px;
                    padding: 5px 14px; border-radius: 14px; cursor: pointer; }
  .grp-bar button.active { background: #5b9bd5; border-color: #5b9bd5; color: #fff; font-weight: 600; }
  .tab-page { display: none; }
  .tab-page.active { display: block; }
  .panel-title { font-size: 15px; font-weight: 600; margin: 20px 0 4px; }
  .band-legend { font-size: 12px; color: #888; margin: 0 0 4px; line-height: 1.8; }
  .band-legend span { margin-right: 14px; white-space: nowrap; }
  .sw { display: inline-block; width: 14px; height: 10px; vertical-align: middle; margin-right: 4px; border-radius: 2px; }
  .chart { width: 100%; }
  .h380 { height: 380px; } .h400 { height: 400px; } .h320 { height: 320px; } .h300 { height: 300px; }
  .note { display: inline-block; margin: 4px 0 8px; padding: 4px 10px; font-size: 12px;
          background: #fffbe6; border: 1px solid #ffe58f; border-radius: 3px; color: #666; }
  .analysis { margin: 14px 0 6px; padding: 12px 14px; background: #f7f9fc; border-left: 3px solid #5b9bd5;
              border-radius: 4px; font-size: 13px; line-height: 1.9; }
  .analysis b { color: #2e5b8f; }
  .tt-title { font-weight: 600; margin: 0 0 5px; color: #333; font-size: 12px; }
  .tt-list { display: flex; flex-direction: column; }
  .tt-item { display: flex; align-items: center; padding: 2px 5px; border-radius: 3px; line-height: 1.7; }
  .tt-item.tt-hl { background: #e8f0fb; font-weight: 600; }
  .tt-dot { width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; flex: none; }
  .tt-name { white-space: nowrap; margin-right: 12px; }
  .tt-val { margin-left: auto; padding-left: 14px; font-variant-numeric: tabular-nums; }
  .up { color: #d43f3a; font-weight: 600; }
  .down { color: #4caf50; font-weight: 600; }
  table.sum { width: 100%; border-collapse: collapse; font-size: 13px; margin: 10px 0 18px; }
  table.sum th, table.sum td { border: 1px solid #eee; padding: 7px 9px; text-align: center; }
  table.sum th { background: #f5f7fa; font-weight: 600; }
  table.sum td.l { text-align: left; }
  @media (max-width: 640px) {
    .wrap { padding: 12px 8px 40px; }
    h1 { font-size: 17px; }
    .tab-bar button { font-size: 12px; padding: 5px 10px; }
    .panel-title { font-size: 14px; }
    .h380 { height: 290px; } .h400 { height: 300px; } .h320 { height: 250px; } .h300 { height: 240px; }
    .analysis { font-size: 12px; }
  }
</style>
</head>
<body>
<div class="wrap">
  <h1>ETF份额变化全景分析</h1>
  <div class="sub">8 大类 × 3 张图：累计份额变化（亿份）/ 长期变化率（起始日=100%）/ 近5自然日变化率 · 鼠标或手指滑动查看数值</div>
  <div class="tab-bar" id="tabBar"></div>
  <div id="pages"></div>
</div>

<script>__ECHARTS__</script>
<script>
const DATA = __DATA__;
const MONTHS = DATA.months;
const chartsByTab = {};
const groupSel = {};
let curTab = 0;

// ---------- 构建 Tab 与页面 ----------
const bar = document.getElementById('tabBar'), pages = document.getElementById('pages');
DATA.cats.forEach((c, i) => {
  const b = document.createElement('button');
  b.textContent = (i + 1) + '.' + c.name;
  b.onclick = () => showTab(i);
  bar.appendChild(b);
  const p = document.createElement('div');
  p.className = 'tab-page'; p.id = 'page-' + i;
  p.innerHTML =
    (c.groups && Object.keys(c.groups).length ? '<div class="grp-bar" id="t' + i + 'grp"></div>' : '') +
    '<div class="panel-title">① 份额变化（亿份，累计）</div>' +
    '<div class="band-legend"><span>右侧滑条拖动手柄＝只缩放纵轴（横轴不变） · 双击图表复位</span></div>' +
    '<div id="t' + i + 'c1" class="chart h400"></div>' +
    '<div class="panel-title">② 长期份额变化率（起始日=100%）</div>' +
    '<div class="band-legend"><span>- - 基准线（100%）</span><span>右侧滑条缩放纵轴 · 双击复位</span></div>' +
    '<div id="t' + i + 'c2" class="chart h400"></div><div class="note" id="t' + i + 'n2"></div>' +
    '<div class="panel-title">③ 调仓动向：上期 vs 当期份额变化率（四象限）</div>' +
    '<div class="win-bar" id="t' + i + 'w3"></div>' +
    '<div class="band-legend"><span><i class="sw" style="background:rgba(212,63,58,.20)"></i>持续吸金（右上）</span>' +
    '<span><i class="sw" style="background:rgba(232,150,60,.20)"></i>转为流入（左上）</span>' +
    '<span><i class="sw" style="background:rgba(91,155,213,.20)"></i>转为流出（右下）</span>' +
    '<span><i class="sw" style="background:rgba(76,175,80,.20)"></i>持续失血（左下）</span>' +
    '<span>气泡大小＝净申赎（亿份）</span></div>' +
    '<div id="t' + i + 'c3" class="chart h400"></div><div class="note" id="t' + i + 'n3"></div>' +
    '<div class="analysis" id="t' + i + 'ana"></div>';
  pages.appendChild(p);
});
// 汇总页
const bs = document.createElement('button');
bs.textContent = (DATA.cats.length + 1) + '.汇总分析';
bs.onclick = () => showTab(DATA.cats.length);
bar.appendChild(bs);
const ps = document.createElement('div');
ps.className = 'tab-page'; ps.id = 'page-sum';
ps.innerHTML =
  '<div class="panel-title">各类别对比：长期冠军 vs 近5日最强</div>' +
  '<div id="cSum" class="chart h380"></div>' +
  '<div class="panel-title">汇总表</div><table class="sum" id="sumTable"></table>' +
  '<div class="panel-title">跨类别要点</div><div class="analysis" id="sumAna"></div>';
pages.appendChild(ps);

// ---------- 图表配置 ----------
const baseTooltip = {
  trigger: 'axis',
  axisPointer: { type: 'line', lineStyle: { color: '#999', type: 'dashed', width: 1 }, snap: true },
  backgroundColor: 'rgba(255,255,255,0.96)', borderColor: '#eee',
  textStyle: { color: '#333', fontSize: 12 },
  extraCssText: 'box-shadow:0 2px 12px rgba(0,0,0,.12);border-radius:4px;',
  enterable: true          // 允许鼠标移入浮层，配合列表项 hover 反向高亮
};
const baseLegend = { type: 'scroll', top: 8, left: 'center', itemWidth: 18, itemHeight: 10,
                     itemGap: 12, textStyle: { fontSize: 12, color: '#333' } };
const gridCommon = { top: 52, left: 46, right: 44, bottom: 42, containLabel: true };
const xAxisCommon = { type: 'category', boundaryGap: false,
                      axisLabel: { color: '#666', fontSize: 11, interval: 'auto', rotate: 35 } };
const yAxisCommon = { type: 'value', splitLine: { lineStyle: { color: '#f0f0f0' } },
                      axisLabel: { color: '#666', fontSize: 11 } };

function mkSeries(store, colors, extra) {
  return colors.map(([n, col]) => Object.assign({
    name: n, type: 'line', color: col, smooth: false, showSymbol: false,
    symbol: 'circle', symbolSize: 7, lineStyle: { width: 1.6 },
    emphasis: { focus: 'series' }, data: store[n]
  }, extra || {}));
}

// ---------- tooltip 高亮联动 ----------
// 需求：鼠标靠近某条线时，浮层列表里对应那一项要高亮，否则数值一多分不清是谁的。
// 做法：自定义 tooltip formatter，直接在渲染时算出"离鼠标最近的那一项"并加 .tt-hl。
//   不监听 mousemove 做状态切换——前三版分别败于 ECharts line 命中区只有线宽、
//   convertFromPixel 对 category 轴返回字符串导致 NaN、以及事件链路时有时无。
//   formatter 由 ECharts 在 tooltip 更新时驱动，鼠标一动它就重跑，天然同步，
//   高亮完全由渲染结果决定，不存在状态错乱。
//   反向：鼠标移到浮层列表项上 → 高亮对应的线（浮层 enterable）。

// 鼠标在图表内的像素坐标，由 mousemove 记录（只存坐标，不做任何计算）
let TT_MOUSE = null;

function mkTooltipFmt(fmtValue, chart) {
  return function (params) {
    if (!params || !params.length) return '';
    // 在"当前 tooltip 列出的这些项"里找离鼠标最近的一条
    let hlSi = -1, bestD = Infinity;
    if (TT_MOUSE) {
      for (let i = 0; i < params.length; i++) {
        const p = params[i];
        if (p.value == null || isNaN(p.value)) continue;
        try {
          const px = chart.convertToPixel({ seriesIndex: p.seriesIndex }, [p.dataIndex, p.value]);
          const d = Math.sqrt((px[0] - TT_MOUSE[0]) * (px[0] - TT_MOUSE[0]) +
                              (px[1] - TT_MOUSE[1]) * (px[1] - TT_MOUSE[1]));
          if (d < bestD) { bestD = d; hlSi = p.seriesIndex; }
        } catch (err) { /* 单个 series 换算失败就跳过，不影响其他项 */ }
      }
    }
    let h = '<div class="tt-title">' + (params[0].axisValue != null ? params[0].axisValue : '') +
            '</div><div class="tt-list">';
    for (let i = 0; i < params.length; i++) {
      const p = params[i], v = p.value;
      const txt = (v == null || isNaN(v)) ? '-' : fmtValue(v);
      const cls = (p.seriesIndex === hlSi) ? 'tt-item tt-hl' : 'tt-item';
      h += '<div class="' + cls + '" data-si="' + p.seriesIndex + '">' +
           '<span class="tt-dot" style="background:' + p.color + '"></span>' +
           '<span class="tt-name">' + p.seriesName + '</span>' +
           '<span class="tt-val">' + txt + '</span></div>';
    }
    return h + '</div>';
  };
}

function bindTipHighlight(chart) {
  const dom = chart.getDom();

  // 只记录鼠标坐标（相对图表容器），高亮计算全部交给 tooltip formatter
  dom.addEventListener('mousemove', function (e) {
    const r = dom.getBoundingClientRect();
    TT_MOUSE = [e.clientX - r.left, e.clientY - r.top];
  });
  dom.addEventListener('mouseleave', function () { TT_MOUSE = null; });
  chart.on('globalout', function () { TT_MOUSE = null; });

  // 反向：鼠标移到浮层列表项上 → 高亮对应的线
  dom.addEventListener('mouseover', function (e) {
    const it = e.target && e.target.closest ? e.target.closest('.tt-item') : null;
    if (it && dom.contains(it)) {
      chart.dispatchAction({ type: 'highlight', seriesIndex: +it.getAttribute('data-si') });
    }
  });
  dom.addEventListener('mouseout', function (e) {
    const it = e.target && e.target.closest ? e.target.closest('.tt-item') : null;
    if (it && dom.contains(it)) {
      chart.dispatchAction({ type: 'downplay', seriesIndex: +it.getAttribute('data-si') });
    }
  });
}

// ---------- 纵轴独立缩放 ----------
// 需求：把右下角挤成一堆的曲线放大看清，但不改时间轴；横轴仍保持滚轮缩放。
// 做法：给纵轴单独挂一个 slider 型 dataZoom（拖手柄压缩纵轴范围），横轴的 inside
// 滚轮缩放保持不变，两者互不干扰。
//   - 纵轴固定 interval 在缩放后会失灵（压到 0~1500 时只剩 0 和 1500 两个刻度），
//     故在 datazoom 事件里按当前真实区间重算步长；
//   - 双击图表 = 横轴 + 纵轴一起复位到初始范围。
function niceStep(span, n) {
  if (!(span > 0)) return null;
  const raw = span / n;
  const e = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) {
    let s = m * e;
    if (s >= raw) return (s >= 1 && s !== Math.floor(s)) ? Math.ceil(s) : s;
  }
  return 10 * e;
}

// 与后端 nice_axis 同口径：给定峰值、刻度数、留白系数、下限，返回 [轴上限, 步长]
function niceAxis(peak, n, pad, floorAt) {
  let v = peak * pad;
  if (floorAt != null) v = Math.max(v, floorAt);
  if (!(v > 0)) return [floorAt || 1, niceStep(floorAt || 1, n) || 1];
  const e = Math.pow(10, Math.floor(Math.log10(v / n)));
  for (const m of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) {
    let step = m * e;
    if (step * n >= v) {
      if (step >= 1 && step !== Math.floor(step)) step = Math.ceil(step);
      return [step * n, step];
    }
  }
  const step = Math.pow(10, Math.floor(Math.log10(v / n)) + 1);
  return [step * n, step];
}

// 按当前图例选中的系列重算纵轴：被点掉的系列不参与定轴
// selOverride 为 legendselectchanged 事件带来的实时选中态，初始化时走 getOption
function axisFromVisible(chart, store, n, pad, floorAt, selOverride) {
  let sel = selOverride;
  if (!sel) {
    const opt = chart.getOption();
    sel = (opt.legend && opt.legend[0] && opt.legend[0].selected) || {};
  }
  let peak = 0;
  for (const name in store) {
    if (sel[name] === false) continue;
    for (const v of store[name]) if (v != null && v > peak) peak = v;
  }
  return niceAxis(peak, n, pad, floorAt);
}

function ySlider(yMax) {
  return { type: 'slider', yAxisIndex: 0, right: 8, width: 12, top: 56, bottom: 46,
           filterMode: 'none', showDetail: false, brushSelect: false,
           handleSize: 14, borderColor: '#ddd', fillerColor: 'rgba(91,155,213,.10)',
           startValue: 0, endValue: yMax };
}

function bindYZoom(chart, store, n, pad, floorAt) {
  // 基线随图例选中态重算：点掉高线后，轴上限按剩余系列的峰值收缩
  let base = axisFromVisible(chart, store, n, pad, floorAt);
  let baseMax = base[0], baseInt = base[1], lastIv = baseInt;
  chart.on('legendselectchanged', function (params) {
    base = axisFromVisible(chart, store, n, pad, floorAt, params.selected);
    baseMax = base[0]; baseInt = base[1]; lastIv = baseInt;
    // 必须异步：事件回调里同步 setOption 会打断 ECharts 自身的 legend 应用，
    // 折线会停在灰色未选中态，直到再点一次空白才重绘。下一帧再改轴即可避开。
    setTimeout(function () {
      if (chart.isDisposed()) return;
      const xz = chart.getOption().dataZoom[0];
      const xStart = xz && xz.start != null ? xz.start : 0;
      const xEnd = xz && xz.end != null ? xz.end : 100;
      chart.setOption({ yAxis: { max: baseMax, interval: baseInt },
                        dataZoom: [{ start: xStart, end: xEnd },
                                   { startValue: 0, endValue: baseMax }] });
    }, 0);
  });
  chart.on('datazoom', function () {
    try {
      const ext = chart.getModel().getComponent('yAxis', 0).axis.scale.getExtent();
      const iv = niceStep(ext[1] - ext[0], 5);
      if (iv && iv !== lastIv) {
        lastIv = iv;
        chart.setOption({ yAxis: { interval: iv } });
      }
    } catch (err) { /* 读不到区间就保持原刻度 */ }
  });
  chart.getDom().addEventListener('dblclick', function () {
    lastIv = baseInt;
    chart.setOption({
      dataZoom: [{ start: 0, end: 100 }, { startValue: 0, endValue: baseMax }],
      yAxis: { max: baseMax, interval: baseInt }
    });
  });
}

function initTab(i) {
  const base = DATA.cats[i];
  const c = (base.groups && groupSel[i]) ? base.groups[groupSel[i]] : base;
  const list = [];
  const colors = c.order.map(n => [n, c.colors[n]]);
  const el1 = document.getElementById('t' + i + 'c1');
  const ch1 = echarts.init(el1);
  ch1.setOption({
    animation: true, animationDurationUpdate: 0,
    legend: baseLegend, grid: gridCommon,
    tooltip: Object.assign({}, baseTooltip, { formatter: mkTooltipFmt(v => v == null ? '-' : v.toLocaleString(), ch1) }),
    xAxis: Object.assign({}, xAxisCommon, { data: MONTHS }),
    yAxis: Object.assign({}, yAxisCommon, { min: 0, max: c.y1max, interval: c.y1int }),
    dataZoom: [{ type: 'inside', xAxisIndex: 0, rangeMode: ['value', 'value'] }, ySlider(c.y1max)],
    series: mkSeries(c.panel1, colors)
  });
  bindYZoom(ch1, c.panel1, 7, 1.12, null);
  list.push(ch1);

  const ch2 = echarts.init(document.getElementById('t' + i + 'c2'));
  ch2.setOption({
    animation: true, animationDurationUpdate: 0,
    legend: baseLegend, grid: gridCommon,
    tooltip: Object.assign({}, baseTooltip, { formatter: mkTooltipFmt(v => v == null ? '-' : v + '%', ch2) }),
    xAxis: Object.assign({}, xAxisCommon, { data: MONTHS }),
    yAxis: Object.assign({}, yAxisCommon, { min: 0, max: c.y2max, interval: c.y2int,
                                            axisLabel: { color: '#666', fontSize: 11, formatter: '{value}%' } }),
    dataZoom: [{ type: 'inside', xAxisIndex: 0, rangeMode: ['value', 'value'] }, ySlider(c.y2max)],
    series: mkSeries(c.panel2, colors, {
      markLine: { symbol: 'none', lineStyle: { color: '#999', type: 'dashed', width: 1 },
                  label: { show: false }, data: [{ yAxis: 100 }] }
    })
  });
  bindYZoom(ch2, c.panel2, 5, 1.06, 110);
  list.push(ch2);
  document.getElementById('t' + i + 'n2').textContent = '长期变化 TOP3: ' + c.top3_p2;

  // 图③：调仓动向四象限（X=上期窗口变化率，Y=当期窗口变化率）
  const ch3 = echarts.init(document.getElementById('t' + i + 'c3'));
  function flowOption(win) {
    const axv = c.flowAxis[win] || [[-1, 1], 1], ax = axv[0], step = axv[1];
    const nmax = c.flowNetMax[win] || 1, pts = c.flow[win] || {};
    const lb = c.flowLabel[win] || {};
    const fmtPct = v => (v >= 0 ? '+' : '') + v.toFixed(1) + '%';
    const lim = ax[1], edge = lim * 0.97;
    const series = c.order.filter(n => pts[n]).map((n, k) => {
      const p = pts[n];
      const sz = Math.max(8, Math.min(26, 8 + 16 * Math.sqrt(Math.abs(p.net) / nmax)));
      const out = Math.abs(p.x) > lim || Math.abs(p.y) > lim;
      const cx = Math.max(-edge, Math.min(edge, p.x));
      const cy = Math.max(-edge, Math.min(edge, p.y));
      const s = {
        name: n, type: 'scatter', data: [[cx, cy, p.net, p.now]], symbolSize: sz, z: 3,
        symbol: out ? 'triangle' : 'circle',
        itemStyle: { color: c.colors[n], opacity: .9, borderColor: '#fff', borderWidth: 1 },
        label: { show: true, position: 'right', fontSize: 11, color: '#666',
                 formatter: out ? n + ' ▲' : n },
        labelLayout: { moveOverlap: 'shiftY' },
        emphasis: { scale: 1.3, label: { fontWeight: 'bold', color: '#333' } }
      };
      if (k === 0) {                       // 象限底色与零轴线只画一次
        s.markArea = { silent: true, data: [
          [{ xAxis: 0, yAxis: 0, itemStyle: { color: 'rgba(212,63,58,.07)' } }, { xAxis: ax[1], yAxis: ax[1] }],
          [{ xAxis: ax[0], yAxis: 0, itemStyle: { color: 'rgba(232,150,60,.09)' } }, { xAxis: 0, yAxis: ax[1] }],
          [{ xAxis: 0, yAxis: ax[0], itemStyle: { color: 'rgba(91,155,213,.09)' } }, { xAxis: ax[1], yAxis: 0 }],
          [{ xAxis: ax[0], yAxis: ax[0], itemStyle: { color: 'rgba(76,175,80,.07)' } }, { xAxis: 0, yAxis: 0 }]
        ] };
        s.markLine = { silent: true, symbol: 'none', lineStyle: { color: '#bbb', width: 1 },
                       label: { show: false }, data: [{ xAxis: 0 }, { yAxis: 0 }] };
      }
      return s;
    });
    return {
      animation: true, animationDurationUpdate: 0,
      legend: { type: 'scroll', bottom: 0, left: 'center', itemWidth: 18, itemHeight: 10,
                itemGap: 12, textStyle: { fontSize: 12, color: '#333' } },
      grid: { top: 34, left: 64, right: 34, bottom: 76, containLabel: true },
      tooltip: {
        trigger: 'item', backgroundColor: 'rgba(255,255,255,0.96)', borderColor: '#eee',
        textStyle: { color: '#333', fontSize: 12 },
        extraCssText: 'box-shadow:0 2px 12px rgba(0,0,0,.12);border-radius:4px;',
        formatter: function (o) {
          const p = pts[o.name]; if (!p) return o.name;
          return '<div class="tt-title">' + o.name + '</div><div class="tt-list">' +
            '<div class="tt-item"><span class="tt-name">当期 ' + (lb.mid || '') + '→' + (lb.cur || '') + '</span>' +
            '<span class="tt-val" style="color:' + (p.y >= 0 ? '#d43f3a' : '#4caf50') + '">' + fmtPct(p.y) + '</span></div>' +
            '<div class="tt-item"><span class="tt-name">上期 ' + (lb.prev || '') + '→' + (lb.mid || '') + '</span>' +
            '<span class="tt-val" style="color:' + (p.x >= 0 ? '#d43f3a' : '#4caf50') + '">' + fmtPct(p.x) + '</span></div>' +
            '<div class="tt-item"><span class="tt-name">净申赎</span><span class="tt-val" style="color:' +
            (p.net >= 0 ? '#d43f3a' : '#4caf50') + '">' + (p.net >= 0 ? '+' : '') + p.net.toFixed(1) + ' 亿份</span></div>' +
            '<div class="tt-item"><span class="tt-name">期末合计</span><span class="tt-val">' + p.now + ' 亿份</span></div></div>' +
            ((Math.abs(p.x) > lim || Math.abs(p.y) > lim)
              ? '<div class="tt-item"><span class="tt-name" style="color:#c88">▲ 坐标已贴边，数值为真实值</span></div>' : '');
        }
      },
      xAxis: { type: 'value', min: ax[0], max: ax[1], interval: step,
               name: '上期 ' + win + ' 日变化率', nameLocation: 'middle', nameGap: 32,
               nameTextStyle: { color: '#666', fontSize: 12 },
               axisLabel: { color: '#666', fontSize: 11, formatter: '{value}%' },
               splitLine: { lineStyle: { color: '#f2f2f2' } } },
      yAxis: { type: 'value', min: ax[0], max: ax[1], interval: step,
               name: '当期 ' + win + ' 日变化率', nameLocation: 'middle', nameGap: 48,
               nameTextStyle: { color: '#666', fontSize: 12 },
               axisLabel: { color: '#666', fontSize: 11, formatter: '{value}%' },
               splitLine: { lineStyle: { color: '#f2f2f2' } } },
      series: series
    };
  }
  const wbar = document.getElementById('t' + i + 'w3');
  wbar.innerHTML = '';                  // 重复 init 时避免按钮叠加
  const wlbl = document.createElement('span');
  wlbl.className = 'win-label'; wlbl.textContent = '窗口：';
  wbar.appendChild(wlbl);
  const hints = { 5: '短线异动', 20: '月度调仓', 60: '季度趋势', 120: '半年主线' };
  const wbtns = {};
  DATA.windows.forEach(w => {
    const b = document.createElement('button');
    b.textContent = w + '日'; b.dataset.win = w; b.title = hints[w] || '';
    b.onclick = () => setWin(w);
    wbar.appendChild(b); wbtns[w] = b;
  });
  const whint = document.createElement('span');
  whint.className = 'win-hint';
  wbar.appendChild(whint);
  function setWin(w) {
    ch3.setOption(flowOption(w), true);
    Object.keys(wbtns).forEach(k => wbtns[k].classList.toggle('active', +k === w));
    whint.textContent = '（' + (hints[w] || '') + '）';
    const lb = c.flowLabel[w] || {};
    document.getElementById('t' + i + 'n3').textContent =
      '当期变化 TOP3: ' + (c.top3_flow[w] || '-') + ' · 区间 ' + (lb.mid || '') + ' → ' + (lb.cur || '');
  }
  setWin(DATA.defaultWin);
  list.push(ch3);
  document.getElementById('t' + i + 'ana').innerHTML = c.analysis;
  chartsByTab[i] = list;
  list.forEach(bindTipHighlight);

  // 父级 / 子主题两级切换（宽基：全部 / 大盘 / 中小盘）
  const gbar = document.getElementById('t' + i + 'grp');
  if (base.groups && gbar) {
    gbar.innerHTML = '';
    const lbl = document.createElement('span');
    lbl.className = 'win-label'; lbl.textContent = '父级：';
    gbar.appendChild(lbl);
    ['全部'].concat(Object.keys(base.groups)).forEach(g => {
      const b = document.createElement('button');
      b.textContent = g;
      const sel = (g === '全部' && !groupSel[i]) || groupSel[i] === g;
      if (sel) b.className = 'active';
      b.onclick = () => {
        if (sel) return;
        groupSel[i] = (g === '全部') ? null : g;
        (chartsByTab[i] || []).forEach(ch => { try { ch.dispose(); } catch (e) {} });
        chartsByTab[i] = null;
        ['c1', 'c2', 'c3'].forEach(k => {
          const el = document.getElementById('t' + i + k);
          if (el) el.replaceWith(el.cloneNode(false));  // 清掉旧容器上的事件监听
        });
        initTab(i);
      };
      gbar.appendChild(b);
    });
  }
}

function initSum() {
  const s = DATA.summary;
  const names = s.map(x => x.name);
  const ch = echarts.init(document.getElementById('cSum'));
  ch.setOption({
    legend: { top: 6, left: 'center', textStyle: { fontSize: 12 } },
    grid: { top: 46, left: 60, right: 30, bottom: 30, containLabel: true },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, enterable: true,
               formatter: mkTooltipFmt(v => v == null ? '-' : v + '%', ch) },
    xAxis: { type: 'category', data: names, axisLabel: { color: '#666', fontSize: 12 } },
    yAxis: { type: 'value', name: '变化率(%)', nameTextStyle: { color: '#666' },
             axisLabel: { color: '#666', formatter: '{value}%' },
             splitLine: { lineStyle: { color: '#f0f0f0' } } },
    series: [
      { name: '长期冠军变化', type: 'bar', barWidth: '32%',
        data: s.map(x => ({ value: x.leader_chg,
          itemStyle: { color: x.leader_chg >= 0 ? '#d43f3a' : '#4caf50' } })),
        label: { show: true, position: 'top', fontSize: 11, color: '#666', formatter: '{c}%' } },
      { name: '近5日最强变化', type: 'bar', barWidth: '32%',
        data: s.map(x => ({ value: x.d5_chg,
          itemStyle: { color: x.d5_chg >= 0 ? '#e8836b' : '#8fc98f' } })),
        label: { show: true, position: 'top', fontSize: 11, color: '#666', formatter: '{c}%' } }
    ]
  });
  chartsByTab['sum'] = [ch];
  bindTipHighlight(ch);

  let rows = '<tr><th>类别</th><th>板块数</th><th>长期冠军</th><th>长期变化</th><th>近5日最强</th><th>近5日变化</th></tr>';
  s.forEach(x => {
    rows += '<tr><td>' + x.name + '</td><td>' + x.n + '</td><td class="l">' + x.leader + '</td>' +
      '<td class="' + (x.leader_chg >= 0 ? 'up' : 'down') + '">' + (x.leader_chg >= 0 ? '+' : '') + x.leader_chg + '%</td>' +
      '<td class="l">' + x.d5 + '</td>' +
      '<td class="' + (x.d5_chg >= 0 ? 'up' : 'down') + '">' + (x.d5_chg >= 0 ? '+' : '') + x.d5_chg + '%</td></tr>';
  });
  document.getElementById('sumTable').innerHTML = rows;
  document.getElementById('sumAna').innerHTML = DATA.sumAna;
}

function showTab(i) {
  curTab = i;
  document.querySelectorAll('.tab-bar button').forEach((b, j) =>
    b.classList.toggle('active', j === i));
  document.querySelectorAll('.tab-page').forEach((p, j) =>
    p.classList.toggle('active', j === i));
  if (i === DATA.cats.length) {
    if (!chartsByTab['sum']) initSum(); else chartsByTab['sum'].forEach(c => c.resize());
  } else {
    if (!chartsByTab[i]) initTab(i); else chartsByTab[i].forEach(c => c.resize());
  }
}

let rt = null;
window.addEventListener('resize', () => {
  clearTimeout(rt);
  rt = setTimeout(() => { (chartsByTab[curTab] || []).forEach(c => c.resize()); }, 120);
});
showTab(0);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
