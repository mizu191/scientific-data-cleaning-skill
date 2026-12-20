#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent consistency checks for run_case.py artifacts.

Examples:
  python verify_report.py --output /app/output
  python verify_report.py --report quality_report.json --table cleaned.csv  # legacy check

Exit status is zero only when every applicable check passes. A verification
report is always written for the --output mode. The script does not repair data.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

POPULATION_STAT_KEYS = ("mean", "std", "sd", "ci", "confidence", "p_value",
                        "pvalue", "t_test", "anova", "correlation", "regression")


def utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    return (rows[0], rows[1:]) if rows else ([], [])


def has_status(row, name):
    return name in [part for part in row.get("status", "").split(";") if part]


def has_conversion(row):
    prefixes = ("enc-", "fmt-", "unit-")
    return any(part.startswith(prefixes) for part in row.get("rule_ids", "").split(";"))


def audit_dicts(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def verify_output(output: Path):
    result = read_json(output / "result.json")
    quality = read_json(output / "quality_report.json")
    duplicates = read_json(output / "duplicates.json") if (output / "duplicates.json").exists() else []
    contract = read_json(output / "contract_validation.json") if (output / "contract_validation.json").exists() else {}
    checks = []

    def check(name, condition, detail=""):
        checks.append({"check": name, "ok": bool(condition), "detail": detail})

    check("result.case_id matches report", result.get("case_id") == quality.get("case_id"))
    check("result.status matches report", result.get("status") == quality.get("status"),
          f"result={result.get('status')} report={quality.get('status')}")
    check("case_id present", bool(result.get("case_id")))
    check("contract fields present", all(name in result for name in contract.get("required_fields", [])))
    unmapped = contract.get("null_or_unmapped_fields", [])
    check("contract fields mapped", not unmapped, ", ".join(unmapped))

    summary_expected = Counter()
    key_map = {"raw_rows": "rows_raw", "cleaned_rows": "rows_clean",
               "raw_cols": "columns_raw", "cleaned_cols": "columns_clean"}
    for table in quality.get("tables", []):
        for key in ("raw_rows", "cleaned_rows", "raw_cols", "cleaned_cols", "changed_cells",
                    "converted_cells", "missing_cells", "outlier_cells", "duplicate_groups",
                    "dropped_duplicate_rows"):
            summary_expected[key] += int(table.get(key_map.get(key, key), 0))
    for key, expected in summary_expected.items():
        check(f"summary.{key}", int(quality["summary"].get(key, -1)) == expected,
              f"report={quality['summary'].get(key)} recomputed={expected}")

    import run_case  # local, deterministic parser used only to read the immutable snapshot

    for table in quality.get("tables", []):
        name = table["table"]
        prefix = f"table {name}"
        cleaned_header, cleaned_rows = read_csv(output / table["cleaned_table"])
        check(f"{prefix}: cleaned row count", len(cleaned_rows) == table["rows_clean"],
              f"actual={len(cleaned_rows)} report={table['rows_clean']}")
        check(f"{prefix}: cleaned column count", len(cleaned_header) == table["columns_clean"])
        audit_path = output / table["cell_audit"]
        audit = audit_dicts(audit_path)
        check(f"{prefix}: audit cell count", len(audit) == table["rows_raw"] * table["columns_raw"],
              f"actual={len(audit)} expected={table['rows_raw'] * table['columns_raw']}")
        retained = [row for row in audit if row["retained"].lower() == "true"]
        dropped = [row for row in audit if row["retained"].lower() != "true"]
        check(f"{prefix}: retained audit rows", len(retained) == table["rows_clean"] * table["columns_clean"])

        # Audit raw_value must match the immutable snapshot, not merely another generated artifact.
        snapshot = output / table["snapshot"]
        raw, encoding, delimiter, source_headers, source_rows, blank = run_case.parse_table_rows(snapshot)
        import hashlib
        check(f"{prefix}: snapshot sha256", hashlib.sha256(raw).hexdigest() == table["sha256"])
        raw_mismatches = []
        for row in audit:
            source_index = int(row["source_row"]) - 1
            if source_index >= len(source_rows) or row["source_column"] not in source_headers:
                raw_mismatches.append(row)
                continue
            expected = source_rows[source_index][row["source_column"]]
            if row["raw_value"] != expected:
                raw_mismatches.append(row)
        check(f"{prefix}: audit raw values match snapshot", not raw_mismatches,
              f"mismatches={len(raw_mismatches)}")

        # Every retained audit cell must appear verbatim in the cleaned table.
        source_order = []
        for row in audit:
            source_row = int(row["source_row"])
            if source_row not in source_order:
                source_order.append(source_row)
        retained_source_rows = [number for number in source_order
                                if any(int(row["source_row"]) == number and row["retained"].lower() == "true" for row in audit)]
        cleaned_lookup = {source: index for index, source in enumerate(retained_source_rows)}
        cleaned_mismatches = []
        for row in retained:
            cleaned_index = cleaned_lookup.get(int(row["source_row"]))
            if cleaned_index is None or row["column"] not in cleaned_header:
                cleaned_mismatches.append(row)
                continue
            actual = cleaned_rows[cleaned_index][cleaned_header.index(row["column"])]
            if actual != row["cleaned_value"]:
                cleaned_mismatches.append(row)
        check(f"{prefix}: cleaned values match audit", not cleaned_mismatches,
              f"mismatches={len(cleaned_mismatches)}")

        imputed = [row for row in retained if has_status(row, "missing") and row["cleaned_value"] != ""]
        check(f"{prefix}: no imputation", not imputed, f"violations={len(imputed)}")
        check(f"{prefix}: dropped cells consistent",
              len(dropped) == table["dropped_duplicate_rows"] * table["columns_raw"])

        duplicate_for_table = [item for item in duplicates if item.get("table") == name]
        check(f"{prefix}: duplicate groups", len(duplicate_for_table) == table["duplicate_groups"])

        for field in table["fields"]:
            column = field["field"]
            cells = [row for row in audit if row["column"] == column]
            kept = [row for row in cells if row["retained"].lower() == "true"]
            label = f"{prefix}: field {column}"
            expected = {
                "missing_raw": sum(has_status(row, "missing") for row in cells),
                "missing_clean": sum(has_status(row, "missing") for row in kept),
                "not_detected": sum(has_status(row, "not_detected") for row in kept),
                "below_lod": sum(has_status(row, "below_lod") for row in kept),
                "true_zero": sum(has_status(row, "true_zero") for row in kept),
                "outliers": sum(has_status(row, "outlier") for row in kept),
                "unparsable": sum(has_status(row, "unparsable") for row in kept),
                "out_of_dictionary": sum(has_status(row, "out_of_dictionary") for row in kept),
                "unknown_unit": sum(has_status(row, "unknown_unit") for row in kept),
                "changed_cells": sum(row["raw_value"] != row["cleaned_value"] for row in kept),
                "unchanged_cells": sum(row["raw_value"] == row["cleaned_value"] for row in kept),
                "converted_cells": sum(has_conversion(row) for row in kept),
            }
            for key, actual in expected.items():
                check(f"{label}: {key}", int(field.get(key, -1)) == actual,
                      f"report={field.get(key)} recomputed={actual}")
            rate = round(expected["missing_clean"] / len(cleaned_rows), 8) if cleaned_rows else 0.0
            check(f"{label}: missing_rate", abs(float(field["missing_rate"]) - rate) < 1e-12)

    stat_hits = [key for key in result if any(token in str(key).lower() for token in POPULATION_STAT_KEYS)]
    check("no population-statistic fields", not stat_hits, ", ".join(stat_hits))
    incomplete_steps = [step for step in quality.get("workorder_checklist", []) if step.get("status") != "done"]
    check("workorder steps complete", not incomplete_steps,
          json.dumps([{"step": step.get("step"), "status": step.get("status")}
                      for step in incomplete_steps], ensure_ascii=False))

    failed = [item for item in checks if not item["ok"]]
    verification = {"case_id": result.get("case_id"), "status": "passed" if not failed else "failed",
                    "checks_total": len(checks), "checks_failed": len(failed), "checks": checks}
    (output / "verification.json").write_text(json.dumps(verification, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    return verification


def legacy_check(report_path: Path, table_path: Path):
    report = read_json(report_path)
    headers, rows = read_csv(table_path)
    problems = []
    for field in report.get("fields", []):
        name = field.get("field")
        if name not in headers:
            problems.append(f"字段 {name} 不在结果表")
            continue
        index = headers.index(name)
        missing = sum(row[index] == "" for row in rows)
        if "missing" in field and int(field["missing"]) != missing:
            problems.append(f"字段 {name} 缺失数不一致: 报告={field['missing']} 实际={missing}")
    return problems


def main(argv=None):
    utf8_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="run_case.py 的输出目录")
    parser.add_argument("--report", help="旧版单表 JSON 报告")
    parser.add_argument("--table", help="旧版单表清洗 CSV")
    args = parser.parse_args(argv)
    if args.output:
        try:
            verification = verify_output(Path(args.output).resolve())
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            output = Path(args.output).resolve()
            failure = {"status": "failed", "checks_total": 0, "checks_failed": 1,
                       "error": f"{type(exc).__name__}: {exc}"}
            try:
                output.mkdir(parents=True, exist_ok=True)
                (output / "verification.json").write_text(
                    json.dumps(failure, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except OSError:
                pass
            print(f"VERIFICATION_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"status": verification["status"],
                          "checks_total": verification["checks_total"],
                          "checks_failed": verification["checks_failed"]}, ensure_ascii=False))
        if verification["checks_failed"]:
            for item in verification["checks"]:
                if not item["ok"]:
                    print(f"FAIL: {item['check']} {item['detail']}")
        return 0 if verification["status"] == "passed" else 1
    if args.report and args.table:
        problems = legacy_check(Path(args.report), Path(args.table))
        for problem in problems:
            print("FAIL:", problem)
        if not problems:
            print("一致性自检通过")
        return 1 if problems else 0
    parser.error("请提供 --output，或同时提供 --report 与 --table")


if __name__ == "__main__":
    sys.exit(main())
