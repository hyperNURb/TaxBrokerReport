import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import hashlib

spec = importlib.util.spec_from_file_location('runner', Path(__file__).parents[2] / 'scripts/local_finance/run.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class RunTest(unittest.TestCase):
    def package(self, p):
        data = b'synthetic data'
        (p / 'trading212-normalized.csv').write_bytes(data)
        (p / 'audit.json').write_text(json.dumps({'format': 'local-finance-v1', 'years': [2024],
            'normalized_files': {'trading212-normalized.csv': {'sha256': hashlib.sha256(data).hexdigest()}}}))

    def test_tampering_is_rejected_before_output_created(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.package(p)
            (p / 'trading212-normalized.csv').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                m.run(p / 'binary', p, p / 'taxpayer', [2024], p / 'out')
            self.assertFalse((p / 'out').exists())

    def test_unprepared_year_rejected_before_output_created(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.package(p)
            with self.assertRaises(ValueError):
                m.run(p / 'binary', p, p / 'taxpayer', [2025], p / 'out')
            self.assertFalse((p / 'out').exists())

    def test_explicit_broker_cli_option(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.package(p)
            audit, options = m.verify(p)
            self.assertEqual(options[0], '--trading212-normalized')
            self.assertEqual(audit['years'], [2024])


class SelectionTest(unittest.TestCase):
    def package(self, p, content):
        data = content.encode()
        (p / 'trading212-normalized.csv').write_bytes(data)
        (p / 'audit.json').write_text(json.dumps({'format': 'local-finance-v1', 'years': [2024],
            'normalized_files': {'trading212-normalized.csv': {'sha256': hashlib.sha256(data).hexdigest()}}}))
        (p / 'binary').touch();(p / 'taxpayer').touch()

    def test_future_income_is_omitted_but_prior_buys_and_30day_window_are_retained(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import csv
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.package(p, 'date,adapter_scope,description\n2022-01-02,capital,old-buy\n2025-01-30,capital,window-buy\n2025-01-31,capital,too-late\n2024-07-02,income,current-income\n2025-07-02,income,future-income\n')
            with patch.object(m.subprocess, 'run', return_value=SimpleNamespace(stdout='', stderr='', returncode=1)):
                m.run(p/'binary', p, p/'taxpayer', [2024], p/'out')
            with (p/'out/2024/inputs/trading212-normalized.csv').open() as h:
                rows = list(csv.DictReader(h))
            self.assertEqual([x['description'] for x in rows], ['old-buy', 'window-buy', 'current-income'])
            selection = json.loads((p/'out/2024/inputs/selection.json').read_text())
            self.assertEqual(len(selection), 5)
            self.assertEqual(selection[0]['prepared_row'], 2)
            self.assertEqual(selection[0]['run_row'], 2)

    def test_later_withholding_refund_reaches_affected_prior_year(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import csv
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.package(p, 'date,adapter_scope,description\n2025-06-02,income_correction,Dividend adjustment | 2024 US dividends withholding tax adjustment\n')
            with patch.object(m.subprocess, 'run', return_value=SimpleNamespace(stdout='', stderr='', returncode=1)):
                m.run(p/'binary', p, p/'taxpayer', [2024], p/'out')
            with (p/'out/2024/inputs/trading212-normalized.csv').open() as h:
                self.assertEqual(len(list(csv.DictReader(h))), 1)

if __name__ == '__main__':
    unittest.main()
