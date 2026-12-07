#!/usr/bin/env python3
"""task-web deliver：52 worker 兜底结果推钉钉。

由 task-web 后端（NAS 容器内）在 52 回传成功后调用，环境变量注入：
  TASKWEB_FINAL_RESPONSE  worker 摘要（pi 结构化输出的 final_response）
  TASKWEB_ARTIFACTS       产物存档路径（容器内路径，换行分隔）
摘要为空时回退读第一个产物文件的「中文摘要」段落。webhook 从本 skill
目录 .env 的 NATGEO_DINGTALK_WEBHOOK 读取，经公共 dingtalk-push CLI 投递。
"""
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_env_file = HERE.parent / ".env"
if _env_file.exists():
    for line in _env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("NATGEO_DINGTALK_WEBHOOK="):
            os.environ.setdefault("NATGEO_DINGTALK_WEBHOOK", line.split("=", 1)[1])

from natgeo_daily import push_to_dingtalk  # noqa: E402

msg = (os.environ.get("TASKWEB_FINAL_RESPONSE") or "").strip()
if not msg:
    for path in (os.environ.get("TASKWEB_ARTIFACTS") or "").splitlines():
        p = pathlib.Path(path.strip())
        if p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
            head = "\n".join(text.splitlines()[:40])
            msg = f"（52 兜底产物摘要）\n\n{head}"
            break
if not msg:
    print("[deliver] 无 TASKWEB_FINAL_RESPONSE 且无产物，跳过推送")
    sys.exit(0)

status = push_to_dingtalk(f"**国家地理每日一图 · 52 兜底**\n\n{msg}")
print(f"[deliver] dingtalk push: {status}")
sys.exit(0 if status in ("sent", "duplicate") else 1)
