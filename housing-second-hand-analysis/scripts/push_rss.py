#!/usr/bin/env python3
"""把滨江二手房分析报告推送到 RSS 中转服务。

按 ~/.hermes/skills/rss-relay-publish 的公共约定投递（幂等、TLS 校验、状态判定）：
  dedupe-key 用业务时区日期，同一天重跑只返回 duplicate，不会重复发。
  channel 固定 housing；频道不存在会自动注册一次（409 视为已存在）。

用法：
    python3 push_rss.py --report /tmp/housing-report.md        # 推送已有 Markdown
    python3 push_rss.py --title "自定义标题" --report x.md     # 覆盖默认标题
    python3 push_rss.py --dry-run --report x.md                # 只预览不发送
"""
import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PUBLISH = Path.home() / ".hermes/skills/rss-relay-publish/scripts/rss_publish.py"
if Path("/hermes-home").exists():
    DEFAULT_STATE = Path("/hermes-home/.rss-state")
else:
    DEFAULT_STATE = Path.home() / ".hermes" / ".rss-state"
BASE_URL = "https://web.duomi77.cn:9443/rss/api/rss-relay"
CHANNEL = "housing"
CHANNEL_TITLE = "滨江二手房"
CHANNEL_DESC = "滨江二手房全览市场分析（透明售房网成交 + 幸福里租金，自采口径）"
SOURCE = "housing-second-hand-analysis"


def ensure_channel() -> None:
    import json
    import urllib.error
    import urllib.request
    url = f"{BASE_URL}/channels"
    body = json.dumps({"id": CHANNEL, "title": CHANNEL_TITLE, "description": CHANNEL_DESC}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(f"频道 {CHANNEL} 已创建 (HTTP {r.status})")
    except urllib.error.HTTPError as e:
        if e.code == 409:
            print(f"频道 {CHANNEL} 已存在")
        else:
            print(f"注册频道失败 HTTP {e.code}（继续尝试发布）: {e.read()[:200]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, help="报告 Markdown 文件路径")
    parser.add_argument("--title", help="覆盖默认标题（默认：滨江二手房分析（YYYY-MM-DD））")
    parser.add_argument("--date", help="dedupe-key 日期（默认今天，Asia/Shanghai）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    report = Path(args.report)
    if not report.is_file():
        sys.exit(f"错误: 报告文件不存在: {report}")

    tz = ZoneInfo("Asia/Shanghai")
    date = args.date or datetime.now(tz).strftime("%Y-%m-%d")
    title = args.title or f"滨江二手房分析（{date}）"

    ensure_channel()
    cmd = [sys.executable, "-u", str(PUBLISH), "publish",
           "--file", str(report), "--title", title,
           "--channel", CHANNEL, "--source", SOURCE,
           "--dedupe-key", f"housing-analysis-{date}"]
    if Path("/hermes-home").exists():
        cmd += ["--state-dir", str(DEFAULT_STATE)]
    if args.dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(cmd)
    sys.exit(proc.returncode)


if __name__ == "__main__":
    main()
