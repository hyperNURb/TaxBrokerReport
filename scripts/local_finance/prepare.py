#!/usr/bin/env python3
"""Offline, fail-closed preparation for the local fork. No submission/network code.

Input manifest and taxpayer data stay outside Git. Every input record has an audit entry;
unsupported or unconfirmed income produces a blocking parser row, never a silent omission.
"""
from __future__ import annotations
import argparse
import collections
import csv
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

COLUMNS = 'datetime date category type asset_class name symbol shares price amount fee tax currency original_amount original_currency fx_rate description transaction_id adapter_broker'.split()
T212_REQUIRED = ['Action', 'Time (UTC)', 'ISIN', 'Ticker', 'Name', 'ID', 'No. of shares', 'Price / share', 'Currency (Price / share)', 'Total', 'Currency (Total)']
ROBO_REQUIRED = ['Date', 'Ticker', 'Type', 'Quantity', 'Price per share', 'Total Amount', 'Currency', 'FX Rate']
CLASSES = {'STOCK', 'FUND', 'BOND', 'DERIVATIVE', 'CRYPTO', 'PRIVATE_FUND', 'UNKNOWN'}


def number(text: str, *, empty: bool = False) -> Decimal:
    if not text and empty:
        return Decimal(0)
    if not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)', text):
        raise ValueError('Invalid plain decimal')
    value = Decimal(text)
    if not value.is_finite() or abs(value) > Decimal('1e14'):
        raise ValueError('Decimal out of bounds')
    return value


def plain(value: Decimal) -> str:
    return format(value, 'f')


def currency(code: str, value: Decimal) -> tuple[str, Decimal]:
    # GBX is pence, not an ECB currency; converting pence to pounds is a unit conversion.
    if code == 'GBX':
        return 'GBP', value / 100
    if not re.fullmatch('[A-Z]{3}', code):
        raise ValueError('Invalid currency')
    return code, value


def money(text: str, code: str) -> Decimal:
    prefix = code + ' '
    if not text.startswith(prefix):
        raise ValueError('Amount currency prefix does not match the row')
    return number(text[len(prefix):])


def rows_of(path: Path, required: list[str]):
    raw = path.read_bytes()
    if len(raw) > 100 * 1024 * 1024:
        raise ValueError('Input too large')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')), strict=True)
    header = reader.fieldnames or []
    if len(header) != len(set(header)) or any(k not in header for k in required):
        raise ValueError(f'Invalid columns in {path.name}')
    rows = list(reader)
    if any(None in r or any(v is None for v in r.values()) for r in rows):
        raise ValueError(f'Invalid field count in {path.name}')
    return raw, rows


