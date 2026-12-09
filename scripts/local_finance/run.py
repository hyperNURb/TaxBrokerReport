#!/usr/bin/env python3
"""Run the local CLI against a verified preparation package. Never imports into eDavki."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


def verify(prepared):
    audit = json.loads((prepared / 'audit.json').read_text())
    if audit.get('format') != 'local-finance-v1' or not audit.get('normalized_files'):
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
        cmd = [str(binary.resolve()), 'report', '--year', str(year), '--taxpayer', str(taxpayer.resolve()),
               *files, '--no-input', '--self-report', '--support-report', '--out', str((output / str(year)).resolve())]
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
