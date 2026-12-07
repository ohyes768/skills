# natgeo-daily 国家地理每日一图

每日抓取 National Geographic Photo of the Day。**2026-12-07 起脚本不负责钉钉推送，也不再内置 DeepSeek 翻译**：推送统一由 task-web 内置 deliver（channel=`natgeo`）投递；翻译由调用方模型（Hermes / 52 pi）完成，经 `--translated` 写入产物。

## 工作流程

1. 先读取当日 og:description，翻译成优美的中文，然后运行：

```bash
python3 /home/ohyes768/skills/photo/natgeo-daily/scripts/natgeo_daily.py --translated "<中文描述译文>"
```

   产物（skill `data/` 目录）：
   - `natgeo_photo_YYYYMMDD.json` 结构化数据（含 `translated_description`）；
   - `natgeo_msg_YYYYMMDD.md` 钉钉 markdown 消息正文（sidecar，task-web deliver 的 `payload_from_path` 读它投递）。

   若没带 `--translated`：脚本退出后把 sidecar 里的英文描述段替换为你的中文译文（不要为翻译重跑抓取）。

2. 向调用方汇报：标题 / 摄影师 / 中文摘要一句。推送结果看 task-web run 记录的 `delivery_status`，不在本 skill 职责内。
3. 脚本退出码：0=抓取落盘成功；2=当日照片提取失败；4=其他异常。非 0 时原样转述 stderr。脚本没有推送环节，失败不要自行重试推送。

## 说明

- 翻译：由你（调用方模型）完成，经 `--translated` 参数落盘；`DEEPSEEK_API_KEY` 已退役，脚本不再读取。
- 钉钉推送：task-web 侧统一走**公共 dingtalk-push CLI**（`personal-tools/dingtalk-push`），回执与去重由 CLI 负责（同内容 → `duplicate` 跳过；超时/5xx → `unknown` 不盲重）。webhook 集中在 task-web 调度环境：`TASKWEB_DELIVER_NATGEO_DINGTALK_WEBHOOK`（关键词缺省即 `natgeo` 对应的「国家地理」，可用 `TASKWEB_DELIVER_NATGEO_DINGTALK_KEYWORD` 覆盖）。
- 52 兜底路径（`fallback: worker52`）：脚本副本在 52 的 `/data/skills` 执行，sidecar 落在 52 本地；task-web 侧读不到时 deliver 自动回退用 run 的 `final_response` 组消息（不推图片，仅文字摘要）。
- 摄影师提取三处来源（优先级从高到低）：og:description 正文里的 `Photograph by X` / `photographer X` → 独立图注 `span.RichText Caption__Credit` → 主图 JSON 的 `crdt` 字段。图注里的机构名（`National Geographic Pristine Seas`、`National Geographic`）会剔除，短资质后缀（`MoCP`）保留；姓名里的小写粒子词（`de`/`van`/`von`/`der`…）不截断（`Robin de Puy`、`Vincent van Gogh`）。
- 调度：由 task-web（personal-web）统一触发；本 skill 不自带 cron。

## 测试

```bash
cd /home/ohyes768/skills/photo/natgeo-daily && python3 -m unittest discover -s tests
```

纯 stdlib unittest（无 pytest 依赖），覆盖摄影师提取（含图注/JSON 兜底）与落盘契约（JSON + 消息 sidecar）。