def timestamp(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('Timestamp must include a timezone')
    return value.astimezone(timezone.utc)


def base_row(broker: str, row: dict, when: datetime, action: str) -> dict:
    result = dict.fromkeys(COLUMNS, '')
    result.update(datetime=when.isoformat().replace('+00:00', 'Z'), date=when.date().isoformat(),
                  category='CASH', type='ADAPTER_REVIEW_REQUIRED', asset_class='UNKNOWN',
                  name=row.get('Name', ''), symbol=row.get('ISIN', ''),
                  description=action, transaction_id=row.get('ID', ''), adapter_broker=broker + '-v1')
    return result


def trade(out: dict, *, buy: bool, units: Decimal, price: Decimal, code: str):
    if units <= 0 or price < 0:
        raise ValueError('Trade units must be positive and price nonnegative')
    code, price = currency(code, price)
    out.update(category='TRADING', type='BUY' if buy else 'SELL', shares=plain(units if buy else -units),
               price=plain(price), currency=code,
               amount=plain((-1 if buy else 1) * units * price))


def normalize_t212(row: dict, policy: dict) -> tuple[dict, list[str]]:
    when = timestamp(row['Time (UTC)'])
    action = row['Action']
    out = base_row('trading212', row, when, action)
    review = []
    asset = policy.get('asset_classes', {}).get(row['ISIN'], 'UNKNOWN')
    if asset not in CLASSES:
        raise ValueError('Unsupported explicit asset class')
    out['asset_class'] = asset
    if action in {'Market buy', 'Limit buy', 'Stop buy', 'Market sell', 'Limit sell', 'Stop sell'}:
        if not row['ISIN'] or not row['Name'] or not row['ID']:
            raise ValueError('Trade identity missing')
        trade(out, buy=action.endswith('buy'), units=number(row['No. of shares']),
              price=number(row['Price / share']), code=row['Currency (Price / share)'])
        if asset == 'UNKNOWN':
            review.append('asset_class_not_confirmed')
        elif asset in {'DERIVATIVE', 'CRYPTO', 'PRIVATE_FUND'}:
            out['type'] = 'ADAPTER_REVIEW_REQUIRED'
            review.append('asset_class_requires_separate_reporting:' + asset)
        # Preserve fees in audit; no tax deductibility or same-currency sum is assumed.
        for field in ('Currency conversion fee', 'Stamp duty reserve tax', 'Charge amount'):
            if row.get(field) and number(row[field]) != 0:
                review.append('fee_preserved_in_audit_not_added_to_tax_basis:' + field)
    elif action in {'Deposit', 'Withdrawal'}:
        out.update(type='CUSTOMER_INBOUND' if action == 'Deposit' else 'CUSTOMER_OUTBOUND_REQUEST')
    elif action.startswith('Dividend ('):
        # The CSV total is cash credited. It alone does not establish a gross dividend, payer,
        # fund-distribution type or foreign tax credit. Never guess price/share is gross or net.
        review.append('dividend_gross_basis_and_classification_require_primary_statement')
    elif action == 'Interest on cash':
        review.append('cash_interest_payer_and_legal_classification_unconfirmed')
    elif action == 'Lending interest':
        review.append('lending_income_classification_unconfirmed')
    elif action in {'Dividend adjustment', 'Result adjustment'}:
        review.append('correction_requires_link_to_original_event')
    elif action.startswith('Stock split '):
        review.append('split_pair_requires_verified_ratio_and_basis')
    else:
        review.append('unsupported_action:' + action)
    return out, review


def normalize_robo(row: dict, policy: dict) -> tuple[dict, list[str]]:
    when = timestamp(row['Date'])
    action = row['Type']
    out = base_row('revolut', row, when, action)
    instrument = policy.get('revolut_instruments', {}).get(row['Ticker'])
    review = []
    if instrument:
        out.update(symbol=instrument['isin'], name=instrument['name'], asset_class=instrument['asset_class'])
        if instrument['asset_class'] not in CLASSES:
            raise ValueError('Unsupported Revolut asset class')
    if action in {'BUY - MARKET', 'SELL - MARKET'}:
        if not instrument:
            review.append('revolut_ticker_requires_documented_isin_mapping')
        else:
            trade(out, buy=action.startswith('BUY'), units=number(row['Quantity']),
                  price=money(row['Price per share'], row['Currency']), code=row['Currency'])
            if instrument['asset_class'] == 'UNKNOWN':
                review.append('asset_class_not_confirmed')
            elif instrument['asset_class'] in {'DERIVATIVE', 'CRYPTO', 'PRIVATE_FUND'}:
                out['type'] = 'ADAPTER_REVIEW_REQUIRED'
                review.append('asset_class_requires_separate_reporting:' + instrument['asset_class'])
            # Broker total is rounded; retain it separately, don't replace the execution price.
            number(plain(money(row['Total Amount'], row['Currency'])))
    elif action == 'DIVIDEND':
        review.append('robo_distribution_gross_withholding_and_payer_unconfirmed')
    elif action == 'ROBO MANAGEMENT FEE':
        review.append('management_fee_preserved_not_deducted_automatically')
    else:
        review.append('unsupported_action:' + action)
    return out, review


def prepare(config: dict, output: Path, *, config_dir: Path):
    if output.exists():
        raise ValueError('Output exists; choose a new run directory (never overwrite previous drafts)')
    policy = config.get('policy', {})
    years = config.get('years', [2022, 2023, 2024, 2025])
    if not years or any(type(y) is not int or y < 2020 or y > 2100 for y in years):
        raise ValueError('Invalid years')
    sources, audit, normalized, counts, seen_files, identities = [], [], collections.defaultdict(list), collections.Counter(), set(), {}
    for spec in config['inputs']:
        broker = spec['broker']
        if broker not in {'trading212', 'revolut'}:
            raise ValueError('Only native Trading212 / Revolut Robo input is supported by this adapter')
        path = Path(spec['path']).expanduser()
        if not path.is_absolute():
            path = config_dir / path
        raw, rows = rows_of(path, T212_REQUIRED if broker == 'trading212' else ROBO_REQUIRED)
        digest = hashlib.sha256(raw).hexdigest()
        source_id = len(sources)
        sources.append({'source_id': source_id, 'path': str(path), 'sha256': digest, 'bytes': len(raw),
                        'rows': len(rows), 'broker': broker})
        if (broker, digest) in seen_files:
            sources[-1]['duplicate_file_skipped'] = True
            continue
        seen_files.add((broker, digest))
        for index, row in enumerate(rows, 2):
            # Read and validate every row, even outside the selected years; no silent bad rows.
            try:
                with localcontext() as ctx:
                    ctx.prec = 60
                    out, review = (normalize_t212 if broker == 'trading212' else normalize_robo)(row, policy)
                when = timestamp(out['datetime'])
            except (ValueError, KeyError, InvalidOperation) as exc:
                raise ValueError(f'{path.name}: row {index}: {exc}') from exc
            relevant = when.year <= max(years) + 1  # includes the year after for loss-rule history
            ident = row.get('ID', '')
            duplicate = False
            if ident:
                key = (broker, ident)
                fingerprint = json.dumps({k: v for k, v in row.items() if v}, sort_keys=True)
                if key in identities:
                    if identities[key] != fingerprint:
                        raise ValueError(f'{path.name}: conflicting broker ID at row {index}')
                    duplicate = True
                else:
                    identities[key] = fingerprint
            # Rows without IDs are kept with multiplicity. We do not invent broker transaction IDs
            # from date/amount. Overlapping exports without IDs block safe report generation.
            if not ident and broker == 'revolut':
                review.append('no_broker_transaction_id_overlap_requires_review')
            audit.append({'source_id': source_id, 'source_row': index, 'broker': broker,
                          'year': when.year, 'action': row.get('Action', row.get('Type')),
                          'raw': row, 'normalized': out, 'review': review,
                          'duplicate_by_broker_id': duplicate, 'included_in_history': relevant and not duplicate,
                          'normalized_file': f'{broker}-normalized.csv' if relevant and not duplicate else None,
                          'normalized_row': len(normalized[broker]) + 2 if relevant and not duplicate else None})
            if relevant and not duplicate:
                normalized[broker].append(out)
                counts[(when.year, broker, row.get('Action', row.get('Type')))] += 1
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.taxbroker-', dir=output.parent))
    try:
        os.chmod(stage, 0o700)
        for broker, rows in normalized.items():
            with (stage / f'{broker}-normalized.csv').open('w', newline='') as h:
                writer = csv.DictWriter(h, COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
        manifest = {'format': 'local-finance-v1', 'status': 'REVIEW_ONLY_NOT_FOR_FILING',
                    'years': years, 'sources': sources, 'policy': policy,
                    'normalized_files': {f.name: {'sha256': hashlib.sha256(f.read_bytes()).hexdigest(), 'bytes': f.stat().st_size} for f in stage.glob('*-normalized.csv')},
                    'counts': [{'year': y, 'broker': b, 'action': a, 'rows': n} for (y, b, a), n in sorted(counts.items())],
                    'records': audit,
                    'limits': ['UTC date from source retained; Slovenian tax-date treatment requires review',
                               'Income with unconfirmed gross/payer/type emits blocking rows, never silently dropped',
                               'Trade asset class stays UNKNOWN unless explicitly mapped',
                               'GBX converted to GBP at 100 pence per pound',
                               'No crypto/staking/Carta/Zenput support; no submission or network requests',
                               'Originals unchanged; normalized row + this manifest maps to original source row',
                               'Missing corporate actions outside CSV not inferred; reconcile with annual statements',
                               'Cross-broker FIFO needs complete verified history, not a balance snapshot']}
        (stage / 'audit.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
        (stage / 'README.md').write_text('# Local audit — NOT FOR FILING\n\n'
            'audit.json contains every source row, SHA-256, source path, decisions and limits.\n'
            'Normalized CSVs use the internal interchange grammar; they are not Trade Republic exports.\n'
            'Run the local fork with --trading212-normalized / --revolut-normalized and --no-input.\n'
            'Unresolved records block reports. Do not remove blockers just to obtain XML.\n'
            'No prior draft or original was overwritten. No files have been submitted.\n')
        if output.exists():
            raise ValueError('Parallel output creation; refusing overwrite')
        stage.rename(output)
    except BaseException:
        shutil.rmtree(stage)
        raise
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    try:
        result = prepare(json.loads(args.config.read_text()), args.out, config_dir=args.config.parent)
    except (ValueError, OSError, csv.Error) as exc:
        parser.exit(2, f'Preparation failed: {exc}\n')
    print(json.dumps({'status': result['status'], 'source_files': len(result['sources']),
                      'records': len(result['records']), 'review_records': sum(bool(x['review']) for x in result['records'])}))

if __name__ == '__main__':
    main()
