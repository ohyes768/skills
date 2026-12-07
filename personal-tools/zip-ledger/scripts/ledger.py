"""Read-only analyzer for Alipay Small Wallet exports (xlsx/csv, optionally zipped)."""
import argparse
import calendar
import csv
import io
import json
import pathlib
import re
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

HEADERS = ['订单号', '交易时间', '交易说明', '备注', '操作人昵称', '操作人姓名', '收入金额', '支出金额']
LIMIT = 100 * 1024 * 1024
ZERO = Decimal('0')


def money(value):
    text = str(value or '').strip().replace(',', '')
    if not text:
        return ZERO
    try:
        result = Decimal(text)
    except InvalidOperation:
        raise ValueError('Invalid monetary value') from None
    if not result.is_finite() or result < 0 or result != result.quantize(Decimal('.01')):
        raise ValueError('Amounts must be finite, nonnegative, with at most two decimals')
    return result


def fmt(value):
    return format(value, '.2f')


def header_index(table):
    for i, row in enumerate(table[:100]):
        normalized = [str(v or '').strip().lstrip('\ufeff') for v in row]
        if all(h in normalized for h in HEADERS):
            if any(normalized.count(h) != 1 for h in HEADERS):
                raise ValueError('Duplicate column headers')
            return i, [normalized.index(h) for h in HEADERS]
    raise ValueError('Unsupported columns: expected Alipay Small Wallet export headers')


