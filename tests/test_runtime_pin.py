"""Offline distribution-contract checks for the bundled Puppetmaster runtime."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def runtime_pin():
    return re.search(r'puppetmaster-ai==(\d+\.\d+\.\d+)',
                     (ROOT / 'pyproject.toml').read_text()).group(1)


class RuntimePinTests(unittest.TestCase):
    def test_operational_surfaces_match_pyproject(self):
        for name in (
            'scripts/install.sh', 'scripts/install.ps1',
            'scripts/doctor.sh', 'scripts/doctor.ps1',
            'harness/diag_bundle.py',
            'webapp/electron/bootstrap.cjs', 'webapp/electron/update-pm.cjs',
            '.github/workflows/tests.yml', '.github/workflows/tests-full.yml',
            '.github/workflows/release.yml',
            'README.md', 'CONTRIBUTING.md', 'docs/evidence/findings.md',
        ):
            with self.subTest(path=name):
                pins = re.findall(r'puppetmaster-ai==(\d+\.\d+\.\d+)',
                                  (ROOT / name).read_text())
                self.assertTrue(pins, 'runtime pin missing')
                self.assertEqual(set(pins), {runtime_pin()})
        lock = (ROOT / 'uv.lock').read_text()
        self.assertIn('name = "puppetmaster-ai"\nversion = "' + runtime_pin() + '"', lock)
        self.assertIn('specifier = "==' + runtime_pin() + '"', lock)


if __name__ == '__main__':
    unittest.main()
