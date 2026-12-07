"""
黄金走势播报（task-web 统一调度版）

Canonical source: skills/investment-analysis/gold-price-brief。

2026-12-07 统一推送改造：本脚本**不再推送钉钉**，与 natgeo-daily 同构——
  - fetch:   取黄金数据，JSON 输出 stdout（供 agent/Hermes 读取）
  - compose: 读 数据JSON + 研判markdown → 组装最终消息 → 落盘
             data/gold_msg_YYYYMMDD.md（sidecar）
推送由 task-web 内置 deliver（channel=gold，notify.py + 公共 dingtalk-push
CLI）在 run 成功后统一投递；webhook 集中在 task-web 调度环境
（TASKWEB_DELIVER_GOLD_DINGTALK_WEBHOOK / _DINGTALK_KEYWORD）。回执去重
与 unknown 不盲重语义由公共 CLI 负责。
"""

import sys
import os
import json
import argparse
from datetime import datetime
from pathlib import Path

# 自动加载 .env 文件（fetch 取数需要的 ALI_API_CODE 等）
_dotenv_path = Path(__file__).resolve().parents[1] / ".env"
if _dotenv_path.exists():
    with open(_dotenv_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())

# 添加本目录到路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gold import get_merged_gold_data
from gold.formatter import build_gold_markdown


def cmd_fetch() -> int:
    """取黄金数据，JSON 输出 stdout。失败退出码 1（不再吞错返回 0）。"""
    try:
        gold_data = get_merged_gold_data()
    except Exception as e:
        print(f"获取数据失败: {e}", file=sys.stderr)
        return 1
    print(json.dumps(gold_data, ensure_ascii=False, default=str))
    return 0


def cmd_compose(json_file: str, analysis_file: str) -> int:
    """读 数据JSON + 研判markdown，组装最终消息落盘 sidecar（不推送）。"""
    try:
        gold_data = json.loads(Path(json_file).read_text(encoding="utf-8"))
        analysis = Path(analysis_file).read_text(encoding="utf-8").strip()
    except Exception as e:
        print(f"输入读取失败: {e}", file=sys.stderr)
        return 1
    if not analysis:
        print("分析文本为空，拒绝组装", file=sys.stderr)
        return 1
    markdown_content = build_gold_markdown(gold_data, analysis)
    data_dir = Path(__file__).resolve().parents[1] / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    sidecar = data_dir / f"gold_msg_{datetime.now().strftime('%Y%m%d')}.md"
    sidecar.write_text(markdown_content, encoding="utf-8")
    print(markdown_content)
    print(f">>> 推送正文已保存: {sidecar}（钉钉推送由 task-web deliver 统一投递）",
          file=sys.stderr)
    return 0


def main():
    parser = argparse.ArgumentParser(description="黄金走势播报（fetch/compose 子命令）")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("fetch", help="取黄金数据，JSON 输出 stdout")
    p_compose = sub.add_parser(
        "compose", help="读 数据JSON+研判markdown 组装消息落盘 data/gold_msg_*.md（不推送）")
    p_compose.add_argument("json_file")
    p_compose.add_argument("analysis_file")
    args = parser.parse_args()

    if args.cmd == "fetch":
        sys.exit(cmd_fetch())
    if args.cmd == "compose":
        sys.exit(cmd_compose(args.json_file, args.analysis_file))
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
