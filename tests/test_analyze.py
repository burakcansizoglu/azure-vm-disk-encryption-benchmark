"""Synthetic, disposable summaries only. Run from repo root with unittest discover -s tests."""

import csv
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import analyze


def fixture(number):
    rows = []
    for rnd, factor in enumerate((1.25, 0.75, 1.0), 1):
        for disk in ("os", "data"):
            for kind in ("rr", "rw", "sr", "sw"):
                rate = number * factor
                iops = rate * 256 if kind.startswith("r") else rate
                rows.append([rnd, disk, kind, iops, rate, 0.375 * number, 0])
    return {
        "vm": f"VM{number}",
        "os": "Off" if number == 1 else "XtsAes128",
        "data": "Aes256" if number == 3 else "Off",
        "cpu": "Fixture <test> & only",
        "version": "2.3.0",
        "started": "2026-03-16T00:00:00.1234567Z",
        "ended": "2026-03-16T00:05:00.1234567Z",
        "rows": rows,
    }


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name)
        self.output = self.source / "report"
        for number in (1, 2, 3):
            self.write(fixture(number))

    def write(self, run):
        (self.source / f'{run["vm"]}-run.json').write_text(json.dumps(run), encoding="utf-8")

    def test_cli(self):
        (self.source / "ignore.json").write_text("invalid", encoding="utf-8")
        subprocess.run([sys.executable, "-B", str(ROOT / "scripts/analyze.py"),
                        str(self.source), str(self.output)], check=True)
        with (self.output / "medians.csv").open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 96)
        table = {(r["vm"], r["volume"], r["workload"], r["metric"]): r for r in rows}
        self.assertEqual(len(table), 96)
        row = table["VM3", "data", "rr", "iops"]
        self.assertEqual([float(row[k]) for k in ("min", "median", "max")], [576, 768, 960])
        self.assertEqual(float(row["delta_pct_vs_vm1"]), 200)
        self.assertEqual(float(row["delta_pct_vs_vm2"]), 50)
        self.assertEqual(table["VM3", "data", "rr", "cpu_pct"]["delta_pct_vs_vm1"], "")
        self.assertEqual(table["VM3", "os", "sw", "p99_ms"]["median"], "1.125")
        html = (self.output / "report.html").read_text(encoding="utf-8")
        self.assertIn("Fixture &lt;test&gt; &amp; only", html)
        self.assertIn("+50.00%", html)
        self.assertEqual(html.count("<caption>"), 17)
        self.assertEqual(html.count('aria-hidden="true"'), 48)
        self.assertNotIn("<script", html)

    def test_invalid_run(self):
        for field, value in (("data", "Aes256"), ("os", "Off"), ("vm", "VM1"),
                             ("started", "2026-02-30T00:00:00Z"),
                             ("started", "2026-03-16T00:00:00+02:00"),
                             ("ended", "2026-03-15T00:00:00Z"), ("rows", [])):
            with self.subTest(field=field, value=value):
                run = fixture(2)
                run[field] = value
                with self.assertRaises(ValueError):
                    analyze.validate_run(run, "VM2")

    def test_bad_rows_block_report(self):
        for column, value in ((0, 2), (0, True), (1, "wrong"), (2, "wrong"), (3, -1),
                              (3, "320"), (4, 1_310_720), (5, math.nan), (6, 101)):
            with self.subTest(column=column, value=value):
                run = fixture(1)
                run["rows"][0][column] = value
                self.write(run)
                with self.assertRaises(ValueError):
                    analyze.analyze(self.source, self.output)
                self.assertFalse(self.output.exists())

    def test_missing_vm(self):
        (self.source / "VM3-run.json").unlink()
        with self.assertRaises(FileNotFoundError):
            analyze.analyze(self.source, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