def analyze_table(table, source):
    start, columns = header_index(table)
    records = []
    for index, row in enumerate(table[start + 1:], start + 2):
        if not any(str(v or '').strip() for v in row):
            continue
        if len(row) <= max(columns):
            raise ValueError(f'Incomplete row {index}')
        values = [row[c] for c in columns]
        try:
            incoming, outgoing = money(values[6]), money(values[7])
            stamp = datetime.strptime(str(values[1]).strip(), '%Y-%m-%d %H:%M:%S')
            if incoming and outgoing:
                raise ValueError('Both income and expense are populated')
            if not incoming and not outgoing:
                raise ValueError('No nonzero transaction amount')
            if not isinstance(values[0], str) or not values[0].strip():
                raise ValueError('Order ID must be stored as text to preserve precision')
        except (ValueError, TypeError) as exc:
            raise ValueError(f'Invalid transaction row {index}: {exc}') from None
        desc = str(values[2] or '').strip()
        if incoming and desc.startswith('退款-'):
            kind = 'refund'
        elif incoming and desc == '转入':
            kind = 'transfer_in'
        elif outgoing and desc == '转出到余额':
            kind = 'transfer_out'
        elif incoming:
            kind = 'other_income'
        else:
            kind = 'purchase'
        records.append(dict(row=index, id=values[0].strip(), time=stamp.strftime('%Y-%m-%d %H:%M:%S'),
                            description=desc, note=str(values[3] or ''),
                            person=str(values[5] or values[4] or '未注明'),
                            income=incoming, outflow=outgoing, kind=kind))
    if not records:
        raise ValueError('No transactions found')
    if len(records) > 100000:
        raise ValueError('Too many transaction rows')
    gross_in = sum((r['income'] for r in records), ZERO)
    gross_out = sum((r['outflow'] for r in records), ZERO)
    sums = {kind: sum((r['income'] if kind != 'transfer_out' else r['outflow']
                      for r in records if r['kind'] == kind), ZERO)
            for kind in ['transfer_in', 'transfer_out', 'refund', 'other_income']}
    purchases = [r for r in records if r['kind'] == 'purchase']
    purchase_out = sum((r['outflow'] for r in purchases), ZERO)
    net = purchase_out - sums['refund']
    balance_change = gross_in - gross_out
    assert balance_change == sums['transfer_in'] - sums['transfer_out'] + sums['other_income'] - net
    counts = Counter(r['id'] for r in records)
    duplicates = sorted(k for k, count in counts.items() if count > 1)
    by_id = defaultdict(list)
    for r in purchases:
        by_id[r['id']].append(r)
    refunds_by_original = defaultdict(lambda: ZERO)
    matches = []
    warnings = []
    for r in records:
        if r['kind'] != 'refund':
            continue
        candidate_ids = [key for key in by_id if r['id'] == key or r['id'].startswith(key + '_')]
        candidates = [item for key in candidate_ids for item in by_id[key]]
        # IDs, rather than a title or a refund label, establish the linkage.
        if len(candidates) == 1:
            base = candidates[0]['id']
            refunds_by_original[base] += r['income']
            status = 'linked'
        else:
            status = 'ambiguous' if candidates else 'unmatched'
        matches.append(dict(refund_id=r['id'], original_id=candidates[0]['id'] if len(candidates) == 1 else None,
                            candidate_ids=candidate_ids,
                            amount=r['income'], status=status))
    for match in matches:
        if match['status'] == 'linked':
            base = match['original_id']
            refunded = refunds_by_original[base]
            paid = by_id[base][0]['outflow']
            match['status'] = 'full' if refunded == paid else ('partial' if refunded < paid else 'over_refund')
        if match['status'] in ('unmatched', 'ambiguous', 'over_refund'):
            warnings.append(f"Refund {match['refund_id']}: {match['status']}; review source records")
    possible = defaultdict(list)
    for r in purchases:
        possible[(r['time'], r['description'], r['outflow'], r['person'])].append(r['id'])
    groups = [ids for ids in possible.values() if len(set(ids)) > 1]
    for r in purchases:
        r['linked_refunds'] = refunds_by_original[r['id']] if len(by_id[r['id']]) == 1 else ZERO
        r['net_amount'] = r['outflow'] - r['linked_refunds']
    daily = defaultdict(lambda: ZERO)
    for r in records:
        if r['kind'] == 'purchase':
            daily[r['time'][:10]] += r['outflow']
        elif r['kind'] == 'refund':
            daily[r['time'][:10]] -= r['income']
    # Only an explicit export-period header authorizes full-month daily averages.
    preamble = '\n'.join(str(v or '') for row in table[:start] for v in row)
    period = re.search(r'自\[(\d{4})年(\d{1,2})月(\d{1,2})日\]至\[(\d{4})年(\d{1,2})月(\d{1,2})日\]', preamble)
    average = None
    declared_period = None
    if period:
        y, m, d, ey, em, ed = map(int, period.groups())
        first, last = datetime(y, m, d), datetime(ey, em, ed)
        if first > last:
            raise ValueError('Export period is reversed')
        if any(not (first.date().isoformat() <= r['time'][:10] <= last.date().isoformat()) for r in records):
            raise ValueError('Transaction falls outside declared export period')
        declared_period = [first.date().isoformat(), last.date().isoformat()]
        if (y, m) == (ey, em) and d == 1 and ed == calendar.monthrange(y, m)[1]:
            average = (net / ed).quantize(Decimal('.01'))
    people = []
    for person in sorted({r['person'] for r in records}):
        owned = [r for r in records if r['person'] == person]
        people.append(dict(person=person,
                           transfer_in=sum((r['income'] for r in owned if r['kind'] == 'transfer_in'), ZERO),
                           gross_outflow=sum((r['outflow'] for r in owned), ZERO)))
    if duplicates:
        warnings.append('Duplicate order IDs preserved; review before deduplication')
    if groups:
        warnings.append('Similar payments with distinct IDs preserved; these are only duplicate candidates')
    warnings.append('Opening/ending balances are unavailable; balance_change is not ending balance')
    result = dict(source=source, declared_period=declared_period,
                  observed_period=[min(r['time'] for r in records), max(r['time'] for r in records)],
                  record_count=len(records), purchase_count=len(purchases), refund_count=len(matches),
                  gross_income=gross_in, gross_outflow=gross_out, transfer_in=sums['transfer_in'],
                  transfer_out=sums['transfer_out'], refunds=sums['refund'], other_income=sums['other_income'],
                  purchase_outflow=purchase_out, net_consumption=net, balance_change=balance_change,
                  ending_balance=None, average_per_calendar_day=average, duplicate_ids=duplicates,
                  possible_duplicate_groups=groups, refund_matches=matches, people=people,
                  largest_purchases=sorted(purchases, key=lambda r: r['net_amount'], reverse=True)[:10],
                  daily_net_consumption=dict(sorted(daily.items())), warnings=warnings, records=records)
    # Decimal amounts are JSON strings so downstream consumers do not lose cents.
    return json.loads(json.dumps(result, ensure_ascii=False, default=fmt))


