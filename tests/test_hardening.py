# -*- coding: utf-8 -*-
"""Regression tests for independently reviewed security and consistency faults."""
import csv
import json
import unittest

from helpers import CaseMixin


class HardeningTests(CaseMixin, unittest.TestCase):
    def make_basic(self, table="id,value\nA,1\n", rules=None, contract=None):
        self.write_input("data.csv", table)
        case = {
            "case_id": "hardening-synthetic",
            "input_files": [{"path": "data.csv", "role": "table"}],
            "cleaning_rules": rules if rules is not None else {"fields": {"id": {}, "value": {}}},
        }
        if contract is not None:
            case["output_contract"] = contract
        self.write_case(case)
        self.write_input("task.md", "# 独立审查合成回归测试\n")

    def cleaned(self, output, name="data.csv"):
        with (output / "cleaned" / name).open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_absent_composite_key_component_disables_all_deletion(self):
        self.make_basic("id,value\nA,1\nA,2\n", rules={
            "primary_key": ["id", "batch"], "duplicate_policy": "drop",
            "fields": {"id": {}, "value": {}},
        })
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["cleaned_rows"], 2)
        self.assertEqual(result["summary"]["dropped_duplicate_rows"], 0)
        self.assertTrue(any("all grouping and row deletion disabled" in item["reason"] for item in result["unresolved"]))
        self.assertEqual(self.verify(output).returncode, 0)

    def test_missing_key_and_invalid_latest_retain_every_row(self):
        self.make_basic("id,time,value\nA,2024-01-01T00:00:00,1\nA,not-a-time,2\n,2024-01-02T00:00:00,3\n", rules={
            "primary_key": ["id"], "duplicate_policy": "drop", "keep": "latest", "timestamp_field": "time",
            "fields": {"id": {}, "time": {"dtype": "datetime"}, "value": {}},
        })
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["summary"]["cleaned_rows"], 3)
        self.assertEqual(result["summary"]["dropped_duplicate_rows"], 0)
        self.assertTrue(any("entire duplicate group retained" in item["reason"] for item in result["unresolved"]))
        self.assertTrue(any("Primary-key component is missing" in item["reason"] for item in result["unresolved"]))
        self.assertEqual(self.verify(output).returncode, 0)

    def test_numeric_value_map_is_rejected_before_arithmetic(self):
        for dtype in ("numeric", "int"):
            with self.subTest(dtype=dtype):
                self.make_basic(rules={"fields": {
                    "id": {},
                    "value": {"dtype": dtype, "value_map": {"1": "2"}, "unit": "g/L",
                              "target_unit": "mg/L", "factor": "1000"},
                }})
                completed, output, result = self.run_pipeline(f"numeric_map_{dtype}")
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(self.cleaned(output)[0]["value"], "1000")
                self.assertTrue(any("numeric dtype cannot be combined with value_map" in item["reason"] for item in result["unresolved"]))
                self.assertEqual(self.verify(output).returncode, 0)

    def test_symbolic_lod_and_malformed_threshold_are_distinguished(self):
        self.make_basic("id,value,unit\nA,<LOD,g/L\nB,<abc,g/L\n", rules={"fields": {
            "id": {}, "unit": {},
            "value": {"dtype": "numeric", "unit_field": "unit", "target_unit": "mg/L",
                      "unit_conversion": {"from": "g/L", "to": "mg/L", "factor": "1000"}},
        }})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        rows = self.cleaned(output)
        self.assertEqual([row["value"] for row in rows], ["<LOD", "<abc"])
        self.assertTrue(all(row["unit"] == "mg/L" for row in rows))
        threshold_errors = [item for item in result["unresolved"] if "LOD threshold" in item["reason"]]
        self.assertEqual(len(threshold_errors), 1)
        self.assertEqual(threshold_errors[0]["value"], "<abc")
        self.assertEqual(self.verify(output).returncode, 0)
        self.make_basic("id,value,unit\nA,<LOD,g/L\nB,<abc,g/L\n", rules={"fields": {
            "id": {}, "unit": {}, "value": {"dtype": "numeric", "unit_field": "unit"},
        }})
        completed, no_target_output, no_target = self.run_pipeline("lod_without_target")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(no_target["status"], "partial")
        threshold_errors = [item for item in no_target["unresolved"] if "LOD threshold" in item["reason"]]
        self.assertEqual(len(threshold_errors), 1)
        self.assertEqual(threshold_errors[0]["value"], "<abc")
        self.assertEqual(self.verify(no_target_output).returncode, 0)

    def test_json_decimal_lexeme_value_survives_without_float_rounding(self):
        self.write_input("data.json", '[{"id":"A","value":1.2300000000000000000001}]')
        self.write_case({
            "case_id": "json-precision", "input_files": [{"path": "data.json", "role": "table"}],
            "cleaning_rules": {"fields": {"id": {}, "value": {"dtype": "numeric"}}},
        })
        self.write_input("task.md", "# JSON 精度合成测试\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.cleaned(output)[0]["value"], "1.2300000000000000000001")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_sanitized_table_name_collisions_do_not_overwrite(self):
        self.write_input("a+b.csv", "id,value\nA,1\n")
        self.write_input("a@b.csv", "id,value\nB,2\n")
        self.write_case({
            "case_id": "sanitized-collision",
            "input_files": [{"path": "a+b.csv", "role": "table"}, {"path": "a@b.csv", "role": "table"}],
            "cleaning_rules": {"fields": {"id": {}, "value": {}}},
        })
        self.write_input("task.md", "# 文件名碰撞合成测试\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["cleaned_tables"], ["cleaned/a_b.csv", "cleaned/a_b_2.csv"])
        self.assertEqual(self.cleaned(output, "a_b.csv")[0]["id"], "A")
        self.assertEqual(self.cleaned(output, "a_b_2.csv")[0]["id"], "B")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_chart_name_cannot_traversal_sidecar_outside_output(self):
        self.write_input("data.json", [{"id": "A", "x": 0, "value": 1}, {"id": "A", "x": 1, "value": 2}])
        self.write_case({
            "case_id": "chart-traversal",
            "input_files": [{"path": "data.json", "role": "table"}],
            "cleaning_rules": {"fields": {"id": {}, "x": {"dtype": "numeric"}, "value": {"dtype": "numeric"}}},
            "output_contract": {"properties": {
                "case_id": {"type": "string"}, "status": {"type": "string"},
                "../../escape": {"type": "file", "artifact_kind": "chart", "value": "out/trend.png",
                                 "table": "data", "x": "x", "y": "value", "kind": "line"},
            }},
        })
        self.write_input("task.md", "# 图表路径合成测试\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertTrue((output / "out" / "trend.png").is_file())
        self.assertTrue((output / "out" / "trend.data.csv").is_file())
        self.assertFalse((self.base / "escape.data.csv").exists())
        self.assertEqual(self.verify(output).returncode, 0)

    def test_contract_artifact_path_collision_writes_neither(self):
        self.make_basic(contract={"properties": {
            "cleaned_table": {"type": "string", "value": "delivery/shared.json"},
            "quality_report": {"type": "string", "value": "delivery/shared.json"},
        }})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["cleaned_table"])
        self.assertIsNone(result["quality_report"])
        self.assertFalse((output / "delivery" / "shared.json").exists())
        self.assertNotEqual(self.verify(output).returncode, 0)

    def test_manifest_is_required_and_unlisted_files_fail(self):
        self.make_basic()
        _, missing_output, _ = self.run_pipeline("missing_manifest")
        (missing_output / "artifact_manifest.json").unlink()
        self.assertNotEqual(self.verify(missing_output).returncode, 0)
        _, extra_output, _ = self.run_pipeline("extra_file")
        (extra_output / "unlisted.txt").write_text("synthetic tamper", encoding="utf-8")
        checked = self.verify(extra_output)
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("manifest file set complete", checked.stdout)

    def test_contracted_verification_tampering_is_detected(self):
        self.make_basic(contract={"properties": {
            "case_id": {"type": "string"}, "status": {"type": "string"},
            "verification": {"type": "string", "value": "delivery/verification.json"},
        }})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.verify(output).returncode, 0)
        path = output / "delivery" / "verification.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["status"] = "failed"
        path.write_text(json.dumps(payload), encoding="utf-8")
        checked = self.verify(output)
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("contract verification copy", checked.stdout)

    def test_contracted_unresolved_copy_is_refreshed_after_field_mapping(self):
        self.make_basic(contract={"properties": {
            "unavailable": {"type": "string"},
            "unresolved": {"type": "string", "value": "delivery/unresolved.json"},
        }})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(result["status"], "partial")
        delivered = json.loads((output / "delivery" / "unresolved.json").read_text(encoding="utf-8"))
        self.assertTrue(any("unavailable" in item["reason"] for item in delivered))

    def test_contracted_manifest_tampering_is_detected(self):
        self.make_basic(contract={"properties": {
            "case_id": {"type": "string"}, "status": {"type": "string"},
            "manifest": {"type": "string", "value": "delivery/manifest.json"},
        }})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.verify(output).returncode, 0)
        path = output / "delivery" / "manifest.json"
        path.write_text(json.dumps({"case_id": result["case_id"], "files": []}), encoding="utf-8")
        checked = self.verify(output)
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("contract manifest copy", checked.stdout)

    def test_contract_cannot_overwrite_internal_cleaned_evidence(self):
        self.make_basic(contract={"properties": {
            "quality_report": {"type": "string", "value": "cleaned/data.csv"},
        }})
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["quality_report"])
        self.assertEqual(self.cleaned(output)[0]["value"], "1")
        self.assertTrue(any("overwrite internal evidence" in item["reason"] for item in result["unresolved"]))

    def test_invalid_qc_bounds_never_pass_as_no_outliers(self):
        scenarios = {
            "text": {"valid_min": "not-a-number"},
            "nonfinite": {"valid_max": "NaN"},
            "reversed": {"valid_min": 2, "valid_max": 1},
        }
        for label, bounds in scenarios.items():
            with self.subTest(bounds=label):
                self.make_basic(rules={"fields": {"id": {}, "value": {"dtype": "numeric", **bounds}}})
                completed, output, result = self.run_pipeline(f"qc_{label}")
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["summary"]["outlier_cells"], 0)
                self.assertEqual(self.cleaned(output)[0]["value"], "1")
                self.assertTrue(any("QC bounds" in item["reason"] for item in result["unresolved"]))
                self.assertEqual(self.verify(output).returncode, 0)

    def test_cross_table_fields_depend_only_on_participating_tables(self):
        for name, text in {
            "a.csv": "id,conc\nA,1\n,4\n",
            "b.csv": "id,conc\nA,2\n,5\n",
            "c.csv": "id,note\nA,ctrl\n",
        }.items():
            self.write_input(name, text)
        self.write_case({
            "case_id": "participating-tables",
            "input_files": [{"path": f"{name}.csv", "role": "table"} for name in ("a", "b", "c")],
            "cleaning_rules": {"primary_key": ["id"], "fields": {
                "id": {}, "conc": {"dtype": "numeric"}, "note": {},
            }},
        })
        self.write_input("task.md", "# 跨表参与集合合成测试\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["summary"]["cross_table_conflicts"], 1)
        alignment = json.loads((output / "cross_table_alignment.json").read_text(encoding="utf-8"))
        self.assertEqual(alignment["conflicts"][0]["key"], ["a"])
        self.assertFalse(any(item.get("key") == [""] for item in result["unresolved"]))
        self.assertEqual(self.verify(output).returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
