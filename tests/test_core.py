# -*- coding: utf-8 -*-
"""Synthetic unit tests; no official case data or prepared answers."""
import sys
import unittest
from decimal import Decimal
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import clean


class CoreTests(unittest.TestCase):
    def test_utf8_beats_single_byte_expansion(self):
        raw = "sample,unit\nA,Ã‚Âµg/mL\n".encode("utf-8")
        text, encoding = clean.decode_best(raw)
        self.assertIn("utf-8", encoding)
        self.assertIn("Ã‚Âµg/mL", text)

    def test_gbk_chinese(self):
        text, encoding = clean.decode_best("求解,浓度\n".encode("gbk"))
        self.assertEqual(encoding, "gb18030")
        self.assertIn("求解", text)

    def test_mojibake_repairs_and_no_false_positive(self):
        cases = {"Ã‚Âµ": "µ", "Âµ": "µ", "æ±‚è§£": "求解", "â‰¤": "≤", "Ã—": "×"}
        for raw, expected in cases.items():
            self.assertEqual(clean.try_mojibake_reverse(raw), expected)
        for valid in ("µg/mL", "normal text", "°C", "≤ 3"):
            self.assertEqual(clean.try_mojibake_reverse(valid), valid)

    def test_number_precision_and_failures(self):
        self.assertEqual(clean.parse_number("1,234.50"), (Decimal("1234.50"), "ok"))
        self.assertEqual(clean.parse_number("1.23e-4"), (Decimal("0.000123"), "ok"))
        self.assertEqual(clean.parse_number("−3.5"), (Decimal("-3.5"), "ok"))
        self.assertEqual(clean.parse_number("1,5")[1], "unparsable")
        self.assertEqual(clean.parse_number("Infinity")[1], "unparsable")
        self.assertEqual(clean.parse_number(float("nan"))[1], "missing")
        self.assertEqual(clean.parse_number(float("inf"))[1], "unparsable")

    def test_missing_semantics(self):
        self.assertEqual(clean.classify_missing("ND"), "not_detected")
        self.assertEqual(clean.classify_missing("未检测"), "not_detected")
        self.assertEqual(clean.classify_missing("<0.1"), "below_lod")
        self.assertEqual(clean.classify_missing("0.00"), "true_zero")
        self.assertEqual(clean.classify_missing("-999"), "sentinel")

    def test_missing_count_does_not_double_count_nan(self):
        series = pd.Series([None, float("nan"), "", "0", "NA"])
        self.assertEqual(clean._count_missing(series), 3)

    def test_delimiters_and_quoted_separator(self):
        self.assertEqual(clean.detect_delimiter("a,b,c\n1,2,3\n"), ",")
        self.assertEqual(clean.detect_delimiter("a\tb\tc\n1\t2\t3\n"), "\t")
        df, _ = clean.parse_table(b'id,name,val\n1,"Smith, John",2.5\n')
        self.assertEqual(df.iloc[0]["name"], "Smith, John")

    def test_identity_conversion_is_decimal(self):
        value = clean.convert_unit("1.50", "mg/L", "mg/L", {})
        self.assertEqual(value, Decimal("1.50"))
        self.assertIsInstance(value, Decimal)

    def test_near_duplicate_keys(self):
        df = pd.DataFrame({"id": ["A-01", " a-01  ", "B-02"], "v": [1, 2, 3]})
        kept, groups = clean.dedupe(df, ["id"])
        self.assertEqual(len(kept), 2)
        self.assertEqual(len(groups), 1)

    def test_numeric_scale_does_not_create_conflict(self):
        converted, conflict = clean.reconcile_same_metric(
            {"a": "1.5", "b": "1.50"}, {("mg/L", "mg/L"): ("1", "identity")},
            src_unit_by_table={"a": "mg/L", "b": "mg/L"}, dst_unit="mg/L")
        self.assertFalse(conflict)
        self.assertEqual(converted["b"], Decimal("1.50"))

    def test_unknown_unit_fails_closed(self):
        with self.assertRaises(KeyError):
            clean.convert_unit("1", "mmol/L", "mg/L", {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
