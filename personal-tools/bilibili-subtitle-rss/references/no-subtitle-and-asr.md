# 无字幕判定与 ASR 回退

## 一、判定「视频确实没有字幕」

不要凭一次失败就下结论。按顺序排除，每步都留证据：

| 步骤 | 做法 | 判据 |
|---|---|---|
| 1 | `bili status` | `authenticated: true` — 排除登录失效 |
| 2 | `bili video <BV> --subtitle-timeline --json` | `subtitle.available` / `subtitle.items` 数量 |
| 3 | 拿一个**历史上有字幕**的 BV 号跑同一条命令 | 能出条目 = 凭证与工具正常，问题在视频本身 |
| 4 | 浏览器加载播放器，拦截 `x/player/wbi/v2` 响应 | `subtitle.subtitles: []` 且 `lan: ""` — 平台侧确实没挂字幕 |
| 5 | 查 `x/web-interface/view` 的 `rights` | `arc_pay`/`ugc_pay` = 0、`is_cooperation` = 1 — 非付费专属，排除权限原因 |
| 6 | 同 UP 主同系列其他集跑一遍 | 有字幕的集说明 UP 传了，这集是漏传 |

### 关键点

- **裸 curl 打 `x/player/wbi/v2` 不可信**：WBI 签名是页面 JS 算的，不签名会返回空 `subtitles`，看起来像"没字幕"实则是请求无效。**必须用浏览器真实加载后拦包**，或用 `bili` CLI（它内部已实现签名）。
- **`subtitle.list: []` 不代表视频没字幕**，要同时看 `lan` 字段。`lan: ""` 才是真没有。
- 同系列 3/6 集有字幕、3/6 没有，是常态——**单集漏传很常见**，不代表账号或接口问题。

### 陷阱：`x/player/v2`（非 wbi）返回的是**诱饵字幕**

裸 curl 打 `x/player/v2?aid=&cid=`（**不带 wbi**）时，B 站会返回**看起来正常、实际完全错配**的字幕：

- `subtitle.subtitles` 里有 `lan: "ai-zh"` 的条目，`subtitle_url` 指向 `aisubtitle.hdslb.com`，下载到的 JSON 结构也合法（有 `body`、有 `from`/`to`/`content`）。
- **但内容是别的视频的**：同一 BV 连续请求几次会分别拿到 iPhone 16 发布、减肥法、日本女友、恐怖直立猿等毫不相干的内容；`subtitle_url` 的路径哈希每次都变。
- 更坑的是 `x/web-interface/view` 的 `subtitle.list: []` 与 `x/player/v2` 的非空结果**互相矛盾**——前者才是可信的"平台侧没挂字幕"信号。

**结论**：判定无字幕只用 `bili` CLI（内部已签名）+ 浏览器真实加载拦包。`x/player/v2` 的返回**不可作为任何方向的证据**，更不能把它的内容写进稿子。

### 判定用的 WBI 签名自实现（仅在需要排除"工具问题"时）

当必须确认"是我这个签名实现有 bug"还是"平台真的没字幕"时，可用 Python 复刻 WBI 签名。**验证标准是同一个签名实现对多个已知有字幕的 BV 都能返回非空 subtitles**：

```python
TAB = [46,47,18,2,53,8,23,32,15,50,10,31,58,3,45,35,27,43,5,49,33,9,42,19,29,28,14,39,12,38,41,13,37,48,7,16,24,55,40,61,26,17,0,1,60,51,30,4,22,25,54,21,56,59,6,63,57,62,11,36,20,34,44,52]
# 1) nav 接口取 wbi_img.img_url / sub_url 的文件名，拼成 raw
# 2) mixin = ''.join(raw[i] for i in TAB)[:32]
# 3) 参数按 key 排序 + wts，urlencode 后去掉 [!'()*]，拼 mixin → md5 → w_rid
```

参数集参考浏览器实际请求：`aid, cid, isGaiaAvoided, web_location, dm_img_list, dm_img_str, dm_cover_img_str, dm_img_inter, x-bili-device-req-json, x-bili-locale-json`。用 `/x/web-interface/nav` 的 `wbi_img` 取 key，不要用页面 `__INITIAL_STATE__.defaultWbiKey`（可能是旧的）。

**自检纪律**：签名实现必须先在 2 个以上**已知有字幕**的 BV 上验证能返回非空 subtitles，再用于判定"目标视频无字幕"。否则就是用一个坏尺子量东西。

## 二、ASR 回退（用户明确同意后才做）

skill 默认禁止自行触发 ASR。以下路径在用户点头后使用。

**首选且唯一：本机 FunASR 容器**（2026-11 部署，见下节）。

### 音频获取（两条路径通用）

