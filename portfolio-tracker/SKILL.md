---
name: portfolio-tracker
description: 个人理财产品持仓管理。Use when user wants 查看当前持仓收益、买入新理财记账、赎回到期理财、到期提醒、持仓产品净值更新。数据源为各管理人官网接口（兴银/信银/光大/杭银/招银），自动拉最新净值计算收益率/年化/回撤/Sharpe。
---

# 个人理财产品持仓管理

**一句话：买入记账 → 日常看收益 → 到期赎回销账，完整生命周期。**

持仓配置在 `scripts/data/holdings.json`，净值缓存在 `scripts/data/`（CSV per code）。

依赖：`numpy`、`cryptography`（信银 legacy SSL + 中国理财网签名）。

---

## 快速上手

```bash
cd scripts/

# 查看当前持仓速览（自动拉最新净值，按近3月年化排序）
python3 portfolio.py

# 用本地缓存（不刷新净值）
python3 portfolio.py --no-refresh
```

输出每只持仓的：持有信息（总收益率、持有年化、近1月/近3月年化）+ 产品指标（风险等级、成立时长、近6月年化、成立年化、最大回撤、成立/近1年Sharpe）。不显示本金、市值与收益金额。

---

## 买入记账

```bash
python3 portfolio.py --buy <代码> --shares <份额> --principal <本金> --date <买入日期>
# 示例：
python3 portfolio.py --buy 120084A --shares 50000 --principal 50000 --date 2026-12-01
python3 portfolio.py --buy AF268304S --shares 30000 --principal 30000 --date 2026-12-15
```

自动写入 `data/holdings.json` 并拉取该产品历史净值缓存。

## 赎回/到期销账

```bash
python3 portfolio.py --redeem <代码> --date <赎回日期>
# 示例：
python3 portfolio.py --redeem TYG3M1906 --date 2026-12-23
```

标记为已赎回（移入 `data/redeemed.json` 保留历史），从当前持仓列表移除。

## 到期提醒

```bash
python3 portfolio.py --expiring 30    # 未来30天内到期/开放的产品
python3 portfolio.py --expiring 7     # 未来7天内
```

按持仓产品的 endDate/开放日期筛选，列出即将到期/可赎回的产品及当前收益率。

---

## 数据文件

| 文件 | 用途 |
|---|---|
| `data/holdings.json` | 当前持仓 {代码: {shares, principal, buy_date}} |
| `data/redeemed.json` | 已赎回历史 {代码: {shares, principal, buy_date, redeem_date, redeem_nav}} |
| `data/<CODE>.csv` | 净值缓存 (date,nav)，portfolio.py 自动维护 |

## 净值拉取

`fetch_nav_history.py` 自动识别代码类型：
- 招银自营（4-6位数字，如 120084A）→ cfweb SM4 签名
- 杭银自营（TYG/JQB/HYG）→ hzbankwealth.cn JSON
- 信银理财（AF/BF）→ wechat.citic-wealth.com（需 legacy SSL）
- 光大理财（GD）→ 招行 cfweb
- 兴银理财（XY）→ 招行 cfweb

其他管理人（南银/民生/华夏）需手动从 `bank-wealth-screening` skill 的脚本拉取后放入 `data/` 目录。

---

## Ghostfolio 同步

把持仓写入本机自托管的 Ghostfolio（Docker，127.0.0.1:3333）：每个产品建
`MANUAL` 自定义资产 + BUY activity，净值批量 upsert，之后 Ghostfolio 自动算收益曲线。

