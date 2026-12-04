---
name: waytoagi-update-log
description: 自动追踪WaytoAGI知识库近7日更新日志，整理指定日期的文章列表（RSS 全文版：原文链接置顶 + 全文正文；钉钉摘要版：标题、说明、链接）。当用户说"查看WaytoAGI更新日志"、"整理近7日文章"、"获取昨日文章"、"追踪WaytoAGI文章更新"时触发。
---

# WaytoAGI 更新日志追踪

## 核心能力

自动抓取 [WaytoAGI 知识库](https://waytoagi.feishu.cn/wiki/QPe5w5g7UisbEkkow8XcDmOpn8e) 的「近7日更新日志」板块，整理指定日期的文章列表。

## 输出格式

RSS 条目为**全文版**（原文链接置顶 + 全文正文，阅读器内直接读、无需跳转）；钉钉群推**摘要版**（保持精简）。每个条目包含：
- **标题**：文章标题
- **链接**（置顶）：
  - **微信来源** → 提供微信原文链接 + 飞书Wiki备份链接（微信为主，Wiki作备）
  - **非微信来源**（博客、播客、社区等）→ 直接使用飞书Wiki链接
- **正文**（仅 RSS）：Step 4 获取的 Wiki 文档全文（Markdown）
- **说明**（仅钉钉）：一句话描述（从日志正文提取）

## 工作流程

### Step 1：确定待推送文章（增量查重，核心规则）

**禁止**用"最新一个有内容日期"作为推送目标——waytoagi 假期可能连续多天不更新，回退会导致同一批文章每天重复推送（2026-10 国庆曾连续 4 天重推同一批 8 篇）。

正确逻辑：

1. 遍历「近 7 日更新日志」**全部日期章节**，收集每篇文章的 `mention-doc` token
2. 读取已推回执（skill 目录下 `data/pushed_articles.json`），**过滤掉已推送的 token**
3. 剩余未推送的文章才是本次推送目标，按日期分组输出
4. 若没有未推送的文章 → 静默退出，不推送任何内容

- **指定日期（如"5月6日"）** → 只在原文档该日期章节内做上述过滤
- 已推文章即使被划进其他日期章节也必须跳过（token 是文章唯一标识，比日期章节更可靠）

### Step 2：获取主文档

使用 `feishu_wiki_space_node` 和 `feishu_fetch_doc` 获取知识库主文档：

1. Wiki节点 token（从URL提取）：`QPe5w5g7UisbEkkow8XcDmOpn8e`
2. 通过 `feishu_wiki_space_node` action=get 获取 `obj_token`
3. 通过 `feishu_fetch_doc` 获取文档完整内容

### Step 3：定位更新日志

在文档中定位「🎏 近 7 日更新日志」章节，格式为：

```
### 5 月 6 日
- 《文章标题》文章说明...
- 《文章标题》文章说明...

### 4 月 30 日
- 《文章标题》文章说明...
```

每个条目是 `<mention-doc>` 格式，包含 `token="{wiki_node_token}"`。

### Step 4：提取文章链接与全文

从 `<mention-doc token="XXX">` 中提取 `token` 即为Wiki节点token，组合Wiki链接：
`https://waytoagi.feishu.cn/wiki/{token}`

**然后检测来源并保留全文（重要！）：**

1. 用 `feishu_fetch_doc` 获取该文章Wiki页面的完整内容
2. **保留全文**：把正文转成 Markdown（保留标题层级、列表、表格、引用），RSS 条目正文直接用它；不要提取完链接就把正文丢掉
3. **图片必须落地为真实可访问的 URL（2026-12-03 起强制，此前配图只剩 alt 文字描述）**：
   - `feishu_fetch_doc` 返回的是 Lark-flavored XML，图片是 `<img name="…" alt="AI描述" mime="…" src="{file_token}"/>` 占位标签——**`src` 才是 file_token，`alt` 只是飞书自动生成的文字描述，不是图片**
   - 对每个 `<img src="{token}">`：先调 `feishu_doc_media`（action=download, resource_type=media, resource_token={token}, output_path=/tmp/w2a_img/{token}.png）下载原图
   - 再上传中转：`curl -X PUT "https://web.duomi77.cn:9443/rss/api/rss-relay/image/{deterministic_id}" -H "Content-Type: {mime}" --data-binary @下载文件`，`{deterministic_id}` 用 `w2a-{mention-doc token 前 12 位}-{序号}`（同文章重跑幂等，不产生重复图片）
   - 上传成功返回 `{"url": "https://web.duomi77.cn:9443/rss/api/rss-relay/image/…"}`，把正文里的 `<img …src="{token}"…/>` 整个替换成 `![{alt 前 80 字}]({url})`
   - **禁止**直接输出 `https://feishu.cn/file/…` 或 `waytoagi.feishu.cn/file/…` 链接——它们 302 跳登录页，RSS 阅读器加载必失败，退化成显示 alt 文字（这正是 2026-12-03 前配图全变成文字描述的原因）
   - 下载或上传失败的单张图：降级为一行 `> 🖼 图：{alt 前 60 字}…（原图见原文）`，不要中断整篇
   - ⚠️ **2026-12-04 实测：当前凭据下飞书配图下载端完全不可用** → 走**整篇级降级**：
     `docs:document.media:download` 是**用户级 scope**，bot 身份没有；`lark-cli` 用户身份 token 缺失
     （`auth status` → user identity missing）；openclaw 存的 UAT 全部过期且 refresh 返 `20014`；
     `feishu.cn/file/<token>` 直连 301→404；`drive +export` 也缺 scope。
     → 此时**不要**逐张重试下载，把该篇所有 `![](https://feishu.cn/file/xxx)` **整篇折叠成一行**：
     `> 🖼 本文含 N 张配图（飞书配图需登录态访问，无法内嵌到 RSS；请通过上方原文 / Wiki 链接查看原图）`
     （2026-12-04：7 篇共移除 92 条死链，正文文字完整保留 → 优于 12-03 前的 92 个 alt 文字占位）。
     → relay 的 `PUT /rss/api/rss-relay/image/{id}` 端点**可用（201）**，只差下载端；
     补上 `docs:document.media:download` + `drive:drive:readonly` scope 后本流程即可恢复。
4. 在文档中查找 `> 🔗 原文链接：` 或 `🔗 原文链接：` 开头的行，提取微信/原站链接
5. 判断逻辑：
   - 如果原文链接包含 `weixin.qq.com` 或 `mp.weixin.qq.com` → **微信来源**
   - 否则 → **非微信来源**
6. 来源决定输出：
   - 微信来源 → 输出微信原文链接（优先），Wiki链接作备
   - 非微信来源 → 仅输出Wiki链接

### Step 5：输出结果

每篇文章准备两个版本：

**A. RSS 全文版**（进入 Relay 的 `content` 字段；原文链接置顶，阅读器内直接读全文）：

微信来源：
```
**序号**. 《标题》

🔗 微信原文：https://mp.weixin.qq.com/... ｜ Wiki备份：https://waytoagi.feishu.cn/wiki/...

<Step 4 保留的全文 Markdown 正文>
```

非微信来源：
```
**序号**. 《标题》

🔗 原文（Wiki）：https://waytoagi.feishu.cn/wiki/...

<Step 4 保留的全文 Markdown 正文>
```

全文超过约 20000 字时截断正文，并在末尾注明"⚠️ 全文过长已截断，点击上方链接阅读完整原文"。

**B. 钉钉摘要版**（写入 `/tmp/waytoagi-dingtalk.md`；群消息保持精简，不发全文）：

```
**序号**. 《标题》

📝 说明文字

🔗 微信原文：https://mp.weixin.qq.com/...

🔗 飞书Wiki：https://waytoagi.feishu.cn/wiki/...
```

非微信来源省略微信原文行，仅保留 Wiki 链接。

**汇总标题行格式**：`## 📅 WaytoAGI 更新日志 · X月X日 更新 N 篇`

### Step 6：推送

**RSS 推送（默认渠道）：**

先安装公共 `rss-relay-publish` skill，并按其 [接入说明](../../knowledge/rss-relay-publish/references/integration.md) 配置 `RSS_RELAY_SKILL_DIR`（独立发布包可按同名公共 skill 定位）。不再手写 HTTP POST。

将 Step 5 的待发布文章准备为 UTF-8 JSON 数组，每项包含 `token`（mention-doc）、`title`、`content`（**RSS 全文版**：原文链接置顶 + 全文 Markdown 正文）、`url`（微信原文优先，否则 Wiki）。运行：

```bash
python scripts/publish_articles.py --articles-json /path/to/articles.json
```

脚本固定 `channel=waytoagi`、`source=waytoagi-daily`，逐篇调用公共 CLI；已存在于 `data/pushed_articles.json` 的 token 跳过，每篇成功/已确认重复后立即追加回执。中途失败时已成功项仍保留，修复后可用同一 JSON 重跑；`unknown` 不盲重发。可用 `--receipts` 指定业务回执位置、`--endpoint` 覆盖旧完整 /post 地址。

`data/pushed_articles.json.lock.sqlite3` 串行化本脚本的回执合并，保留它及原 JSON；其他渠道写回执也应通过同一锁协议，不能并发直接覆写旧 JSON。公共回执与 token 回执职责不同，两者都保留。仅没有新文章时静默，不调用发布脚本。

**钉钉推送（cron 场景必做 / 手动场景可选）：**

- **cron 场景**（`adad4bb38199`）：prompt 里明确要求"同步推送到钉钉"，则**必须执行**，不能因为"用户没直接说"而跳过
- **手动场景**：当用户明确要求"发送到钉钉"或"推送到钉钉"时，执行发送

> ⚠️ **关键词坑（2026-10-23 实测）**：钉钉群机器人开启了**关键词安全校验**。正文/标题里不含 `WaytoAGI` 这个字符串会被直接拒绝：
> ```
> {"errcode":310000,"errmsg":"错误描述:关键词不匹配;解决方案:请联系群管理员查看此机器人的关键词，并在发送的消息中包含此关键词;"}
> ```
> 实测：标题含 `WaytoAGI` → `errcode:0` 通过；标题含 `AI` / `更新` / `日报` / 无关词 → 全部 `310000` 拒绝。
> 实际发送由公共 skill `dingtalk-push` 执行，调用时固定 `--title "WaytoAGI 更新日报"` + `--keyword WaytoAGI`，**标题已满足要求**；正文首行仍建议写 `## 📅 WaytoAGI 更新日志 · X月X日 更新 N 篇` 双重保险。
> 报 `关键词不匹配` 时**补上关键词重试一次**即可，不要反复重试。

**钉钉 Webhook 地址**（从 skill 目录下的 `.env` 读取 `DINGTALK_WEBHOOK`，不要硬编码到调用方）：

```bash
# 在调用前先加载 .env
set -a; . "$(dirname $(readlink -f $0))/.env" 2>/dev/null; set +a
# 或者直接读
WEBHOOK=$(grep ^DINGTALK_WEBHOOK .env | cut -d= -f2-)
```

**调用脚本**（在 skill 目录下执行；`scripts/send_dingtalk.js` 现在只是兼容 shim，实际经公共 `dingtalk-push` 发送，webhook 参数可省略）：
```bash
node scripts/send_dingtalk.js \
  "$DINGTALK_WEBHOOK" \
  "<完整markdown内容>"
# 或正文经 stdin 传入（cron_runner.js 即此方式）：
node scripts/send_dingtalk.js < "<正文.md>"
```

> `DINGTALK_WEBHOOK` 从 skill 目录下的 `.env` 文件加载（`.env` 已被 `.gitignore` 排除）；省略 webhook 参数时 shim 会经 `--env-file` 交给公共 CLI 读取。

**注意：**
- 公共 CLI 输出单个 JSON（`status: sent/duplicate/failed/unknown/conflict`），`sent=0` 已送达；`unknown`（超时等）**不要自动重发**，先到群里人工核对；`duplicate` 表示同内容已发过，不再刷屏
- 标题自动渲染，链接 `[]()` 格式可点击
- 图片行（`![]()`）钉钉不支持，发送前过滤
- cron 路径 `scripts/cron_runner.js` 已同样经公共 CLI 投递（正文走 stdin），`sent`/`duplicate` 都会记录 `data/pushed_articles.json` 回执；改动它之前先看 `dingtalk-push/references/integration.md` 的迁移约定

### Step 7：推送成功后记录回执（必做，防重复的核心）

任一渠道（RSS / 钉钉）推送成功后，**立即**把这批文章的 mention-doc token 写入回执文件 `data/pushed_articles.json`（相对 skill 目录，`data/` 目录不存在则创建）：

```json
{
  "articles": {
    "<wiki_node_token_1>": "2026-10-07T10:03:00+08:00",
    "<wiki_node_token_2>": "2026-10-07T10:03:00+08:00"
  }
}
```

规则：
- key 是文章的 `mention-doc` token，value 是推送时间（ISO 8601）
- 更新时**保留**文件里已有的其他 token，只新增本次的
- 漏记回执 = 下次必然重复推送，推送成功但未写回执视为任务失败
- 回执只增不删；用户明确要求重推某篇时，先征得同意再删除对应 token

## 配置参考

详见 [references/config.md](references/config.md)

## 注意事项

- 文档可能很长（>50000字符），使用 `feishu_fetch_doc` 时关注"近7日更新日志"附近的区块
- 配图处理见 Step 4 第 3 步：下载 → 上传 relay → 替换 URL，不允许留下 feishu.cn/file 死链；图片行（`![]()`）仍不出现在钉钉摘要版
- 如果某日期无文章，输出"该日期无更新文章"
- **链接策略（核心规则）**：
  - 微信来源 → 微信原文链接为主，Wiki链接作备
  - 非微信来源 → 仅输出Wiki链接
- 原文链接从文档正文顶部 `> 🔗 原文链接：` 或 `🔗 原文链接：` 字段提取
- 如果原文链接字段缺失，微信来源按"来源不明"处理并同时附上Wiki链接，非微信来源仅保留Wiki