每个 BV 用独立子目录，避免多个视频的段文件互相覆盖，也便于转写成功后精确清理：

```bash
BVID=BVxxxxxxxxxx
AUDIO_DIR="/tmp/bili_audio/$BVID"
uvx --from 'git+https://github.com/ZeroMarker/bilibili-cli.git@6962d5b' --with av \
    bili audio "$BVID" -o "$AUDIO_DIR/"
```

- **必须 `--with av`**：切分需要 PyAV，缺了报 `音频切分失败: 音频切分需要 PyAV 库`
- 产出 `seg_NNN.wav`，16kHz mono PCM，每段 25 秒
- 87 分钟视频 → 210 段，约 161MB
- `$AUDIO_DIR` 是临时目录，只用于本次转写；不要复用其他 BV 的目录

### 先定语言再选引擎：英文内容用 faster-whisper，不要用 FunASR

FunASR 跑的是 **SenseVoiceSmall（中文为主）**。纯英文访谈它能吐出英文词，但会：
- 到处插中文垃圾标点（`。` `，` `。` `，`），同一句里反复出现；
- 漏词吞词（实测 `Japan moved out their industries` 丢了主语，`1997` 变成 `997`）；
- 专名错字更多。

实测同一段（BV1NzC7zQEZH seg_000）：

| 引擎 | 输出 |
|---|---|
| FunASR | `I think those period now with that period ,，I think the bigger move of Japanese capital Japanese factories to Southeast Asia came after...` |
| faster-whisper small | `I think those periods, now with that period I think the big move of Japanese capital, Japanese factories to Southeast Asia came after...` |

**规则**：中文视频走 FunASR 容器；**英文/中英混合视频走 faster-whisper**。判断方法：先跑 2~3 段，看是否夹中文标点、是否漏词；不要等全片跑完才发现。

### 方案 A：FunASR 容器（中文视频首选）

容器：`funasr-asr`，SenseVoiceSmall + fsmn-vad + ct-punc，部署在 `/home/ohyes768/funasr-asr/`（docker compose 管理，restart: unless-stopped）。

```bash
# 健康检查；不通时 cd /home/ohyes768/funasr-asr && docker compose up -d
curl -s -m5 http://127.0.0.1:10301/health

# 逐段转写（$AUDIO_DIR 见音频获取步骤）
curl -s -X POST http://127.0.0.1:10301/asr -F "file=@$AUDIO_DIR/seg_000.wav"
# 返回: {"results":[{"text":"..."}], "text":"..."}
```

要点：

- **繁简与标点容器内已处理**（SenseVoice 输出的 `<|zh|>` 类标签由服务端清理），不需要 zhconv、不需要 initial_prompt/vad_filter 参数——faster-whisper 的那批坑在这里不存在。
- **时间戳**：响应不带逐句时间戳，用段文件名 `seg_NNN` 推算：`from = NNN × 25`，`to = from + 25`（末段按剩余时长封顶）。精度是段级的，对合并分段（间隔>1.5s 规则）够用；`items` 的 `from`/`to` 用全片累计秒数。
- **失败重试**：单段 curl 超时（默认 7200s 上限太长，建议 `-m 300`）或返回非 200 时，重试该段，不要硬磨。
- **长视频直传**：小视频（<10 分钟）可把 `bili audio` 换成整文件直传 `/asr`（容器内 VAD 自动切段），一段请求搞定；更长的仍建议用 25s 分段，避免单请求内存峰值过高（容器限额 3G）。
- 段间拼 `text` 即全文；正文按 skill 的合并分段规则再处理。

### 方案 B：faster-whisper（英文/中英混合视频首选）

FunASR 是中文模型，英文内容质量差（见上文对比）。英文视频改用 **faster-whisper**（本机 `/home/ohyes768/agent/hermes-agent/venv`，已装 faster_whisper 1.2.1 + zhconv + av）。

**模型下载**（本机 HF 直连不通，必须走镜像）：

```bash
HF_ENDPOINT=https://hf-mirror.com /home/ohyes768/agent/hermes-agent/venv/bin/python -c "
from huggingface_hub import snapshot_download
print(snapshot_download('Systran/faster-whisper-small', allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.txt']))
"
```

- `small`（~480MB）英文访谈够用；`medium`（~1.5GB）更准但 CPU 上慢到不可用（实测单段 25s 音频要 **5 分半**，35 段不可能跑完）。
- **HF 直连 `huggingface.co` 返回 Network unreachable**，`HF_ENDPOINT=https://hf-mirror.com` 是唯一可行路径。
- 缓存目录 `~/.cache/huggingface/hub/models--Systran--faster-whisper-*`。

**逐段转写脚本要点**（放 `/tmp/bili_audio/<BV>/whisper_run.py`）：

