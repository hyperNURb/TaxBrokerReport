#!/usr/bin/env python3
"""Run the local CLI against a verified preparation package. Never imports into eDavki."""
import argparse
import csv
import io
import re
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess


def verify(prepared):
    audit = json.loads((prepared / 'audit.json').read_text())
    if audit.get('format') not in {'local-finance-v1', 'local-finance-v2'} or not audit.get('normalized_files'):
        raise ValueError('Not a versioned preparation package with checksums')
    files = []
    for broker in ['trading212', 'revolut']:
        name = f'{broker}-normalized.csv'
        if name in audit['normalized_files']:
            path = prepared / name
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != audit['normalized_files'][name]['sha256']:
                raise ValueError('Normalized file changed; create a new preparation package')
            files.extend([f'--{broker}-normalized', str(path.resolve())])
    if not files:
        raise ValueError('No normalized broker files')
    return audit, files


def run(binary, prepared, taxpayer, years, output):
    audit, files = verify(prepared)
    if not set(years).issubset(audit['years']):
        raise ValueError('Requested year outside preparation scope')
    if output.exists():
        raise ValueError('Output exists; previous reports must not be overwritten')
    if not binary.is_file() or not taxpayer.is_file():
        raise ValueError('Binary or private taxpayer file missing')
    output.mkdir(parents=True, mode=0o700)
    results = []
    for year in years:
        input_dir = output / str(year) / 'inputs'
        input_dir.mkdir(parents=True)
        selection = []
        selected_files = []
        for option, name in zip(files[::2], files[1::2]):
            source = Path(name)
            raw = source.read_bytes()
            if hashlib.sha256(raw).hexdigest() != audit['normalized_files'][source.name]['sha256']:
                raise ValueError('Normalized file changed while selecting year inputs')
            with io.StringIO(raw.decode('utf-8-sig')) as h:
                reader = csv.DictReader(h)
                fields = reader.fieldnames
                rows = list(reader)
            chosen = []
            for index, row in enumerate(rows, 2):
                event_date = date.fromisoformat(row['date'])
                scope = row.get('adapter_scope', 'all')
                if scope == 'income':
                    keep = event_date.year == year
                    reason = 'income_in_selected_tax_year' if keep else 'income_outside_selected_tax_year'
                elif scope == 'income_correction':
                    # Refund booked later can change a prior year. No automatic allocation.
                    matched = re.search(r'\b(20\d{2})\b', row.get('description', ''))
                    target = int(matched.group()) if matched else None
                    keep = target is None or year in {target, event_date.year}
                    reason = 'correction_may_affect_year' if keep else 'correction_other_year'
                else:
                    keep = event_date <= date(year + 1, 1, 30)
                    reason = 'capital_history_and_30day_window' if keep else 'after_capital_history_window'
                entry = {'prepared_file': source.name, 'prepared_row': index, 'included': keep, 'reason': reason}
                if keep:
                    entry['run_file'] = source.name
                    entry['run_row'] = len(chosen) + 2
                    chosen.append(row)
                selection.append(entry)
            if chosen:
                destination = input_dir / source.name
                with destination.open('w', newline='') as h:
                    writer = csv.DictWriter(h, fields)
                    writer.writeheader()
                    writer.writerows(chosen)
                selected_files.extend([option, str(destination.resolve())])
        (input_dir / 'selection.json').write_text(json.dumps(selection, indent=2) + '\n')

        cmd = [str(binary.resolve()), 'report', '--year', str(year), '--taxpayer', str(taxpayer.resolve()),
               *selected_files, '--no-input', '--self-report', '--support-report', '--out', str((output / str(year)).resolve())]
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        (output / f'{year}-stdout.txt').write_text(completed.stdout)
        (output / f'{year}-stderr.txt').write_text(completed.stderr)
        results.append({'year': year, 'exit_code': completed.returncode,
                        'xml_files': [p.name for p in (output / str(year)).glob('*.xml')]})
    # Exit 1 from this CLI means blocked/pending, not an instruction to bypass a blocker.
    # A generated XML also remains a review draft. Income workflow differs from KDVP; see upstream.
    (output / 'run-results.json').write_text(json.dumps({'status': 'REVIEW_ONLY_NOT_FOR_FILING',
        'prepared_audit_sha256': hashlib.sha256((prepared / 'audit.json').read_bytes()).hexdigest(),
        'results': results}, indent=2) + '\n')
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ['binary', 'prepared', 'taxpayer', 'out']:
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--year', type=int, nargs='+', required=True)
    args = parser.parse_args()
    try:
        results = run(args.binary, args.prepared, args.taxpayer, args.year, args.out)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(2, f'Local run stopped: {exc}\n')
    print(json.dumps(results))
