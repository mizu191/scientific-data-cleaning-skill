# -*- coding: utf-8 -*-
"""Evidence-based inference: execute what evidence supports and record assumptions."""
import csv
import json
import sqlite3
import unittest

from helpers import CaseMixin

try:
    import openpyxl  # noqa: F401
    HAVE_OPENPYXL = True
except ImportError:
    HAVE_OPENPYXL = False


class InferenceTests(CaseMixin, unittest.TestCase):
    def run_case(self, files, case, task="# 合成推断测试\n"):
        for name, content in files.items():
            self.write_input(name, content)
        self.write_case(case)
        self.write_input("task.md", task)
        return self.run_pipeline()

    def cleaned(self, output, name="data.csv"):
        with (output / "cleaned" / name).open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_builtin_unit_conversion_without_declared_factor(self):
        rules = {"fields": {"id": {}, "conc": {"dtype": "numeric", "unit_field": "unit", "target_unit": "μg/mL"},
                            "unit": {"dtype": "text"}}}
        completed, output, result = self.run_case(
            {"data.csv": "id,conc,unit\nA,1.5,mg/L\nB,0.002,g/L\nC,3,μg/mL\n"},
            {"case_id": "builtin-units", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": rules})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok", result["unresolved"])
        rows = {row["id"]: row for row in self.cleaned(output)}
        self.assertEqual(rows["A"]["conc"], "1.5")
        self.assertEqual(rows["B"]["conc"], "2")
        self.assertEqual(rows["C"]["conc"], "3")
        self.assertTrue(all(row["unit"] == "μg/mL" for row in rows.values()))
        self.assertTrue(any(item["kind"] == "builtin_unit_factor" for item in result["assumptions"]))
        changes = [json.loads(line) for line in (output / "change_records.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(any(change["action"] == "convert_unit" and change["source"].startswith("builtin dimensional analysis") for change in changes))
        self.assertEqual(self.verify(output).returncode, 0)

    def test_workorder_authorises_dedup_and_records_assumption(self):
        rules = {"primary_key": ["id"], "fields": {"id": {}, "value": {"dtype": "numeric"}},
                 "workorder": [{"step": 1, "requirement": "按样品编号去重，保留信息最完整的记录", "action": "dedupe"}]}
        completed, output, result = self.run_case(
            {"data.csv": "id,value,note\nA,1,\nA,2,kept\nB,3,x\n"},
            {"case_id": "dedupe-inferred", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": rules})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok", result["unresolved"])
        self.assertEqual(result["summary"]["dropped_duplicate_rows"], 1)
        self.assertEqual(self.cleaned(output)[0]["note"], "kept")
        self.assertTrue(any(item["kind"] == "inferred_duplicate_policy" for item in result["assumptions"]))
        report_only = dict(rules)
        report_only["workorder"] = [{"step": 1, "requirement": "标记重复记录，不要删除", "action": "dedupe"}]
        completed, output, result = self.run_case(
            {"data.csv": "id,value,note\nA,1,\nA,2,kept\nB,3,x\n"},
            {"case_id": "dedupe-report", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": report_only})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["summary"]["cleaned_rows"], 3)

    def test_numeric_sentinel_without_declaration(self):
        rules = {"fields": {"id": {}, "value": {"dtype": "numeric"}}}
        completed, output, result = self.run_case(
            {"data.csv": "id,value\nA,-999\nB,2.5\n"},
            {"case_id": "sentinel", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": rules})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok", result["unresolved"])
        rows = self.cleaned(output)
        self.assertEqual(rows[0]["value"], "")
        self.assertEqual(result["summary"]["missing_cells"], 1)
        self.assertTrue(any(item["kind"] == "inferred_missing_sentinel" for item in result["assumptions"]))

    def test_undescribed_columns_get_inferred_dtype(self):
        rules = {"fields": {"id": {}}}
        completed, output, result = self.run_case(
            {"data.csv": "id,value,day\nA,1.5,2024/01/02\nB,2,2024.02.03\n"},
            {"case_id": "inferred-dtype", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": rules})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok", result["unresolved"])
        rows = self.cleaned(output)
        self.assertEqual(rows[0]["day"], "2024-01-02T00:00:00")
        kinds = {(item["field"], item["kind"]) for item in result["assumptions"]}
        self.assertIn(("value", "inferred_dtype"), kinds)
        self.assertIn(("day", "inferred_dtype"), kinds)
        with (output / "field_catalog.csv").open(encoding="utf-8-sig", newline="") as handle:
            catalog = {row["column"]: row for row in csv.DictReader(handle)}
        self.assertEqual(catalog["value"]["sql_type"], "NUMERIC")
        self.assertEqual(catalog["day"]["sql_type"], "TEXT")
        self.assertEqual(catalog["value"]["inferred"], "true")
        self.assertEqual(self.verify(output).returncode, 0)

    def test_workorder_chart_selection_and_database_artifacts(self):
        rules = {"fields": {"id": {}, "day": {"dtype": "datetime"}, "conc": {"dtype": "numeric"}},
                 "workorder": [{"step": 1, "requirement": "绘制清洗后浓度随时间变化趋势图", "action": "chart"},
                               {"step": 2, "requirement": "导出数据库表", "action": "database"}]}
        completed, output, result = self.run_case(
            {"data.csv": "id,day,conc\nA,2024-01-01,1\nA,2024-01-02,2\nA,2024-01-03,3\n"},
            {"case_id": "chart-inferred", "input_files": [{"path": "data.csv", "role": "table"}], "cleaning_rules": rules})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok", result["unresolved"])
        records = json.loads((output / "chart_records.json").read_text(encoding="utf-8"))
        self.assertEqual(records[0]["kind"], "line")
        self.assertEqual(records[0]["x"], "day")
        self.assertIn("workorder requests a chart", records[0]["selection_reason"])
        self.assertGreater((output / records[0]["path"]).stat().st_size, 1000)
        self.assertTrue((output / "charts" / "quality_overview.png").is_file())
        self.assertEqual(result["quality_overview"]["status"], "generated")
        connection = sqlite3.connect(output / "cleaned.sqlite")
        try:
            self.assertEqual([str(row[0]) for row in connection.execute('SELECT conc FROM "data" ORDER BY day')], ["1", "2", "3"])
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM "tables"').fetchone()[0], 1)
        finally:
            connection.close()
        self.assertIn('CREATE TABLE "data"', (output / "schema.sql").read_text(encoding="utf-8"))
        self.assertEqual(result["database"]["tables"], 1)
        self.assertEqual(self.verify(output).returncode, 0)

    @unittest.skipUnless(HAVE_OPENPYXL, "openpyxl not installed")
    def test_xlsx_workbook_first_sheet_is_read(self):
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["id", "value"])
        sheet.append(["A", 1.5])
        sheet.append(["B", None])
        self.write_input("data.xlsx", b"")
        workbook.save(self.inputs / "data.xlsx")
        self.write_case({"case_id": "xlsx", "input_files": [{"path": "data.xlsx", "role": "table"}],
                         "cleaning_rules": {"fields": {"id": {}, "value": {"dtype": "numeric"}}}})
        self.write_input("task.md", "# 合成 XLSX 测试\n")
        completed, output, result = self.run_pipeline()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(result["status"], "ok", result["unresolved"])
        self.assertEqual(result["summary"]["cleaned_rows"], 2)
        self.assertEqual(self.cleaned(output)[1]["value"], "")
        self.assertEqual(self.verify(output).returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
