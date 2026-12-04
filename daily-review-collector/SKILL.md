---
name: daily-review-collector
description: 采集 NAS 本机 DSH 会话/task board/git commit 为结构化记录并上送到 daily-review 后端 ingest API，支持 --days N 回填。Use when user wants 回顾最近几天做了什么、回填 daily-review 数据、同步 NAS DSH 工作记录、生成采集汇总。不用于读取会话原文展示——只上送结构化摘要，原文不出本机。
---

# daily-review-collector：NAS 本机 DSH 采集上送

> **生产调度已迁移（2026-12-04）**：task-web 日常采集现由 `daily-review-collect` 任务执行——stock-info 镜像跑 `stock-info-dingding/daily_review_collect.py --days 3`（每 4 小时，替代原后端自采 `daily-review-sync`）。**本 skill 保留作为手动回填/调试工具**，口径与生产脚本一致（按活跃日拆分）。

把 `~/.dsh`（本机即 NAS）的会话、task board ledger、各仓库 git commit 解析为**结构化摘要记录**，批量 POST 到 daily-review 后端 `/api/review/ingest/records`，按 `UNIQUE(machine,kind,external_id)` 幂等，可重复执行。

## 执行

```bash
python3 ~/.skills/daily-review-collector/scripts/collect_nas.py --days 7
```

依赖：系统 python3.12 自带 `zstandard`、`httpx`，无需安装。

## 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--days` | `7` | 回填最近 N 天（按会话起始时间 / commit 时间过滤） |
| `--dsh-dir` | `~/.dsh` | DSH 数据根目录（只读） |
| `--repos` | `~/personal-web` | 逗号分隔的 git 仓库路径，逐个只读 `git log --since` 采 commit |
| `--api-base` | `https://web.duomi77.cn:9443` | daily-review 后端地址 |
| `--token` | env `DAILY_REVIEW_INGEST_TOKEN` | ingest 鉴权 token（X-Ingest-Token） |
| `--output` | 打印 | 汇总 JSON 输出路径；不传则打印到 stdout |

## 产出记录口径

- `kind=session`：每会话一条。project = 会话桶名剥首尾 `--` 并剥 `home-<user>-` 前缀（如 `--home-ohyes768-personal-web--` → `personal-web`）；external_id = 会话 uuid；title 来自 `session/title` 事件；summary_text = 用户诉求要点 + tool/assistant 活动计数归纳，**不含原文**；时间取 `session.createdAt` 与最后事件 `time`。
- `kind=task_board`：`task-board/ledger-v2.json` 一次 open 整读一条；external_id = 内容 sha256 前 16 位 + 日期。
- `kind=git_commit`：external_id = `<repo短名>:<hash>`。

## 安全红线（必须遵守）

1. **只读 `~/.dsh`**：解析器绝不写挂载/数据目录。
2. **勿动**：`*.lock`、`*.json.dpapi`、`.credentials.yaml`、`profiles\`（运行中进程持有）、synapse `.bak/.corrupt`。ledger 一次 open 整读，绝不增量读、绝不写。
3. **会话原文不出本机**：只上送结构化摘要；凭据不入库、不入日志。
4. 解析失败的单文件跳过并计入 `errors`，不中断整体；上送失败可整跑重试（幂等）。

## 幂等与重试

同一会话/commit/ledger 快照重复采集会被后端按唯一约束计为 skipped。上送失败（网络/后端不可用）直接重跑本脚本即可，已入库记录不会重复。
