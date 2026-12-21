#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent snapshot -> change-chain -> audit -> cleaned-table verification.

Usage: python verify_report.py --output /app/output
Exit 0 means every applicable mechanical check passed. No artifact is repaired.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sys
import unicodedata
from collections import Counter
from decimal import Decimal
from pathlib import Path

POPULATION_KEYS = ("mean", "std", "stdev", "confidence_interval", "p_value", "pvalue", "t_test", "anova", "regression")


def console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def contained_path(output: Path, reference):
    candidate = Path(str(reference))
    resolved = candidate.resolve() if candidate.is_absolute() else (output / candidate).resolve()
    resolved.relative_to(output.resolve())
    return resolved


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    return (rows[0], rows[1:]) if rows else ([], [])


def read_dicts(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def has(row, status):
    return status in [part for part in row.get("status", "").split(";") if part]


def converted(row):
    return any(part.startswith(("enc-", "fmt-", "unit-")) for part in row.get("rule_ids", "").split(";"))


def norm_key(value):
    return " ".join(unicodedata.normalize("NFKC", text(value)).casefold().split())


def parse_snapshot_json(value):
    def reject_constant(constant):
        raise ValueError(f"Non-standard JSON constant: {constant}")
    return json.loads(value, parse_float=Decimal, parse_constant=reject_constant)


def snapshot_rows(report, raw: bytes):
    encoding = report["encoding"]
    if report["source_format"] == "xlsx":
        import openpyxl
        sheet = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True).worksheets[0]
        records = [[text(value) for value in row] for row in sheet.iter_rows(values_only=True)]
        while records and all(value == "" for value in records[-1]):
            records.pop()
        headers = records[0]
        rows = [dict(zip(headers, list(values) + [""] * (len(headers) - len(values)))) for values in records[1:]
                if not all(value == "" for value in values)]
        return headers, rows
    if report["source_format"] in {"json", "jsonl"}:
        decoded = raw.decode(encoding)
        if report["source_format"] == "jsonl":
            data = [parse_snapshot_json(line) for line in decoded.splitlines() if line.strip()]
        else:
            data = parse_snapshot_json(decoded)
        if isinstance(data, dict):
            data = next(data[key] for key in ("rows", "records", "data") if isinstance(data.get(key), list))
        headers = []
        for record in data:
            for key in record:
                if str(key) not in headers:
                    headers.append(str(key))
        rows = [{header: text(record.get(header, "")) for header in headers} for record in data]
        return headers, rows
    decoded = raw.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    records = list(csv.reader(io.StringIO(decoded), delimiter=report["delimiter"]))
    headers = records[0]
    rows = []
    for values in records[1:]:
        if not values or all(value == "" for value in values):
            continue
        rows.append(dict(zip(headers, values)))
    return headers, rows


def value_type_matches(value, expected):
    if expected in (None, []) or value is None:
        return True
    types = expected if isinstance(expected, list) else [expected]
    checks = {
        "string": lambda x: isinstance(x, str), "array": lambda x: isinstance(x, list),
        "object": lambda x: isinstance(x, dict), "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
        "boolean": lambda x: isinstance(x, bool), "null": lambda x: x is None,
        "file": lambda x: isinstance(x, str), "table": lambda x: isinstance(x, (str, list)),
    }
    return any(checks.get(kind, lambda x: True)(value) for kind in types)


def verification_projection(value):
    checks = [item for item in value.get("checks", [])
              if not str(item.get("check", "")).startswith("contract verification copy ")]
    failed = [item for item in checks if not item.get("ok")]
    return {"case_id": value.get("case_id"), "status": value.get("status"),
            "checks_total": len(checks), "checks_failed": len(failed), "checks": checks}