```python
from faster_whisper import WhisperModel
model = WhisperModel(SIZE, device='cpu', compute_type='int8', cpu_threads=4)
segments, info = model.transcribe(wav, language='en', vad_filter=True,
                                  beam_size=1, condition_on_previous_text=False)
```

关键参数与踩坑：

- `compute_type='int8'` + `cpu_threads=4`（本机 4 核）。
- `condition_on_previous_text=False` —— 25 秒一段独立切分时必须关掉，否则前一段的幻觉会滚雪球重复。
- `beam_size=1`（greedy）—— 提速；`small` 模型下质量损失可接受。
- `vad_filter=True` —— 去静音，段边界更准。
- **逐段独立调用 `transcribe()`，不要整片一次性 transcribe**：一次性的调用在 CPU 上极慢（medium 实测单段 5.5 分钟且不出结果）；逐段 small 全 35 段约 **5 分钟**（每段 5~14 秒）。
- 每段结果单独落 JSON，可断点续跑（已存在且非空就跳过）。
- **时间戳偏移**：`from = seg_NNN × 25 + 段内 start`，否则全片时间戳全错。

**生成 CLI 同构 envelope**：`items` 带上 `from/to/content`，`subtitle.transcript_source='asr'`，`subtitle.available=true`，再走 `subtitle_rss.py --input-json` 复用现成的排版、查重、推送链路。

### 输出 schema（两条路径通用）

必须产出 `bili` CLI 同构的 JSON，才能复用 `--input-json` 链路：

```json
{
  "ok": true,
  "schema_version": "1",
  "data": {
    "video": {"bvid": "BV...", "title": "...", "duration": "1:27:25",
              "url": "https://www.bilibili.com/video/BV...",
              "owner": {"name": "..."}, "aid": 0, "duration_seconds": 0},
    "subtitle": {"available": true, "format": "timeline",
                 "text": "...", "items": [{"from": 0.1, "to": 1.86, "content": "..."}]},
    "ai_summary": "", "comments": [], "related": [], "warnings": []
  }
}
```

- `items` 的 `from`/`to` 必须是**全片累计时间戳**，不是分段内相对值（分段时加偏移量）。
- ASR 稿额外加 `subtitle.transcript_source: "asr"`，正文模板才会自动换成「以下为语音识别（ASR）生成的文字稿」。
- **视频元数据从原始 `.cli.json` 抄**（`bili video <BV> --json` 那次的结果已在 output 目录）：ASR 路径拿不到 title/owner/duration，不要瞎填。

### 清理临时音频（必须）

只在**全文拼好、`.cli.json` 已落盘、且 RSS 已确认发布（或本次只生成本地稿）**之后，删除本次的音频目录。**不要中途删**，失败重试还要用这些分段。

```bash
rm -rf "$AUDIO_DIR"
```

- 清理的是 `$AUDIO_DIR`（即 `/tmp/bili_audio/$BVID`），只含本次 BV 的 `seg_NNN.wav`，不是整个 `/tmp/bili_audio/`。
- RSS 推送失败但稿件已生成：音频可以删，`.cli.json` 留着供 `--input-json` 重试推送，无需重下音频。
- 成片稿里的文字稿已落盘，音频不再需要；删完再向用户报告完成。

## 三、诚实披露

ASR 稿与平台字幕性质不同，必须让读者知道。三个选项：

1. 标题 `B站文字稿｜<原标题>`，正文顶部加说明行 —— **推荐**，不破坏标题契约
2. 标题 `B站文字稿｜[ASR转写] <原标题>` —— 标题层面标注，但偏离 skill 固定格式
3. 什么都不标 —— **不推荐**，机器稿有错字风险，读者无从判断

正文模板里「以下为平台字幕原文」对 ASR 稿是错的，应改为「以下为语音识别生成的文字稿」。这是必要的事实修正，不属于内容编辑。

## 四、RSS 硬约束

- **RSS relay 只有 POST，没有更新/删除接口**。标题写错改不掉，**必须一次写对**。
- 服务端会**去除正文开头空行** → 正文不能以空行开头，否则读回不符返回 `unknown`。
- 读回核对只允许 CRLF/CR→LF 等价，其他正文或元数据变化都不算核对成功。
- 文章保留 15 天，列表最多 200 篇。查不到 ≠ 从未发布。

## 五、web_search 后端不可用时的替代

DeepSeek 后端欠费会返回 `HTTP 402: Insufficient Balance`，`web_search` / `web_extract` 全挂。改用：

- `curl` 直连目标站（B 站 `x/web-interface/*`、巨潮、东财）
- Playwright 加载页面并拦包（适合需要 JS 签名的接口）
- 站内搜索 API（B 站 `x/web-interface/search/type`）
