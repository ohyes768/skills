import importlib.util
import io
import pathlib
import unittest
import zipfile

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / 'scripts' / 'ledger.py'


class LedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SCRIPT.exists():
            raise AssertionError('Reusable ledger analyzer has not been implemented')
        spec = importlib.util.spec_from_file_location('ledger', SCRIPT)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def row(self, id, desc, inc='', out='', time='2026-10-15 20:04:33'):
        return [id, time, desc, '', 'nickname', 'member', inc, out]

    def analyze(self, data):
        return self.mod.analyze_table([self.mod.HEADERS] + data, 'fixture.csv')

    def test_partial_refund_and_direction(self):
        report = self.analyze([
            self.row('t1', '转入', '1000'),
            self.row('p1', '已退款 - 商品', out='100'),
            self.row('p1_r', '退款-商品', inc='40'),
            self.row('t2', '转出到余额', out='200'),
            self.row('p3', '收钱码收款', out='20'),
            self.row('p4', '文胸定金', out='20'),
            self.row('p5', '文胸定金', out='20'),
            self.row('p6', '商品', out='50'),
        ])
        self.assertEqual(report['gross_income'], '1040.00')
        self.assertEqual(report['gross_outflow'], '410.00')
        self.assertEqual(report['net_consumption'], '170.00')
        self.assertEqual(report['balance_change'], '630.00')
        self.assertEqual(report['refund_matches'][0]['status'], 'partial')
        self.assertEqual(len(report['possible_duplicate_groups']), 1)
        self.assertEqual(report['record_count'], 8)
        self.assertIsNone(report['ending_balance'])

    def test_unmatched_refund_is_not_fabricated(self):
        report = self.analyze([self.row('old_refund', '退款-上期订单', inc='80')])
        self.assertEqual(report['net_consumption'], '-80.00')
        self.assertEqual(report['refund_matches'][0]['status'], 'unmatched')

    def test_duplicate_ids_are_preserved_and_flagged(self):
        r = self.row('same', '商品', out='10')
        report = self.analyze([r, r])
        self.assertEqual(report['record_count'], 2)
        self.assertEqual(report['gross_outflow'], '20.00')
        self.assertEqual(report['duplicate_ids'], ['same'])

    def test_unknown_income_is_not_transfer(self):
        report = self.analyze([self.row('x', '未知入账', inc='5')])
        self.assertEqual(report['other_income'], '5.00')
        self.assertEqual(report['transfer_in'], '0.00')

    def test_refund_matches_full_id_and_flags_ambiguous_prefixes(self):
        report = self.analyze([self.row('a_b', '商品', out='100'),
                               self.row('a_b_r', '退款-商品', inc='40')])
        self.assertEqual(report['refund_matches'][0]['original_id'], 'a_b')
        self.assertEqual(report['refund_matches'][0]['status'], 'partial')
        report = self.analyze([self.row('a', '商品', out='100'),
                               self.row('a_b', '商品', out='100'),
                               self.row('a_b_r', '退款-商品', inc='40')])
        self.assertEqual(report['refund_matches'][0]['status'], 'ambiguous')

    def test_formula_workbook_is_rejected(self):
        import openpyxl
        book = openpyxl.Workbook()
        book.active.append(self.mod.HEADERS)
        book.active.append(self.row('x', '商品', out='=1+2'))
        stream = io.BytesIO()
        book.save(stream)
        with self.assertRaisesRegex(ValueError, 'Formula'):
            self.mod.read_table(stream.getvalue(), '.xlsx')

    def test_ambiguous_or_malformed_rows_fail(self):
        for data in [
            [self.row('x', '商品', out='oops')],
            [self.row('x', '商品', inc='2', out='3')],
            [self.row('x', '商品', out='-2')],
            [self.row('x', '商品', out='NaN')],
            [self.row('x', '商品', out='1.001')],
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.analyze(data)

    def test_csv_with_preamble_and_bom(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            p = pathlib.Path(directory) / 'statement.csv'
            p.write_text('账单说明\n' + ','.join(self.mod.HEADERS) + '\nx,2026-10-01 10:00:00,商品,,,,,1.20\n', encoding='utf-8-sig')
            report = self.mod.analyze_path(p)
            self.assertEqual(report['net_consumption'], '1.20')

    def test_zip_requires_member_selection(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            p = pathlib.Path(directory) / 'many.zip'
            with zipfile.ZipFile(p, 'w') as archive:
                archive.writestr('a.csv', ','.join(self.mod.HEADERS))
                archive.writestr('b.csv', ','.join(self.mod.HEADERS))
            with self.assertRaisesRegex(ValueError, 'multiple'):
                self.mod.analyze_path(p)

    def test_xlsx_with_incorrect_export_dimensions(self):
        import openpyxl
        book = openpyxl.Workbook()
        book.active.append(self.mod.HEADERS)
        book.active.append(self.row('x', '商品', out='12.34'))
        stream = io.BytesIO()
        book.save(stream)
        fixed = io.BytesIO()
        import re
        with zipfile.ZipFile(stream) as source, zipfile.ZipFile(fixed, 'w') as dest:
            for info in source.infolist():
                payload = source.read(info)
                if info.filename == 'xl/worksheets/sheet1.xml':
                    payload = re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1"', payload)
                dest.writestr(info, payload)
        table = self.mod.read_table(fixed.getvalue(), '.xlsx')
        self.assertEqual(self.mod.analyze_table(table, 'synthetic.xlsx')['net_consumption'], '12.34')


if __name__ == '__main__':
    unittest.main()
