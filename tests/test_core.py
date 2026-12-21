# -*- coding: utf-8 -*-
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import clean


class CoreTests(unittest.TestCase):
    def test_utf8_and_gbk_decoding(self):
        self.assertIn("utf-8", clean.decode_best("浓度,µg/mL\n".encode("utf-8"))[1])
        text, encoding = clean.decode_best("编号,浓度\n甲,1.5\n".encode("gbk"))
        self.assertEqual(encoding, "gb18030")
        self.assertIn("编号", text)

    def test_mojibake_repair_is_conservative(self):
        self.assertEqual(clean.repair_mojibake("Ã‚Âµg/mL"), "µg/mL")
        self.assertEqual(clean.repair_mojibake("æ±‚è§£"), "求解")
        for value in ("µg/mL", "正常文本", "≤ 3", "ordinary"):
            self.assertEqual(clean.repair_mojibake(value), value)

    def test_number_precision_and_nonfinite(self):
        self.assertEqual(clean.parse_number("1,234.50"), (Decimal("1234.50"), "ok"))
        self.assertEqual(clean.parse_number("1.2e-3"), (Decimal("0.0012"), "ok"))
        self.assertEqual(clean.parse_number("−3.5"), (Decimal("-3.5"), "ok"))
        self.assertEqual(clean.parse_number("Infinity")[1], "unparsable")
        self.assertEqual(clean.parse_number("1,5")[1], "unparsable")

    def test_missing_semantics_and_declared_sentinel(self):
        self.assertEqual(clean.missing_kind("ND", {}), "not_detected")
        self.assertEqual(clean.missing_kind("<0.1", {}), "below_lod")
        self.assertEqual(clean.missing_kind("0.00", {}), "true_zero")
        self.assertIsNone(clean.missing_kind("-999", {}))
        self.assertEqual(clean.missing_kind("-999", {"missing_sentinel": ["-999"]}), "missing")

    def test_declared_precision_preserves_fixed_point(self):
        self.assertEqual(clean.decimal_text(clean._precision(Decimal("1.5") * 1000, {"decimal_places": 2})), "1500.00")
        self.assertEqual(clean.decimal_text(clean._precision(Decimal("1234"), {"significant_figures": 2})), "1200")

    def test_key_normalization_does_not_return_output_edit(self):
        self.assertEqual(clean.normalize_key(" Ａ-01  "), "a-01")
        self.assertEqual(clean.normalize_key(" A-01   "), "a-01")

    def test_rule_aliases_and_unit_conversion(self):
        documents = [{"name": "rules.json", "data": {"columns": [
            {"column": "conc", "type": "numeric", "min": 0, "max": 2,
             "missing": "-999", "conversion": {"from": "g/L", "to": "mg/L", "factor": "1000"}}
        ]}, "text": None}]
        rules = clean.compile_rules({}, documents)
        spec = rules["fields"]["conc"]
        self.assertEqual(spec["dtype"], "numeric")
        self.assertEqual(spec["valid_max"], 2)
        self.assertEqual(spec["target_unit"], "mg/L")
        self.assertEqual(clean.conversion_factor(rules, spec, "g/L", "mg/L"), Decimal("1000"))

    def test_markdown_dictionary_compilation(self):
        text = """| field | type | target_unit | range | missing | is_key |
|---|---|---|---|---|---|
| sample_id | categorical |  |  |  | yes |
| conc | numeric | μg/mL | 0–100 | -999 | no |
"""
        rules = clean.compile_rules({}, [{"name": "dictionary.md", "data": None, "text": text}])
        self.assertTrue(rules["fields"]["sample_id"]["is_key"])
        self.assertEqual(rules["fields"]["conc"]["valid_max"], "100")
        self.assertEqual(rules["fields"]["conc"]["target_unit"], "μg/mL")

    def test_table_override_merges_fields(self):
        rules = {"fields": {"v": {"dtype": "numeric"}},
                 "tables": {"a.csv": {"fields": {"v": {"valid_max": 3}}, "duplicate_policy": "drop"}}}
        config = clean.table_config(rules, "a.csv")
        self.assertEqual(config["fields"]["v"]["dtype"], "numeric")
        self.assertEqual(config["fields"]["v"]["valid_max"], 3)
        self.assertEqual(config["duplicate_policy"], "drop")

    def test_identity_factor_is_one(self):
        self.assertIsNone(clean.conversion_factor({}, {}, "mmol/L", "mg/L"))
        self.assertEqual(clean.conversion_factor({}, {}, "mg/L", "mg/L"), Decimal(1))
        self.assertEqual(clean.canonical_unit("µg/mL"), clean.canonical_unit("μg/mL"))

    def test_builtin_dimensional_analysis_units(self):
        cases = {("mg/L", "μg/mL"): "1", ("g/L", "mg/L"): "1000", ("μg/mL", "mg/L"): "1",
                 ("mg/dL", "mg/L"): "10", ("kg", "g"): "1000", ("mL", "L"): "0.001", ("nmol/L", "μmol/L"): "0.001"}
        for (source, target), expected in cases.items():
            with self.subTest(source=source, target=target):
                factor, note = clean.conversion_factor({}, {}, source, target, with_note=True)
                self.assertEqual(factor, Decimal(expected))
                self.assertTrue(note.startswith("builtin dimensional analysis"))
        for source, target in (("mmol/L", "mg/L"), ("mg", "L"), ("kg/m2", "kg/m3"), ("mg/L", "mg")):
            with self.subTest(source=source, target=target):
                self.assertIsNone(clean.conversion_factor({}, {}, source, target))

    def test_fullwidth_digits_and_utf16_bom(self):
        self.assertEqual(clean.parse_number("１２３．５"), (Decimal("123.5"), "ok"))
        self.assertEqual(clean.parse_number("–3.5"), (Decimal("-3.5"), "ok"))
        text, encoding = clean.decode_best("编号,浓度\n".encode("utf-16"))
        self.assertEqual(encoding, "utf-16")
        self.assertIn("编号", text)
        self.assertEqual(clean.infer_dtype(["2024/01/02", "2024.03.04", "20240506"]), "datetime")
        self.assertEqual(clean.infer_dtype(["1.5", "ND", "<0.1", "2"]), "numeric")
        self.assertEqual(clean.infer_dtype(["ctrl", "treat", "ctrl"]), "text")

    def test_decimal_json_default_is_lossless_string(self):
        self.assertEqual(clean.json_default(Decimal("1.2300")), "1.2300")

    def test_json_decimal_precision_and_nonstandard_constants(self):
        value = clean.parse_json('[{"x": 1.2300000000000000000001}]')[0]["x"]
        self.assertIsInstance(value, Decimal)
        self.assertEqual(str(value), "1.2300000000000000000001")
        with self.assertRaises(ValueError):
            clean.parse_json('{"x": NaN}')

    def test_bare_factor_is_scoped_to_declared_units_and_finite(self):
        mixed = {"unit_field": "unit", "target_unit": "mg/L", "factor": "1000"}
        self.assertTrue(clean.conversion_factor({}, mixed, "g/L", "mg/L", with_note=True)[1].startswith("builtin"))
        fixed = {"unit": "g/L", "target_unit": "mg/L", "factor": "1000"}
        self.assertEqual(clean.conversion_factor({}, fixed, "g/L", "mg/L"), Decimal("1000"))
        # A bare factor applies only to its declared pair; other pairs fall through
        # to dimensional analysis with the origin recorded in the note.
        self.assertTrue(clean.conversion_factor({}, fixed, "kg/L", "mg/L", with_note=True)[1].startswith("builtin"))
        # An invalid declared factor blocks the pair instead of silently falling back.
        self.assertIsNone(clean.conversion_factor({}, {**fixed, "factor": "NaN"}, "g/L", "mg/L", with_note=True))
        self.assertIsNone(clean.conversion_factor({}, {**fixed, "factor": "0"}, "g/L", "mg/L", with_note=True))
        self.assertIsNone(clean.conversion_factor({}, {"factor": "1000"}, "mmol/L", "mg/L"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
