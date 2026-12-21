# -*- coding: utf-8 -*-
import sys
import unittest
from pathlib import Path

from helpers import CaseMixin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import contract


class ContractTests(CaseMixin, unittest.TestCase):
    def test_input_files_preserve_order_and_roles(self):
        self.write_input("first.csv", "id\n1\n")
        self.write_input("dictionary.json", {"fields": {"id": {}}})
        case = {"input_files": [{"path": "first.csv", "role": "table"},
                                {"path": "dictionary.json", "role": "dictionary"}]}
        found = contract.discover_inputs(case, self.inputs)
        self.assertEqual([item["path"].name for item in found["tables"]], ["first.csv"])
        self.assertEqual([item["path"].name for item in found["rules"]], ["dictionary.json"])

    def test_json_records_are_tables_not_dictionary(self):
        self.write_input("data.json", [{"id": "A", "value": 1}])
        case = {"input_files": [{"path": "data.json", "role": "input"}]}
        found = contract.discover_inputs(case, self.inputs)
        self.assertEqual(len(found["tables"]), 1)
        self.assertEqual(found["tables"][0]["path"].name, "data.json")

    def test_properties_value_creates_field_and_artifact(self):
        plan = contract.normalize_contract({"properties": {
            "case_id": {"type": "string"},
            "cleaned_table": {"type": "string", "value": "delivery/final.csv"},
            "quality_report": {"type": "string", "value": "delivery/report.json"},
        }})
        self.assertEqual(list(plan["fields"]), ["case_id", "cleaned_table", "quality_report"])
        self.assertEqual(plan["artifacts"][0]["path"], "delivery/final.csv")
        self.assertEqual(plan["artifacts"][0]["kind"], "cleaned_table")

    def test_artifact_list_value_form(self):
        plan = contract.normalize_contract([
            {"name": "cleaned_table", "value": "out/data.csv", "type": "table"},
            {"name": "summary", "type": "object"},
        ])
        self.assertEqual(plan["artifacts"][0]["name"], "cleaned_table")
        self.assertEqual(plan["fields"]["summary"]["type"], "object")

    def test_result_json_wrapper(self):
        plan = contract.normalize_contract({"result.json": {"properties": {
            "case_id": {"type": "string"}, "status": {"type": "string"}}}})
        self.assertEqual(list(plan["fields"]), ["case_id", "status"])

    def test_non_path_value_is_not_an_artifact(self):
        plan = contract.normalize_contract({"properties": {"status": {"type": "string", "value": "ok"}}})
        self.assertEqual(plan["artifacts"], [])
        self.assertFalse(contract.looks_like_path("mg/L"))
        self.assertFalse(contract.looks_like_path("μg/mL"))
        arbitrary = contract.normalize_contract({"properties": {
            "cleaned_table": {"type": "string", "value": "delivery/final.parquet"}}})
        self.assertEqual(arbitrary["artifacts"][0]["path"], "delivery/final.parquet")
        extensionless = contract.normalize_contract({"properties": {
            "cleaned_table": {"type": "string", "value": "delivery/final"}}})
        self.assertEqual(extensionless["artifacts"][0]["path"], "delivery/final")

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            contract.safe_artifact_path(self.base / "output", "../outside.csv")

    def test_kind_inference(self):
        self.assertEqual(contract.infer_kind("change_records", "x.jsonl"), "change_records")
        self.assertEqual(contract.infer_kind("figure", "trend.png"), "chart")
        self.assertEqual(contract.infer_kind("quality_report", "report.md"), "quality_report")
        self.assertEqual(contract.infer_kind("quality_report", "cleaned/data.csv"), "quality_report")
        self.assertEqual(contract.infer_kind("cleaned_table", "report.md"), "cleaned_table")

    def test_nested_missing_input_is_not_rebased_to_basename(self):
        self.write_input("data.csv", "id\nA\n")
        found = contract.discover_inputs({"input_files": [{"path": "nested/data.csv", "role": "table"}]}, self.inputs)
        self.assertEqual(found["tables"][0]["path"], (self.inputs / "nested" / "data.csv").resolve())
        self.assertNotEqual(found["tables"][0]["path"], (self.inputs / "data.csv").resolve())

    def test_contract_paths_are_canonical_and_collisions_fail_closed(self):
        _, relative = contract.safe_artifact_path(self.base / "output", "sub/../manifest.json")
        self.assertEqual(relative, "manifest.json")
        plan = contract.normalize_contract({"properties": {
            "cleaned_table": {"type": "string", "value": "delivery/shared.json"},
            "quality_report": {"type": "string", "value": "delivery/shared.json"},
        }})
        errors = contract.validate_artifact_plan(plan, self.base / "output")
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(item.get("error") for item in plan["artifacts"]))
        reserved = contract.normalize_contract({"properties": {
            "cleaned_table": {"type": "string", "value": "code/autopilot.py"}}})
        self.assertTrue(contract.validate_artifact_plan(reserved, self.base / "output"))
        provenance = contract.normalize_contract({"properties": {
            "rules": {"type": "string", "value": "rule_evidence.json"}}})
        self.assertTrue(contract.validate_artifact_plan(provenance, self.base / "output"))

    def test_malformed_explicit_contract_is_not_discarded(self):
        with self.assertRaises(ValueError):
            contract.get_contract({"output_contract": "{not-json"}, "")
        with self.assertRaises(ValueError):
            contract.get_contract({"output_contract": 42}, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
