#!/usr/bin/env python3
"""三分法股基换基周检解读脚本。

全部数据经 `docker exec fund-select-backend` 进入容器获取（证据 jsonl 与
localhost API），不在宿主机直连卷路径。子命令：

  laggards   读换基证据，输出当前持仓谁落后（排名分位 + 跑输基准 + 连续周数）
  recommend  拉雪球三分法股基筛选数据，与观察名单对照给出候选

Python 3.10+，无第三方依赖。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys

CONTAINER = "fund-select-backend"
EVIDENCE = "/app/data/scheduler/fund_replacement_weeks.jsonl"
WATCHLIST = "/app/data/scheduler/fund_replacement_watchlist.json"
SCREEN_URL = "http://localhost:8095/api/funds/stock/screen"


def _exec(args: list[str], *, input_text: str | None = None) -> str:
    result = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, *args],
        capture_output=True, text=True, input=input_text, timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"docker exec 失败: {result.stderr.strip()[:300]}")
    return result.stdout


def _read_evidence() -> list[dict]:
    raw = _exec(["cat", EVIDENCE]).strip()
    if not raw:
        return []
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _load_watchlist() -> dict[str, str]:
    return json.loads(_exec(["cat", WATCHLIST]))


def _cell(value, width: int = 9) -> str:
    """数字右对齐两位小数；对象（如 rank_3y 的 {position,total}）取其数值拼接。"""
    if isinstance(value, (int, float)):
        return f"{value:>{width}.2f}"
    if isinstance(value, dict):
        inner = "/".join(str(v) for v in value.values() if isinstance(v, (int, float)))
        return f"{inner[:width]:>{width}}"
    return f"{str(value or '')[:width]:>{width}}"


def _screen(sort: str, top: int) -> list[dict]:
    raw = _exec(["curl", "-sf", f"{SCREEN_URL}?source=curated&limit=200&sort={sort}&order=desc"])
    return json.loads(raw).get("items", [])[:top]


def _verdict(row: dict) -> tuple[bool, str]:
    """落后 = 3 月分位在后 1/3 且跑输基准。preview 周不计正式结论。"""
    percentile = row["rank"] / row["rank_total"] * 100
    behind = percentile > 66.7 and row["gap_3m_pp"] < 0
    note = ""
    if row.get("status") == "preview" or row.get("preview"):
        note = "（预览周，不计量）"
    return behind, note


def _print_week(week: dict) -> None:
    print(f"\n周快照 {week['week']}（run_id {week.get('run_id', '')[:8]}，"
          f"{'预览' if week.get('preview') else '正式'}）")
    header = f"{'基金':<16}{'分位':>8}{'3月差距pp':>10}{'6月差距pp':>10}{'连续周':>7}  结论"
    print(header)
    rows = sorted(week["rows"], key=lambda r: (r["rank"] / r["rank_total"]), reverse=True)
    for row in rows:
        percentile = row["rank"] / row["rank_total"] * 100
        behind, note = _verdict(row)
        verdict = "❌ 落后" if behind else "OK"
        streak = f"{row.get('streak', 0)}"
        print(f"{row['name']:<16}{percentile:>7.1f}%{row['gap_3m_pp']:>10.2f}"
              f"{row['gap_6m_pp']:>10.2f}{streak:>7}  {verdict}{note}")


def cmd_laggards(args: argparse.Namespace) -> int:
    weeks = _read_evidence()
    if not weeks:
        print("证据文件为空或不可读：服务可能尚未产生任何周检数据")
        return 1
    if args.all:
        for week in weeks:
            _print_week(week)
        return 0
    if args.week:
        matches = [w for w in weeks if w.get("week") == args.week]
        if not matches:
            print(f"没有 {args.week} 的快照；可用周：{[w['week'] for w in weeks]}")
            return 1
        _print_week(matches[-1])
        return 0
    _print_week(weeks[-1])
    return 0


def cmd_recommend(args: argparse.Namespace) -> int:
    watchlist = _load_watchlist()
    items = _screen(args.sort, args.top)
    if not items:
        print("筛选数据不可用")
        return 1
    print(f"三分法股基（curated，按 {args.sort} 降序，前 {args.top}）：")
    print(f"{'代码':<8}{'名称':<20}{'近3月%':>9}{'近6月%':>9}{'夏普':>8}{'alpha_ir':>9}{'rank_3y':>9}  在观察名单")
    for item in items:
        mark = "✅" if item["code"] in watchlist else ""
        print(f"{item['code']:<8}{item['name']:<20}"
              f"{_cell(item.get('mr_ret_3m'))}{_cell(item.get('mr_ret_6m'))}"
              f"{_cell(item.get('sharpe'), 8)}{_cell(item.get('alpha_ir'))}"
              f"{_cell(item.get('rank_3y'))}  {mark}")
    held = [code for code in watchlist if code not in {i["code"] for i in items}]
    outside = sorted(set(watchlist) - {i["code"] for i in items})
    print(f"\n观察名单共 {len(watchlist)} 只；未进当前前 {args.top}：{outside or '无'}")
    candidates = [i for i in items if i["code"] not in watchlist][:3]
    if candidates:
        print("候选提示（非观察名单、指标靠前，仅筛选数据，非交易建议）："
              + "、".join(f"{c['name']}({c['code']})" for c in candidates))
    return 0


def _lookup_name(code: str) -> str | None:
    """用服务端代码精确查询校验基金存在，并取官方名称。"""
    raw = _exec(["curl", "-sf", f"{SCREEN_URL}?code={code}"])
    items = json.loads(raw).get("items", [])
    return items[0]["name"] if items else None


def _load_watchlist() -> dict[str, str]:
    return json.loads(_exec(["cat", WATCHLIST]))


def _save_watchlist(watchlist: dict[str, str]) -> None:
    payload = json.dumps(watchlist, ensure_ascii=False, indent=1, sort_keys=True)
    # 经 stdin 传入容器，避免 shell 转义问题；文件属主 root 与容器内一致
    _exec(["sh", "-c",
           "cat > /app/data/scheduler/fund_replacement_watchlist.json"],
          input_text=payload)


def cmd_watchlist(args: argparse.Namespace) -> int:
    watchlist = _load_watchlist()
    if args.action == "list":
        print(f"观察名单（{len(watchlist)} 只）：")
        for code, name in sorted(watchlist.items()):
            print(f"  {code}  {name}")
        return 0
    if args.action == "add":
        codes = args.codes
        added = []
        for code in codes:
            if not (len(code) == 6 and code.isdigit()):
                print(f"✗ {code}：不是 6 位基金代码，跳过")
                continue
            if code in watchlist:
                print(f"✗ {code}：已在名单（{watchlist[code]}）")
                continue
            name = args.name if (args.name and len(codes) == 1) else _lookup_name(code)
            if not name:
                print(f"✗ {code}：服务里查不到这只基金（不在 curated/market 数据内），未加入")
                continue
            watchlist[code] = name
            added.append(f"{code} {name}")
        if added:
            _save_watchlist(watchlist)
            for entry in added:
                print(f"✓ 已加入：{entry}")
    elif args.action == "remove":
        removed = []
        for code in args.codes:
            if code not in watchlist:
                print(f"✗ {code}：不在名单")
                continue
            removed.append(f"{code} {watchlist.pop(code)}")
        if removed:
            _save_watchlist(watchlist)
            for entry in removed:
                print(f"✓ 已移除：{entry}")
    print(f"\n当前名单 {len(watchlist)} 只：{'、'.join(f'{c} {n}' for c, n in sorted(watchlist.items()))}")
    print("提醒：名单即刻生效，下一次周六 11:45 正式计周按新名单执行；已计入的历史周不受影响。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    lag = sub.add_parser("laggards", help="当前持仓谁落后")
    lag.add_argument("--week", help="指定周（YYYY-MM-DD，周一为周首）")
    lag.add_argument("--all", action="store_true", help="输出全部历史周")
    rec = sub.add_parser("recommend", help="三分法股基最新筛选与对照")
    rec.add_argument("--top", type=int, default=10)
    rec.add_argument("--sort", default="sharpe",
                     help="排序字段：sharpe / ret_3y / excess_3y / mr_ret_3m 等")
    wl = sub.add_parser("watchlist", help="观察名单查看与增删（写操作需用户明确指定基金）")
    wl.add_argument("action", choices=["list", "add", "remove"])
    wl.add_argument("codes", nargs="*", help="6 位基金代码；add 时可配 --name 覆盖名称")
    wl.add_argument("--name", help="add 单只时的自定义显示名（默认取服务端官方名称）")
    args = parser.parse_args()
    try:
        if args.command == "laggards":
            return cmd_laggards(args)
        if args.command == "recommend":
            return cmd_recommend(args)
        return cmd_watchlist(args)
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        print(f"数据不可用：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
