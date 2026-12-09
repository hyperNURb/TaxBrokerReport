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

if __name__ == '__main__':
    unittest.main()
