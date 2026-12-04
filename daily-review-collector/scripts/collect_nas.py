#!/usr/bin/env python3
"""daily-review-collector：采集 NAS 本机 DSH 会话/task board/git commit 为结构化记录并上送。

自包含单文件（不 import 仓库代码），与 backend/daily-review/src/parser/ 同口径。
只读 ~/.dsh；绝不写数据目录；会话原文不出本机，只上送结构化摘要。
依赖：系统 python3.12 自带 zstandard、httpx。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import zstandard

MAX_POINTS = 8
POINT_MAX_CHARS = 120

# 与 backend/daily-review/src/parser/session.py 同口径：过滤注入的系统内容
_NOISE_MARKS = (
    "<system-reminder>", "<available_skills>", "<hindsight_", "[open-model state",
    "current runtime context", "snapshot supersedes", "workspace instructions",
    "agent teams is available", "browser time zone", "time sampled",
    "progress_update", "state anchor", "dsh file policy", "rule: follow goal",
    "files:", "instructions from:", "trellis", "current working directory",
    "approval prompts", "team lead and all", "elapsed since the preceding",
    "see the browser console", "<tool", "<available-skills>",
)




def _is_noise_line(line: str) -> bool:
    low = line.lower()
    return any(m in low for m in _NOISE_MARKS)


def _sanitize(body: str) -> str:
    """只保留真实诉求：注入的系统块跟在用户文本后面，遇到第一条噪音行即截断；
    截断前的行再过一遍噪音标记兜底。"""
    kept: list[str] = []
    for ln in body.splitlines():
        t = ln.strip()
        if not t:
            continue
        if _is_noise_line(t):
            break
        kept.append(t)
    return " ".join(kept).strip()
BATCH_SIZE = 200


# ---------- 时间工具 ----------


def ms_to_iso(ms: str | int | None) -> str:
    """DSH 事件 time / session.createdAt：epoch 毫秒字符串 → ISO UTC。"""
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return ""


def iso_to_date(s: str) -> str:
    return s[:10] if s else ""


# ---------- 解析口径（与 backend/daily-review/src/parser 一致） ----------


def bucket_to_project(bucket: str) -> str:
    """`--home-ohyes768-personal-web--` → personal-web（项目名可含连字符）。"""
    name = bucket.strip("-")
    parts = name.split("-")
    if len(parts) > 2 and parts[0] == "home":
        return "-".join(parts[2:])
    return name


def extract_text(data: dict) -> str:
    """宽容提取 message content 文本。"""
    msg = data.get("message")
    if isinstance(msg, dict):
        content = msg.get("content")
    else:
        content = data.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("text")
        )
    return ""


def parse_session_file(path: Path, since_date: str) -> list[dict]:
    """流式解析 session.v4.jsonl.zstd → 按活跃日（UTC）拆分的多条 session 记录。

    一个会话跨多天活跃时，每天输出一条（external_id 带 `:<UTC日期>` 后缀，
    服务端幂等去重仍兼容）；统计口径（用户要点/工具/输出量）按天归桶。
    早于 since_date 的活跃日丢弃；无时间戳时回退 mtime 单条。
    损坏或窗口内无活跃日返回 []。
    """
    bucket = path.parent.parent.name
    session_id = path.parent.name

    class _Day:
        __slots__ = ("started_ms", "ended_ms", "user_points", "tool_names", "assistant_chars", "assistant_events")

        def __init__(self):
            self.started_ms = ""
            self.ended_ms = ""
            self.user_points: list[str] = []
            self.tool_names: list[str] = []
            self.assistant_chars = 0
            self.assistant_events = 0

    days: dict[str, _Day] = {}
    session_created_ms = ""
    title = ""

    try:
        with open(path, "rb") as raw:
            with zstandard.ZstdDecompressor().stream_reader(raw) as reader:
                text = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
                for line in text:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    et = str(obj.get("type") or "")
                    t = obj.get("time")
                    if et == "session":
                        created = obj.get("createdAt", "")
                        if created and not session_created_ms:
                            session_created_ms = str(created)
                    if not (isinstance(t, str) and t):
                        if et != "session":
                            continue  # 无时间戳的杂项事件：不归日
                        t = session_created_ms
                    day_key = str(ms_to_iso(t) or "")[:10]
                    if not day_key:
                        continue
                    day = days.setdefault(day_key, _Day())
                    if not day.started_ms:
                        day.started_ms = str(t)
                    day.ended_ms = str(t)
                    data = obj.get("data")
                    data = data if isinstance(data, dict) else {}

                    if et == "session/title":
                        if not title:
                            title = str(data.get("title") or "")[:120]
                    elif et == "user/message":
                        body = extract_text(data).strip()
                        body = _sanitize(body)
                        if body and len(day.user_points) < MAX_POINTS:
                            day.user_points.append(body[:POINT_MAX_CHARS])
                    elif et == "assistant/message":
                        day.assistant_chars += len(extract_text(data))
                        day.assistant_events += 1
                    elif et == "tool/call":
                        day.tool_names.append(str(data.get("name") or "unknown"))
    except (OSError, zstandard.ZstdError, ValueError):
        return []

    # 无任何带时间事件：回退 mtime 单条
    if not days:
        mt = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        days[mt[:10]] = None  # 占位，下面统一处理

    records: list[dict] = []
    for day_key in sorted(days):
        if day_key < since_date:
            continue  # 早于回填窗口的活跃日
        day = days.get(day_key)
        if day is None:
            started_at = ended_at = datetime.fromtimestamp(
                path.stat().st_mtime, tz=timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            user_points: list[str] = []
            tool_counts: dict[str, int] = {}
            assistant_chars = assistant_events = 0
        else:
            started_at = ms_to_iso(day.started_ms) or ""
            ended_at = ms_to_iso(day.ended_ms) or started_at
            user_points = day.user_points
            assistant_chars = day.assistant_chars
            assistant_events = day.assistant_events
            tool_counts: dict[str, int] = {}
            for n in day.tool_names:
                tool_counts[n] = tool_counts.get(n, 0) + 1
        if not title:
            title = f"会话 {session_id[:8]}"
        top_tools = ", ".join(f"{k}x{v}" for k, v in sorted(tool_counts.items(), key=lambda x: -x[1])[:5])
        points = [f"- {p}" for p in user_points] or ["-（会话内无用户消息要点）"]
        summary_text = "\n".join(
            [f"做了什么要点（来自用户消息，共 {len(user_points)} 条）：", *points,
             f"assistant 输出 {assistant_events} 次约 {assistant_chars} 字；tool 调用 {sum(tool_counts.values())} 次（{top_tools or '无'}）。"]
        )
        records.append({
            "machine": "nas",
            "kind": "session",
            "project": bucket_to_project(bucket),
            "external_id": f"{session_id}:{day_key}",
            "session_id": session_id,
            "title": title,
            "summary_text": summary_text,
            "started_at": started_at,
            "ended_at": ended_at,
            "payload": {
                "bucket": bucket,
                "tool_counts": tool_counts,
                "assistant_chars": assistant_chars,
                "user_point_count": len(user_points),
                "active_date": day_key,
            },
            "ingested_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return records


def parse_ledger(path: Path) -> dict | None:
    """一次 open 整读 ledger-v2.json → 一条 task_board 记录。"""
    try:
        with open(path, "rb") as f:
            raw = f.read()  # 一次整读：ledger 可能被运行中的 Host 随时写
    except OSError:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None

    sha16 = hashlib.sha256(raw).hexdigest()[:16]
    cards: list[dict] = []
    for key in ("tasks", "cards", "items"):
        v = data.get(key)
        if isinstance(v, list):
            cards = [c for c in v if isinstance(c, dict)]
            break
    status_counts: dict[str, int] = {}
    for c in cards:
        st = str(c.get("status") or c.get("column") or "unknown").lower()
        status_counts[st] = status_counts.get(st, 0) + 1

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    mtime_iso = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    titles = [str(c.get("title") or c.get("subject") or "")[:80] for c in cards[:10]]
    summary_text = "\n".join(
        [f"任务板共 {len(cards)} 张卡片，状态分布：{json.dumps(status_counts, ensure_ascii=False)}"]
        + [f"- {t}" for t in titles if t]
    )
    return {
        "machine": "nas",
        "kind": "task_board",
        "project": "task-board",
        "external_id": f"{sha16}:{today}",
        "session_id": "",
        "title": f"任务板快照 {today}",
        "summary_text": summary_text,
        "started_at": mtime_iso,
        "ended_at": mtime_iso,
        "payload": {"card_count": len(cards), "status_counts": status_counts, "content_sha16": sha16},
        "ingested_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def parse_git_commits(repo: Path, since: str) -> list[dict]:
    """只读 `git log --since` → git_commit 记录列表。"""
    fmt = "%H%x1f%aI%x1f%s%x1e"
    cmd = ["git", "-C", str(repo), "log", f"--since={since}", "--pretty=format:" + fmt]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    short = repo.name
    records = []
    for chunk in out.split("\x1e"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split("\x1f")
        if len(parts) < 3:
            continue
        sha, committed_at, subject = parts
        records.append({
            "machine": "nas",
            "kind": "git_commit",
            "project": short,
            "external_id": f"{short}:{sha}",
            "session_id": "",
            "title": subject[:120],
            "summary_text": f"{subject}（{short}）",
            "started_at": committed_at,
            "ended_at": committed_at,
            "payload": {"sha": sha, "repo": str(repo)},
            "ingested_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return records


# ---------- 采集与上送 ----------


def collect(args) -> dict:
    dsh = Path(args.dsh_dir).expanduser().resolve()
    since_dt = datetime.now(timezone.utc) - timedelta(days=args.days)
    since_date = since_dt.strftime("%Y-%m-%d")
    records: list[dict] = []
    errors: list[str] = []

    sessions_root = dsh / "sessions"
    if sessions_root.is_dir():
        for f in sorted(sessions_root.glob("*/*/session.v4.jsonl.zstd")):
            try:
                mtime_date = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
                if mtime_date < since_date:
                    continue  # mtime 预过滤，避免逐个解压旧文件
                recs = parse_session_file(f, since_date)
                if recs:
                    records.extend(recs)
            except OSError as e:
                errors.append(f"session stat failed: {f.relative_to(dsh)}: {e}")
    else:
        errors.append(f"sessions dir not found: {sessions_root}")

    ledger = dsh / "task-board" / "ledger-v2.json"
    if ledger.is_file():
        rec = parse_ledger(ledger)
        if rec is not None:
            records.append(rec)
        else:
            errors.append("ledger-v2.json parse failed")

    for repo_str in args.repos.split(","):
        repo = Path(repo_str.strip()).expanduser().resolve()
        if not repo.is_dir():
            errors.append(f"repo not found: {repo}")
            continue
        records.extend(parse_git_commits(repo, since_dt.strftime("%Y-%m-%dT%H:%M:%S")))

    # 上送：分批 ≤200，幂等可重跑
    inserted = skipped = 0
    send_error = ""
    if not args.dry_run:
        headers = {"X-Ingest-Token": args.token, "Content-Type": "application/json"}
        for i in range(0, len(records), BATCH_SIZE):
            batch = records[i:i + BATCH_SIZE]
            try:
                resp = httpx.post(
                    f"{args.api_base.rstrip('/')}/api/review/ingest/records",
                    json={"records": batch}, headers=headers, timeout=60,
                )
                resp.raise_for_status()
                data = resp.json()
                inserted += data.get("inserted", 0)
                skipped += data.get("skipped", 0)
            except Exception as e:  # 网络/后端失败：幂等可整跑重试
                send_error = f"batch {i // BATCH_SIZE} send failed: {e}"
                errors.append(send_error)
                break

    return {
        "window_days": args.days,
        "records_collected": len(records),
        "by_kind": {
            k: sum(1 for r in records if r["kind"] == k)
            for k in ("session", "task_board", "git_commit")
        },
        "inserted": inserted,
        "skipped": skipped,
        "errors": errors,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="NAS 本机 DSH 采集上送 daily-review")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dsh-dir", default=os.path.expanduser("~/.dsh"))
    ap.add_argument("--repos", default=os.path.expanduser("~/personal-web"))
    ap.add_argument("--api-base", default="https://web.duomi77.cn:9443")
    ap.add_argument("--token", default=os.environ.get("DAILY_REVIEW_INGEST_TOKEN", ""))
    ap.add_argument("--output", default="")
    ap.add_argument("--dry-run", action="store_true", help="只解析不上送")
    args = ap.parse_args()

    result = collect(args)
    out = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
        print(f"written: {args.output}")
    print(out)
    if result["errors"] and not args.dry_run and result["inserted"] == 0 and result["skipped"] == 0:
        print("\n提示：上送全部失败，请检查后端地址与 token；采集幂等，修正后直接重跑本脚本。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
