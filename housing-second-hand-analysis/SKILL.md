---
name: housing-second-hand-analysis
description: 获取 personal-web「滨江二手房全览」页面的全部数据并生成市场分析报告。Use when the user asks about 滨江/杭州二手房行情、小区房价对比、租售比、街道环比、区域价格走势，or wants a housing market analysis based on their own housing-map collected data; also when asked to extract or analyze 二手房全览 data via the housing-map API. 只要用户问到滨江二手房、具体小区（如玲珑府、彩虹城、东方郡）的价格/租金/成交、或「滨江房价怎么样/哪个小区值得买/现在是不是抄底时机」这类问题，即使没有明确说「分析」或「报告」，也应该触发本 skill。不适用于新房、法拍、非滨江区域或公开行情网站数据。
metadata:
  version: 1.2.0
---

# 滨江二手房全览分析

从 personal-web 的 housing-map 后端读取已采集的滨江二手房数据（透明售房网成交价 + 幸福里租金），按本 skill 的口径生成分析报告。数据是用户自己采集维护的，口径严格（月份不混算、零与缺失区分）；分析时必须沿用这些口径，不得重新解读。

## 运行环境

本 skill 在 **NAS 环境**下运行。寻址顺序自动处理：docker 网络内直连服务名 `housing-map-backend:8096`；宿主机上自动 `docker inspect` 容器 IP 直连（8096 未映射到宿主机）。全部失败时明确报错，不要静默改用臆测数据或公开网站。

首次运行先取数验证连通性：

```bash
python3 scripts/fetch_overview.py --summary
```

## 数据字段（GET /api/second-hand-overview 一次返回全部）

| 区块 | 字段 | 口径要点 |
|---|---|---|
| `rows[]` 142 个小区 | `community_name` `street`（西兴/长河/浦沿/滨盛/待确认） | 滨盛是透明售房网板块分组，非行政街道 |
| | `deal_avg_price` `deal_month` `mom_percent` | 成交均价按自然月；环比只在紧邻两月都有价时才有值 |
| | `price_trend[]` | 该小区历史月度均价序列（每小区不同，几十个月不等） |
| | `deal_count` `counts_captured_at` | 近30日签约套数（滚动窗口，非自然月），0 与缺失不同 |
| | `rent_to_sale_ratio` `rent_sample_count` `rent_captured_at` `rent_stale` | 月租售比 = 成交单价 ÷ 整租月租中位数；`rent_stale=true` 时租金样本超 30 天，数值仅供参考 |
| 派生 | 年租金回报率 = 12 ÷ rent_to_sale_ratio × 100%（页面已展示，毛口径未扣物业费/空置/税费） |
| `streets[]` 4 张卡 | `current`/`previous` 双月对照（avg_price/community_count/deal_count/captured_date）+ `mom_percent` | 街道均价为当月有价小区等权平均；环比只对比两月都有价的小区（固定样本） |
| `region_trend[]` | 按月全区域等权均价 + 参与小区数 | 60 个月历史；早期月份参与少，波动大 |
| `street_trends[]` | 四街道各自月度均价序列 | 33~48 个月 |
| `latest_signings` | `total` `captured_date` | 区域近30日签约之和，截面值非自然月成交 |
| `street_trends[]` | 四街道各自月度均价序列 | 33~48 个月 |

## 数据更新节奏（2026-12-04 起）

housing-map 后端内置调度器自动采集，无需手动触发：
- **每周二 05:30**（Asia/Shanghai）全量刷新全部已收录小区（mode=all，约 6~8 分钟）
- **每周五 05:30** 补齐缺价小区（mode=missing，只刷缺当前价格者）
- 数据新鲜度：周二早晨的数据覆盖到上周；周五补漏缩短「新成交价可见」滞后。报告里如遇「当月参与小区很少」属正常（月中数据未出全）

## 分析流程

1. 取数：运行 `python3 scripts/fetch_overview.py --out <工作目录>/overview.json`，后续分析基于该文件，不重复请求。
2. 分析切片：运行 `python3 scripts/analyze.py <工作目录>/overview.json`，输出数据健康、区域趋势、街道对照、环比榜单、租售比、签约活跃度等全部确定性切片。**报告数字直接引用脚本输出，不要另写临时脚本重算**（口径已在脚本内固化，重算容易引入口径漂移）。
3. 单小区深查：`python3 scripts/analyze.py <工作目录>/overview.json --community <小区名>`，输出当前价/环比/租售比/近12月走势。
4. 跨月环比陷阱（脚本已标注，解读时必须遵守）：环比榜单中的小区若 `deal_month` 不是最新统计月，其环比是与更早月份的**跨月对比**，不是紧邻月涨跌——脚本会把这类项单独列出并标「跨月」，报告中只能作线索，不得写入涨跌结论。
5. 数据健康检查（写进报告开头）：统计月份、各街道参与小区数、有价小区占比、过期租金比例（脚本已输出）。参与数 < 5 的街道当月结论要标注「样本少」。某街道 0 参与时明确说明「本月该街道无新成交价，非零成交」。
6. 分析维度（按用户问题取舍，不必全写）：
   - **区域趋势**：`region_trend` 近 12 个月走势，标注最新月参与小区数；早期月份（2020-2023）波动大只作背景。
   - **街道对比**：用 `streets` 双月数据 + 固定样本环比；参与数悬殊时（如 2 vs 22）提示均值不可直接比较。
   - **小区榜单**：涨幅/跌幅前列（只用紧邻月口径的项）、高/低租售比（过期租金项已被脚本剔除，如需展示须标注「（旧）」）、近30日签约活跃度。
7. 输出 Markdown 报告，结构：`# 滨江二手房分析（YYYY-MM）` → 数据健康 → 核心结论（3-5 条，每条带数字）→ 详细维度 → 口径附注。所有数字注明月份；过期租金标注「（旧）」。
8. 结论措辞：这是收录小区的等权平均参考，不是官方全量网签均价；签约套数是 30 天滚动窗口截面。不要把月度均价差异解读为官方涨跌幅。

## RSS 推送（可选）

报告完成后可推送到 rss-relay 的 `housing` 频道（NAS 内网 hermes 容器 / 宿主机均可）：

```bash
python3 scripts/push_rss.py --report /tmp/housing-report.md
```

幂等：dedupe-key 按日期，同一天重跑返回 duplicate 不会重复发。依赖 `~/.hermes/skills/rss-relay-publish` 公共推送器。

## 报告口径附注模板

```
> 数据来源：透明售房网（成交）+ 幸福里（租金），经 personal-web housing-map 采集清洗。
> 街道/区域均价为收录小区等权平均；环比为固定样本口径；签约套数为近30日滚动窗口的采集截面。
> 租售比标注（旧）= 租金样本超 30 天时效。数据截至 {latest captured_date}。
```
