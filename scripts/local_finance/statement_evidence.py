"""Read local Trading 212 annual PDFs; all values remain private in the run package."""
import hashlib
import re
import subprocess
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ISIN = re.compile(r'[A-Z]{2}[A-Z0-9]{9}\d')


def amount(text):
    if not re.fullmatch(r'-?[€$£p]?-?[\d,]+(?:\.\d+)?', text):
        raise ValueError('Invalid annual-statement amount')
    return Decimal(text.replace('€', '').replace('$', '').replace('£', '').replace('p', '').replace(',', ''))


def parse_layout(text, source):
    result = {'source': source, 'incomes': [], 'positions': [], 'other_transactions': [], 'text': text}
    section = None
    for page_number, page in enumerate(text.split('\f'), 1):
        for line_number, line in enumerate(page.splitlines(), 1):
            value = line.strip()
            if 'Invest account - dividend overview' in value:
                section = 'equity_dividend'
            elif 'Invest account - distribution overview' in value:
                section = 'fund_distribution'
            elif 'Invest account - other transactions' in value:
                section = 'other'
            elif 'Invest account - open positions' in value:
                section = 'positions'
            elif value.startswith('Invest account -'):
                section = None
            fields = re.split(r'\s{2,}', value)
            if section == 'other' and len(fields) == 3 and fields[0] in {'Dividend', 'Result Adjustment'}:
                result['other_transactions'].append({'type': fields[0], 'description': fields[1],
                    'value': str(amount(fields[2])), 'evidence': {**source, 'page': page_number, 'line': line_number}})
            if len(fields) > 1 and ISIN.fullmatch(fields[1]):
                evidence = {**source, 'page': page_number, 'line': line_number}
                if section == 'positions' and len(fields) == 7:
                    result['positions'].append({'isin': fields[1], 'name': fields[0],
                        'broker_class': fields[2], 'evidence': evidence})
                elif section in {'equity_dividend', 'fund_distribution'}:
                    if len(fields) != 12:
                        raise ValueError('Annual income row has an unexpected layout')
                    name, isin, country, units, paid, unit_gross, gross, fx, gross_eur, rate, wht, net = fields
                    result['incomes'].append({'name': name, 'isin': isin, 'country': country,
                        'quantity': str(Decimal(units)), 'paid_printed': datetime.strptime(paid, '%d.%m.%Y %H:%M').isoformat(),
                        'unit_gross_printed': unit_gross, 'gross_printed': gross, 'gross': str(amount(gross)),
                        'gross_eur': str(amount(gross_eur)), 'wht_eur': '0' if wht == '-' else str(amount(wht)),
                        'net_eur': str(amount(net)), 'fx_printed': fx, 'wht_rate_printed': rate,
                        'kind': section, 'evidence': evidence})
    if not result['positions'] or not result['incomes']:
        raise ValueError('Annual statement has no recognized positions or income; refusing empty enrichment')
    return result


def load_pdf(path, executable='pdftotext'):
    path = Path(path)
    raw = path.read_bytes()
    if not raw.startswith(b'%PDF-') or len(raw) > 100 * 1024 * 1024:
        raise ValueError('Invalid or oversized local PDF')
    process = subprocess.run([executable, '-layout', '-', '-'], input=raw, capture_output=True, timeout=60, check=True)
    source = {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
              'extractor': 'pdftotext -layout'}
    return parse_layout(process.stdout.decode('utf-8'), source)


def income_candidates(row, statements):
    """Unique match only: ISIN, quantity, printed-minute (Cyprus clock), net cash and currency symbol.

    Annual printed times are matched on the Cyprus clock (Europe/Nicosia, including DST),
    independently of the Slovenian tax-date timezone. ISIN, quantity and net also must match.
    """
    when = datetime.fromisoformat(row['Time (UTC)'].replace('Z', '+00:00'))
    if when.tzinfo is None:
        raise ValueError('CSV source instant must include timezone')
    printed = when.astimezone(ZoneInfo('Europe/Nicosia')).replace(tzinfo=None)
    candidates = []
    for statement in statements:
        for item in statement['incomes']:
            if item['isin'] != row['ISIN']:
                continue
            if abs(Decimal(item['quantity']) - Decimal(row['No. of shares'])) > Decimal('0.00000001'):
                continue
            if abs((datetime.fromisoformat(item['paid_printed']) - printed).total_seconds()) >= 60:
                continue
            if row['Currency (Total)'] != 'EUR' or abs(Decimal(item['net_eur']) - Decimal(row['Total'])) > Decimal('0.01'):
                continue
            symbol = item['gross_printed'].lstrip('-')[0]
            allowed = {'€': {'EUR'}, '£': {'GBP'}, 'p': {'GBX'}, '$': {'USD', 'CAD', 'AUD', 'NZD', 'HKD', 'SGD'}}
            if row['Currency (Price / share)'] not in allowed.get(symbol, set()):
                continue
            candidates.append(item)
    return candidates


def match_income(row, statements):
    candidates = income_candidates(row, statements)
    return candidates[0] if len(candidates) == 1 else None