def verify_output(output: Path, check_contract_verification=False):
    previous_verification = read_json(output / "verification.json") if (output / "verification.json").is_file() else None
    previous_manifest = read_json(output / "artifact_manifest.json") if (output / "artifact_manifest.json").is_file() else None
    result = read_json(output / "result.json")
    quality = read_json(output / "quality_report.json")
    contract = read_json(output / "contract_validation.json") if (output / "contract_validation.json").exists() else {}
    duplicates = read_json(output / "duplicates.json") if (output / "duplicates.json").exists() else []
    alignment = read_json(output / "cross_table_alignment.json") if (output / "cross_table_alignment.json").exists() else {"conflicts": []}
    changes = []
    change_path = output / "change_records.jsonl"
    if change_path.exists():
        changes = [json.loads(line) for line in change_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    checks = []

    def check(name, condition, detail=""):
        checks.append({"check": name, "ok": bool(condition), "detail": detail})

    check("case_id present", bool(result.get("case_id")))
    check("result/report case_id", result.get("case_id") == quality.get("case_id"))
    check("result/report status", result.get("status") == quality.get("status"), f"result={result.get('status')} report={quality.get('status')}")
    required = contract.get("required_fields", [])
    check("contract fields present", all(name in result for name in required))
    check("contract fields mapped", not contract.get("unmapped_fields", []), ", ".join(contract.get("unmapped_fields", [])))
    for item in contract.get("field_checks", []):
        check(f"contract type {item['field']}", item.get("type_matches", True) and value_type_matches(result.get(item["field"]), item.get("expected_type")))
    for artifact in contract.get("artifacts", []):
        try:
            artifact_path = contained_path(output, artifact["path"])
            artifact_ok = bool(artifact.get("exists") and artifact_path.is_file())
        except (KeyError, TypeError, ValueError):
            artifact_ok = False
        check(f"contract artifact {artifact.get('name', '<unnamed>')}", artifact_ok, artifact.get("path") or "missing/unsafe path")

    expected = Counter()
    key_map = {"raw_rows": "rows_raw", "cleaned_rows": "rows_clean", "raw_cols": "columns_raw", "cleaned_cols": "columns_clean"}
    for table in quality.get("tables", []):
        for key in ("raw_rows", "cleaned_rows", "raw_cols", "cleaned_cols", "changed_cells", "converted_cells", "missing_cells", "outlier_cells", "duplicate_groups", "dropped_duplicate_rows"):
            expected[key] += int(table.get(key_map.get(key, key), 0))
        expected["processed_tables"] += 1
    expected["cross_table_conflicts"] = len(alignment.get("conflicts", []))
    for key, value in expected.items():
        check(f"summary.{key}", int(quality["summary"].get(key, -1)) == value, f"report={quality['summary'].get(key)} recomputed={value}")

    change_groups = {}
    for index, change in enumerate(changes):
        if change.get("row", 0) > 0 and change.get("field") != "__row__":
            change_groups.setdefault((change.get("table"), change.get("row"), change.get("field")), []).append((index, change))
    for key in change_groups:
        change_groups[key].sort(key=lambda item: item[0])

    for table in quality.get("tables", []):
        name = table["table"]
        prefix = f"table {name}"
        try:
            cleaned_path = contained_path(output, table["cleaned_table"])
            audit_path = contained_path(output, table["cell_audit"])
            snapshot_path = contained_path(output, table["snapshot"])
        except (KeyError, TypeError, ValueError) as exc:
            check(f"{prefix} contained evidence paths", False, str(exc))
            continue
        check(f"{prefix} contained evidence paths", True)
        cleaned_header, cleaned_rows = read_csv(cleaned_path)
        check(f"{prefix} cleaned rows", len(cleaned_rows) == table["rows_clean"])
        check(f"{prefix} cleaned columns", len(cleaned_header) == table["columns_clean"])
        audit = read_dicts(audit_path)
        check(f"{prefix} audit cell count", len(audit) == table["rows_raw"] * table["columns_raw"])
        retained = [row for row in audit if row["retained"].casefold() == "true"]
        dropped = [row for row in audit if row["retained"].casefold() != "true"]
        check(f"{prefix} retained audit cells", len(retained) == table["rows_clean"] * table["columns_clean"])
        check(f"{prefix} dropped audit cells", len(dropped) == table["dropped_duplicate_rows"] * table["columns_raw"])
        raw = snapshot_path.read_bytes()
        check(f"{prefix} snapshot sha256", hashlib.sha256(raw).hexdigest() == table["sha256"])
        source_headers, source_rows = snapshot_rows(table, raw)
        raw_mismatches = []
        for row in audit:
            source_index = int(row["source_row"]) - 1
            if source_index >= len(source_rows) or row["source_column"] not in source_headers:
                raw_mismatches.append(row)
            elif text(source_rows[source_index][row["source_column"]]) != row["raw_value"]:
                raw_mismatches.append(row)
        check(f"{prefix} audit raw values match snapshot", not raw_mismatches, f"mismatches={len(raw_mismatches)}")

        source_order = []
        for row in audit:
            number = int(row["source_row"])
            if number not in source_order:
                source_order.append(number)
        retained_source = [number for number in source_order if any(int(row["source_row"]) == number and row["retained"].casefold() == "true" for row in audit)]
        cleaned_lookup = {source: index for index, source in enumerate(retained_source)}
        cleaned_mismatches = []
        for row in retained:
            index = cleaned_lookup.get(int(row["source_row"]))
            if index is None or row["column"] not in cleaned_header:
                cleaned_mismatches.append(row)
            elif cleaned_rows[index][cleaned_header.index(row["column"])] != row["cleaned_value"]:
                cleaned_mismatches.append(row)
        check(f"{prefix} cleaned values match audit", not cleaned_mismatches, f"mismatches={len(cleaned_mismatches)}")
        imputed = [row for row in retained if has(row, "missing") and row["cleaned_value"] != ""]
        check(f"{prefix} no imputation", not imputed, f"violations={len(imputed)}")

        chain_errors = []
        for row in audit:
            key = (name, int(row["source_row"]), row["column"])
            chain = [change for _, change in change_groups.get(key, [])]
            if not chain:
                if row["raw_value"] != row["cleaned_value"]:
                    chain_errors.append({"cell": key, "reason": "changed value without change record"})
                continue
            if text(chain[0].get("raw_value")) != row["raw_value"]:
                chain_errors.append({"cell": key, "reason": "first raw_value differs from snapshot"})
            for previous, current in zip(chain, chain[1:]):
                if text(previous.get("new_value")) != text(current.get("raw_value")):
                    chain_errors.append({"cell": key, "reason": "change chain is not continuous"})
            if text(chain[-1].get("new_value")) != row["cleaned_value"]:
                chain_errors.append({"cell": key, "reason": "last new_value differs from audit"})
        check(f"{prefix} continuous cell change chains", not chain_errors, json.dumps(chain_errors[:5], ensure_ascii=False))

        table_duplicates = [item for item in duplicates if item.get("table") == name]
        check(f"{prefix} duplicate groups", len(table_duplicates) == table["duplicate_groups"])
        check(f"{prefix} dropped duplicate rows", sum(len(item.get("dropped_rows", [])) for item in table_duplicates) == table["dropped_duplicate_rows"])
        if table.get("duplicate_policy") in {"drop", "drop_duplicates", "deduplicate"} and table.get("primary_key"):
            keys = table["primary_key"]
            if all(key in cleaned_header for key in keys):
                positions = [cleaned_header.index(key) for key in keys]
                normalized = [tuple(norm_key(row[position]) for position in positions) for row in cleaned_rows]
                counts = Counter(normalized)
                authorized_keys = {tuple(item.get("normalized_key", [])) for item in table_duplicates if item.get("dropped_rows")}
                check(f"{prefix} authorized dedupe leaves unique keys",
                      all(counts.get(key) == 1 for key in authorized_keys),
                      json.dumps({str(key): counts.get(key, 0) for key in sorted(authorized_keys)}, ensure_ascii=False))

        for field in table["fields"]:
            column = field["field"]
            cells = [row for row in audit if row["column"] == column]
            kept = [row for row in cells if row["retained"].casefold() == "true"]
            label = f"{prefix} field {column}"
            recomputed = {
                "missing_raw": sum(has(row, "missing") for row in cells),
                "missing_clean": sum(has(row, "missing") for row in kept),
                "not_detected": sum(has(row, "not_detected") for row in kept),
                "below_lod": sum(has(row, "below_lod") for row in kept),
                "true_zero": sum(has(row, "true_zero") for row in kept),
                "outliers": sum(has(row, "outlier") for row in kept),
                "unparsable": sum(has(row, "unparsable") for row in kept),
                "out_of_dictionary": sum(has(row, "out_of_dictionary") for row in kept),
                "unknown_unit": sum(has(row, "unknown_unit") for row in kept),
                "changed_cells": sum(row["raw_value"] != row["cleaned_value"] for row in kept),
                "unchanged_cells": sum(row["raw_value"] == row["cleaned_value"] for row in kept),
                "converted_cells": sum(converted(row) for row in kept),
            }
            for key, actual in recomputed.items():
                check(f"{label} {key}", int(field.get(key, -1)) == actual, f"report={field.get(key)} recomputed={actual}")
            rate = round(recomputed["missing_clean"] / len(cleaned_rows), 8) if cleaned_rows else 0.0
            check(f"{label} missing_rate", abs(float(field["missing_rate"]) - rate) < 1e-12)

    stat_hits = [key for key in result if any(token in key.casefold() for token in POPULATION_KEYS)]
    check("no population-statistic fields", not stat_hits, ", ".join(stat_hits))
    incomplete = [step for step in quality.get("workorder_checklist", []) if step.get("status") != "done"]
    check("workorder steps complete", not incomplete, json.dumps(incomplete, ensure_ascii=False))

    manifest_path = output / "artifact_manifest.json"
    check("artifact manifest present", manifest_path.is_file())
    if manifest_path.is_file():
        manifest = read_json(manifest_path)
        entries = manifest.get("files", []) if isinstance(manifest, dict) else []
        check("manifest file list is an array", isinstance(entries, list))
        excluded = {"artifact_manifest.json", "verification.json"}
        for artifact in contract.get("artifacts", []):
            if artifact.get("kind") in {"verification", "manifest"} and artifact.get("path"):
                try:
                    excluded.add(contained_path(output, artifact["path"]).relative_to(output.resolve()).as_posix())
                except (TypeError, ValueError):
                    pass
        actual = {
            path.relative_to(output).as_posix() for path in output.rglob("*")
            if path.is_file() and path.relative_to(output).as_posix() not in excluded
        }
        listed, duplicates_seen = set(), set()
        for item in entries if isinstance(entries, list) else []:
            reference = item.get("path") if isinstance(item, dict) else None
            try:
                path = contained_path(output, reference)
                relative = path.relative_to(output.resolve()).as_posix()
            except (KeyError, TypeError, ValueError):
                check("manifest contained path", False, str(reference))
                continue
            if relative in listed:
                duplicates_seen.add(relative)
            listed.add(relative)
            if not path.is_file():
                check(f"manifest {relative}", False, "missing")
                continue
            raw = path.read_bytes()
            check(f"manifest {relative}", len(raw) == item.get("bytes") and hashlib.sha256(raw).hexdigest() == item.get("sha256"), "size/hash mismatch")
        check("manifest paths unique", not duplicates_seen, ", ".join(sorted(duplicates_seen)))
        check("manifest file set complete", listed == actual,
              json.dumps({"unlisted": sorted(actual - listed), "missing": sorted(listed - actual)}, ensure_ascii=False))
    if check_contract_verification and previous_verification is not None:
        expected_projection = verification_projection(previous_verification)
        for artifact in contract.get("artifacts", []):
            if artifact.get("kind") != "verification" or not artifact.get("path") or artifact.get("path") == "verification.json":
                continue
            label = f"contract verification copy {artifact.get('name', '<unnamed>')}"
            try:
                copy_path = contained_path(output, artifact["path"])
                copy_matches = verification_projection(read_json(copy_path)) == expected_projection
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                copy_matches = False
            check(label, copy_matches, "copy differs from the preceding canonical verification")
    if check_contract_verification and previous_manifest is not None:
        for artifact in contract.get("artifacts", []):
            if artifact.get("kind") != "manifest" or not artifact.get("path") or artifact.get("path") == "artifact_manifest.json":
                continue
            label = f"contract manifest copy {artifact.get('name', '<unnamed>')}"
            try:
                copy_path = contained_path(output, artifact["path"])
                copy_matches = read_json(copy_path) == previous_manifest
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                copy_matches = False
            check(label, copy_matches, "copy differs from the canonical artifact manifest")

    failed = [item for item in checks if not item["ok"]]
    verification = {
        "case_id": result.get("case_id"), "status": "passed" if not failed else "failed",
        "checks_total": len(checks), "checks_failed": len(failed), "checks": checks,
    }
    (output / "verification.json").write_text(json.dumps(verification, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return verification


def main(argv=None):
    console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    output = Path(args.output).resolve()
    try:
        verification = verify_output(output, check_contract_verification=True)
    except Exception as exc:
        failure = {"status": "failed", "checks_total": 0, "checks_failed": 1, "error": f"{type(exc).__name__}: {exc}"}
        try:
            output.mkdir(parents=True, exist_ok=True)
            (output / "verification.json").write_text(json.dumps(failure, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        print(f"VERIFICATION_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({key: verification[key] for key in ("status", "checks_total", "checks_failed")}, ensure_ascii=False))
    for item in verification["checks"]:
        if not item["ok"]:
            print(f"FAIL: {item['check']} {item['detail']}")
    return 0 if verification["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
