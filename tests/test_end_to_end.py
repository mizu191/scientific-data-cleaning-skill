# -*- coding: utf-8 -*-
import csv
import json
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import CaseMixin, ROOT, SCRIPTS


class EndToEndTests(CaseMixin, unittest.TestCase):
    def test_contract_example_three_runs_and_saved_code_reproduction(self):
        shutil.copytree(ROOT / "examples" / "minimal", self.inputs, dirs_exist_ok=True)
        outputs = []
        for index in range(3):
            completed, output, result = self.run_pipeline(f"out_{index}")
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["summary"]["raw_rows"], 8)
            self.assertEqual(result["summary"]["cleaned_rows"], 7)
            self.assertEqual(result["summary"]["duplicate_groups"], 1)
            self.assertTrue((output / "deliverables" / "final.csv").exists())
            self.assertTrue((output / "deliverables" / "verification.json").exists())
            checked = self.verify(output)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            outputs.append(output)
        with (outputs[0] / "deliverables" / "final.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 7)
        self.assertTrue(all(row["unit"] == "μg/mL" for row in rows))
        by_id = {row["sample_id"]: row for row in rows}
        self.assertEqual(by_id["A-02"]["conc"], "1.2")
        self.assertEqual(by_id["A-03"]["conc"], "ND")
        self.assertEqual(by_id["A-06"]["conc"], "<0.1")
        self.assertEqual(by_id["A-04"]["conc"], "120")
        relative = [
            "result.json", "quality_report.json", "rules.json", "change_records.jsonl",
            "duplicates.json", "contract_validation.json", "preflight.json",
            "cleaned/raw.csv", "audit/raw.cell_audit.csv", "deliverables/final.csv",
            "deliverables/report.json", "deliverables/changes.jsonl",
            "code/autopilot.py", "code/clean.py", "code/contract.py", "code/verify_report.py",
            "logs/run.json", "verification.json",
        ]
        for name in relative:
            expected = (outputs[0] / name).read_bytes()
            for output in outputs[1:]:
                self.assertEqual((output / name).read_bytes(), expected, name)
        reproduce = (outputs[0] / "reproduce.txt").read_text(encoding="utf-8").splitlines()
        before = {name: (outputs[0] / name).read_bytes() for name in relative}
        for command_line in reproduce[1:]:
            completed = subprocess.run(shlex.split(command_line), capture_output=True, text=True,
                                       encoding="utf-8", errors="replace")
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        for name, expected in before.items():
            self.assertEqual((outputs[0] / name).read_bytes(), expected, name)

    def test_markdown_rules_cross_table_conflict_and_numeric_scale(self):
        self.write_input("a.csv", "sample_id,conc,unit,group\nA-01,1.5,mg/L,ctrl\nA-02,2,mg/L,treat\n")
        self.write_input("b.csv", "sample_id,conc,unit,group\n a-01 ,1.50,Ã‚Âµg/mL,ctrl\nA-02,2.1,μg/mL,treat\n")
        self.write_input("dictionary.md", """| field | type | unit_field | target_unit | missing | is_key |
|---|---|---|---|---|---|
| sample_id | categorical |  |  |  | yes |
| conc | numeric | unit | μg/mL | -999 | no |
| unit | categorical |  |  |  | no |
| group | categorical |  |  |  | no |
""")
        case = {
            "case_id": "synthetic-cross-table",
            "input_files": [{"path": "a.csv", "role": "table"}, {"path": "b.csv", "role": "table"},
                            {"path": "dictionary.md", "role": "dictionary"}],
            "cleaning_rules": {
                "primary_key": ["sample_id"], "duplicate_policy": "drop", "keep": "most_complete",
                "unit_conversions": {"mg/L->μg/mL": {"factor": "1"}},
                "workorder": [{"step": 1, "requirement": "单位换算", "action": "unit"},
                              {"step": 2, "requirement": "跨表核对", "action": "cross_table"},
                              {"step": 3, "requirement": "生成报告", "action": "report"}],
            },
            "output_contract": {"properties": {"case_id": {"type": "string"}, "status": {"type": "string"},
                                               "summary": {"type": "object"}, "uncertainty": {"type": "array"}}},
        }
        self.write_case(case)
        self.write_input("task.md", "# 合成跨表案例\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["cross_table_conflicts"], 1)
        self.assertTrue(any("Cross-table" in item for item in result["uncertainty"]))
        alignment = json.loads((output / "cross_table_alignment.json").read_text(encoding="utf-8"))
        self.assertEqual(alignment["conflicts"][0]["field"], "conc")
        self.assertEqual(alignment["conflicts"][0]["key"], ["a-02"])
        with (output / "cleaned" / "b.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["conc"], "1.50")
        self.assertEqual(rows[0]["unit"], "μg/mL")
        checked = self.verify(output)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_json_records_and_explicit_chart_contract(self):
        records = [
            {"sample_id": "A", "time": 0, "value": "1.0"},
            {"sample_id": "A", "time": 1, "value": "1.5"},
            {"sample_id": "A", "time": 2, "value": "2.0"},
        ]
        self.write_input("data.json", records)
        dictionary = {
            "primary_key": ["sample_id", "time"],
            "fields": {"sample_id": {"dtype": "categorical", "is_key": True},
                       "time": {"dtype": "numeric", "is_key": True},
                       "value": {"dtype": "numeric"}},
            "workorder": [{"step": 1, "requirement": "生成报告", "action": "report"},
                          {"step": 2, "requirement": "绘制清洗后趋势图", "action": "chart"}],
        }
        self.write_input("dictionary.json", dictionary)
        case = {
            "case_id": "synthetic-json-chart",
            "input_files": [{"path": "data.json", "role": "table"}, {"path": "dictionary.json", "role": "dictionary"}],
            "output_contract": [
                {"name": "case_id", "type": "string"}, {"name": "status", "type": "string"},
                {"name": "cleaned_table", "type": "table", "value": "out/data.csv"},
                {"name": "quality_report", "type": "file", "value": "out/report.md"},
                {"name": "chart", "type": "file", "value": "out/trend.png", "table": "data", "x": "time", "y": "value", "kind": "line"},
                {"name": "summary", "type": "object"},
            ],
        }
        self.write_case(case)
        self.write_input("task.md", "# 合成 JSON 图表案例\n")
        completed, output, result = self.run_pipeline()
        diagnostics = completed.stdout + completed.stderr
        if (output / "verification.json").exists():
            diagnostics += (output / "verification.json").read_text(encoding="utf-8")
        self.assertEqual(completed.returncode, 0, diagnostics)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["chart"], "out/trend.png")
        self.assertGreater((output / "out" / "trend.png").stat().st_size, 1000)
        self.assertTrue((output / "out" / "report.md").exists())
        chart_records = json.loads((output / "chart_records.json").read_text(encoding="utf-8"))
        self.assertEqual(chart_records[0]["kind"], "line")
        self.assertEqual(chart_records[0]["points"], 3)
        checked = self.verify(output)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
