---
name: gold-price-brief
description: 黄金走势每日研判播报 skill。每日取国内金价/伦敦金/SPDR 持仓/美联储利率预期/RSI 实时数据，生成走势研判（钉钉推送由 task-web deliver 统一投递）。由 task-web 定时触发；数据获取失败时明确失败不推送。不适用于实盘下单或杠杆交易建议。
---

## 无人值守执行要点（task-web fallback / agent 非交互）

入口只有两条命令，取数在前、推送在后，中间由你（agent）写研判：

```bash
python3 <skill-dir>/scripts/gold_price_push.py fetch > <工作目录>/gold-data-<时间戳>.json   # 取数
PUSH_MODE=1 python3 <skill-dir>/scripts/gold_price_push.py push <数据JSON> <研判md>         # 推送
```

- 取数失败即整体失败，不推送、不做分析
- 其余细节见下文「流程」「配置」

# 黄金走势研判播报

数据一律来自取数脚本实时返回，禁止凭模型记忆回答价格类事实；缺失字段保留"资料不足"，不估算、不切换数据源。默认中文输出，注明数据时间（Asia/Shanghai）。结论仅供研究参考。

> 运行环境：python3 + pandas + numpy + requests + openpyxl（均为预装依赖）。`openpyxl` 是 pandas 读写 SSGA 的 `.xlsx` 净值/持仓文件的引擎，缺失时取数直接失败，不要在运行时临时安装。

Canonical source：本包。

## 流程

1. **取数**（失败即中止，不推送、不做分析）：

```bash
python3 <skill-dir>/scripts/gold_price_push.py fetch > /tmp/gold-data-$(date +%Y%m%d-%H%M).json
```

检查退出码为 0 且 JSON 非空；非 0 时直接以失败结束并说明 stderr 内容。

2. **研判**：读取该 JSON，基于以下事实生成研判（事实部分照抄 JSON 数值，带单位与日期）：
   - 当前金价（元/克）、五日/区间涨跌、MA5/MA20 位置关系
   - RSI(14) 三个口径（gold_rsi_14 / simple_rsi_14 / ali_rsi_14）
   - SPDR 持仓及近一日变动（吨）
   - 美联储利率预期（各会议 hold/hike 分布与方向变化）
   - 结论段：偏多/偏空/震荡 判断 + 一句话理由；风险提示一句。不编造 JSON 之外的事实。

3. **落盘**：研判 Markdown 写入 `/tmp/gold-analysis-<同批次时间戳>.md`。

4. **组装消息 sidecar**（**不推送**；2026-12-07 起推送由 task-web deliver 统一投递）：

```bash
python3 <skill-dir>/scripts/gold_price_push.py compose <数据JSON路径> <研判md路径>
```

检查退出码 0 且 stderr 出现「推送正文已保存」；sidecar 固定写在 `<skill>/data/gold_msg_YYYYMMDD.md`，task-web deliver 的 `payload_from_path` 读它投递钉钉。脚本没有推送环节，不要尝试自行发送或重试推送；推送结果看 task-web run 记录的 `delivery_status`。

## 配置

`<skill>/.env` 只放取数相关变量（已被 gitignore 排除）：

| 变量 | 说明 |
|---|---|
| `ALI_API_CODE` | 阿里云行情 API code |
| `GOLD_FED_CACHE_PATH` | 金十利率预期缓存位置，默认 `<skill>/data/gold_fed_expectations.json` |

钉钉 webhook 是推送凭据，2026-12-07 起集中在 task-web 调度环境：`TASKWEB_DELIVER_GOLD_DINGTALK_WEBHOOK`（群机器人安全设置「自定义关键词：黄金」，勿加签；`TASKWEB_DELIVER_GOLD_DINGTALK_KEYWORD` 可覆盖，缺省 channel 名 `gold`）。task-web 侧经公共 `dingtalk-push` CLI 发送：回执去重（同内容 → duplicate 跳过）、unknown 不盲重、token 不落日志；同日重写研判属新内容，正常发送。

## 边界

- 不得修改本 SKILL.md，不得改动调用方调度配置；研判正文由模型生成，脚本不改写。
- 输出摘要：最终回复只写研判要点两三句，不要粘贴全文。
- 金十利率预期的口径、缓存与降级规则见 [references/gold-fed-expectations.md](references/gold-fed-expectations.md)；离线排版样例见 [references/preview-sample.md](references/preview-sample.md)。
- 调度：由 task-web（hermes_trigger → Runs API）统一触发；本 skill 不自带 cron。
