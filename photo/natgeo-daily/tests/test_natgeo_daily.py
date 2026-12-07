"""natgeo_daily 回归测试：摄影师提取 + 落盘契约（推送已上收 task-web deliver）。

重点覆盖历史缺陷：
  1. 摄影师只从 og:description 正文匹配，"Photograph by" 之外的正文内嵌写法恒为 null。
  2. 署名在正文之外（独立图注 / 主图 JSON crdt）时提取不到 → 兜底。
  3. 2026-12-07 统一推送：脚本不推送，落盘 JSON + 消息 sidecar 供 task-web 投递。
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).parents[1] / 'scripts/natgeo_daily.py'
_spec = importlib.util.spec_from_file_location('natgeo_daily', _SCRIPT)
assert _spec is not None and _spec.loader is not None
natgeo_daily = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(natgeo_daily)


class PhotographerTests(unittest.TestCase):
    """extract_photographer_from_description：两种署名写法 + 负例。"""

    def test_credit_appended_to_description(self):
        desc = ('Nine-year-old Kerim Efe Umut sits on a ceremonial throne ... '
                'but photographer Emre Çaylak says rising gold prices ...')
        self.assertEqual(natgeo_daily.extract_photographer_from_description(desc), 'Emre Çaylak')

    def test_photograph_by_signature(self):
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description('A boy in dress. Photograph by Benjamin Pawlica'),
            'Benjamin Pawlica')

    def test_photographed_by_signature(self):
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description('A boy in dress. Photographed by Sasha Arutyunova'),
            'Sasha Arutyunova')

    def test_credit_suffix_is_kept(self):
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description('Photograph by Endia Beal, MoCP'),
            'Endia Beal, MoCP')

    def test_name_with_lowercase_particle(self):
        """回归点：姓名里的粒子词（de/van/von…）不能被截断。

        2026-11-20：'photographer Robin de Puy says' 只抽到 'Robin'，
        推送到群里的摄影师署名缺姓氏。
        """
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description(
                '... who photographer Robin de Puy says was often perched on her shoulder'),
            'Robin de Puy')
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description('photographer Vincent van Gogh says'),
            'Vincent van Gogh')
        self.assertEqual(
            natgeo_daily.normalize_credit('Robin de Puy'), 'Robin de Puy')

    def test_organization_name_still_rejected(self):
        """加了粒子词不能把机构名放进来：'National Geographic Pristine Seas' 仍不认。"""
        self.assertIsNone(natgeo_daily.normalize_credit('National Geographic Pristine Seas'))
        self.assertIsNone(natgeo_daily.normalize_credit('National Geographic'))

    def test_signature_ends_at_sentence_boundary(self):
        """回归点：署名后面的正文不能被吸进来。

        2026-11-20：'Photograph by Emre Çaylak. His work spans ...' 抽成
        'Emre Çaylak. His'，多了一个 ' His'。
        """
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description(
                'Photograph by Emre Çaylak. His work spans four continents.'),
            'Emre Çaylak')

    def test_institution_after_comma_is_dropped(self):
        """回归点：'Steve Winter, National Geographic' 里的机构名不能进署名。"""
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description(
                'Photograph by Steve Winter, National Geographic'),
            'Steve Winter')
        self.assertEqual(
            natgeo_daily.normalize_credit('Steve Winter, National Geographic'),
            'Steve Winter')

    def test_name_suffix_is_kept(self):
        self.assertEqual(
            natgeo_daily.extract_photographer_from_description(
                'Photograph by Carlton Ward Jr. He is based in Maine.'),
            'Carlton Ward Jr')

    def test_lowercase_phrase_is_not_a_name(self):
        self.assertIsNone(natgeo_daily.extract_photographer_from_description(
            'The photographer notes that the market was quiet that day.'))

    def test_empty_description(self):
        self.assertIsNone(natgeo_daily.extract_photographer_from_description(''))


class CreditFallbackTests(unittest.TestCase):
    """署名不在 og:description 正文时的兜底：图注 + 主图 JSON。"""

    CAPTION_HTML = (
        '<span aria-label="Manu San Félix, National Geographic Pristine Seas" '
        'class="RichText Caption__Credit">Manu San Félix, National Geographic Pristine Seas</span>'
    )
    JSON_HTML = (
        '{"rt":"https://i.natgeofe.com/x.jpg","src":"https://i.natgeofe.com/x.jpg",'
        '"altText":"Bright blue giant clams with wavy mantles.",'
        '"crdt":"Manu San Félix, National Geographic Pristine Seas",'
        '"dsc":"Giant clams (Tridacna maxima) ..."}'
    )

    def test_caption_credit_is_used(self):
        self.assertEqual(
            natgeo_daily.extract_photographer_from_html(self.CAPTION_HTML), 'Manu San Félix')

    def test_json_credit_is_used(self):
        self.assertEqual(
            natgeo_daily.extract_photographer_from_html(self.JSON_HTML), 'Manu San Félix')

    def test_organization_only_is_not_a_person(self):
        """机构名不是人名：超过 3 个词 → 不认。"""
        self.assertIsNone(natgeo_daily.normalize_credit('National Geographic Pristine Seas'))

    def test_normalize_credit_keeps_credential_only(self):
        self.assertEqual(natgeo_daily.normalize_credit('Endia Beal, MoCP'), 'Endia Beal, MoCP')
        self.assertEqual(
            natgeo_daily.normalize_credit('Manu San Félix, National Geographic Pristine Seas'),
            'Manu San Félix')
        self.assertEqual(natgeo_daily.normalize_credit('  Manu San Félix '), 'Manu San Félix')

    def test_extract_from_page_prefers_description(self):
        html = (
            '<meta property="og:title" content="Electric Reef">'
            '<meta property="og:description" content="A boy in dress. Photograph by Benjamin Pawlica">'
            '<meta property="og:image" content="https://i.natgeofe.com/x.jpg">'
            + self.CAPTION_HTML
        )
        photo = natgeo_daily.extract_from_page(html, 'https://www.nationalgeographic.com/photo-of-the-day/')
        self.assertIsNotNone(photo)
        self.assertEqual(photo.photographer, 'Benjamin Pawlica')

    def test_extract_from_page_falls_back_to_caption(self):
        html = (
            '<meta property="og:title" content="Electric Reef">'
            '<meta property="og:description" content="Giant clams spread their mantles.">'
            '<meta property="og:image" content="https://i.natgeofe.com/x.jpg">'
            + self.CAPTION_HTML
        )
        photo = natgeo_daily.extract_from_page(html, 'https://www.nationalgeographic.com/photo-of-the-day/')
        self.assertIsNotNone(photo)
        self.assertEqual(photo.photographer, 'Manu San Félix')


class SidecarContractTests(unittest.TestCase):
    """2026-12-07 统一推送契约：不推送，落盘 JSON + 消息 sidecar。"""

    def test_no_push_symbols(self):
        """脚本不再持有推送实现（防回潮：推送只能走 task-web deliver）。"""
        for name in ('push_to_dingtalk', '_load_dingtalk_push', '_push_exit_code'):
            self.assertFalse(hasattr(natgeo_daily, name), f'不应再有 {name}')

    def test_markdown_contains_all_fields(self):
        photo = natgeo_daily.PhotoItem(
            title='Electric Reef', description='Desc.',
            translated_description='译文。',
            image_url='https://i.natgeofe.com/x.jpg',
            page_url='https://example.com/p', date='2026-12-07',
            photographer='Nico Ferri')
        md = natgeo_daily.build_dingtalk_markdown(photo)
        self.assertIn('### 国家地理 · Electric Reef', md)
        self.assertIn('Nico Ferri', md)
        self.assertIn('译文。', md)
        self.assertIn('![photo](https://i.natgeofe.com/x.jpg)', md)

    def test_main_writes_json_and_sidecar(self):
        """main 的落盘契约：task-web deliver 的 payload_from_path 依赖 sidecar。"""
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            fake_script = (Path(tmp) / 'photo' / 'natgeo-daily' / 'scripts'
                           / 'natgeo_daily.py')
            data_dir = fake_script.parent.parent / 'data'
            html = ('<meta property="og:title" content="Electric Reef">'
                    '<meta property="og:description" content="A reef. Photograph by Nico Ferri">'
                    '<meta property="og:image" content="https://i.natgeofe.com/x.jpg">')
            with patch.object(natgeo_daily, 'fetch_page', return_value=html), \
                    patch.object(natgeo_daily, '__file__', str(fake_script)):
                code = natgeo_daily.main()
            self.assertEqual(code, 0)
            files = sorted(p.name for p in data_dir.iterdir())
            self.assertTrue(any(n.startswith('natgeo_photo_') for n in files), files)
            sidecars = [p for p in data_dir.glob('natgeo_msg_*.md')]
            self.assertEqual(len(sidecars), 1)
            self.assertIn('Electric Reef', sidecars[0].read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
