# -*- coding: utf-8 -*-
"""End-to-end synthetic fixture with injected faults, run three times for determinism."""
import csv
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        test_root = os.environ.get("CLEANING_TEST_ROOT")
        self.temp = None if test_root else tempfile.TemporaryDirectory()
        self.base = (Path(test_root) / f"e2e-{uuid.uuid4().hex}") if test_root else Path(self.temp.name)
        self.base.mkdir(parents=True, exist_ok=True)
        self.inputs = self.base / "input"
        self.inputs.mkdir()
        (self.inputs / "table_a.csv").write_text(
            "sample_id,conc,unit,temp,group\n"
            "A-01,1.5,mg/L,37.0,ctrl\n"
            "A-02,-999,mg/L,36.5,ctrl\n"
            "A-02,1.2,mg/L,36.6,ctrl\n"
            "A-03,ND,mg/L,37.1,treat\n"
            "A-04,0,mg/L,38.0,treat\n"
            "A-05,120,mg/L,39.0,treat\n", encoding="utf-8")
        (self.inputs / "table_b.csv").write_text(
            "sample_id,conc,unit\n"
            " a-01 ,1.50,Ã‚Âµg/mL\n"
            "A-06,2,μg/mL\n", encoding="utf-8")
        self.rules = {
            "primary_key": ["sample_id"], "duplicate_policy": "drop", "keep": "most_complete",
            "fields": {
                "sample_id": {"dtype": "categorical", "is_key": True},
                "conc": {"dtype": "numeric", "unit_field": "unit", "target_unit": "μg/mL",
                         "valid_min": 0, "valid_max": 100, "qc_unit": "mg/L",
                         "missing_sentinel": ["-999"]},
                "unit": {"dtype": "categorical"},
                "temp": {"dtype": "numeric", "valid_min": 0, "valid_max": 60},
                "group": {"dtype": "categorical", "allowed_values": ["ctrl", "treat"]},
            },
            "unit_conversions": {"mg/L->μg/mL": {"factor": "1"}},
            "workorder": [
                {"step": 1, "requirement": "修复编码", "action": "encoding"},
                {"step": 2, "requirement": "标记缺失", "action": "missing"},
                {"step": 3, "requirement": "换算单位", "action": "unit"},
                {"step": 4, "requirement": "按主键去重", "action": "dedupe"},
                {"step": 5, "requirement": "生成报告", "action": "report"},
            ],
        }
        (self.inputs / "rules.json").write_text(json.dumps(self.rules, ensure_ascii=False), encoding="utf-8")
        case = {
            "case_id": "synthetic-demo",
            "tables": [{"path": "table_a.csv"}, {"path": "table_b.csv"}],
            "output_contract": {"properties": {
                "case_id": {"type": "string"}, "status": {"type": "string"},
                "cleaned_tables": {"type": "array"}, "quality_report": {"type": "string"},
                "change_records": {"type": "string"}, "summary": {"type": "object"},
                "sources": {"type": "array"}, "uncertainty": {"type": "array"},
            }},
        }
        (self.inputs / "case.json").write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
        (self.inputs / "task.md").write_text("# 合成测试\n按工单清洗。\n", encoding="utf-8")

    def tearDown(self):
        if self.temp is not None:
            self.temp.cleanup()
        else:
            shutil.rmtree(self.base, ignore_errors=True)

    def run_pipeline(self, name):
        output = self.base / name
        command = [sys.executable, str(SCRIPTS / "run_case.py"),
                   "--case", str(self.inputs / "case.json"), "--task", str(self.inputs / "task.md"),
                   "--input-dir", str(self.inputs), "--rules", str(self.inputs / "rules.json"),
                   "--work", str(self.base / (name + "_work")), "--output", str(output)]
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        verify = subprocess.run([sys.executable, str(SCRIPTS / "verify_report.py"), "--output", str(output)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        diagnostics = verify.stdout + verify.stderr
        if (output / "result.json").exists():
            diagnostics += "\nRESULT:\n" + (output / "result.json").read_text(encoding="utf-8")
        self.assertEqual(verify.returncode, 0, diagnostics)
        return output

    def test_pipeline_and_three_repeat_runs(self):
        outputs = [self.run_pipeline(f"out_{index}") for index in range(3)]
        result = json.loads((outputs[0] / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["case_id"], "synthetic-demo")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"]["raw_rows"], 8)
        self.assertEqual(result["summary"]["cleaned_rows"], 7)
        self.assertEqual(result["summary"]["duplicate_groups"], 1)
        self.assertEqual(result["summary"]["cross_table_conflicts"], 0)
        self.assertEqual(result["uncertainty"], [])
        for name in ("case_id", "status", "cleaned_tables", "quality_report", "change_records", "summary"):
            self.assertIn(name, result)

        with (outputs[0] / "cleaned" / "table_a.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 5)
        by_id = {row["sample_id"]: row for row in rows}
        self.assertEqual(by_id["A-01"]["conc"], "1.5")  # 1 mg/L == 1 μg/mL
        self.assertEqual(by_id["A-01"]["unit"], "μg/mL")
        self.assertEqual(by_id["A-02"]["conc"], "1.2")  # actual value beats -999 in most_complete
        self.assertEqual(by_id["A-03"]["conc"], "ND")
        self.assertEqual(by_id["A-04"]["conc"], "0")
        self.assertEqual(by_id["A-05"]["conc"], "120")  # retained and flagged, not capped
        with (outputs[0] / "cleaned" / "table_b.csv").open(encoding="utf-8-sig", newline="") as handle:
            table_b = list(csv.DictReader(handle))
        self.assertEqual(table_b[0]["conc"], "1.50")  # scale preserved; equals A-01 numerically

        report = json.loads((outputs[0] / "quality_report.json").read_text(encoding="utf-8"))
        conc = next(field for field in report["tables"][0]["fields"] if field["field"] == "conc")
        self.assertEqual(conc["missing_raw"], 1)
        self.assertEqual(conc["missing_clean"], 0)
        self.assertEqual(conc["outliers"], 1)
        self.assertTrue((outputs[0] / "duplicates" / "table_a.dropped.csv").exists())

        # Repeated runs must produce byte-identical scientific artifacts, not merely similar prose.
        relative_files = ["result.json", "quality_report.json", "rules.json", "change_records.jsonl",
                          "issues.jsonl", "duplicates.json", "cross_table_alignment.json",
                          "workorder_checklist.json", "cleaned/table_a.csv", "cleaned/table_b.csv",
                          "audit/table_a.cell_audit.csv", "audit/table_b.cell_audit.csv",
                          "code/run_case.py", "code/clean.py", "code/verify_report.py",
                          "logs/run.json", "verification.json"]
        for relative in relative_files:
            expected = (outputs[0] / relative).read_bytes()
            for other in outputs[1:]:
                self.assertEqual((other / relative).read_bytes(), expected, relative)

        # The generated commands use the copied code and must reproduce the same artifacts.
        reproduce = (outputs[0] / "reproduce.txt").read_text(encoding="utf-8").splitlines()
        before = {relative: (outputs[0] / relative).read_bytes() for relative in relative_files}
        for command_line in reproduce[1:]:
            completed = subprocess.run(shlex.split(command_line), capture_output=True, text=True,
                                       encoding="utf-8", errors="replace")
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        for relative, expected in before.items():
            self.assertEqual((outputs[0] / relative).read_bytes(), expected, relative)


if __name__ == "__main__":
    unittest.main(verbosity=2)
