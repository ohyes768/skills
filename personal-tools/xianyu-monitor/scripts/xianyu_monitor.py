#!/usr/bin/env python3
"""闲鱼捡漏监控 CLI。

对接闲鱼智能监控机器人 (http://192.168.31.73:8010, FastAPI v2.0.0)：
  wish     新建监控任务（许愿）
  wishes   列出全部许愿与运行状态
  check    闲鱼登录态健康检查（--passive 本地启发式；默认真实触发抓取验证）
  remove   取消许愿（买到后删除任务；--pause 仅停用保留配置）
  report   拉取结果并汇总为 Markdown（增量，按本地水位线 state）
  publish  report + 通过公共 rss-relay-publish CLI 推送 RSS

仅依赖 Python 3.10+ 标准库。RSS 投递委托 knowledge/rss-relay-publish 的
rss_publish.py（定位逻辑见 _locate_rss_cli），不自行 POST。
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

DEFAULT_BASE = os.environ.get("XIANYU_API_BASE", "http://192.168.31.73:8010")
# 同一服务的备选地址（Tailscale/局域网），主地址不可达时自动切换
FALLBACK_BASES = ["http://192.168.31.73:8010", "http://100.111.184.19:8010"]
CST = timezone(timedelta(hours=8))  # Asia/Shanghai
SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_STATE_DIR = SKILL_DIR / "state"


def _state_dir() -> Path:
    d = Path(os.environ.get("XIANYU_MONITOR_STATE_DIR", str(DEFAULT_STATE_DIR)))
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- HTTP helpers

def _request(method: str, path: str, *, base: str = DEFAULT_BASE,
             payload: dict | None = None, timeout: int = 20) -> tuple[int, object]:
    url = base.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        status = exc.code
    except urllib.error.URLError as exc:
        # 主地址不可达时按备选地址自动切换（仅 GET 等幂等请求；写操作不带 base 重试）
        if method == "GET" and base == DEFAULT_BASE:
            for fb in FALLBACK_BASES:
                if fb == base:
                    continue
                try:
                    return _request(method, path, base=fb, payload=payload, timeout=timeout)
                except SystemExit:
                    continue
        raise SystemExit(f"[xianyu-monitor] API 不可达: {url} ({exc.reason})")
    try:
        return status, (json.loads(body) if body else None)
    except ValueError:
        return status, body


def _ok(status: int, body: object, action: str) -> object:
    if status >= 400:
        raise SystemExit(f"[xianyu-monitor] {action} 失败 HTTP {status}: {json.dumps(body, ensure_ascii=False)[:500]}")
    return body


# ---------------------------------------------------------------- wish / wishes / remove

def cmd_wish(args: argparse.Namespace) -> None:
    # 服务端硬约束：AI 模式 description 不能为空（422），提前校验给出可操作的报错
    if args.mode == "ai" and not (args.description or "").strip():
        raise SystemExit("[xianyu-monitor] mode=ai 必须提供 --description（给 AI 的推荐标准），"
                         "例如：'只推荐低于150元、功能正常、成色较好的，排除进水/坏轴'")
    task = {
        "task_name": args.name,
        "keyword": args.keyword,
        "description": args.description or "",
        "enabled": not args.paused,
        "analyze_images": not args.no_images,
        "max_pages": args.pages,
        "personal_only": not args.all_sellers,
        "min_price": args.min_price or "",
        "max_price": args.max_price or "",
        "free_shipping": args.free_shipping,
        "region": args.region or "",
        "cron": args.cron,
        "decision_mode": args.mode,
        "keyword_rules": [k.strip() for k in args.rules.split(",")] if args.rules else [],
        "account_strategy": args.account_strategy,
    }
    if not task["cron"]:
        task["cron"] = None
    # AI 模式必须挂 ai_prompt_criteria_file，否则分析器报「任务未配置AI prompt，跳过分析」。
    # 服务端没有创建提示词文件的 API（PUT 只能更新已有文件），直接写 NAS 本地 prompts 卷。
    criteria_rel = ""
    if args.mode == "ai":
        fname = f"{args.name}_criteria.txt"
        prompts = []
        for src in (os.environ.get("XIANYU_PROMPTS_DIR", ""),
                    os.path.expanduser("~/ai-goofish-monitor/prompts")):
            if src and os.path.isdir(src):
                prompts.append(Path(src))
        if not prompts:
            raise SystemExit("[xianyu-monitor] mode=ai 需要写判定标准文件，但找不到监控服务 prompts 目录"
                             "（默认 ~/ai-goofish-monitor/prompts，可用 XIANYU_PROMPTS_DIR 指定）")
        criteria_text = (
            "### **判定标准（用户许愿池需求）**\n\n"
            "用户想捡漏「" + args.keyword + "」，请按以下标准评估：\n- "
            + (args.description or "").strip().replace("\n", "\n- ") + "\n"
        )
        target = prompts[0] / fname
        target.write_text(criteria_text, "utf-8")
        criteria_rel = f"prompts/{fname}"
        task["ai_prompt_criteria_file"] = criteria_rel
        print(f"[xianyu-monitor] 已写判定标准 → {target}", file=sys.stderr)
    status, body = _request("POST", "/api/tasks/", payload=task)
    _ok(status, body, f"创建任务 {args.name!r}")
    print(json.dumps(body, ensure_ascii=False, indent=1))
    print(f"[xianyu-monitor] 已创建许愿「{args.name}」 keyword={args.keyword}", file=sys.stderr)
    if task["cron"]:
        print("[xianyu-monitor] cron 已设置，定时抓取由监控服务自行执行。", file=sys.stderr)
    else:
        print("[xianyu-monitor] 未设置 cron，需要手动 POST /api/tasks/start/{task_id} 触发抓取。", file=sys.stderr)


def cmd_wishes(args: argparse.Namespace) -> None:
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    if args.json:
        print(json.dumps(tasks, ensure_ascii=False, indent=1))
        return
    # 合并 dashboard 统计：商品数、最近抓取时间（接口失败不阻塞列表展示）
    dash = {}
    try:
        summary = _ok(*_request("GET", "/api/dashboard/summary", timeout=10),
                      action="获取看板统计").get("task_summaries", [])
        dash = {s.get("task_id"): s for s in summary}
    except SystemExit as exc:
        print(f"[xianyu-monitor] 看板统计不可用，仅列任务配置：{exc}", file=sys.stderr)
    header = (f"{'id':>3}  {'运行':^4}  {'启用':^4}  {'模式':^7}  {'价格':^9}  {'商品':>5}  "
              f"{'最近抓取':^16}  名称 / 关键词 / 地区 / cron")
    print(header)
    for t in tasks:
        price = "-".join([t.get("min_price") or "", t.get("max_price") or ""]).strip("-") or "-"
        s = dash.get(t["id"], {})
        total = s.get("total_items", "-")
        last = str(s.get("latest_crawl_time") or "-")
        last_fmt = last[:16].replace("T", " ") if last != "-" else "-"
        print(f"{t['id']:>3}  {'▶' if t.get('is_running') else '·':^4}  {'✓' if t.get('enabled') else '✗':^4}"
              f"  {t.get('decision_mode', ''):^7}  {price:^9}  {str(total):>5}  {last_fmt:^16}"
              f"  {t['task_name']} / {t['keyword']} / {t.get('region') or '-'} / {t.get('cron') or '-'}")
    # 登录态启发式告警（纯本地判断，dash 已拉过时复用）
    _print_warnings(_health_warnings(tasks, dash), action="wishes")


def _find_task(task_id: int | None, name: str | None) -> dict:
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    if task_id is not None:
        for t in tasks:
            if t["id"] == task_id:
                return t
        raise SystemExit(f"[xianyu-monitor] 找不到 task_id={task_id}")
    if name:
        hits = [t for t in tasks if t["task_name"] == name]
        if not hits:
            raise SystemExit(f"[xianyu-monitor] 找不到任务名 {name!r}；现有: {[t['task_name'] for t in tasks]}")
        if len(hits) > 1:
            raise SystemExit(f"[xianyu-monitor] 任务名 {name!r} 有 {len(hits)} 个同名，请用 --task-id")
        return hits[0]
    raise SystemExit("[xianyu-monitor] 需要 --task-id 或 --task-name")


def cmd_remove(args: argparse.Namespace) -> None:
    task = _find_task(args.task_id, args.task_name)
    tid, tname = task["id"], task["task_name"]
    if args.pause:
        status, body = _request("PATCH", f"/api/tasks/{tid}", payload={"enabled": False})
        _ok(status, body, f"停用任务 {tid}")
        print(f"[xianyu-monitor] 已停用「{tname}」(task_id={tid})，配置保留。", file=sys.stderr)
    else:
        if not args.yes:
            raise SystemExit(f"[xianyu-monitor] 将删除「{tname}」(task_id={tid})。确认请加 --yes")
        status, body = _request("DELETE", f"/api/tasks/{tid}")
        _ok(status, body, f"删除任务 {tid}")
        print(f"[xianyu-monitor] 已删除许愿「{tname}」(task_id={tid})。", file=sys.stderr)
        if args.keep_results:
            print("[xianyu-monitor] --keep-results：结果文件保留。", file=sys.stderr)
        else:
            _cleanup_results(tname, task.get("keyword") or tname)


def _cleanup_results(task_name: str, keyword: str) -> None:
    """删除任务后清理其结果文件与水位线；跳过仍被其他任务引用的共享文件。"""
    remaining = _ok(*_request("GET", "/api/tasks"), action="获取剩余任务")
    used = set()
    for t in remaining:
        used.update({t["task_name"], t.get("keyword") or ""})
    for cand in dict.fromkeys([task_name, keyword]):
        fname = f"{cand}_full_data.jsonl"
        if fname in {f"{u}_full_data.jsonl" for u in used if u}:
            print(f"[xianyu-monitor] 结果文件 {fname} 仍被其他心愿使用，保留。", file=sys.stderr)
            continue
        status, _ = _request("GET", f"/api/results/{urllib.parse.quote(fname)}?page=1&limit=1", timeout=10)
        if status >= 400:
            continue  # 文件本来就不存在
        status, body = _request("DELETE", f"/api/results/{urllib.parse.quote(fname)}")
        if status < 400:
            print(f"[xianyu-monitor] 已删除结果文件 {fname}。", file=sys.stderr)
        else:
            print(f"[xianyu-monitor] 结果文件 {fname} 删除失败 HTTP {status}（可稍后手动清理）。", file=sys.stderr)
    # 清水位线
    f = _state_dir() / "watermarks.json"
    try:
        marks = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        marks = {}
    for key in [task_name, keyword]:
        marks.pop(key, None)
    f.write_text(json.dumps(marks, ensure_ascii=False, indent=1), "utf-8")


# ---------------------------------------------------------------- 登录态健康

# 服务端 src/scraper.py 抛 LoginRequiredError（passport/mini_login 重定向）时会打印这些串；
# src/parsers.py 在 API 响应里找不到 resultList 时只 print 一行、**不抛异常**——
# 所以"抓不到货"是静默的，必须靠日志标记 + 抓取时间停滞来判断。
LOGIN_MARKERS = (
    "Login required",
    "passport.goofish.com",
    "mini_login",
    "检测到登录失效",
    "登录状态可能已失效",
)
RISK_MARKERS = (
    "baxia-dialog",
    "J_MIDDLEWARE_FRAME_WIDGET",
    "检测到风控或验证触发",
    "RiskControlError",
)
STATE_MISSING_MARKERS = ("未找到可用的登录状态文件", "登录状态文件不存在")
EMPTY_RESULT_MARKERS = ("API响应中未找到商品列表", "resultList")
AI_MARKERS = ("AI客户端未初始化", "任务未配置AI prompt")
GENERIC_ERROR_MARKERS = (
    "任务运行失败",
    "本次尝试失败",
    "爬取过程中发生未知错误",
    "操作超时错误",
)
SUCCESS_MARKERS = ("正常结束，本次运行共处理了", "任务执行完毕")

# 失败熔断状态文件（服务端 src/failure_guard.py 落盘，宿主 logs/ 卷可读）
GUARD_FILE_CANDIDATES = (
    os.environ.get("XIANYU_GUARD_FILE", ""),
    os.path.expanduser("~/ai-goofish-monitor/logs/task-failure-guard.json"),
)
STALL_GRACE_HOURS = float(os.environ.get("XIANYU_STALL_GRACE_HOURS", "2"))


def _parse_ts(value: object) -> datetime | None:
    """解析服务端时间戳（ISO8601，可能带 Z / 偏移 / 无时区），统一到 CST。"""
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    for cand in (s, s.replace(" ", "T")):
        try:
            dt = datetime.fromisoformat(cand)
        except ValueError:
            continue
        if dt.tzinfo is None:  # 服务端落库多为本地时间，按 CST 解释
            dt = dt.replace(tzinfo=CST)
        return dt.astimezone(CST)
    return None


def _cron_field_values(field: str, lo: int, hi: int) -> set[int] | None:
    """展开 cron 字段；'*' 返回 None 表示不限制。"""
    field = field.strip()
    if field in ("*", "?"):
        return None
    out: set[int] = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, _, step_s = part.partition("/")
            try:
                step = max(1, int(step_s))
            except ValueError:
                return None
        if part in ("*", "?"):
            rng = range(lo, hi + 1)
        elif "-" in part:
            a, _, b = part.partition("-")
            try:
                rng = range(int(a), int(b) + 1)
            except ValueError:
                return None
        else:
            try:
                out.add(int(part))
            except ValueError:
                return None
            continue
        out.update(rng.start + i for i in range(0, len(rng), step))
    return {v for v in out if lo <= v <= hi} or None


def _cron_next(expr: str, after: datetime) -> datetime | None:
    """5 段 cron 在 after 之后的下一次触发时间（Vixie 语义：dom 与 dow 都限定时取或）。"""
    parts = (expr or "").split()
    if len(parts) != 5:
        return None
    minutes = _cron_field_values(parts[0], 0, 59)
    hours = _cron_field_values(parts[1], 0, 23)
    doms = _cron_field_values(parts[2], 1, 31)
    months = _cron_field_values(parts[3], 1, 12)
    dows_raw = _cron_field_values(parts[4], 0, 7)
    dows = None if dows_raw is None else {(d - 1) % 7 for d in dows_raw}  # cron 0=周日 → python weekday
    if minutes is None:
        minutes = set(range(60))
    if hours is None:
        hours = set(range(24))
    base = after.astimezone(CST).replace(second=0, microsecond=0)
    for day in range(0, 400):
        d = base + timedelta(days=day)
        if months is not None and d.month not in months:
            continue
        dom_ok = doms is None or d.day in doms
        dow_ok = dows is None or d.weekday() in dows
        if doms is not None and dows is not None:
            if not (dom_ok or dow_ok):
                continue
        elif not (dom_ok and dow_ok):
            continue
        for h in sorted(hours):
            for m in sorted(minutes):
                cand = d.replace(hour=h, minute=m)
                if cand > base:
                    return cand
    return None


def _read_guard() -> dict:
    """读取服务端失败熔断状态；不可读时返回 {}（不阻塞主流程）。"""
    for cand in GUARD_FILE_CANDIDATES:
        if cand and os.path.isfile(cand):
            try:
                data = json.loads(Path(cand).read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data.get("tasks", {}) or {}
    return {}


def _dashboard_map() -> dict:
    try:
        summary = _ok(*_request("GET", "/api/dashboard/summary", timeout=10),
                      action="获取看板统计").get("task_summaries", [])
    except SystemExit:
        return {}
    return {s.get("task_id"): s for s in summary}


def _health_warnings(tasks: list[dict], dash: dict | None = None,
                     *, now: datetime | None = None) -> list[str]:
    """纯本地启发式：判断闲鱼登录态是否疑似失效。不请求闲鱼，cron 里可放心调用。"""
    now = now or datetime.now(CST)
    dash = dash if dash is not None else _dashboard_map()
    guard = _read_guard()
    warns: list[str] = []
    for t in tasks:
        tname, tid = t.get("task_name", "?"), t.get("id")
        if not t.get("enabled") or t.get("is_running"):
            continue
        g = guard.get(tname) or {}
        reason = str(g.get("last_failure_reason") or "")
        paused = _parse_ts(g.get("paused_until"))
        if g.get("consecutive_failures"):
            kind = "登录态失效" if any(m in reason for m in LOGIN_MARKERS) else "抓取失败"
            tail = f"；已熔断暂停到 {paused:%Y-%m-%d %H:%M}" if paused and paused > now else ""
            warns.append(f"任务「{tname}」连续失败 {g['consecutive_failures']} 次（{kind}）："
                         f"{reason[:120] or '原因未记录'}{tail}")
            continue
        cron = (t.get("cron") or "").strip()
        if not cron:
            continue
        last = _parse_ts((dash.get(tid) or {}).get("latest_crawl_time"))
        if last is None:
            warns.append(f"任务「{tname}」有 cron（{cron}）但从未抓到过商品——"
                         f"先用 check 确认是否闲鱼登录态失效")
            continue
        nxt = _cron_next(cron, last)
        if nxt and now > nxt + timedelta(hours=STALL_GRACE_HOURS):
            hrs = (now - nxt).total_seconds() / 3600
            warns.append(f"任务「{tname}」最近抓取停在 {last:%Y-%m-%d %H:%M}，"
                         f"本该 {nxt:%m-%d %H:%M} 抓取却已逾期 {hrs:.0f} 小时——"
                         f"疑似闲鱼登录态失效或风控，先跑 check 确认")
    return warns


def _print_warnings(warns: list[str], *, action: str) -> None:
    if not warns:
        return
    print(f"[xianyu-monitor] ⚠️ {action}：发现 {len(warns)} 项疑似登录态/抓取异常", file=sys.stderr)
    for w in warns:
        print(f"  - {w}", file=sys.stderr)
    print("  确认方式：python3 xianyu_monitor.py check --task-name <任务名>（会真实触发一次抓取）",
          file=sys.stderr)


def _log_pos(task_id: int) -> int:
    status, body = _request("GET", f"/api/logs?from_pos=0&task_id={task_id}", timeout=15)
    if status >= 400 or not isinstance(body, dict):
        return 0
    try:
        return int(body.get("new_pos") or 0)
    except (TypeError, ValueError):
        return 0


def _log_since(task_id: int, pos: int) -> str:
    status, body = _request("GET", f"/api/logs?from_pos={pos}&task_id={task_id}", timeout=30)
    if status < 400 and isinstance(body, dict):
        content = str(body.get("new_content") or "")
        if content:
            return content
    # 日志被截断/重建（pos 超出文件大小）时退回尾部
    status, body = _request("GET", f"/api/logs/tail?task_id={task_id}&limit_lines=200", timeout=30)
    if status < 400 and isinstance(body, dict):
        return str(body.get("content") or "")
    return ""


def _classify_log(text: str) -> tuple[str, str]:
    """把一次抓取日志归类为 (verdict, 证据行)。"""
    def hit(markers: tuple[str, ...]) -> str:
        for line in text.splitlines():
            if any(m in line for m in markers):
                return line.strip()[:200]
        return ""

    for kind, markers in (
        ("login_expired", LOGIN_MARKERS),
        ("risk_control", RISK_MARKERS),
        ("state_missing", STATE_MISSING_MARKERS),
        ("empty_result", EMPTY_RESULT_MARKERS),
    ):
        line = hit(markers)
        if line:
            return kind, line
    line = hit(GENERIC_ERROR_MARKERS)
    if line:
        return "error", line
    line = hit(AI_MARKERS)
    if line:
        return "ai_broken", line
    line = hit(SUCCESS_MARKERS)
    if line:
        return "ok", line
    return "unknown", ""


VERDICT_TEXT = {
    "ok": "✅ 抓取正常，登录态有效",
    "login_expired": "❌ 闲鱼登录态已失效 —— 去监控服务 Web UI 重新扫码/导入登录态 JSON",
    "risk_control": "⚠️ 触发闲鱼风控/验证弹窗 —— 先停一段时间再试，并检查登录态",
    "state_missing": "❌ 找不到登录状态文件 —— 去 Web UI 导入登录态",
    "empty_result": "⚠️ 抓不到商品（resultList 缺失）—— 多为登录态失效或风控，见 SKILL.md 排查顺序",
    "ai_broken": "⚠️ 抓取正常但 AI 判定失效 —— 见 SKILL.md「AI客户端未初始化」条目",
    "error": "⚠️ 抓取报错 —— 见下方证据行与服务日志",
    "unknown": "❓ 未识别到明确结论 —— 手动看 /api/logs?task_id=",
}


def cmd_check(args: argparse.Namespace) -> None:
    """主动探测：真实触发一次抓取，用本次日志判断登录态是否失效。"""
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    if args.task_id is not None:
        targets = [t for t in tasks if t["id"] == args.task_id]
        if not targets:
            raise SystemExit(f"[xianyu-monitor] 找不到 task_id={args.task_id}")
    elif args.task_name:
        targets = [t for t in tasks if t["task_name"] == args.task_name]
        if not targets:
            raise SystemExit(f"[xianyu-monitor] 找不到任务名 {args.task_name!r}")
    else:
        targets = [t for t in tasks if t.get("enabled")]
    if not targets:
        raise SystemExit("[xianyu-monitor] 没有可探测的任务")

    if args.passive:
        warns = _health_warnings(targets)
        if args.json:
            print(json.dumps({"mode": "passive", "warnings": warns}, ensure_ascii=False, indent=1))
        elif warns:
            _print_warnings(warns, action="被动检查")
        else:
            print("[xianyu-monitor] 被动检查：未发现登录态/抓取异常。", file=sys.stderr)
        return

    results = []
    for t in targets:
        tid, tname = t["id"], t["task_name"]
        if t.get("is_running"):
            print(f"[xianyu-monitor] 「{tname}」正在运行，跳过触发。", file=sys.stderr)
            results.append({"task_id": tid, "task_name": tname, "verdict": "skipped_running",
                            "detail": "任务已在运行，未重复触发"})
            continue
        if not t.get("enabled"):
            print(f"[xianyu-monitor] 「{tname}」已停用，跳过。", file=sys.stderr)
            results.append({"task_id": tid, "task_name": tname, "verdict": "skipped_disabled",
                            "detail": "任务已停用"})
            continue
        before = (_dashboard_map().get(tid) or {})
        pos = _log_pos(tid)
        status, body = _request("POST", f"/api/tasks/start/{tid}", timeout=30)
        if status >= 400:
            results.append({"task_id": tid, "task_name": tname, "verdict": "start_failed",
                            "detail": f"HTTP {status}: {json.dumps(body, ensure_ascii=False)[:200]}"})
            continue
        print(f"[xianyu-monitor] 已触发「{tname}」(task_id={tid})，等待抓取结束"
              f"（最长 {args.timeout}s）…", file=sys.stderr)
        deadline = datetime.now(CST) + timedelta(seconds=args.timeout)
        while datetime.now(CST) < deadline:
            time.sleep(args.poll)
            cur = next((x for x in _ok(*_request("GET", "/api/tasks"), action="轮询任务状态")
                        if x["id"] == tid), None)
            if cur and not cur.get("is_running"):
                break
        else:
            results.append({"task_id": tid, "task_name": tname, "verdict": "timeout",
                            "detail": f"{args.timeout}s 内未结束，任务可能仍在跑；"
                                      f"稍后用 /api/logs?task_id={tid} 看结果"})
            continue
        text = _log_since(tid, pos)
        verdict, evidence = _classify_log(text)
        after = (_dashboard_map().get(tid) or {})
        results.append({
            "task_id": tid, "task_name": tname, "verdict": verdict,
            "detail": VERDICT_TEXT.get(verdict, verdict), "evidence": evidence,
            "items_before": before.get("total_items"), "items_after": after.get("total_items"),
            "latest_crawl_time": after.get("latest_crawl_time"),
        })

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
    else:
        for r in results:
            head = VERDICT_TEXT.get(r["verdict"], r["verdict"])
            print(f"\n=== {r['task_name']} (task_id={r['task_id']}) ===")
            print(f"结论：{head}")
            if r.get("evidence"):
                print(f"证据：{r['evidence']}")
            if r.get("items_before") is not None or r.get("items_after") is not None:
                print(f"商品数：{r.get('items_before', '-')} → {r.get('items_after', '-')}"
                      f"｜最近抓取：{r.get('latest_crawl_time') or '-'}")
            if r["verdict"] not in VERDICT_TEXT:
                print(f"详情：{r.get('detail', '')}")
    bad = [r for r in results if r["verdict"] not in ("ok", "skipped_running", "skipped_disabled")]
    if bad:
        raise SystemExit(f"[xianyu-monitor] {len(bad)}/{len(results)} 个任务异常，详见上方结论。")


# ---------------------------------------------------------------- report / publish

def _load_watermark(task_name: str) -> str:
    f = _state_dir() / "watermarks.json"
    try:
        return json.loads(f.read_text("utf-8")).get(task_name, "")
    except (OSError, ValueError):
        return ""


def _save_watermark(task_name: str, crawl_time: str) -> None:
    f = _state_dir() / "watermarks.json"
    try:
        data = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    data[task_name] = crawl_time
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")


def _fetch_all_items(filename: str, *, recommended_only: bool = False) -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        qs = urllib.parse.urlencode({"page": page, "limit": 100,
                                     "recommended_only": str(recommended_only).lower()})
        status, body = _request("GET", f"/api/results/{urllib.parse.quote(filename)}?{qs}")
        _ok(status, body, f"读取结果 {filename} 第 {page} 页")
        batch = body.get("items", [])
        items.extend(batch)
        total, got = body.get("total_items", 0), page * 100
        if not batch or got >= total:
            break
        page += 1
    return items


def _fmt_price(info: dict) -> str:
    return str(info.get("当前售价") or "").replace("¥", "").strip() or "?"


def _item_row(it: dict) -> dict:
    info = it.get("商品信息", {})
    ai = it.get("ai_analysis") or {}
    ref = ((it.get("价格参考") or {}).get("本商品价格位置") or {})
    return {
        "crawl": it.get("爬取时间", ""),
        "task": it.get("任务名称", ""),
        "id": str(info.get("商品ID") or ""),
        "title": info.get("商品标题", ""),
        "price": _fmt_price(info),
        "region": info.get("发货地区", ""),
        "published": info.get("发布时间", ""),
        "url": info.get("商品链接", ""),
        "app_url": f"fleamarket://item?id={info.get('商品ID')}" if info.get("商品ID") else "",
        "image": info.get("商品主图链接", ""),
        "seller": (it.get("卖家信息") or {}).get("卖家昵称", ""),
        "credit": (it.get("卖家信息") or {}).get("卖家信用等级", ""),
        "deal_score": ref.get("deal_score"),
        "deal_label": ref.get("deal_label"),
        "reason": ai.get("reason", ""),
        "recommended": bool(ai.get("is_recommended")) if ai.get("is_recommended") is not None else None,
        "matched": ai.get("matched_keywords") or [],
        "source": ai.get("analysis_source", ""),
    }


def _render_md(rows: list[dict], *, since: str, total_seen: int) -> str:
    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    lines = [f"# 闲鱼捡漏速报 {now}", ""]
    if since:
        lines.append(f"> 增量范围：爬取时间晚于 `{since}`；本次新增 {len(rows)} 条（推荐池共 {total_seen} 条）。")
    else:
        lines.append(f"> 全量首报：推荐池共 {total_seen} 条，本次展示 {len(rows)} 条。")
    lines.append("")
    for r in rows:
        score = f" {r['deal_score']}分" if r["deal_score"] is not None else ""
        label = f"（{r['deal_label']}）" if r["deal_label"] else ""
        lines.append(f"## [{r['title']}]({r['url']})")
        lines.append("")
        lines.append(f"- **价格**：¥{r['price']}{score}{label}｜地区：{r['region'] or '-'}｜发布：{r['published'] or '-'}")
        seller_bits = [r["seller"] or "-"]
        if r["credit"]:
            seller_bits.append(r["credit"])
        lines.append(f"- **卖家**：{'，'.join(seller_bits)}")
        if r["reason"]:
            src = "AI" if r["source"] == "ai" else "关键词"
            mark = "✅推荐" if r["recommended"] else ("不推荐" if r["recommended"] is False else "待定")
            lines.append(f"- **判定**：{mark}（{src}）—— {r['reason']}")
        if r["image"]:
            lines.append(f"- ![商品图]({r['image']})")
        lines.append("")
    return "\n".join(lines) + "\n"


def _collect(args: argparse.Namespace) -> tuple[str, list[dict], int]:
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    targets = []
    if args.task_name:
        targets = [t for t in tasks if t["task_name"] == args.task_name]
        if not targets:
            raise SystemExit(f"[xianyu-monitor] 找不到任务 {args.task_name!r}")
    else:
        targets = [t for t in tasks if t.get("enabled")]
    if not targets:
        raise SystemExit("[xianyu-monitor] 没有可汇总的启用任务")

    all_rows: list[dict] = []
    newest_seen = ""
    for t in targets:
        tname, fname = t["task_name"], _result_filename(t)
        since = "" if args.full else _load_watermark(tname)
        items = _fetch_all_items(fname)
        kept = []
        for it in items:
            crawl = it.get("爬取时间", "")
            if since and crawl <= since:
                continue
            if it.get("_effective_hidden"):
                continue
            kept.append(_item_row(it))
        if items:
            newest_seen = max(newest_seen, max(i.get("爬取时间", "") for i in items))
        all_rows.extend(kept)
    all_rows.sort(key=lambda r: (r["recommended"] is True,
                                 r["deal_score"] if r["deal_score"] is not None else -1),
                  reverse=True)
    if getattr(args, "recommended_only", False):
        all_rows = [r for r in all_rows if r["recommended"] is True]
    rows = all_rows if args.full else all_rows[: args.top]
    return _render_md(rows, since="".join(sorted({r["crawl"] for r in rows})[-1:] if rows else []) or "",
                      total_seen=len(all_rows)), all_rows, ("" if args.full else newest_seen)


def cmd_report(args: argparse.Namespace) -> None:
    md, all_rows, newest = _collect(args)
    out = Path(args.output) if args.output else _state_dir() / f"report-{datetime.now(CST):%Y%m%d-%H%M%S}.md"
    out.write_text(md, "utf-8")
    print(f"[xianyu-monitor] 汇总 {len(all_rows)} 条增量，展示前 {min(len(all_rows), args.top) if not args.full else len(all_rows)} 条 → {out}",
          file=sys.stderr)
    # 增量为空时最可疑的就是登录态掉了——先查再报，避免"没货"掩盖"没抓"
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    _print_warnings(_health_warnings([t for t in tasks if t.get("enabled")]), action="report")
    if args.update_watermark and newest and not args.full:
        for tname in {r["task"] for r in all_rows}:
            _save_watermark(tname, newest)
        print(f"[xianyu-monitor] 水位线已更新 → {newest}", file=sys.stderr)
    if args.print:
        sys.stdout.write(md)
    else:
        print(str(out))


def _locate_rss_cli() -> Path:
    env = os.environ.get("RSS_RELAY_SKILL_DIR")
    candidates = ([Path(env) / "scripts/rss_publish.py"] if env else []) + [
        Path("/home/ohyes768/skills/knowledge/rss-relay-publish/scripts/rss_publish.py"),
        Path(__file__).resolve().parents[2] / "knowledge/rss-relay-publish/scripts/rss_publish.py",
        Path.home() / ".hermes/skills/rss-relay-publish/scripts/rss_publish.py",
        Path.home() / ".codex/skills/rss-relay-publish/scripts/rss_publish.py",
        Path.home() / ".agents/skills/rss-relay-publish/scripts/rss_publish.py",
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    raise SystemExit("[xianyu-monitor] 找不到 rss-relay-publish 公共 CLI；安装后设置 RSS_RELAY_SKILL_DIR")


def _ensure_channel(channel: str, *, insecure: bool = False) -> None:
    """频道未登记时先创建（POST /channels），避免正式发布 404。"""
    base = os.environ.get("RSS_RELAY_BASE_URL", "https://web.duomi77.cn:9443/rss/api/rss-relay")
    try:
        req = urllib.request.Request(f"{base}/channels", method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            channels = json.loads(resp.read().decode("utf-8")).get("channels", [])
        if any(c.get("id") == channel for c in channels):
            return
        payload = json.dumps({"id": channel, "title": channel, "description": "闲鱼监控捡漏速报"},
                             ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{base}/channels", data=payload,
                                     headers={"Content-Type": "application/json"}, method="POST")
        ctx = None
        if insecure:
            ctx = ssl._create_unverified_context()  # noqa: SLF001 显式 --insecure 才走
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            created = json.loads(resp.read().decode("utf-8"))
        print(f"[xianyu-monitor] RSS 频道 {channel!r} 不存在，已自动创建: {json.dumps(created, ensure_ascii=False)}",
              file=sys.stderr)
    except Exception as exc:  # 频道预检失败不阻塞发布，交给公共 CLI 报错
        print(f"[xianyu-monitor] 频道 {channel!r} 预检失败（将直接尝试发布）: {exc}", file=sys.stderr)


def cmd_publish(args: argparse.Namespace) -> None:
    _ensure_channel(args.channel, insecure=args.insecure)
    md, all_rows, newest = _collect(args)
    if not all_rows and not args.full:
        print("[xianyu-monitor] 无新增推荐，跳过发布。", file=sys.stderr)
        return
    out = _state_dir() / f"report-{datetime.now(CST):%Y%m%d-%H%M%S}.md"
    out.write_text(md, "utf-8")
    cli = _locate_rss_cli()
    key = args.dedupe_key or f"xianyu:{datetime.now(CST):%Y-%m-%d}"
    cmd_args = [sys.executable, str(cli), "publish", "--file", str(out),
                "--title", args.title, "--channel", args.channel, "--source", "xianyu-monitor",
                "--dedupe-key", key, "--timeout", "30"]
    if args.insecure:
        cmd_args.append("--insecure")
    if args.dry_run:
        cmd_args.append("--dry-run")
    proc = subprocess.run(cmd_args, capture_output=True)
    stdout = proc.stdout.decode("utf-8", "replace")
    try:
        result = json.loads(stdout)
    except ValueError:
        raise SystemExit(f"[xianyu-monitor] RSS CLI 未返回 JSON（exit={proc.returncode}）\n{stdout[:800]}\n{proc.stderr.decode('utf-8', 'replace')[:800]}")
    if args.update_watermark and newest and result.get("status") in ("published", "duplicate"):
        for tname in {r["task"] for r in all_rows}:
            _save_watermark(tname, newest)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    print(f"[xianyu-monitor] Markdown: {out}", file=sys.stderr)


def _result_filename(task: dict) -> str:
    """AI 模式任务的结果文件按关键词命名（划船机_full_data.jsonl），关键词模式按任务名。
    两者探测：先按任务名，404/不存在则回退关键词。"""
    for cand in dict.fromkeys([task["task_name"], task.get("keyword") or task["task_name"]]):
        fname = f"{cand}_full_data.jsonl"
        status, _ = _request("GET", f"/api/results/{urllib.parse.quote(fname)}?page=1&limit=1",
                             timeout=10)
        if status < 400:
            return fname
    return f"{task['task_name']}_full_data.jsonl"


def cmd_show(args: argparse.Namespace) -> None:
    """逛全池：与水位线无关，列出推荐商品（含停用任务），买到/隐藏的默认排除。"""
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    targets = ([t for t in tasks if t["task_name"] == args.task_name] if args.task_name else tasks)
    if args.task_name and not targets:
        raise SystemExit(f"[xianyu-monitor] 找不到任务 {args.task_name!r}")
    rows: list[dict] = []
    for t in targets:
        fname = _result_filename(t)
        for it in _fetch_all_items(fname):
            if it.get("_effective_hidden"):
                continue
            ai = it.get("ai_analysis") or {}
            if args.include_rejected or ai.get("is_recommended"):
                rows.append(_item_row(it))
    if args.keyword:
        rows = [r for r in rows if args.keyword.lower() in r["title"].lower()]
    if args.region:
        rows = [r for r in rows if args.region in (r["region"] or "")]
    if args.max_price:
        rows = [r for r in rows if r["price"].replace(".", "").isdigit() and float(r["price"]) <= args.max_price]
    seen_ids = set()
    deduped = []
    for r in rows:
        if r["id"] and r["id"] in seen_ids:
            continue
        seen_ids.add(r["id"])
        deduped.append(r)
    deduped.sort(key=lambda r: (r["deal_score"] if r["deal_score"] is not None else -1), reverse=True)
    rows = deduped[: args.top]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return
    print(f"共 {len(rows)} 件（按捡漏分排序，排除已买到/隐藏；当前水位线不参与本视图）")
    for r in rows:
        score = f"{r['deal_score']}分" if r["deal_score"] is not None else "-"
        print(f"[{score:^4}] ¥{r['price']:>7}  {r['region'] or '-':<6}  {r['title'][:36]}")
        short = r["url"].split("&referPageArgs")[0] or r["url"]
        print(f"        web: {short[:100]}")
        if r["app_url"]:
            print(f"        app: {r['app_url']}   （手机装了闲鱼时可直接唤起 App）")
        if r["reason"]:
            print(f"        判定: {r['reason'][:80]}")
    if not rows:
        print("（空）")


def cmd_bought(args: argparse.Namespace) -> None:
    """买到/不要了：把商品标记为 hidden，浏览与增量自动排除，但历史保留。"""
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    for t in tasks:
        fname = _result_filename(t)
        items = _fetch_all_items(fname)
        hits = [i for i in items if str((i.get("商品信息") or {}).get("商品ID")) == args.item_id]
        if hits:
            info = hits[0].get("商品信息") or {}
            status, body = _request("PATCH",
                f"/api/results/{urllib.parse.quote(fname)}/items/{args.item_id}/status",
                payload={"status": "hidden"})
            _ok(status, body, f"标记商品 {args.item_id}")
            print(f"[xianyu-monitor] 已标记「{info.get('商品标题', '')[:30]}」为 hidden"
                  f"（任务「{t['task_name']}」），浏览与增量不再展示。", file=sys.stderr)
            return
    raise SystemExit(f"[xianyu-monitor] 在所有任务结果里都没找到商品ID {args.item_id}")


def _collect_wishlist_rows(args_top: int) -> list[dict]:
    """所有许愿（含停用）的推荐池，按商品ID去重。"""
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    rows: list[dict] = []
    for t in tasks:
        fname = _result_filename(t)
        for it in _fetch_all_items(fname):
            if it.get("_effective_hidden"):
                continue
            ai = it.get("ai_analysis") or {}
            if ai.get("is_recommended"):
                r = _item_row(it)
                # 归属到当前遍历的心愿：老心愿删除后，其结果文件由现存同关键词心愿继承
                r["task"] = t["task_name"]
                rows.append(r)
    seen = set()
    deduped = []
    for r in rows:
        if r["id"] and r["id"] in seen:
            continue
        seen.add(r["id"])
        deduped.append(r)
    deduped.sort(key=lambda r: (r["deal_score"] if r["deal_score"] is not None else -1), reverse=True)
    enabled_map = {t["task_name"]: t.get("enabled") for t in tasks}
    for r in deduped:
        r["task_enabled"] = enabled_map.get(r["task"])
    return deduped


def _render_digest(tasks: list[dict], rows: list[dict], top: int) -> str:
    # 2026-11-27：正文不嵌分钟级时间戳。公共 CLI 的回执表按 payload 的 sha256 判重，
    # 正文含时间戳 → 每次重跑 digest 都不同 → 同 dedupe-key 必然 key_conflict（不 POST）。
    # 时刻信息放在标题里，正文保持稳定 → digest 可幂等重推。
    now = datetime.now(CST).strftime("%Y-%m-%d")
    lines = [f"# 许愿池现状 {now}", ""]
    lines.append(f"> 共 {len(tasks)} 个心愿，推荐池展示每个心愿前 {top} 条，按捡漏分排序。")
    for t in tasks:
        state = "✅ 启用" if t.get("enabled") else "⏸ 停用"
        mode = "AI 判定" if t.get("decision_mode") == "ai" else "关键词"
        req = (t.get("description") or "").strip()
        if t.get("decision_mode") == "keyword" and t.get("keyword_rules"):
            req = "关键词命中：" + "、".join(t["keyword_rules"])
        lines.append("")
        lines.append(f"## {t['task_name']}（{state} · {mode} · 每{({'0 21 * * *': '晚 21:00'}.get(t.get('cron') or '', (t.get('cron') or '手动触发')))}）")
        lines.append("")
        lines.append(f"- **要求**：{req or '（未填写）'}")
        price = "~".join([t.get("min_price") or "0", t.get("max_price") or "不限"])
        lines.append(f"- **条件**：价格 {price}｜地区 {t.get('region') or '不限'}")
        wish_rows = [r for r in rows if r["task"] == t["task_name"]]
        if not wish_rows:
            lines.append("- （暂无推荐）")
        for i, r in enumerate(wish_rows[:top], 1):
            score = f"{r['deal_score']}分" if r["deal_score"] is not None else "-"
            mark = "✅" if r.get("task_enabled") else "⏸"
            short = r["url"].split("&referPageArgs")[0] or r["url"]
            lines.append(f"{i}. [{score}] ¥{r['price']} {r['region'] or '-'}｜[{r['title'][:32]}…]({short}) {mark}")
            if r["app_url"]:
                lines.append(f"   - App 打开：{r['app_url']}")
            if r["reason"] and "关键词" not in r["reason"]:
                lines.append(f"   - 判定：{r['reason'][:90]}")
    return "\n".join(lines) + "\n"


def cmd_digest(args: argparse.Namespace) -> None:
    """把许愿池现状（心愿+要求+每个心愿前 N 条推荐）推到 RSS。"""
    tasks = _ok(*_request("GET", "/api/tasks"), action="获取任务列表")
    rows = _collect_wishlist_rows(args.top)
    md = _render_digest(tasks, rows, args.top)
    _print_warnings(_health_warnings(tasks), action="digest")
    out = _state_dir() / f"digest-{datetime.now(CST):%Y%m%d-%H%M%S}.md"
    out.write_text(md, "utf-8")
    if args.print:
        sys.stdout.write(md)
        return
    _ensure_channel(args.channel, insecure=args.insecure)
    cli = _locate_rss_cli()
    key = args.dedupe_key or f"xianyu-digest:{datetime.now(CST):%Y-%m-%d}"
    cmd_args = [sys.executable, str(cli), "publish", "--file", str(out),
                "--title", args.title, "--channel", args.channel, "--source", "xianyu-monitor",
                "--dedupe-key", key, "--timeout", "30"]
    if args.insecure:
        cmd_args.append("--insecure")
    if args.dry_run:
        cmd_args.append("--dry-run")
    proc = subprocess.run(cmd_args, capture_output=True)
    try:
        result = json.loads(proc.stdout.decode("utf-8"))
    except ValueError:
        raise SystemExit(f"[xianyu-monitor] RSS CLI 未返回 JSON: {proc.stdout.decode('utf-8', 'replace')[:400]}")
    print(json.dumps(result, ensure_ascii=False, indent=1))
    print(f"[xianyu-monitor] Markdown: {out}", file=sys.stderr)


def main() -> None:
    p = argparse.ArgumentParser(description="闲鱼捡漏监控（许愿池）")
    sub = p.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("wish", help="新建监控任务")
    w.add_argument("--name", required=True, help="任务名（唯一）")
    w.add_argument("--keyword", required=True)
    w.add_argument("--min-price", default="", help="最低价")
    w.add_argument("--max-price", default="", help="最高价")
    w.add_argument("--region", default="", help='如 "浙江/杭州/全杭州"')
    w.add_argument("--description", default="", help="AI 模式必填：给 AI 的推荐标准描述")
    w.add_argument("--cron", default=None, help="5 段 cron；不填则需手动触发 start")
    w.add_argument("--pages", type=int, default=3)
    w.add_argument("--mode", choices=["ai", "keyword"], default="ai")
    w.add_argument("--rules", default="", help="逗号分隔关键词规则（mode=keyword 时）")
    w.add_argument("--all-sellers", action="store_true", help="不限个人卖家")
    w.add_argument("--no-images", action="store_true", help="不做图片 AI 分析")
    w.add_argument("--free-shipping", action="store_true")
    w.add_argument("--account-strategy", default="auto", choices=["auto", "fixed", "rotate"])
    w.add_argument("--paused", action="store_true", help="创建但停用")
    w.set_defaults(func=cmd_wish)

    l = sub.add_parser("wishes", help="列出全部许愿")
    l.add_argument("--json", action="store_true")
    l.set_defaults(func=cmd_wishes)

    r = sub.add_parser("remove", help="取消许愿（买到后）")
    r.add_argument("--task-id", type=int)
    r.add_argument("--task-name")
    r.add_argument("--pause", action="store_true", help="只停用不删除")
    r.add_argument("--keep-results", action="store_true", help="删除任务但保留结果文件")
    r.add_argument("--yes", action="store_true")
    r.set_defaults(func=cmd_remove)

    s = sub.add_parser("show", help="逛全池：列出推荐商品（与水位线无关）")
    s.add_argument("--task-name", help="只看该任务")
    s.add_argument("--keyword", help="标题包含")
    s.add_argument("--region", help="地区包含，如 滨江/萧山")
    s.add_argument("--max-price", type=float)
    s.add_argument("--top", type=int, default=7)
    s.add_argument("--include-rejected", action="store_true", help="连 AI/关键词否决的也列出")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_show)

    b = sub.add_parser("bought", help="买到/不要了：按商品ID标记 hidden")
    b.add_argument("item_id", help="商品ID（show --json 或结果链接里取）")
    b.set_defaults(func=cmd_bought)

    d = sub.add_parser("digest", help="许愿池现状（心愿+要求+每个心愿Top7）推 RSS")
    d.add_argument("--title", default=None, help="默认「许愿池现状 <日期>」")
    d.add_argument("--channel", default="xianyu")
    d.add_argument("--top", type=int, default=7, help="每个心愿展示前 N 条（默认 7）")
    d.add_argument("--dedupe-key", default=None)
    d.add_argument("--print", action="store_true", help="只生成不推送，stdout 输出 Markdown")
    d.add_argument("--dry-run", action="store_true")
    d.add_argument("--insecure", action="store_true")
    d.set_defaults(func=cmd_digest)

    for name, fn in (("report", cmd_report), ("publish", cmd_publish)):
        c = sub.add_parser(name, help=f"汇总增量结果{'并推 RSS' if name == 'publish' else ''}")
        c.add_argument("--task-name", help="只汇总该任务；默认全部启用任务")
        c.add_argument("--full", action="store_true", help="忽略水位线全量汇总")
        c.add_argument("--top", type=int, default=7, help="展示前 N 条(默认 7)；已按「推荐优先 → 捡漏分」排序")
        c.add_argument("--recommended-only", action="store_true", help="只保留 AI 判定为推荐的商品")
        c.add_argument("--output", help="Markdown 输出路径")
        if name == "report":
            c.add_argument("--print", action="store_true", help="输出 Markdown 到 stdout")
            c.add_argument("--update-watermark", action="store_true")
        else:
            c.add_argument("--title", required=True)
            c.add_argument("--channel", default="xianyu")
            c.add_argument("--dedupe-key", default=None)
            c.add_argument("--dry-run", action="store_true")
            c.add_argument("--insecure", action="store_true")
            c.add_argument("--update-watermark", action="store_true", help="发布确认后推进水位线")
        c.set_defaults(func=fn)

    k = sub.add_parser("check", help="闲鱼登录态健康检查：--passive 纯本地启发式；默认真实触发一次抓取")
    k.add_argument("--task-id", type=int)
    k.add_argument("--task-name")
    k.add_argument("--passive", action="store_true", help="不触发抓取，只按熔断状态/抓取停滞判断")
    k.add_argument("--timeout", type=int, default=420, help="等待单次抓取结束的最长秒数（默认 420）")
    k.add_argument("--poll", type=float, default=10.0, help="轮询运行状态的间隔秒数（默认 10）")
    k.add_argument("--json", action="store_true")
    k.set_defaults(func=cmd_check)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