def load_robo_pnl(path):
    import csv
    import io
    path = Path(path)
    raw = path.read_bytes()
    source = {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
    rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig')), strict=True))
    incomes = []
    in_income = False
    for index, row in enumerate(rows, 1):
        if row and row[0] == 'Other income & fees':
            in_income = True
            continue
        if in_income and row and row[0] != 'Date':
            if len(row) != 9:
                raise ValueError('Unexpected Revolut income layout')
            paid, ticker, name, isin, country, gross, wht, net, code = row
            if not ISIN.fullmatch(isin) or code != 'EUR':
                raise ValueError('Unsupported Revolut income identifier or currency')
            tax_currency = {'$': 'USD', '€': 'EUR', '£': 'GBP'}.get(wht.lstrip('-')[:1])
            if not tax_currency:
                raise ValueError('Missing explicit Revolut withholding currency')
            incomes.append({'date': paid, 'ticker': ticker, 'name': name, 'isin': isin, 'country': country,
                'gross': str(Decimal(gross)), 'currency': code, 'wht': str(amount(wht)),
                'tax_currency': tax_currency, 'net': str(amount(net)), 'evidence': {**source, 'row': index}})
    if not incomes:
        raise ValueError('No recognized Revolut income evidence')
    return {'source': source, 'incomes': incomes}


def match_robo(row, statements):
    when = datetime.fromisoformat(row['Date'].replace('Z', '+00:00'))
    if when.tzinfo is None:
        raise ValueError('Revolut source instant must include timezone')
    day = when.astimezone(ZoneInfo('Europe/Ljubljana')).date().isoformat()
    text = row['Total Amount']
    code = row['Currency']
    if not text.startswith(code + ' '):
        raise ValueError('Revolut cash amount lacks its currency prefix')
    net = Decimal(text[len(code) + 1:])
    found = [i for s in statements for i in s['incomes'] if i['date'] == day and i['ticker'] == row['Ticker']
             and i['currency'] == code and Decimal(i['net']) == net]
    return found[0] if len(found) == 1 else None


def resolve_canceled_duplicates(records, statements):
    """Resolve only an explicit broker duplicate reversal, confirmed by both CSV and PDF.

    Equivalent positives are paired deterministically, without claiming their broker identity.
    No economic event is deleted: both positives and the reversal remain in the audit.
    """
    resolutions = []
    for correction in records:
        raw = correction['raw']
        if correction['broker'] != 'trading212' or correction['action'] != 'Dividend adjustment':
            continue
        match = re.fullmatch(r'(.+) - Duplicated dividend payment with ex-date (\d{4}-\d{2}-\d{2})', raw.get('Notes', ''))
        if not match or Decimal(raw['Total']) >= 0 or raw['Currency (Total)'] != 'EUR':
            continue
        issuer = match.group(1)
        moment = datetime.fromisoformat(raw['Time (UTC)'])
        candidates = [r for r in records if r['broker'] == 'trading212' and r['action'].startswith('Dividend (')
            and r['raw']['Name'] == issuer and r['raw']['Currency (Total)'] == 'EUR'
            and Decimal(r['raw']['Total']) == -Decimal(raw['Total'])
            and timedelta(0) <= moment - datetime.fromisoformat(r['raw']['Time (UTC)']) < timedelta(days=1)]
        if len(candidates) != 2 or candidates[0]['raw'] != candidates[1]['raw']:
            continue
        proofs = income_candidates(candidates[0]['raw'], statements)
        others = [o for s in statements for o in s.get('other_transactions', [])
                  if o['description'] == raw['Notes'] and Decimal(o['value']) == Decimal(raw['Total'])]
        if len(proofs) != 2 or len(others) != 1:
            continue
        same = lambda v: {k: val for k, val in v.items() if k != 'evidence'}
        if same(proofs[0]) != same(proofs[1]):
            continue
        kept, canceled = candidates
        if proofs[0]['kind'] != 'equity_dividend' or kept['normalized']['asset_class'] != 'STOCK' or 'manufactured' in kept['action'].lower():
            continue
        cur = kept['raw']['Currency (Price / share)']
        if cur == 'GBX':
            code, gross = 'GBP', Decimal(proofs[0]['gross']) / 100
        else:
            code, gross = cur, Decimal(proofs[0]['gross'])
        tax = Decimal(kept['raw'].get('Withholding tax') or '0')
        tax_cur = kept['raw'].get('Currency (Withholding tax)') or code
        if tax_cur == 'GBX':
            tax_cur, tax = 'GBP', tax / 100
        if gross < 0 or tax < 0:
            continue
        kept['normalized'].update(type='DIVIDEND', asset_class='STOCK', amount=format(gross, 'f'), currency=code,
                                  tax=format(-tax, 'f'), adapter_tax_currency=tax_cur)
        kept['income_evidence'] = proofs[0]
        kept['review'] = []
        canceled['normalized'].update(type='ADAPTER_REVIEW_REQUIRED', adapter_scope='info')
        canceled['income_evidence'] = proofs[1]
        canceled['review'] = ['duplicate_payment_canceled_by_explicit_broker_reversal']
        correction['normalized'].update(type='ADAPTER_REVIEW_REQUIRED', adapter_scope='info')
        correction['review'] = ['explicit_duplicate_reversal_linked_to_equivalent_payment_pair']
        resolution = {'kind': 'explicit_duplicate_payment_reversal',
            'positive_rows': [{'source_id': x['source_id'], 'source_row': x['source_row']} for x in candidates],
            'reversal_row': {'source_id': correction['source_id'], 'source_row': correction['source_row']},
            'annual_positive_evidence': [x['evidence'] for x in proofs], 'annual_reversal_evidence': others[0]['evidence'],
            'retained_tax_payments': 1, 'note': 'Equivalent positives paired deterministically; no broker ID inferred. All three cash records retained.'}
        for r in [kept, canceled, correction]:
            r['reconciliation'] = resolution
        resolutions.append(resolution)
    return resolutions