def read_table(payload, suffix, sheet=None):
    if suffix == '.csv':
        for encoding in ['utf-8-sig', 'gb18030']:
            try:
                return list(csv.reader(io.StringIO(payload.decode(encoding))))
            except UnicodeDecodeError:
                continue
        raise ValueError('Unsupported CSV encoding')
    if suffix == '.xlsx':
        try:
            import openpyxl
        except ImportError:
            raise ValueError('Missing openpyxl; install requirements.txt in an approved Python environment') from None
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            if sum(i.file_size for i in archive.infolist()) > LIMIT:
                raise ValueError('Expanded workbook exceeds size limit')
        book = openpyxl.load_workbook(io.BytesIO(payload), read_only=True, data_only=False)
        try:
            tables = []
            if sheet and sheet not in book.sheetnames:
                raise ValueError('Requested worksheet not found')
            for ws in ([book[sheet]] if sheet else book):
                # Alipay exports can declare A1 even when all ledger rows exist.
                # Scan actual cells, bounded below, rather than trusting dimensions.
                ws.reset_dimensions()
                table = []
                for row in ws.iter_rows():
                    if any(cell.data_type == 'f' for cell in row):
                        raise ValueError('Formula-bearing workbooks require a verified values-only export')
                    table.append([cell.value for cell in row])
                    if len(table) > 100100:
                        raise ValueError('Worksheet exceeds row limit')
                try:
                    header_index(table)
                except ValueError:
                    continue
                tables.append(table)
            if len(tables) != 1:
                raise ValueError('Expected exactly one ledger worksheet; select --sheet or inspect the format')
            return tables[0]
        finally:
            book.close()
    raise ValueError('Supported ledger formats are .xlsx and .csv; inspect other formats separately')


def analyze_path(path, password=None, member=None, sheet=None):
    path = pathlib.Path(path)
    if path.stat().st_size > LIMIT:
        raise ValueError('Input exceeds size limit')
    suffix = path.suffix.lower()
    if suffix != '.zip':
        return analyze_table(read_table(path.read_bytes(), suffix, sheet), path.name)
    # Read members in memory: archive paths can never write outside a workspace.
    def load(archive_type):
        with archive_type(path) as archive:
            infos = archive.infolist()
            if len(infos) > 128 or sum(i.file_size for i in infos) > LIMIT:
                raise ValueError('Archive exceeds member or expanded-size limit')
            candidates = [i for i in infos if not i.is_dir()
                          and not i.filename.startswith('__MACOSX/')
                          and pathlib.PurePosixPath(i.filename).suffix.lower() in ('.xlsx', '.csv')]
            if member:
                candidates = [i for i in candidates if i.filename == member]
            if len(candidates) != 1:
                raise ValueError('Archive has zero or multiple ledgers; inspect member names and use --member')
            info = candidates[0]
            if info.flag_bits & 1 and password is None:
                raise ValueError('Encrypted ZIP requires a password via --password-stdin')
            data = archive.read(info, pwd=password.encode('utf-8') if password is not None else None)
            if len(data) > LIMIT:
                raise ValueError('Expanded member exceeds size limit')
            return analyze_table(read_table(data, pathlib.PurePosixPath(info.filename).suffix.lower(), sheet), info.filename)
    try:
        return load(zipfile.ZipFile)
    except NotImplementedError:
        try:
            import pyzipper
        except ImportError:
            raise ValueError('AES ZIP requires optional pyzipper; no password cracking is attempted') from None
        return load(pyzipper.AESZipFile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=pathlib.Path)
    parser.add_argument('--member', help='Exact ZIP member name when more than one ledger is present')
    parser.add_argument('--sheet', help='Exact worksheet name')
    parser.add_argument('--password-stdin', action='store_true', help='Read one password line from stdin; never persist it')
    parser.add_argument('--ask-password', action='store_true', help='Prompt interactively with hidden input')
    args = parser.parse_args()
    if args.password_stdin and args.ask_password:
        parser.error('Choose either --password-stdin or --ask-password')
    password = sys.stdin.readline().rstrip('\r\n') if args.password_stdin else None
    if args.ask_password:
        import getpass
        import warnings
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                password = getpass.getpass('ZIP password: ')
        except getpass.GetPassWarning:
            parser.error('Hidden input is unavailable; use a tool with private stdin')
    try:
        result = analyze_path(args.path, password, args.member, args.sheet)
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        # Third-party exception strings can contain data; do not expose them verbatim.
        message = str(exc) if isinstance(exc, ValueError) else 'Unable to read input; check file integrity, access, and password'
        print(json.dumps(dict(status='error', message=message), ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
