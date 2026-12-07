#!/usr/bin/env python3
"""国家地理每日精选：抓取 + 落盘（task-web/skill 版）。

来源：stock-info-dingding/natgeo/natgeo_push.py（2026-11-07 迁入 skill）。
2026-12-07 统一推送改造：脚本**不再自带钉钉推送**，只负责抓取并落盘两份文件：
  - data/natgeo_photo_YYYYMMDD.json  结构化数据
  - data/natgeo_msg_YYYYMMDD.md      钉钉 markdown 消息正文（sidecar）
翻译也不再走脚本内 DeepSeek（DEEPSEEK_API_KEY 退役）：调用方模型（Hermes /
52 pi）用 --translated "<中文描述>" 传入，或不传参后由模型自行编辑 sidecar
补译文。推送由 task-web 的内置 deliver（channel=natgeo，经 notify.py + 公共
dingtalk-push CLI）在 run 成功后统一投递；52 兜底路径上 sidecar 落在
52 本地，task-web 侧读不到时自动回退 final_response。回执去重与
「unknown 不盲重」语义由公共 dingtalk-push CLI 负责。

退出码：0=抓取落盘成功；2=当日照片提取失败；4=其他异常。
调度由 task-web 负责，本脚本不自带 cron。
"""
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

PAGE_URL = "https://www.nationalgeographic.com/photo-of-the-day/"
DINGTALK_KEYWORD = "国家地理"


def load_skill_env() -> None:
    """加载 skill 目录 .env（不覆盖已有环境变量）。翻译已上收调用方模型
    （Hermes / 52 pi），脚本不再消费 DEEPSEEK_API_KEY；保留加载能力供未来
    脚本级配置使用。"""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


@dataclass
class PhotoItem:
    title: str = ""
    description: str = ""
    translated_description: Optional[str] = None
    image_url: str = ""
    page_url: str = ""
    date: str = ""
    photographer: Optional[str] = None


# 摄影师署名：首字母大写的姓名（最多 3 个大写词），部分带资质后缀如 "Endia Beal, MoCP"
# 姓名里可含小写粒子词（de/van/von…）："Robin de Puy"、"Vincent van Gogh"、"Ludwig Mies van der Rohe"
_NAME = r"[A-ZÀ-Ý][\w'’\-]*"
_INITIAL = r"[A-ZÀ-Ý]\."  # 名字缩写：J. / R.
_SUFFIX = r"(?:Jr|Sr|II|III|IV)\."  # 头衔：Jr. / Sr.
_PARTICLES = r"de|del|della|di|da|van|von|der|den|du|la|le|los|das|dos|bin|ibn|ten|ter"
_NAME_WORD = rf"(?:{_INITIAL}|{_SUFFIX}|{_NAME})"
# 大写词上限仍是 3（"National Geographic Pristine Seas" 这类机构名要被排除）
_FULL_NAME = rf"{_NAME_WORD}(?:\s+(?:(?:{_PARTICLES})\s+)*{_NAME_WORD}){{0,2}}"
# 逗号后可能是资质（MoCP）也可能是机构（National Geographic…），判定交给 normalize_credit
_CREDIT = rf"{_FULL_NAME}(?:,\s*[A-Za-z][A-Za-z0-9&\.]*)?"
# NatGeo 描述里署名的两种写法
_BY_PATTERNS = (r"[Pp]hotograph(?:ed)? by\s+", r"photographer\s+")
# 独立图注里的署名（NatGeo 常把署名放在正文之外）：
#   <span aria-label="..." class="RichText Caption__Credit">Manu San Félix, ...</span>
_CAPTION_CREDIT_RE = re.compile(r'class="[^"]*Caption__Credit[^"]*"[^>]*>([^<]{1,160})<')
# 主图 JSON 里的署名字段（"altText" 与 "crdt" 相邻，属同一张主图对象）
_JSON_CREDIT_RE = re.compile(r'"altText":"[^"]{0,400}","crdt":"([^"]{1,160})"')
# 资质后缀（MoCP、AFP 这类缩写）：大写为主，最多一个小写字母；"National" 这种普通词不算
_CREDENTIAL_RE = re.compile(r"^[A-Z][A-Z0-9&\.]*[a-z]?[A-Z0-9&\.]*$")
# 机构名不是摄影师：词数上限挡不住 "National Geographic" 这种两词机构名
_ORG_NAMES = ("National Geographic",)


def normalize_credit(raw: str) -> Optional[str]:
    """署名归一：'姓名, 机构' → '姓名'；短资质后缀（MoCP）保留。

    NatGeo 图注给的是 "Manu San Félix, National Geographic Pristine Seas"，
    后半段是机构不是摄影师；"Endia Beal, MoCP" 的 MoCP 是资质，要留。
    """
    text = " ".join(str(raw or "").split()).strip(" .,;:")
    if not text:
        return None
    parts = [p.strip() for p in text.split(",")]
    name = parts[0]
    if not re.fullmatch(_FULL_NAME, name):
        return None
    if name.startswith(_ORG_NAMES):
        return None
    if len(parts) > 1 and _CREDENTIAL_RE.fullmatch(parts[1]):
        return f"{name}, {parts[1]}"
    return name


