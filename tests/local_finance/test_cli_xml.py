"""Synthetic end-to-end contract: normalized v2 -> native CLI -> FURS-shaped XML."""
import csv
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
sys.path.insert(0, str(Path(__file__).parents[2] / 'scripts/local_finance'))
import prepare

ROOT = Path(__file__).parents[2]
BINARY = ROOT / 'build/local/src/taxbroker'


@unittest.skipUnless(BINARY.is_file() and shutil.which('xmllint'), 'Native build and xmllint required')
class CliXmlTest(unittest.TestCase):
    def test_slovenian_new_year_dividend_keeps_gross_value_in_generated_valid_xml(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            row = dict.fromkeys(prepare.COLUMNS, '')
            # Public reference ISIN selects a built-in payer; every amount and identity is synthetic.
            row.update(datetime='2024-12-31T23:30:00Z', date='2025-01-01', category='CASH', type='DIVIDEND',
                asset_class='STOCK', name='Synthetic dividend with public reference data', symbol='US0378331005',
                amount='10.00', tax='0', currency='EUR', adapter_broker='trading212-v2', adapter_scope='income',
                adapter_tax_currency='EUR', adapter_date_policy='Europe/Ljubljana')
            source = p/'normalized.csv'
            with source.open('w', newline='') as h:
                writer = csv.DictWriter(h, prepare.COLUMNS);writer.writeheader();writer.writerow(row)
            completed = subprocess.run([str(BINARY), 'report', '--year', '2025', '--taxpayer',
                str(ROOT/'tests/test_data/cli/taxpayer.json'), '--trading212-normalized', str(source),
                '--no-input', '--out', str(p/'report')], capture_output=True, text=True, timeout=30)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            xml = p/'report/Doh-Div_2025.xml'
            tree = ET.parse(xml)
            ns = {'d': 'http://edavki.durs.si/Documents/Schemas/Doh_Div_3.xsd'}
            self.assertEqual(tree.find('.//d:Value', ns).text, '10.00')
            self.assertEqual(tree.find('.//d:Date', ns).text, '2025-01-01')
            checked = subprocess.run(['xmllint', '--noout', '--schema',
                str(ROOT/'resources/xml/schemas/Doh_Div_3.xsd'), str(xml)], capture_output=True, text=True, timeout=10)
            self.assertEqual(checked.returncode, 0, checked.stderr)


if __name__ == '__main__':
    unittest.main()
