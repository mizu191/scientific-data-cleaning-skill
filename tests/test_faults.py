# -*- coding: utf-8 -*-
import csv
import json
import unittest

from helpers import CaseMixin


class FaultTests(CaseMixin, unittest.TestCase):
    def make_basic(self, table="id,value\nA,1\n", rules=None, contract=None):
        self.write_input("data.csv", table)
        case = {"case_id": "fault-synthetic", "input_files": [{"path": "data.csv", "role": "table"}],
                "cleaning_rules": rules if rules is not None else {"fields": {"id": {}, "value": {}}}}
        if contract is not None:
            case["output_contract"] = contract
        self.write_case(case)
        self.write_input("task.md", "# 合成故障测试\n")

    def test_empty_table_is_failed(self):
        self.make_basic("id,value\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("no data rows" in item["reason"] for item in result["unresolved"]))

    def test_malformed_row_is_failed(self):
        self.make_basic("id,value\nA,1,extra\n")
        completed, _, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("columns" in item["reason"] for item in result["unresolved"]))

    def test_unknown_unit_preserves_value(self):
        self.make_basic(rules={"fields": {"id": {}, "value": {"dtype": "numeric", "unit": "mmol/L", "target_unit": "mg/L"}}})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(result["status"], "partial")
        with (output / "cleaned" / "data.csv").open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(list(csv.DictReader(handle))[0]["value"], "1")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_duplicate_without_delete_policy_is_retained(self):
        self.make_basic("id,value\nA,1\n a ,2\n", rules={"primary_key": ["id"], "fields": {"id": {}, "value": {}}})
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["cleaned_rows"], 2)
        self.assertEqual(result["summary"]["duplicate_groups"], 1)
        self.assertEqual(self.verify(output).returncode, 0)

    def test_invalid_numeric_is_not_imputed(self):
        self.make_basic("id,value\nA,abc\n", rules={"fields": {"id": {}, "value": {"dtype": "numeric"}}})
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "partial")
        with (output / "cleaned" / "data.csv").open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(list(csv.DictReader(handle))[0]["value"], "abc")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_all_missing_column_is_explicit(self):
        self.make_basic("id,value\nA,-999\nB,NA\n", rules={"fields": {"id": {}, "value": {"missing_sentinel": ["-999"]}}})
        _, output, result = self.run_pipeline()
        report = json.loads((output / "quality_report.json").read_text(encoding="utf-8"))
        self.assertTrue(report["tables"][0]["fields"][1]["all_missing"])
        self.assertEqual(self.verify(output).returncode, 0)

    def test_unknown_contract_field_is_null_and_fails_verification(self):
        contract = {"properties": {"case_id": {"type": "string"}, "unavailable": {"type": "string"}}}
        self.make_basic(contract=contract)
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 1)
        self.assertIsNone(result["unavailable"])
        self.assertEqual(result["status"], "partial")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_verifier_detects_report_tampering(self):
        self.make_basic()
        _, output, _ = self.run_pipeline()
        path = output / "quality_report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report["tables"][0]["fields"][0]["unchanged_cells"] += 1
        path.write_text(json.dumps(report), encoding="utf-8")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_verifier_detects_cleaned_tampering(self):
        self.make_basic()
        _, output, _ = self.run_pipeline()
        (output / "cleaned" / "data.csv").write_text("id,value\nA,999\n", encoding="utf-8")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_verifier_detects_audit_tampering(self):
        self.make_basic()
        _, output, _ = self.run_pipeline()
        path = output / "audit" / "data.cell_audit.csv"
        text = path.read_text(encoding="utf-8-sig")
        changed = text.replace(",value,value,1,1,", ",value,value,2,1,", 1)
        self.assertNotEqual(changed, text)
        path.write_text(changed, encoding="utf-8")
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_same_named_tables_do_not_overwrite(self):
        self.write_input("a/data.csv", "id,value\nA,1\n")
        self.write_input("b/data.csv", "id,value\nB,2\n")
        case = {"case_id": "same-name", "input_files": [{"path": "a/data.csv", "role": "table"}, {"path": "b/data.csv", "role": "table"}],
                "cleaning_rules": {"fields": {"id": {}, "value": {}}}}
        self.write_case(case)
        self.write_input("task.md", "# 合成同名表测试\n")
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["cleaned_tables"], ["cleaned/data_1.csv", "cleaned/data_2.csv"])
        self.assertEqual(self.verify(output).returncode, 0)

    def test_lod_threshold_and_nd_units_are_normalized(self):
        self.write_input("data.csv", "id,value,unit\nA,<0.001,g/L\nB,ND,g/L\n")
        rules = {"fields": {"id": {}, "unit": {},
                            "value": {"dtype": "numeric", "unit_field": "unit", "target_unit": "mg/L",
                                      "unit_conversion": {"from": "g/L", "to": "mg/L", "factor": "1000"},
                                      "decimal_places": 2}}}
        case = {"case_id": "lod-unit", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": rules}
        self.write_case(case)
        self.write_input("task.md", "# 合成 LOD 单位测试\n")
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "ok")
        with (output / "cleaned" / "data.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["value"], "<1.00")
        self.assertEqual(rows[1]["value"], "ND")
        self.assertTrue(all(row["unit"] == "mg/L" for row in rows))
        self.assertEqual(self.verify(output).returncode, 0)

    def test_contract_path_traversal_is_not_written(self):
        contract = {"properties": {"cleaned_table": {"type": "string", "value": "../outside.csv"}}}
        self.make_basic(contract=contract)
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 1)
        self.assertFalse((self.base / "outside.csv").exists())
        self.assertEqual(result["status"], "partial")

    def test_no_rules_is_partial_not_guessed(self):
        self.write_input("data.csv", "id,value\nA,1\n")
        self.write_case({"case_id": "no-rules", "input_files": [{"path": "data.csv", "role": "table"}]})
        self.write_input("task.md", "# 无字典合成测试\n")
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["uncertainty"])
        self.assertEqual(self.verify(output).returncode, 0)

    def test_gbk_table(self):
        self.write_input("gbk.csv", "编号,浓度\n甲,1.5\n".encode("gbk"))
        case = {"case_id": "gbk", "input_files": [{"path": "gbk.csv", "role": "table"}],
                "cleaning_rules": {"fields": {"编号": {"dtype": "categorical"}, "浓度": {"dtype": "numeric"}}}}
        self.write_case(case)
        self.write_input("task.md", "# GBK 合成测试\n")
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_jsonl_input(self):
        self.write_input("data.jsonl", '{"id":"A","value":1}\n{"id":"B","value":2}\n')
        case = {"case_id": "jsonl", "input_files": [{"path": "data.jsonl", "role": "table"}],
                "cleaning_rules": {"fields": {"id": {}, "value": {"dtype": "numeric"}}}}
        self.write_case(case)
        self.write_input("task.md", "# JSONL 合成测试\n")
        _, output, result = self.run_pipeline()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"]["cleaned_rows"], 2)
        self.assertEqual(self.verify(output).returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
