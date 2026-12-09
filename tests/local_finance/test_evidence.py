import sys
import json
from pathlib import Path
import tempfile
import unittest
from decimal import Decimal
from unittest.mock import patch
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).parents[2] / 'scripts/local_finance'))
import statement_evidence as e
import prepare as p
import run as runner


def statement(paid='2024-07-02T15:00:00'):
    return {'incomes': [{'isin': 'XX0000000001', 'name': 'Synthetic Share', 'country': 'US',
        'quantity': '2', 'paid_printed': paid, 'gross_printed': '$10.00', 'gross': '10.00',
        'net_eur': '7.00', 'kind': 'equity_dividend',
        'evidence': {'path': 'synthetic.pdf', 'sha256': 'synthetic-hash', 'page': 3, 'line': 7}}]}


def dividend():
    return {'Action': 'Dividend (Dividend)', 'Time (UTC)': '2024-07-02 12:00:10+00:00',
        'ISIN': 'XX0000000001', 'Ticker': 'TEST', 'Name': 'Synthetic Share', 'ID': '',
        'No. of shares': '2', 'Price / share': '3.50', 'Currency (Price / share)': 'USD',
        'Total': '7.00', 'Currency (Total)': 'EUR', 'Withholding tax': '2.00', 'Currency (Withholding tax)': 'USD'}


