#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_holders_panel.py — 从 data/holders/holdings_YYYYQn.json 生成"大资金持仓"独立面板

数据源：iFinD 前十大流通股东（上市公司季报强制披露），与 ETF 份额看板完全独立。
输出：docs/holders.html 单文件，可直接部署。

用法：python src/tools/build_holders_panel.py
      python src/tools/build_holders_panel.py --data data/holders/holdings_2026Q3.json
"""
import argparse
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_DATA = os.path.join(ROOT, "data", "holders", "holdings_2026Q3.json")
OUT = os.path.join(ROOT, "docs", "holders.html")

CSS = """
*{box-sizing:border-box}html,body{margin:0;padding:0}
body{background:#fafafa;color:#222;font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:24px 18px 80px}
h1{font-size:22px;font-weight:600;margin:0 0 4px}
.sub{color:#888;font-size:12px;margin-bottom:18px}
.tab-bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:18px;border-bottom:1px solid #e8e8e8;padding-bottom:10px}
.tab-bar button{padding:7px 16px;border:1px solid #d8d8d8;background:#fff;border-radius:18px;cursor:pointer;font-size:13px;color:#555}
.tab-bar button.on{background:#2e5b8f;color:#fff;border-color:#2e5b8f}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:16px}
.card{background:#fff;border:1px solid #eaeaea;border-radius:10px;padding:12px 14px}
.card .k{color:#888;font-size:12px}.card .v{font-size:21px;font-weight:600;margin-top:2px;font-variant-numeric:tabular-nums}
.card .v small{font-size:12px;color:#999;font-weight:400}
.fund-desc{background:#fff;border:1px solid #eaeaea;border-left:4px solid #2e5b8f;border-radius:8px;padding:10px 14px;font-size:13px;color:#555;margin-bottom:16px}
.panel{display:none}.panel.on{display:block}
.sec-title{font-size:15px;font-weight:600;margin:18px 0 8px;color:#333}
table{width:100%;border-collapse:collapse;font-size:13px;background:#fff;border:1px solid #eaeaea;border-radius:8px;overflow:hidden}
th{text-align:left;color:#888;font-weight:400;font-size:12px;padding:8px 10px;background:#fbfbfb;border-bottom:1px solid #efefef;white-space:nowrap}
td{padding:7px 10px;border-bottom:1px solid #f4f4f4}
tr:hover td{background:#f7fbff}
td.code{font-family:ui-monospace,Consolas,monospace;color:#185FA5;white-space:nowrap}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
th.num{text-align:right}
.bar-wrap{display:flex;align-items:center;gap:8px}
.bar{height:8px;background:#eef4fb;border-radius:4px;flex:1;min-width:60px;max-width:180px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:4px}
.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:4px;background:#f0f0f0;color:#777}
.dash{color:#bbb}
th.sortable{cursor:pointer;user-select:none;-webkit-user-select:none}
th.sortable:hover{background:#eef4fb;color:#185FA5}
th.sortable .arrow{display:inline-block;width:12px;color:#185FA5;font-size:11px}
th.sortable.asc .arrow:after{content:" ▲"}
th.sortable.desc .arrow:after{content:" ▼"}
.note{background:#fffbe6;border:1px solid #ffe58f;border-radius:6px;padding:9px 12px;font-size:12px;color:#8a6d3b;margin:12px 0;line-height:1.7}
footer{margin-top:32px;padding-top:14px;border-top:1px solid #e8e8e8;color:#999;font-size:12px;line-height:1.8}
@media(max-width:640px){.wrap{padding:14px 10px 50px}h1{font-size:18px}.bar{max-width:80px}td,th{padding:6px}}
"""


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def build(data, history=None):
    funds = data["funds"]
    period = data.get("report_date", data.get("report_period", "-"))
    history = history or {"series": {}}

    # 历史变化区块：仅对已有序列的标的生成，放在对应资金页
    hist_blocks = {}
    for code, s in history.get("series", {}).items():
        qs = s.get("quarters", [])
        if not qs:
            continue
        rows_h = "".join('<tr><td>%s</td><td class="num">%s</td><td class="num">%s%%</td></tr>' % (
            esc(q["date"]), q.get("shares_yi", "-"),
            ("%.2f" % q["ratio"]) if q.get("ratio") is not None else "-") for q in qs)
        hist_blocks[code] = '''<div class="sec-title">历史变化 · %s %s（汇金持股）</div>
<table><thead><tr><th>报告期</th><th style="text-align:right">持股（亿股）</th><th style="text-align:right">占流通股</th></tr></thead>
<tbody>%s</tbody></table>
<div class="note">%s</div>''' % (esc(code), esc(s.get("name", "")), rows_h, esc(s.get("note", "")))
    # tab 条
    tabs = ['<button class="%s" data-i="%d">%s</button>' % (
        "on" if i == 0 else "", i, esc(f["name"])) for i, f in enumerate(funds)]
    pages = []

    for i, f in enumerate(funds):
        holds = f["holdings"]
        # 有比例的按比例降序，无比例的保持原序
        with_r = sorted([h for h in holds if h.get("ratio") is not None],
                        key=lambda x: -x["ratio"])
        without_r = [h for h in holds if h.get("ratio") is None]
        ordered = with_r + without_r
        ratios = [h["ratio"] for h in with_r]
        max_r = max(ratios) if ratios else 0
        color = f.get("color", "#5b9bd5")

        cards = []
        tv = f.get("total_value_yi")
        if tv:
            cards.append('<div class="card"><div class="k">持仓市值（按现价）</div><div class="v">%s<small> 亿元</small></div></div>' % "{:,.0f}".format(tv))
        cards.append('<div class="card"><div class="k">重仓股数</div><div class="v">%d<small> 只</small></div></div>' % len(holds))
        if ratios:
            cards.append('<div class="card"><div class="k">最高持股占比</div><div class="v">%.2f<small>%%</small></div></div>' % max_r)
            cards.append('<div class="card"><div class="k">平均持股占比</div><div class="v">%.2f<small>%%</small></div></div>' % (sum(ratios) / len(ratios)))
        cards.append('<div class="card"><div class="k">报告期</div><div class="v" style="font-size:16px">%s</div></div>' % esc(period))

        rows = []
        for h in ordered:
            r = h.get("ratio")
            if r is not None:
                bar = '<div class="bar-wrap"><div class="bar"><i style="width:%.1f%%;background:%s"></i></div><span class="num">%.2f%%</span></div>' % (
                    (r / max_r * 100) if max_r else 0, color, r)
            else:
                bar = '<span class="dash">—</span>'
            shares = h.get("shares")
            shares_s = ('%.2f 亿股' % shares) if shares is not None else '<span class="dash">—</span>'
            val = h.get("value_yi")
            val_s = ('%s 亿' % "{:,.0f}".format(val)) if val else '<span class="dash">—</span>'
            rows.append('<tr data-share="%s" data-value="%s" data-ratio="%s"><td class="code">%s</td><td>%s</td><td><span class="tag">%s</span></td><td class="num">%s</td><td class="num">%s</td><td>%s</td></tr>' % (
                shares if shares is not None else "", val if val else "", r if r is not None else "",
                esc(h["code"]), esc(h["name"]), esc(h.get("combo", "-")), shares_s, val_s, bar))

        note = ''
        if f["key"] in ("shebao", "yanglao"):
            note = '<div class="note">%s 为 iFinD 导出 CSV 全量明细；同一股票可能被多个社保/养老组合持有，故按组合逐条列出（行数多于股票数）。持股比例为该组合占流通股比例。"—"表示查询未取到该数值，不代表未持有。</div>' % esc(f["name"])
        elif f["key"] == "zhengjin":
            note = '<div class="note">证金仅从 iFinD 取到「出现在前十大流通股东」的名单，持股比例尚未批量取到；已根据华夏时报 2026-10-28 报道补入 6 只核心股的确切持股数（均标注与上期持平）。"—"= 未取到该数值，不代表证金未持有。</div>'
        elif f["key"] == "huijin":
            note = '<div class="note">汇金系持股数与比例已用公开财报交叉核实补全。同一股票若被汇金投资与汇金资管同时持有，在「持有主体」列并列标注。"—"= 未取到该数值。</div>'

        # 该资金页下命中的历史序列区块
        hist_html = "".join(hist_blocks[h["code"]] for h in holds if h["code"] in hist_blocks)

        pages.append('''<div class="panel%s" data-i="%d">
<div class="fund-desc" style="border-left-color:%s">%s</div>
<div class="cards">%s</div>
%s
<div class="sec-title">重仓股明细（点表头可排序，默认按占比降序）</div>
<table><thead><tr><th>代码</th><th>股票名称</th><th>持有主体</th><th class="sortable num" data-sort="share">持股数<span class="arrow"></span></th><th class="sortable num" data-sort="value">持仓市值<span class="arrow"></span></th><th class="sortable num" data-sort="ratio">占流通股比例<span class="arrow"></span></th></tr></thead>
<tbody>%s</tbody></table>
%s
</div>''' % (" on" if i == 0 else "", i, color, esc(f.get("desc", "")),
             "".join(cards), note, "".join(rows), hist_html))

    html = '''<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>大资金持仓全景 · %s</title><style>%s</style></head><body><div class="wrap">
<h1>大资金持仓全景</h1>
<div class="sub">中央汇金 · 中国证金 · 社保基金 · 养老保险基金 · 报告期 %s · 来源：上市公司前十大流通股东（季报强制披露）</div>
<div class="tab-bar" id="tabBar">%s</div>
<div id="pages">%s</div>
<div class="note">%s</div>
<footer>数据口径：机构作为上市公司前十大流通股东的持股，季度更新，与 ETF 份额看板（日频、产品维度）是两个独立维度。<br>
持仓市值 = 报告期末（2026-09-30）持股数 × 当前股价（东方财富公开行情，2026-11-30），两者时点不同，为「按现价重估」口径，非报告期末市值。<br>
本页为静态快照，数据存于 data/holders/，由 src/tools/build_holders_panel.py 生成。</footer>
</div><script>
var btns=document.querySelectorAll('#tabBar button');
var panels=document.querySelectorAll('.panel');
for (var i=0;i<btns.length;i++){
  btns[i].addEventListener('click',function(){
    for (var j=0;j<btns.length;j++) btns[j].classList.remove('on');
    for (var k=0;k<panels.length;k++) panels[k].classList.remove('on');
    this.classList.add('on');
    panels[parseInt(this.getAttribute('data-i'),10)].classList.add('on');
    window.scrollTo(0,0);
  });
}
// 表头排序：点击持股数/持仓市值/占比切换升降，空值恒沉底
var sortState = {};
var ths = document.querySelectorAll('th.sortable');
for (var t=0;t<ths.length;t++){
  ths[t].addEventListener('click',function(){
    var key = this.getAttribute('data-sort');
    var scope = this.parentNode.parentNode.parentNode; // thead -> table
    var tbody = scope.querySelector('tbody');
    var panel = scope.parentNode;
    var gid = panel.getAttribute('data-i') || '0';
    var sk = gid + '_' + key;
    var asc = sortState[sk] ? !sortState[sk] : false; // 首次点击降序
    sortState[sk] = asc;
    var rows = Array.prototype.slice.call(tbody.querySelectorAll('tr'));
    rows.sort(function(a,b){
      var av=a.getAttribute('data-'+key), bv=b.getAttribute('data-'+key);
      if (av===''||av==null) return 1;
      if (bv===''||bv==null) return -1;
      var d=parseFloat(av)-parseFloat(bv);
      return asc ? d : -d;
    });
    for (var r=0;r<rows.length;r++) tbody.appendChild(rows[r]);
    var sibs = scope.querySelectorAll('th.sortable');
    for (var q=0;q<sibs.length;q++){
      var sk2=sibs[q].getAttribute('data-sort');
      sibs[q].className='sortable num';
    }
    this.className='sortable num'+(asc?' asc':' desc');
  });
}
</script></body></html>''' % (
        esc(period), CSS, esc(period), "".join(tabs), "".join(pages), esc(data.get("note", "")))

    with open(OUT, "w", encoding="utf-8") as fp:
        fp.write(html)
    print("[build] 已生成 %s（%.1f KB）" % (OUT, len(html) / 1024))
    for f in funds:
        print("  %s：%d 只" % (f["name"], len(f["holdings"])))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=DEFAULT_DATA)
    args = ap.parse_args()
    with open(args.data, encoding="utf-8") as fp:
        data = json.load(fp)
    hist_path = os.path.join(os.path.dirname(args.data), "history.json")
    history = None
    if os.path.exists(hist_path):
        with open(hist_path, encoding="utf-8") as fp:
            history = json.load(fp)
        print("[build] 载入历史序列 %d 只" % len(history.get("series", {})))
    build(data, history)


if __name__ == "__main__":
    main()
