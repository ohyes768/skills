#!/usr/bin/env python3
"""macro 报告看板推送助手（task-web deliver shell 步专用，2026-12-12）。

与 a-share/bond skill 的 publish_report.py 第二段（/api/macro/reports/upload
追加看板推送）同一接口，但只做看板这一段——RSS 由 task-web deliver rss 步
负责，这里不碰 RSS。token 读 finance-macro/.env 的 MACRO_SIGNAL_UPLOAD_TOKEN，
不出 NAS。看板侧按标题幂等（duplicate 正常返回 0）。

用法：
    python3 macro_board_push.py <report.md 路径> [--source my-bot] [--title 覆盖标题]

不带路径参数时，从 TASKWEB_ARTIFACTS（task-web deliver shell 注入的回传产物
路径列表，换行分隔）里找 report.md。找不到文件 → exit 0（视同无事可做，
如 52 兜底未回传）；推送网络失败 → exit 1（deliver 记 failed，不影响 run 终态）。
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
from pathlib import Path
from urllib.request import Request, urlopen

ENDPOINT = "https://web.duomi77.cn:9443/api/macro/reports/upload"
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_token() -> str:
    if not ENV_FILE.is_file():
        return ""
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("MACRO_SIGNAL_UPLOAD_TOKEN="):
            return line.split("=", 1)[1].strip()
    return ""


def find_report(argv_path: str | None) -> Path | None:
    if argv_path:
        p = Path(argv_path)
        return p if p.is_file() else None
    for raw in (os.environ.get("TASKWEB_ARTIFACTS") or "").splitlines():
        p = Path(raw.strip())
        if p.name == "report.md" and p.is_file():
            return p
    return None


def title_of(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    raise SystemExit("报告缺少一级标题，无法确定看板标题")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("markdown", nargs="?", default=None)
    parser.add_argument("--title", default="", help="覆盖标题（默认取报告首个一级标题）")
    parser.add_argument("--source", default="my-bot")
    args = parser.parse_args()

    report = find_report(args.markdown)
    if report is None:
        print(json.dumps({"board_push": "skipped_no_report"}, ensure_ascii=False))
        return 0
    token = load_token()
    if not token:
        print(json.dumps({"board_push": "skipped_no_token"}, ensure_ascii=False))
        return 0
    content = report.read_text(encoding="utf-8")
    title = args.title.strip() or title_of(content)
    payload = json.dumps(
        {"title": title, "content": content, "url": "", "source": args.source},
        ensure_ascii=False,
    ).encode("utf-8")
    req = Request(
        ENDPOINT,
        data=payload,
        headers={"Content-Type": "application/json", "X-Upload-Token": token},
        method="POST",
    )
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # 自签证书，与其余 skill 脚本 --insecure 同口径
    try:
        with urlopen(req, timeout=20, context=ctx) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - deliver 只看退出码
        print(json.dumps({"board_push": f"failed: {exc}"}, ensure_ascii=False))
        return 1
    data = body.get("data") or {}
    status = "duplicate" if data.get("duplicate") else "ok"
    print(json.dumps({"board_push": status, "title": title}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
