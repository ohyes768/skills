#!/usr/bin/env python3
"""滨江二手房全览分析切片（读取 fetch_overview.py 保存的 overview.json）。

用法:
    python3 analyze.py overview.json                # 输出全部分析切片
    python3 analyze.py overview.json --community 玲珑府   # 单小区深查

输出的所有数字与榜单均为确定性计算，分析报告直接引用，不要用临时脚本重算。
口径与后端一致：环比榜单含跨月对比项（非最新统计月的环比会标注「跨月」，
不可解读为紧邻月涨跌）；rent_stale=true 的租售比标注「（旧）」。
"""
import argparse
import json
import sys


def fmt(v, unit=""):
    if isinstance(v, (int, float)):
        return f"{v:,.0f}{unit}"
    return "—"


def mom_line(r: dict, latest_month: str) -> str:
    """环比描述，跨月对比显式标注。"""
    mom = r.get("mom_percent")
    if mom is None:
        return "环比 —"
    tag = "" if r.get("deal_month") == latest_month else f"（跨月，deal_month={r.get('deal_month')}，非紧邻月涨跌）"
    return f"环比 {mom:+.1f}%{tag}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("overview", help="fetch_overview.py --out 保存的 JSON 文件")
    parser.add_argument("--community", help="单小区深查：按小区名模糊匹配")
    args = parser.parse_args()

    with open(args.overview, encoding="utf8") as fp:
        d = json.load(fp)
    rows = d.get("rows", [])
    latest_month = d.get("month")

    if args.community:
        hits = [r for r in rows if args.community in r.get("community_name", "")]
        if not hits:
            print(f"未找到匹配「{args.community}」的小区", file=sys.stderr)
            sys.exit(1)
        for r in hits:
            print(f"## {r['community_name']}（{r.get('street')}）")
            print(f"- 成交均价: {fmt(r.get('deal_avg_price'), ' 元/㎡')}（{r.get('deal_month') or '—'}），{mom_line(r, latest_month)}")
            print(f"- 近30日签约: {fmt(r.get('deal_count'), ' 套')}")
            ratio = r.get("rent_to_sale_ratio")
            rent_note = "（旧）" if r.get("rent_stale") else ""
            if ratio:
                print(f"- 月租售比: {ratio:.2f}{rent_note}（样本 {r.get('rent_sample_count') or 0}）→ 年租金回报率 {12 / ratio * 100:.2f}%")
            else:
                print("- 月租售比: —")
            trend = r.get("price_trend") or []
            if trend:
                tail = trend[-12:]
                seq = " → ".join(f"{m['month'].replace('-','/')}:{fmt(m['avg_price'])}" for m in tail)
                print(f"- 近{len(tail)}月走势: {seq}")
        return

    # ---- 数据健康 ----
    months = sorted({r.get("deal_month") for r in rows if r.get("deal_month")})
    priced = sum(1 for r in rows if r.get("deal_avg_price"))
    stale = sum(1 for r in rows if r.get("rent_stale"))
    cur_priced = sum(1 for r in rows if r.get("deal_month") == latest_month)
    print(f"## 数据健康（统计月 {latest_month}）")
    print(f"- 小区 {len(rows)} 个；有成交价 {priced}；最新月有价 {cur_priced}（不足 5 个时当月结论须标「样本少」）")
    print(f"- 成交月份分布: {', '.join(months)}")
    print(f"- 过期租金 {stale} 个（租售比标「（旧）」）")
    for s in d.get("streets", []):
        cur = s.get("current") or {}
        if not cur.get("community_count"):
            print(f"- ⚠️ {s['name']} 最新月 0 小区参与：本月无新成交价，非零成交")

    # ---- 区域近12月趋势 ----
    print("\n## 区域近12月趋势（等权均价）")
    for m in d.get("region_trend", [])[-12:]:
        flag = "（样本少）" if m.get("community_count", 0) < 5 else ""
        print(f"- {m['month']}: {fmt(m['avg_price'], ' 元/㎡')}（{m.get('community_count')} 小区）{flag}")

    # ---- 街道双月对照 ----
    print("\n## 街道双月对照（环比为固定样本口径）")
    for s in d.get("streets", []):
        cur, prev = s.get("current") or {}, s.get("previous") or {}
        mom = s.get("mom_percent")
        mom_t = f"{mom:+.2f}%" if isinstance(mom, (int, float)) else "—"
        n = cur.get("community_count") or 0
        flag = "，样本少" if n < 5 else ""
        print(f"- {s['name']}: 当月 {fmt(cur.get('avg_price'), ' 元/㎡')}（{n} 小区{flag}）"
              f" · 签约 {fmt(cur.get('deal_count'), ' 套')} | 上月 {fmt(prev.get('avg_price'), ' 元/㎡')} · 环比 {mom_t}")

    # ---- 环比榜单（只含最新月环比 + 跨月项单独列出）----
    movers = [r for r in rows if r.get("mom_percent") is not None]
    cur_movers = sorted([r for r in movers if r.get("deal_month") == latest_month],
                        key=lambda r: r["mom_percent"])
    old_movers = [r for r in movers if r.get("deal_month") != latest_month]
    print(f"\n## 环比榜单（最新月 {latest_month} 出价小区，{len(cur_movers)} 个）")
    print("### 跌幅（紧邻月口径，可信）")
    for r in cur_movers[:5]:
        print(f"- {r['community_name']}（{r.get('street')}）: {fmt(r.get('deal_avg_price'), ' 元/㎡')}，{r['mom_percent']:+.1f}%")
    print("### 涨幅（紧邻月口径，可信）")
    for r in cur_movers[-5:][::-1]:
        print(f"- {r['community_name']}（{r.get('street')}）: {fmt(r.get('deal_avg_price'), ' 元/㎡')}，{r['mom_percent']:+.1f}%")
    if old_movers:
        print(f"### 跨月对比项 {len(old_movers)} 个（deal_month 非最新月，仅作线索，不作涨跌结论）")
        for r in sorted(old_movers, key=lambda r: r["mom_percent"])[:10]:
            print(f"- {r['community_name']}（{r.get('street')}）: {r['mom_percent']:+.1f}%（deal_month={r.get('deal_month')}）")

    # ---- 租售比 ----
    valid = [r for r in rows if r.get("rent_to_sale_ratio") and not r.get("rent_stale")]
    by_ratio = sorted(valid, key=lambda r: r["rent_to_sale_ratio"])
    print(f"\n## 租售比（剔除过期租金后 {len(valid)} 个）")
    print("### 最低 5（房价相对租金便宜 → 年租金回报率高）")
    for r in by_ratio[:5]:
        print(f"- {r['community_name']}（{r.get('street')}）: {r['rent_to_sale_ratio']:.2f}（{r.get('rent_sample_count')} 样本）→ 年回报 {12 / r['rent_to_sale_ratio'] * 100:.2f}%")
    print("### 最高 5（房价相对租金贵 → 年租金回报率低）")
    for r in by_ratio[-5:][::-1]:
        print(f"- {r['community_name']}（{r.get('street')}）: {r['rent_to_sale_ratio']:.2f}（{r.get('rent_sample_count')} 样本）→ 年回报 {12 / r['rent_to_sale_ratio'] * 100:.2f}%")
    if valid:
        yields = sorted(12 / r["rent_to_sale_ratio"] * 100 for r in valid)
        print(f"### 年租金回报率分布（= 12 ÷ 月租售比, 毛口径未扣物业费/空置/税费）")
        print(f"- 中位数 {yields[len(yields)//2]:.2f}%；区间 {yields[0]:.2f}% ~ {yields[-1]:.2f}%")

    # ---- 签约活跃 ----
    act = sorted([r for r in rows if r.get("deal_count")], key=lambda r: -r["deal_count"])[:5]
    print("\n## 近30日签约前5（滚动窗口截面）")
    for r in act:
        print(f"- {r['community_name']}（{r.get('street')}）: {r['deal_count']} 套")


if __name__ == "__main__":
    main()