class EvidenceTest(unittest.TestCase):
    def test_summer_cyprus_clock_is_not_fixed_utc_plus_two(self):
        match = e.match_income(dividend(), [statement()])
        self.assertIsNotNone(match)
        self.assertEqual(match['gross'], '10.00')

    def test_winter_clock_matches_with_two_hour_offset(self):
        row = dividend();row['Time (UTC)'] = '2024-01-02T12:00:10+00:00'
        self.assertIsNotNone(e.match_income(row, [statement('2024-01-02T14:00:00')]))

    def test_equal_candidates_are_ambiguous_never_deduplicated(self):
        s = statement();s['incomes'] *= 2
        self.assertIsNone(e.match_income(dividend(), [s]))

    def test_quantity_mismatch_and_wrong_currency_refuse_match(self):
        row = dividend();row['No. of shares'] = '3'
        self.assertIsNone(e.match_income(row, [statement()]))
        row = dividend();row['Currency (Price / share)'] = 'GBP'
        self.assertIsNone(e.match_income(row, [statement()]))

    def test_uses_reported_gross_not_csv_net_or_unit_product(self):
        out, review = p.normalize_t212(dividend(), {'_annual_statements': [statement()], 'asset_classes': {'XX0000000001': 'STOCK'}})
        self.assertEqual(out['type'], 'DIVIDEND')
        self.assertEqual(Decimal(out['amount']), Decimal('10.00'))
        self.assertEqual(Decimal(out['tax']), Decimal('-2.00'))
        self.assertEqual(out['adapter_tax_currency'], 'USD')
        self.assertEqual(out['_income_evidence']['evidence']['page'], 3)

    def test_manufactured_income_has_known_values_but_unknown_tax_kind(self):
        row = dividend();row['Action'] = 'Dividend (Dividend manufactured payment)'
        out, review = p.normalize_t212(row, {'_annual_statements': [statement()]})
        self.assertEqual(out['type'], 'INTEREST_PAYMENT')
        self.assertEqual(out['asset_class'], 'UNKNOWN')
        self.assertIn('manufactured_payment_tax_classification_unconfirmed', review)
        self.assertEqual(out['amount'], '10.00')

    def test_slovenian_year_boundary_retains_original_utc_instant(self):
        row = dividend();row['Time (UTC)'] = '2024-12-31T23:30:00+00:00'
        out, review = p.normalize_t212(row, {'tax_date_timezone': 'Europe/Ljubljana'})
        self.assertEqual(out['date'], '2025-01-01')
        self.assertEqual(out['datetime'], '2024-12-31T23:30:00Z')

    def test_pdf_page_and_row_are_recorded(self):
        text = ('Invest account - open positions\nSynthetic Share  XX0000000001  Stock  2  $10  $10  €0\n\f'
                'Invest account - dividend overview\nSynthetic Share  XX0000000001  US  2  02.07.2024 15:00  $5  $10  0.9  €9  20%  €2  €7\n')
        s = e.parse_layout(text, {'path': 'synthetic.pdf', 'sha256': 'fake'})
        self.assertEqual(s['incomes'][0]['evidence']['page'], 2)
        self.assertEqual(s['incomes'][0]['gross'], '10')
        self.assertEqual(s['positions'][0]['broker_class'], 'Stock')

    def test_robo_primary_pnl_supplies_gross_and_separate_tax_currency(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'pnl.csv'
            f.write_text('Other income & fees\nDate,Symbol,Security name,ISIN,Country,Gross amount,Withholding tax,Net Amount,Currency\n2024-07-02,TEST,Synthetic Fund dividend,XX0000000001,DE,10.00,€2,€8,EUR\n')
            s = e.load_robo_pnl(f)
            row = {'Date': '2024-07-02T10:00:00Z', 'Type': 'DIVIDEND', 'Ticker': 'TEST', 'Currency': 'EUR', 'Total Amount': 'EUR 8'}
            out, review = p.normalize_robo(row, {'_robo_statements': [s]})
            self.assertEqual((out['amount'],out['tax'],out['adapter_tax_currency']), ('10.00','-2','EUR'))
            self.assertEqual(out['symbol'], 'XX0000000001')
            self.assertEqual(out['type'], 'INTEREST_PAYMENT')
            self.assertEqual(out['asset_class'], 'UNKNOWN')

class DuplicateReconciliationTest(unittest.TestCase):
    def test_explicit_csv_and_pdf_reversal_keeps_one_equivalent_dividend(self):
        import copy
        row = dividend();row['Time (UTC)'] = '2024-07-02T12:00:10+00:00'
        a, _ = p.normalize_t212(row, {'asset_classes': {'XX0000000001': 'STOCK'}})
        records = [
            {'broker': 'trading212', 'action': row['Action'], 'raw': row, 'normalized': a,
             'source_id': 0, 'source_row': 2, 'review': ['ambiguous']},
            {'broker': 'trading212', 'action': row['Action'], 'raw': copy.deepcopy(row), 'normalized': copy.deepcopy(a),
             'source_id': 0, 'source_row': 3, 'review': ['ambiguous']},
            {'broker': 'trading212', 'action': 'Dividend adjustment', 'source_id': 0, 'source_row': 4,
             'raw': {'Notes': 'Synthetic Share - Duplicated dividend payment with ex-date 2024-06-01',
                     'Time (UTC)': '2024-07-02T13:00:00+00:00', 'Total': '-7.00', 'Currency (Total)': 'EUR'},
             'normalized': {'type': 'ADAPTER_REVIEW_REQUIRED'}, 'review': ['unlinked']}]
        st = statement();other = copy.deepcopy(st['incomes'][0]);other['evidence']['line'] = 8;st['incomes'].append(other)
        st['other_transactions'] = [{'description': records[2]['raw']['Notes'], 'value': '-7.00',
                                    'evidence': {'path': 'synthetic.pdf', 'page': 2, 'line': 2}}]
        resolved = e.resolve_canceled_duplicates(records, [st])
        self.assertEqual(len(resolved), 1)
        self.assertEqual(records[0]['normalized']['type'], 'DIVIDEND')
        self.assertEqual(records[0]['normalized']['amount'], '10.00')
        self.assertEqual(records[1]['normalized']['adapter_scope'], 'info')
        self.assertEqual(records[2]['normalized']['adapter_scope'], 'info')
        self.assertEqual(len(records), 3)

    def test_without_primary_reversal_two_equivalent_rows_remain_blocked(self):
        st = statement();st['incomes'] *= 2
        self.assertIsNone(e.match_income(dividend(), [st]))
        self.assertEqual(e.resolve_canceled_duplicates([], [st]), [])

if __name__ == '__main__':
    unittest.main()
