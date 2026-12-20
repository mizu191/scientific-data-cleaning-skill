# -*- coding: utf-8 -*-
"""Adversarial fixtures and tamper tests. All data are synthetic."""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class FaultTests(unittest.TestCase):
    def setUp(self):
        test_root = os.environ.get("CLEANING_TEST_ROOT")
        self.temp = None if test_root else tempfile.TemporaryDirectory()
        self.base = (Path(test_root) / f"fault-{uuid.uuid4().hex}") if test_root else Path(self.temp.name)
        self.base.mkdir(parents=True, exist_ok=True)
        self.inputs = self.base / "input"
        self.inputs.mkdir()

    def tearDown(self):
        if self.temp is not None:
            self.temp.cleanup()
        else:
            shutil.rmtree(self.base, ignore_errors=True)

    def make_case(self, table_text="id,value\nA,1\n", rules=None, contract=None, table_name="data.csv"):
        (self.inputs / table_name).write_text(table_text, encoding="utf-8")
        case = {"case_id": "fault-synthetic", "tables": [{"path": table_name}]}
        if contract is not None:
            case["output_contract"] = contract
        (self.inputs / "case.json").write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
        if rules is not None:
            (self.inputs / "rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        return self.inputs / "case.json"

    def run_case(self, name="out"):
        output = self.base / name
        command = [sys.executable, str(SCRIPTS / "run_case.py"), "--case", str(self.inputs / "case.json"),
                   "--input-dir", str(self.inputs), "--work", str(self.base / (name + "_work")),
                   "--output", str(output)]
        if (self.inputs / "rules.json").exists():
            command += ["--rules", str(self.inputs / "rules.json")]
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        return completed, output, result

    def verify(self, output):
        return subprocess.run([sys.executable, str(SCRIPTS / "verify_report.py"), "--output", str(output)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_empty_table_is_failed_not_fabricated(self):
        self.make_case("id,value\n", rules={"fields": {"id": {}, "value": {}}})
        completed, output, result = self.run_case()
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("空表" in item["reason"] for item in result["unresolved"]))

    def test_malformed_row_is_reported(self):
        self.make_case("id,value\nA,1,extra\n", rules={"fields": {"id": {}, "value": {}}})
        completed, _, result = self.run_case()
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("列" in item["reason"] for item in result["unresolved"]), result)

    def test_unknown_unit_preserves_value(self):
        rules = {"fields": {"id": {}, "value": {"dtype": "numeric", "unit": "mmol/L",
                                               "target_unit": "mg/L"}}}
        self.make_case("id,value\nA,2.5\n", rules=rules)
        completed, output, result = self.run_case()
        self.assertEqual(result["status"], "partial")
        with (output / "cleaned" / "data.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["value"], "2.5")
        report = json.loads((output / "quality_report.json").read_text(encoding="utf-8"))
        value_field = next(field for field in report["tables"][0]["fields"] if field["field"] == "value")
        self.assertEqual(value_field["unknown_unit"], 1)
        self.assertEqual(self.verify(output).returncode, 0)

    def test_duplicate_without_delete_policy_is_retained(self):
        rules = {"primary_key": ["id"], "fields": {"id": {"is_key": True}, "value": {"dtype": "numeric"}}}
        self.make_case("id,value\nA,1\n a  ,2\n", rules=rules)
        _, output, result = self.run_case()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["cleaned_rows"], 2)
        self.assertEqual(result["summary"]["duplicate_groups"], 1)
        self.assertEqual(self.verify(output).returncode, 0)

    def test_invalid_numeric_is_not_imputed(self):
        rules = {"fields": {"id": {}, "value": {"dtype": "numeric"}}}
        self.make_case("id,value\nA,abc\n", rules=rules)
        _, output, result = self.run_case()
        self.assertEqual(result["status"], "partial")
        with (output / "cleaned" / "data.csv").open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(list(csv.DictReader(handle))[0]["value"], "abc")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_all_missing_column_is_explicit(self):
        rules = {"fields": {"id": {}, "value": {"missing_sentinel": ["-999"]}}}
        self.make_case("id,value\nA,-999\nB,NA\n", rules=rules)
        _, output, result = self.run_case()
        report = json.loads((output / "quality_report.json").read_text(encoding="utf-8"))
        field = report["tables"][0]["fields"][1]
        self.assertTrue(field["all_missing"])
        self.assertEqual(field["missing_clean"], 2)
        checked = self.verify(output)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_unknown_contract_field_is_null_and_flagged(self):
        self.make_case(rules={"fields": {"id": {}, "value": {}}},
                       contract={"properties": {"case_id": {}, "unavailable_evidence": {}}})
        _, output, result = self.run_case()
        self.assertIn("unavailable_evidence", result)
        self.assertIsNone(result["unavailable_evidence"])
        self.assertEqual(result["status"], "partial")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_verifier_detects_report_tampering(self):
        self.make_case(rules={"fields": {"id": {}, "value": {}}})
        _, output, result = self.run_case()
        self.assertEqual(self.verify(output).returncode, 0)
        path = output / "quality_report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report["tables"][0]["fields"][0]["unchanged_cells"] += 1
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        checked = self.verify(output)
        self.assertNotEqual(checked.returncode, 0)

    def test_verifier_detects_cleaned_value_tampering(self):
        self.make_case(rules={"fields": {"id": {}, "value": {}}})
        _, output, result = self.run_case()
        cleaned = output / "cleaned" / "data.csv"
        cleaned.write_text("id,value\nA,999\n", encoding="utf-8")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_verifier_detects_audit_tampering(self):
        self.make_case(rules={"fields": {"id": {}, "value": {}}})
        _, output, result = self.run_case()
        audit = output / "audit" / "data.cell_audit.csv"
        text = audit.read_text(encoding="utf-8-sig")
        changed = text.replace(",value,value,1,1,", ",value,value,2,1,", 1)
        self.assertNotEqual(changed, text)
        audit.write_text(changed, encoding="utf-8")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_decimal_places_are_preserved(self):
        rules = {"fields": {"id": {}, "value": {"dtype": "numeric", "unit": "g/L",
                                               "target_unit": "mg/L", "factor": "1000",
                                               "decimal_places": 2}}}
        self.make_case("id,value\nA,1.5\n", rules=rules)
        _, output, result = self.run_case()
        with (output / "cleaned" / "data.csv").open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(list(csv.DictReader(handle))[0]["value"], "1500.00")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_same_named_tables_do_not_overwrite(self):
        for folder, value in (("a", "1"), ("b", "2")):
            directory = self.inputs / folder
            directory.mkdir()
            (directory / "data.csv").write_text(f"id,value\nA,{value}\n", encoding="utf-8")
        case = {"case_id": "same-name-synthetic",
                "tables": [{"path": "a/data.csv"}, {"path": "b/data.csv"}]}
        (self.inputs / "case.json").write_text(json.dumps(case), encoding="utf-8")
        (self.inputs / "rules.json").write_text(json.dumps({"fields": {"id": {}, "value": {}}}), encoding="utf-8")
        _, output, result = self.run_case()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"]["processed_tables"], 2)
        self.assertEqual(result["cleaned_tables"], ["cleaned/data_1.csv", "cleaned/data_2.csv"])
        self.assertTrue(all((output / name).exists() for name in result["cleaned_tables"]))
        self.assertEqual(self.verify(output).returncode, 0)

    def test_gbk_table(self):
        (self.inputs / "gbk.csv").write_bytes("编号,浓度\n甲,1.5\n".encode("gbk"))
        case = {"case_id": "gbk-synthetic", "tables": [{"path": "gbk.csv"}]}
        (self.inputs / "case.json").write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
        rules = {"fields": {"编号": {"dtype": "categorical"}, "浓度": {"dtype": "numeric"}}}
        (self.inputs / "rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        _, output, result = self.run_case()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"]["cleaned_rows"], 1)
        self.assertEqual(self.verify(output).returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