def extract_photographer_from_description(description: str) -> Optional[str]:
    """从 OG 描述里取摄影师。

    NatGeo 的描述有两种写法：
      1) 结尾署名 "Photograph by Emre Çaylak"
      2) 正文内嵌 "photographer Emre Çaylak says ..."
    只认首字母大写的词组，避免把 "the photographer notes ..." 之类的普通短语误当成人名。
    """
    text = description or ""
    for prefix in _BY_PATTERNS:
        m = re.search(rf"{prefix}({_CREDIT})", text)
        if m:
            return normalize_credit(m.group(1))
    return None


def extract_photographer_from_html(html: str) -> Optional[str]:
    """从页面 HTML 兜底取摄影师署名（署名不在 og:description 正文时的场景）。

    2026-11-12：当日照片（Electric Reef）的署名只出现在图注与主图 JSON 里，
    og:description 里没有 → 推送内容缺「摄影师」一行。
    """
    for pattern in (_CAPTION_CREDIT_RE, _JSON_CREDIT_RE):
        m = pattern.search(html or "")
        if not m:
            continue
        name = normalize_credit(m.group(1))
        if name:
            return name
    return None


def extract_og_tag(html: str, property_name: str) -> Optional[str]:
    m = re.search(
        rf'<meta[^>]+property=["\']{re.escape(property_name)}["\'][^>]+content=["\']([^"\']+)["\']',
        html,
    ) or re.search(
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']{re.escape(property_name)}["\']',
        html,
    )
    return m.group(1) if m else None


def fetch_page(url: str) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
    }
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.text


def extract_from_page(html: str, page_url: str) -> Optional[PhotoItem]:
    title = extract_og_tag(html, "og:title")
    description = extract_og_tag(html, "og:description")
    image_url = extract_og_tag(html, "og:image")
    if not title or not image_url:
        return None
    photo = PhotoItem(
        title=title.strip(),
        description=(description or "").strip(),
        image_url=image_url,
        page_url=page_url,
        date=page_url.rstrip("/").split("/")[-1] if page_url.rstrip("/").split("/")[-1].count("-") == 2 else "",
        # 正文内嵌署名优先，图注/主图 JSON 兜底
        photographer=(extract_photographer_from_description(description or "")
                     or extract_photographer_from_html(html)),
    )
    return photo


def build_dingtalk_markdown(photo: PhotoItem) -> str:
    lines = [f"### {DINGTALK_KEYWORD} · {photo.title}"]
    if photo.date:
        lines.append(f"**日期**: {photo.date}")
    if photo.photographer:
        lines.append(f"**摄影师**: {photo.photographer}")
    if photo.translated_description:
        lines.append(f"\n{photo.translated_description}")
    lines.append(f"\n{photo.description}")
    if photo.page_url:
        lines.append(f"\n[查看原图]({photo.page_url})")
    lines.append(f"\n![photo]({photo.image_url})")
    return "\n".join(lines)


def main() -> int:
    load_skill_env()
    # 可选：调用方（Hermes / 52 pi）把翻译好的中文描述作为 --translated 传入，
    # 会写进 JSON 与推送 sidecar；不传则 sidecar 用英文原描述，由调用方模型
    # 自行编辑 sidecar 补译文。
    translated: Optional[str] = None
    if "--translated" in sys.argv:
        i = sys.argv.index("--translated")
        if i + 1 < len(sys.argv):
            translated = sys.argv[i + 1].strip() or None
    print(">>> 国家地理每日精选")
    data_dir = Path(__file__).resolve().parent.parent / "data"
    today = datetime.now().strftime('%Y%m%d')
    output_file = data_dir / f"natgeo_photo_{today}.json"
    message_file = data_dir / f"natgeo_msg_{today}.md"
    try:
        html = fetch_page(PAGE_URL)
        page_url = extract_og_tag(html, "og:url") or PAGE_URL
        photo = extract_from_page(html, page_url)
        if not photo:
            print(">>> 提取数据失败：当日照片 OG 标签缺失")
            return 2
        print(f">>> 标题: {photo.title} | 摄影师: {photo.photographer}")
        photo.translated_description = translated
        data_dir.mkdir(parents=True, exist_ok=True)
        output_file.write_text(json.dumps(asdict(photo), ensure_ascii=False, indent=2), encoding="utf-8")
        # 推送正文 sidecar：task-web deliver（channel=natgeo）读这份文件投递
        message_file.write_text(build_dingtalk_markdown(photo), encoding="utf-8")
        print(f">>> 数据已保存: {output_file}")
        print(f">>> 推送正文已保存: {message_file}"
              + ("" if translated else "（描述暂为英文，请由调用方模型翻译后编辑此文件）"))
        print(">>> 完成!（钉钉推送由 task-web deliver 统一投递）")
        return 0
    except Exception as e:
        print(f">>> 错误: {e}")
        import traceback
        traceback.print_exc()
        return 4


if __name__ == "__main__":
    sys.exit(main())