```bash
cd scripts/

# 凭据已存 data/.env（git 忽略，chmod 600），自动加载，无需 export。
# GHOSTFOLIO_TOKEN 支持三种形态，脚本自动识别：
#   1. API Key（UI 生成，32字符带-分组）→ 直接 Api-Key 头
#   2. JWT                              → 直接 Bearer
#   3. 访问令牌（128位hex，UI "访问令牌"）→ 先 POST /auth/anonymous 换 JWT
python3 sync_ghostfolio.py --dry-run   # 预览 payload，不写入
python3 sync_ghostfolio.py             # 全量：资产 + BUY + 净值
python3 sync_ghostfolio.py --navs-only # 只补净值（BUY 已导入时用）
python3 sync_ghostfolio.py --sell      # 导入已赎回产品的 SELL activity
python3 sync_ghostfolio.py --sell XY040307  # 只导某一只（赎回日净值自动定价）
python3 sync_ghostfolio.py --status    # 查看两侧同步状态
```

增量机制：`data/ghostfolio_state.json` 记录已导入 BUY 的产品代码（`imported`）、
SELL 的赎回事件（`sold`，格式 `code|redeem_date`）和每只净值同步到的日期
（`nav_until`），重复执行安全。赎回的产品须先导入过 BUY 才能配对 SELL；
无净值缓存的赎回记录会被跳过；BUY 未导入的产品跳过净值（404 防护）。
`--navs-only` 只补已导入产品的净值，不导入新 BUY（BUY 导入跑全量同步）。
币种固定 CNY；资产类别 FIXED_INCOME。Ghostfolio 外网入口
（https://web.duomi77.cn:9443/ghostfolio/）有 nginx Basic Auth，同步脚本走本地端口不受影响。
定时任务（hermes-portfolio-tracker，周一/周四 23:00）在容器里跑同步时用
`GHOSTFOLIO_URL=http://ghostfolio:3333` 覆盖（任务容器与 Ghostfolio 容器同在
nginx_nginx-bridge 网络），宿主侧保持默认 127.0.0.1:3333。

**在哪跑，决定用哪个 URL（2026-12-03 实测）**：
- 宿主机 Hermes 会话（gateway 跑在宿主）：`ghostfolio` 域名解析不了
  （socket.gaierror Errno -3），用默认 `http://127.0.0.1:3333`（宿主端口已映射）。
- docker 网络内的容器：`http://ghostfolio:3333`。宿主机上想走容器网络就跑
  `docker run --rm --network nginx_nginx-bridge -e GHOSTFOLIO_URL=http://ghostfolio:3333 \
   -v /home/ohyes768/skills/portfolio-tracker/scripts:/app -w /app python:3.11-slim \
   python sync_ghostfolio.py --navs-only`——注意 scripts/data/.env 里写的是
  `http://127.0.0.1:3333`，容器内必须显式覆盖，否则连到自己会 Connection refused。

实测约束（2026-11-30，Ghostfolio latest）：
- MANUAL 资产 symbol 必须以 `GF_` 开头；导入后后端会把它替换为内部 UUID，
  脚本通过 portfolio holdings 的 assetProfile 反查"理财 <代码>"→真实 symbol 来 upsert 净值。
- /asset-profiles 端点需要 admin 权限，普通用户用 holdings 反查替代。
- 赎回某只产品后：`portfolio.py --redeem` 移入 redeemed.json，再跑
  `sync_ghostfolio.py --sell` 即可在 Ghostfolio 侧补 SELL activity（自动按赎回日净值定价）。

---

## 与 bank-wealth-screening skill 的关系

| | bank-wealth-screening | portfolio-tracker |
|---|---|---|
| 定位 | **发现**：筛在售→推荐→拉净值 | **管理**：持仓速览→买卖记账→到期提醒 |
| 输入 | 筛选条件（风险/期限/管理人） | 持仓配置（holdings.json） |
| 输出 | 候选清单 + 推荐理由 | 持仓收益 + 到期提醒 |

典型的组合使用：先在 bank-wealth-screening 里筛+推荐，买入后用 portfolio-tracker 记账跟踪。

---

## 业绩指标门槛

| 指标 | 最低门槛 | 勉强可信 |
|---|---|---|
| 成立年化 | 3个月 | 6个月+ |
| 最大回撤 | 6个月 | 1年 |
| Sharpe | 1年 | 2年+ |
