#!/usr/bin/env python3
"""拉取滨江二手房全览数据（NAS 内部直连 housing-map-backend:8096）。

用法:
    python3 fetch_overview.py                  # 全量 JSON 输出到 stdout
    python3 fetch_overview.py --out data.json  # 保存到文件
    python3 fetch_overview.py --summary        # 打印人类可读摘要

数据来源: housing-map 后端 GET /api/second-hand-overview（只读聚合接口，
页面访问不触发外部采集）。接口失败时明确报错退出，不猜测数据。

寻址顺序（自动）:
    1. http://housing-map-backend:8096   # docker 网络内（NAS 容器里跑本 skill）
    2. docker inspect 查容器 IP 直连      # 宿主机上跑（8096 未映射到宿主机）
    3. 全部失败则报错退出，不猜测数据
"""
import argparse
import json
import shutil
import subprocess
import sys
import urllib.request
import urllib.error

# NAS 内部直连；容器网络内用服务名。
DEFAULT_BASE = "http://housing-map-backend:8096"


def discover_base() -> str | None:
    """宿主机上通过 docker inspect 找到容器在 bridge 网络里的 IP。"""
    if not shutil.which("docker"):
        return None
    try:
        ip = subprocess.run(
            ["docker", "inspect", "housing-map-backend",
             "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return None
    return f"http://{ip}:8096" if ip else None


def fetch(base: str) -> dict:
    url = f"{base}/api/second-hand-overview"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            payload = json.load(resp)
    except urllib.error.URLError as exc:
        print(f"错误: 无法访问 {url}（{exc.reason}）。"
              f"容器网络内用服务名 housing-map-backend:8096；宿主机上需 docker 可用"
              f"（自动 docker inspect 容器 IP），或用 --base 显式指定可达地址。",
              file=sys.stderr)
        sys.exit(2)
    if payload.get("success") is not True:
        print(f"错误: 接口返回异常: {payload}", file=sys.stderr)
        sys.exit(3)
    return payload["data"]


def fmt_price(v) -> str:
    return f"{v:,.0f}" if isinstance(v, (int, float)) else "—"


def summary(data: dict) -> str:
    lines = []
    month = data.get("month") or "—"
    lines.append(f"# 滨江二手房全览 数据摘要（区域统计月份 {month}）")
    for s in data.get("streets", []):
        cur = s.get("current") or {}
        prev = s.get("previous") or {}
        mom = s.get("mom_percent")
        mom_text = f"{mom:+.2f}%" if isinstance(mom, (int, float)) else "—"
        lines.append(
            f"- {s['name']}: 当月({s.get('month')}) {fmt_price(cur.get('avg_price'))} 元/㎡"
            f" · {cur.get('community_count')} 小区 · 签约 {cur.get('deal_count') if cur.get('deal_count') is not None else '—'} 套"
            f" | 上月({s.get('previous_month')}) {fmt_price(prev.get('avg_price'))} 元/㎡ · 环比 {mom_text}")
    ls = data.get("latest_signings")
    if ls:
        lines.append(f"- 区域近30日签约: {ls['total']} 套（采集于 {ls.get('captured_date') or ls.get('month')}）")
    rows = data.get("rows", [])
    stale = sum(1 for r in rows if r.get("rent_stale"))
    priced = sum(1 for r in rows if r.get("deal_avg_price"))
    lines.append(f"- 小区: 共 {len(rows)} 个；有成交价 {priced}；租售比可算 {len(rows) - sum(1 for r in rows if r.get('rent_to_sale_ratio') is None)}"
                 f"（其中过期租金 {stale} 个，需标注「旧」）")
    rt = data.get("region_trend", [])
    if rt:
        first, last = rt[0], rt[-1]
        lines.append(f"- 区域月度均价: {first['month']} → {last['month']} 共 {len(rt)} 个月，"
                     f"最新 {fmt_price(last['avg_price'])} 元/㎡（{last['community_count']} 小区）")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=DEFAULT_BASE, help="后端地址（默认容器网络服务名）")
    parser.add_argument("--out", help="保存全量 JSON 到该文件")
    parser.add_argument("--summary", action="store_true", help="打印人类可读摘要而非全量 JSON")
    args = parser.parse_args()

    data = None
    if args.base == DEFAULT_BASE:
        # 未显式指定 --base 时按寻址顺序自动尝试。
        candidates = [DEFAULT_BASE]
        discovered = discover_base()
        if discovered and discovered != DEFAULT_BASE:
            candidates.append(discovered)
        for base in candidates:
            try:
                data = fetch(base)
                break
            except SystemExit:
                continue
        if data is None:
            print("错误: 所有寻址方式均失败（服务名 / docker inspect）。", file=sys.stderr)
            sys.exit(2)
    else:
        data = fetch(args.base)
    if args.summary:
        print(summary(data))
    if args.out:
        with open(args.out, "w", encoding="utf8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=1)
        print(f"已保存 {args.out}", file=sys.stderr)
    elif not args.summary:
        json.dump(data, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
