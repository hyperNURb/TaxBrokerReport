import csv
import importlib.util
import json
from pathlib import Path
import tempfile
import sys
sys.path.insert(0, str(Path(__file__).parents[2] / "scripts/local_finance"))
import unittest
from decimal import Decimal

spec = importlib.util.spec_from_file_location('prepare', Path(__file__).parents[2] / 'scripts/local_finance/prepare.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def row(**overrides):
    value = dict.fromkeys(m.T212_REQUIRED, '')
    value.update({'Action': 'Market buy', 'Time (UTC)': '2024-01-02 10:00:00+00:00',
                  'ISIN': 'XX0000000001', 'Ticker': 'TEST', 'Name': 'Synthetic Share', 'ID': 'synthetic-1',
                  'No. of shares': '2', 'Price / share': '100', 'Currency (Price / share)': 'GBX',
                  'Total': '2', 'Currency (Total)': 'GBP'})
    value.update(overrides)
    return value


class PrepareTest(unittest.TestCase):
    def test_pence_to_pounds_once_and_unknown_class_stays_unknown(self):
        out, review = m.normalize_t212(row(), {})
        self.assertEqual((out['currency'], Decimal(out['price']), Decimal(out['amount'])), ('GBP', Decimal(1), Decimal(-2)))
        self.assertEqual(out['asset_class'], 'UNKNOWN')
        self.assertIn('asset_class_not_confirmed', review)

    def test_dividend_is_not_silently_assumed_gross(self):
        out, review = m.normalize_t212(row(Action='Dividend (Dividend)', ID=''), {})
        self.assertEqual(out['type'], 'ADAPTER_REVIEW_REQUIRED')
        self.assertTrue(review)

    def test_adjustment_lending_split_and_unknown_are_blocking(self):
        for action in ['Dividend adjustment', 'Lending interest', 'Stock split open', 'Mystery action']:
            out, review = m.normalize_t212(row(Action=action), {})
            self.assertEqual(out['type'], 'ADAPTER_REVIEW_REQUIRED')
            self.assertTrue(review)

    def test_unsupported_tax_form_is_blocked_even_when_asset_class_is_known(self):
        out, review = m.normalize_t212(row(), {'asset_classes': {'XX0000000001': 'DERIVATIVE'}})
        self.assertEqual(out['type'], 'ADAPTER_REVIEW_REQUIRED')
        self.assertIn('asset_class_requires_separate_reporting:DERIVATIVE', review)

    def test_naive_date_and_nondecimal_are_rejected(self):
        for overrides in [{'Time (UTC)': '2024-01-02 10:00:00'}, {'No. of shares': 'NaN'}, {'Price / share': '1,000'}]:
            with self.assertRaises(ValueError):
                m.normalize_t212(row(**overrides), {})

    def test_robo_unknown_ticker_is_not_invented(self):
        out, review = m.normalize_robo({'Date': '2025-01-01T10:00:00Z', 'Type': 'BUY - MARKET', 'Ticker': 'TEST'}, {})
        self.assertEqual(out['symbol'], '')
        self.assertEqual(out['type'], 'ADAPTER_REVIEW_REQUIRED')
        self.assertTrue(review)

    def make_csv(self, directory, name, rows):
        path = directory / name
        with path.open('w', newline='') as h:
            writer = csv.DictWriter(h, m.T212_REQUIRED)
            writer.writeheader()
            writer.writerows(rows)
        return path

    def test_invalid_last_record_leaves_no_output(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            f = self.make_csv(p, 'test.csv', [row(), row(ID='second', **{'No. of shares': 'bad'})])
            with self.assertRaises(ValueError):
                m.prepare({'inputs': [{'broker': 'trading212', 'path': str(f)}]}, p / 'out', config_dir=p)
            self.assertFalse((p / 'out').exists())

    def test_dedup_by_id_retains_audit_and_no_id_multiplicity(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            a = self.make_csv(p, 'a.csv', [row(), row(Action='Dividend (Dividend)', ID=''), row(Action='Dividend (Dividend)', ID='')])
            b = self.make_csv(p, 'b.csv', [row()])
            result = m.prepare({'inputs': [{'broker': 'trading212', 'path': str(f)} for f in [a, b]]}, p / 'out', config_dir=p)
            self.assertEqual(len(result['records']), 4)
            self.assertEqual(sum(r['duplicate_by_broker_id'] for r in result['records']), 1)
            with (p / 'out/trading212-normalized.csv').open() as h:
                self.assertEqual(len(list(csv.DictReader(h))), 3)
            with self.assertRaises(ValueError):
                m.prepare({'inputs': []}, p / 'out', config_dir=p)

    def test_conflicting_broker_id_fails_atomically(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            f = self.make_csv(p, 'a.csv', [row(), row(**{'Price / share': '101'})])
            with self.assertRaises(ValueError):
                m.prepare({'inputs': [{'broker': 'trading212', 'path': str(f)}]}, p / 'out', config_dir=p)
            self.assertFalse((p / 'out').exists())

    def test_duplicate_file_is_skipped_with_source_hash_proof(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            f = self.make_csv(p, 'a.csv', [row()])
            result = m.prepare({'inputs': [{'broker': 'trading212', 'path': str(f)}] * 2}, p / 'out', config_dir=p)
            self.assertEqual(len(result['records']), 1)
            self.assertTrue(result['sources'][1]['duplicate_file_skipped'])

if __name__ == '__main__':
    unittest.main()
