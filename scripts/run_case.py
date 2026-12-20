#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic, evidence-preserving cleaning driver for scientific table transcriptions.

The driver never imputes a source value and never computes population statistics.
Field semantics, keys, sentinels, units and deletion policies come only from the
case dictionary/rules supplied by the Agent. Unknowns remain visible in outputs.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import sys
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import clean

PIPELINE_VERSION = "3.0"
TABLE_SUFFIXES = {".csv", ".tsv", ".txt"}
GENERAL_MISSING = {"", "na", "n/a", "null", "none", "nan"}
NOT_DETECTED = {"nd", "n.d.", "n/d", "not detected", "未检测"}
REFERENCE_WORDS = re.compile(r"dictionary|workorder|qc[_-]?rules|unit[_-]?rules", re.I)


def utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_csv(path: Path, headers, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def read_structured(path: Path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError(f"读取 {path.name} 需要 PyYAML；也可改用 JSON 规则") from exc
    return yaml.safe_load(text)


def resolve_input(reference: str, input_dir: Path) -> Path:
    candidate = Path(os.path.expandvars(reference)).expanduser()
    if candidate.is_absolute() and candidate.exists():
        return candidate.resolve()
    direct = (input_dir / reference).resolve()
    if direct.exists():
        return direct
    by_name = (input_dir / candidate.name).resolve()
    return by_name


def collect_references(value, found):
    if isinstance(value, str):
        if Path(value).suffix.lower() in TABLE_SUFFIXES:
            found.append(value)
    elif isinstance(value, list):
        for item in value:
            collect_references(item, found)
    elif isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in {"path", "file", "filepath", "file_path", "tables", "inputs", "materials", "artifacts", "resources", "data"}:
                collect_references(item, found)
            elif isinstance(item, (dict, list)):
                collect_references(item, found)


def discover_tables(case: dict, case_path: Path, input_dir: Path, output: Path, work: Path):
    references = []
    for key in ("tables", "inputs", "materials", "artifacts", "resources", "data", "files"):
        if key in case:
            collect_references(case[key], references)
    paths = []
    for ref in references:
        path = resolve_input(ref, input_dir)
        if path not in paths:
            paths.append(path)
    if not paths:
        for path in sorted(input_dir.rglob("*")):
            if path.is_file() and path.suffix.lower() in TABLE_SUFFIXES and not REFERENCE_WORDS.search(path.name):
                paths.append(path.resolve())
    excluded = {case_path.resolve()}
    usable = []
    for path in paths:
        resolved = path.resolve()
        if resolved in excluded or REFERENCE_WORDS.search(resolved.name):
            continue
        if output in resolved.parents or work in resolved.parents:
            continue
        usable.append(resolved)
    return usable


def load_rules(case: dict, input_dir: Path, explicit: str | None):
    sources = []
    if explicit:
        path = resolve_input(explicit, input_dir)
        if not path.exists():
            raise FileNotFoundError(f"规则文件不存在: {path}")
        rules = read_structured(path) or {}
        sources.append(path)
        return rules, sources, "explicit"
    for key in ("cleaning_rules", "rules", "dictionary"):
        if isinstance(case.get(key), dict):
            return deepcopy(case[key]), sources, f"case.{key}"
    candidates = []
    for pattern in ("rules.json", "cleaning_rules.json", "rules.yaml", "rules.yml",
                    "*dictionary*.json", "*dictionary*.yaml", "*dictionary*.yml",
                    "*qc*.json", "*unit*rules*.json"):
        candidates.extend(sorted(input_dir.glob(pattern)))
    merged = {}
    for path in dict.fromkeys(p.resolve() for p in candidates if p.is_file()):
        data = read_structured(path)
        if not isinstance(data, dict):
            continue
        merged = merge_rules(merged, data)
        sources.append(path)
    if merged:
        return merged, sources, "discovered"
    return {}, sources, "missing"


def merge_rules(base: dict, extra: dict) -> dict:
    result = deepcopy(base)
    for key, value in extra.items():
        if key == "fields":
            existing = result.setdefault("fields", {})
            if isinstance(value, list):
                value = {str(item.get("field") or item.get("name")): item for item in value}
            if isinstance(existing, list):
                existing = {str(item.get("field") or item.get("name")): item for item in existing}
                result["fields"] = existing
            if isinstance(value, dict):
                existing.update(deepcopy(value))
        elif key == "dictionary" and isinstance(value, dict):
            result[key] = merge_rules(result.get(key, {}), value)
        elif key not in result:
            result[key] = deepcopy(value)
    return result


def fields_map(container: dict) -> dict:
    fields = container.get("fields", {})
    if not fields and isinstance(container.get("dictionary"), dict):
        fields = container["dictionary"].get("fields", {})
    if isinstance(fields, list):
        return {str(item.get("field") or item.get("name")): item for item in fields if isinstance(item, dict)}
    return fields if isinstance(fields, dict) else {}


def table_config(rules: dict, table_name: str) -> dict:
    config = deepcopy(rules)
    stem = Path(table_name).stem
    overrides = rules.get("tables", {}) if isinstance(rules.get("tables"), dict) else {}
    selected = overrides.get(table_name) or overrides.get(stem) or overrides.get("*")
    if isinstance(selected, dict):
        base_fields = fields_map(config)
        config.update(deepcopy(selected))
        merged_fields = dict(base_fields)
        merged_fields.update(fields_map(selected))
        config["fields"] = merged_fields
    config["fields"] = fields_map(config)
    return config


def key_fields(config: dict) -> list:
    for key in ("primary_key", "dedupe_keys", "key_fields", "keys", "key"):
        value = config.get(key)
        if isinstance(value, str):
            return [value]
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return value
    return [name for name, spec in config["fields"].items()
            if isinstance(spec, dict) and (spec.get("is_key") or spec.get("primary_key"))]


def nested(spec: dict, *names):
    for name in names:
        if name in spec:
            return spec[name]
    qc = spec.get("qc_rule") or spec.get("qc") or {}
    if isinstance(qc, dict):
        for name in names:
            if name in qc:
                return qc[name]
    return None


def sentinels_for(spec: dict) -> set:
    values = nested(spec, "missing_sentinel", "missing", "sentinels") or []
    if isinstance(values, str):
        values = [values]
    result = set(GENERAL_MISSING)
    result.update(str(item).strip().casefold() for item in values)
    return result


def missing_kind(value, spec: dict):
    if value is None:
        return "missing"
    text = str(value).strip()
    folded = text.casefold()
    if folded in NOT_DETECTED:
        return "not_detected"
    if folded.startswith("<") or folded in {"低于检出限", "低于定量限"}:
        return "below_lod"
    if folded in sentinels_for(spec):
        return "missing"
    try:
        if Decimal(text.replace("−", "-")) == 0:
            return "true_zero"
    except (InvalidOperation, ValueError):
        pass
    return None


def decimal_text(value: Decimal) -> str:
    """Fixed-point rendering that preserves declared scale and trailing zeroes."""
    return format(value, "f")


def canonical_unit(unit) -> str:
    if unit is None:
        return ""
    return str(unit).strip().replace("µ", "u").replace("μ", "u").replace(" ", "")


def conversion_factor(config: dict, spec: dict, source: str, target: str):
    pair = spec.get("unit_conversion")
    if isinstance(pair, dict) and canonical_unit(pair.get("from", source)) == canonical_unit(source) \
            and canonical_unit(pair.get("to", target)) == canonical_unit(target):
        if pair.get("factor") is not None:
            return Decimal(str(pair["factor"]))
    for key in ("factor", "conversion_factor"):
        if spec.get(key) is not None:
            return Decimal(str(spec[key]))
    conversions = config.get("unit_conversions", {})
    if isinstance(conversions, dict):
        for key in (f"{source}->{target}", f"{source}|{target}", f"{source},{target}"):
            item = conversions.get(key)
            if isinstance(item, dict) and item.get("factor") is not None:
                return Decimal(str(item["factor"]))
            if item is not None and not isinstance(item, dict):
                return Decimal(str(item))
    if isinstance(conversions, list):
        for item in conversions:
            if isinstance(item, dict) and canonical_unit(item.get("from")) == canonical_unit(source) \
                    and canonical_unit(item.get("to")) == canonical_unit(target) and item.get("factor") is not None:
                return Decimal(str(item["factor"]))
    return None


def extract_workorder(task_text: str):
    steps = []
    for line in task_text.splitlines():
        match = re.match(r"^\s*(?:\d+[.)]|[-*]\s+\[[ xX]\])\s+(.+?)\s*$", line)
        if match:
            steps.append({"step": len(steps) + 1, "requirement": match.group(1),
                          "action": "custom", "status": "needs_review"})
    return steps


def parse_table_rows(path: Path):
    raw = path.read_bytes()
    text, encoding = clean.decode_best(raw)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    delimiter = clean.detect_delimiter(text)
    if delimiter is None:
        # A malformed data row can make column counts inconsistent before parsing.
        # Use an unambiguous multi-column header only to reach the specific row check.
        candidates = []
        for candidate in (",", "\t", ";", "|"):
            try:
                header = next(csv.reader([text.splitlines()[0]], delimiter=candidate))
            except (csv.Error, IndexError):
                continue
            if len(header) > 1:
                candidates.append((len(header), candidate))
        if candidates:
            delimiter = max(candidates)[1]
    if delimiter is None:
        raise ValueError("无法判定分隔符")
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    records = list(reader)
    if not records:
        raise ValueError("空表")
    headers = records[0]
    if not headers or any(not str(item).strip() for item in headers):
        raise ValueError("存在空表头")
    if len(set(headers)) != len(headers):
        raise ValueError("表头存在重复字段")
    rows = []
    blank_rows = 0
    for row_number, values in enumerate(records[1:], start=1):
        if not values or all(value == "" for value in values):
            blank_rows += 1
            continue
        if len(values) != len(headers):
            raise ValueError(f"第 {row_number} 行有 {len(values)} 列，表头有 {len(headers)} 列")
        rows.append(dict(zip(headers, values)))
    return raw, encoding, delimiter, headers, rows, blank_rows


def process_table(path: Path, output: Path, work: Path, rules: dict, table_index: int,
                  display_name: str | None = None, unique_stem: bool = False):
    name = display_name or path.name
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", path.stem) or f"table_{table_index}"
    if unique_stem:
        safe_stem = f"{safe_stem}_{table_index}"
    config = table_config(rules, path.name)
    changes, issues, unresolved = [], [], []
    raw, encoding, delimiter, source_headers, rows, blank_rows = parse_table_rows(path)
    snapshot_rel = f"snapshots/{safe_stem}_{sha256_bytes(raw)[:12]}{path.suffix.lower()}"
    snapshot_path = output / snapshot_rel
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(raw)
    raw_rows = deepcopy(rows)
    if not rows:
        unresolved.append({"table": name, "reason": "空表：只有表头，无数据行"})

    # Header renames are explicit dictionary mappings only.
    header_map = config.get("header_map", {}) if isinstance(config.get("header_map"), dict) else {}
    headers = [header_map.get(item, item) for item in source_headers]
    if len(set(headers)) != len(headers):
        raise ValueError("header_map 导致重复字段")
    for index, old in enumerate(source_headers):
        new = headers[index]
        if old != new:
            changes.append({"table": name, "row": 0, "field": old, "raw_value": old,
                            "new_value": new, "action": "rename_header", "rule_id": "fmt-header-map",
                            "source": "rules.header_map"})
    mapped_rows = []
    for row in rows:
        mapped_rows.append({headers[i]: row[source_headers[i]] for i in range(len(headers))})
    rows = mapped_rows
    source_for_header = dict(zip(headers, source_headers))

    statuses = {}
    rules_by_cell = {}
    converted_by_cell = set()

    def meta(row_index, column):
        return statuses.setdefault((row_index, column), []), rules_by_cell.setdefault((row_index, column), [])

    def add_change(row_index, column, old, new, rule_id, action, source="rules"):
        if old == new:
            return
        changes.append({"table": name, "row": row_index + 1, "field": column,
                        "raw_value": old, "new_value": new, "action": action,
                        "rule_id": rule_id, "source": source})

    uncovered = [column for column in headers if column not in config["fields"]]
    for column in uncovered:
        unresolved.append({"table": name, "field": column,
                           "reason": "未提供字段级机读规则；仅做可逆编码修复和通用缺失标记"})

    # Phase 1: complete all structural repairs before any dependent field is read.
    for row_index, row in enumerate(rows):
        for column in headers:
            spec = config["fields"].get(column, {})
            if not isinstance(spec, dict):
                spec = {}
            _, applied = meta(row_index, column)
            original = row[column]
            fixed = clean.try_mojibake_reverse(original)
            if fixed != original:
                add_change(row_index, column, original, fixed,
                           "enc-mojibake-reverse", "repair_encoding", "raw snapshot + reversible round-trip")
                row[column] = fixed
                applied.append("enc-mojibake-reverse")
                converted_by_cell.add((row_index, column))
            if spec.get("normalize_structure"):
                normalized = clean.normalize_structure_char(row[column])
                if normalized != row[column]:
                    add_change(row_index, column, row[column], normalized,
                               "fmt-structure-normalize", "normalize_format")
                    row[column] = normalized
                    applied.append("fmt-structure-normalize")
                    converted_by_cell.add((row_index, column))

    # Phase 2: field semantics, units, QC and explicit deletion policies.
    for row_index, row in enumerate(rows):
        for column in headers:
            spec = config["fields"].get(column, {})
            if not isinstance(spec, dict):
                spec = {}
            state, applied = meta(row_index, column)
            kind = missing_kind(row[column], spec)
            if kind == "missing":
                if row[column] != "":
                    add_change(row_index, column, row[column], "",
                               "missing-sentinel", "mark_missing", "dictionary missing_sentinel")
                    row[column] = ""
                    applied.append("missing-sentinel")
                state.append("missing")
                continue
            if kind in {"not_detected", "below_lod", "true_zero"}:
                state.append(kind)
                if kind != "true_zero":
                    continue

            dtype = str(spec.get("dtype", spec.get("type", "text"))).lower()
            parsed = None
            if dtype in {"numeric", "number", "integer", "int", "float", "decimal"}:
                value, parse_status = clean.parse_number(row[column])
                if parse_status == "ok" and value is not None:
                    parsed = value
                    if dtype in {"integer", "int"} and value != value.to_integral_value():
                        state.append("unparsable")
                        unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                           "value": row[column], "reason": "应为整数，保留原值"})
                        parsed = None
                    elif any(char in row[column] for char in ("−", "\u00a0", ",")):
                        normalized = decimal_text(value)
                        add_change(row_index, column, row[column], normalized,
                                   "fmt-number-normalize", "normalize_number")
                        row[column] = normalized
                        applied.append("fmt-number-normalize")
                        converted_by_cell.add((row_index, column))
                elif kind != "true_zero":
                    state.append("unparsable")
                    unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                       "value": row[column], "reason": f"数值解析失败({parse_status})，保留原值"})
            elif dtype in {"datetime", "date"}:
                text = str(row[column])
                try:
                    normalized_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                    if spec.get("normalise_datetime"):
                        normalized = normalized_dt.isoformat()
                        add_change(row_index, column, text, normalized,
                                   "fmt-datetime-iso", "normalize_datetime")
                        row[column] = normalized
                        applied.append("fmt-datetime-iso")
                        converted_by_cell.add((row_index, column))
                    if normalized_dt.tzinfo is None:
                        state.append("timezone_unspecified")
                except ValueError:
                    state.append("unparsable")
                    unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                       "value": text, "reason": "非 ISO 日期时间；未猜测格式"})

            value_map = spec.get("value_map", {})
            if isinstance(value_map, dict) and row[column] in value_map:
                mapped = str(value_map[row[column]])
                add_change(row_index, column, row[column], mapped,
                           "fmt-category-map", "map_category")
                row[column] = mapped
                applied.append("fmt-category-map")
                converted_by_cell.add((row_index, column))
            allowed = nested(spec, "allowed_values")
            if isinstance(allowed, list) and row[column] not in allowed and kind is None:
                state.append("out_of_dictionary")
                issues.append({"table": name, "row": row_index + 1, "field": column,
                               "value": row[column], "issue": "out_of_dictionary"})

            target_unit = nested(spec, "target_unit")
            if target_unit and parsed is not None:
                unit_field = spec.get("unit_field")
                source_unit = row.get(unit_field) if unit_field else nested(spec, "unit")
                source_unit = source_unit if source_unit not in (None, "") else nested(spec, "unit")
                unit_succeeded = canonical_unit(source_unit) == canonical_unit(target_unit)
                if not unit_succeeded:
                    factor = conversion_factor(config, spec, source_unit, target_unit)
                    if factor is None:
                        state.append("unknown_unit")
                        unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                           "value": row[column], "unit": source_unit,
                                           "reason": f"未声明 {source_unit} -> {target_unit} 的换算因子，保留原值"})
                    else:
                        converted = parsed * factor
                        places = nested(spec, "decimal_places")
                        if places is not None:
                            converted = converted.quantize(Decimal(1).scaleb(-int(places)))
                        normalized = decimal_text(converted)
                        add_change(row_index, column, row[column], normalized,
                                   "unit-convert", "convert_unit", "dictionary unit/factor")
                        row[column] = normalized
                        applied.append("unit-convert")
                        converted_by_cell.add((row_index, column))
                        parsed = converted
                        unit_succeeded = True
                if unit_field and unit_succeeded and row.get(unit_field) != target_unit:
                    old_unit = row[unit_field]
                    add_change(row_index, unit_field, old_unit, target_unit,
                               "unit-alias-normalize", "normalize_unit", "dictionary unit alias")
                    row[unit_field] = target_unit
                    unit_state, unit_rules = meta(row_index, unit_field)
                    unit_rules.append("unit-alias-normalize")
                    converted_by_cell.add((row_index, unit_field))

            minimum = nested(spec, "valid_min", "min")
            maximum = nested(spec, "valid_max", "max")
            qc_unit = nested(spec, "qc_unit")
            if parsed is not None and qc_unit and target_unit and canonical_unit(qc_unit) != canonical_unit(target_unit):
                qc_factor = conversion_factor(config, spec, qc_unit, target_unit)
                if qc_factor is None:
                    state.append("unknown_unit")
                    unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                       "reason": f"未声明 QC 单位 {qc_unit} -> {target_unit} 的换算因子，未执行范围判定"})
                    minimum = maximum = None
                else:
                    minimum = Decimal(str(minimum)) * qc_factor if minimum is not None else None
                    maximum = Decimal(str(maximum)) * qc_factor if maximum is not None else None
            if parsed is not None and (minimum is not None or maximum is not None):
                try:
                    outside = (minimum is not None and parsed < Decimal(str(minimum))) or \
                              (maximum is not None and parsed > Decimal(str(maximum)))
                except InvalidOperation:
                    outside = False
                if outside:
                    state.append("outlier")
                    issues.append({"table": name, "row": row_index + 1, "field": column,
                                   "value": row[column], "issue": "outlier",
                                   "decision": "flag_keep",
                                   "criterion": {"min": str(minimum), "max": str(maximum), "unit": target_unit}})

    # Duplicate discovery is key-driven. Deletion requires an explicit policy.
    keys = [key for key in key_fields(config) if key in headers]
    missing_key_columns = [key for key in key_fields(config) if key not in headers]
    for key in missing_key_columns:
        unresolved.append({"table": name, "field": key, "reason": "字典声明的主键不在表中，未去重"})
    groups = {}
    if keys:
        for row_index, row in enumerate(rows):
            if any(missing_kind(row[key], config["fields"].get(key, {})) == "missing" for key in keys):
                state, _ = meta(row_index, keys[0])
                state.append("key_missing")
                continue
            normalized = tuple(clean.norm_key(row[key]) for key in keys)
            groups.setdefault(normalized, []).append(row_index)
    duplicate_groups = []
    policy = str(config.get("duplicate_policy", "report")).lower()
    keep_rule = str(config.get("keep", "first")).lower()
    retained = set(range(len(rows)))
    for group_index, (normalized, indices) in enumerate((item for item in groups.items() if len(item[1]) > 1), start=1):
        kept = list(indices)
        dropped = []
        if policy in {"drop", "drop_duplicates", "deduplicate"}:
            winner = indices[0]
            if keep_rule == "most_complete":
                winner = max(indices, key=lambda idx: (
                    sum(1 for col in headers
                        if missing_kind(rows[idx][col], config["fields"].get(col, {})) != "missing"), -idx))
            kept = [winner]
            dropped = [idx for idx in indices if idx != winner]
            retained.difference_update(dropped)
            for idx in dropped:
                changes.append({"table": name, "row": idx + 1, "field": "__row__",
                                "raw_value": raw_rows[idx], "new_value": None,
                                "action": "drop_duplicate", "rule_id": f"dedupe-{keep_rule}",
                                "source": "rules.primary_key + duplicate_policy"})
        else:
            unresolved.append({"table": name, "key": list(normalized), "rows": [idx + 1 for idx in indices],
                               "reason": "发现重复主键，但未获明确删除策略；全部保留并标记"})
        duplicate_groups.append({"group": group_index, "table": name, "key_fields": keys,
                                 "normalized_key": list(normalized), "rows": [idx + 1 for idx in indices],
                                 "kept_rows": [idx + 1 for idx in kept], "dropped_rows": [idx + 1 for idx in dropped],
                                 "policy": policy, "keep_rule": keep_rule if dropped else None})

    retained_indices = [idx for idx in range(len(rows)) if idx in retained]
    cleaned_path = output / "cleaned" / f"{safe_stem}.csv"
    write_csv(cleaned_path, headers, [[rows[idx][column] for column in headers] for idx in retained_indices])

    row_map = []
    cleaned_row_lookup = {source_idx: clean_idx + 1 for clean_idx, source_idx in enumerate(retained_indices)}
    audit_rows = []
    field_stats = {column: {"field": column, "missing_raw": 0, "missing_clean": 0,
                            "not_detected": 0, "below_lod": 0, "true_zero": 0,
                            "outliers": 0, "unparsable": 0, "out_of_dictionary": 0,
                            "unknown_unit": 0, "changed_cells": 0, "unchanged_cells": 0,
                            "converted_cells": 0, "duplicate_groups": len(duplicate_groups) if column in keys else 0}
                   for column in headers}
    for row_index, row in enumerate(rows):
        row_map.append({"table": name, "source_row": row_index + 1,
                        "cleaned_row": cleaned_row_lookup.get(row_index),
                        "retained": row_index in retained})
        for column in headers:
            state = statuses.get((row_index, column), [])
            applied = rules_by_cell.get((row_index, column), [])
            source_column = source_for_header[column]
            raw_value = raw_rows[row_index][source_column]
            cleaned_value = row[column]
            is_retained = row_index in retained
            changed = raw_value != cleaned_value
            converted = (row_index, column) in converted_by_cell
            audit_rows.append([name, row_index + 1, source_column, column, raw_value, cleaned_value,
                               str(is_retained).lower(), ";".join(state), ";".join(applied)])
            stats = field_stats[column]
            for label in ("missing", "not_detected", "below_lod", "true_zero", "outlier",
                          "unparsable", "out_of_dictionary", "unknown_unit"):
                if label in state:
                    if label == "missing":
                        stats["missing_raw"] += 1
                        if is_retained:
                            stats["missing_clean"] += 1
                    elif is_retained:
                        stats[{"outlier": "outliers"}.get(label, label)] += 1
            if is_retained:
                stats["changed_cells" if changed else "unchanged_cells"] += 1
                if converted:
                    stats["converted_cells"] += 1
    row_count = len(retained_indices)
    for stats in field_stats.values():
        stats["rows_clean"] = row_count
        stats["missing_rate"] = round(stats["missing_clean"] / row_count, 8) if row_count else 0.0
        if stats["missing_clean"] == row_count and row_count:
            stats["all_missing"] = True
            unresolved.append({"table": name, "field": stats["field"], "reason": "清洗后整列缺失"})

    write_csv(output / "audit" / f"{safe_stem}.cell_audit.csv",
              ["table", "source_row", "source_column", "column", "raw_value", "cleaned_value",
               "retained", "status", "rule_ids"], audit_rows)
    write_csv(output / "audit" / f"{safe_stem}.row_map.csv",
              ["table", "source_row", "cleaned_row", "retained"],
              [[item["table"], item["source_row"], item["cleaned_row"], str(item["retained"]).lower()]
               for item in row_map])
    if any(group["dropped_rows"] for group in duplicate_groups):
        dropped = [idx for idx in range(len(rows)) if idx not in retained]
        write_csv(output / "duplicates" / f"{safe_stem}.dropped.csv", headers,
                  [[rows[idx][column] for column in headers] for idx in dropped])

    report = {
        "table": name, "snapshot": snapshot_rel, "sha256": sha256_bytes(raw),
        "encoding": encoding, "delimiter": delimiter, "blank_rows_skipped": blank_rows,
        "rows_raw": len(rows), "columns_raw": len(headers), "rows_clean": row_count,
        "columns_clean": len(headers), "changed_cells": sum(x["changed_cells"] for x in field_stats.values()),
        "converted_cells": sum(x["converted_cells"] for x in field_stats.values()),
        "missing_cells": sum(x["missing_clean"] for x in field_stats.values()),
        "outlier_cells": sum(x["outliers"] for x in field_stats.values()),
        "duplicate_groups": len(duplicate_groups),
        "dropped_duplicate_rows": sum(len(x["dropped_rows"]) for x in duplicate_groups),
        "cleaned_table": str(cleaned_path.relative_to(output)).replace("\\", "/"),
        "cell_audit": f"audit/{safe_stem}.cell_audit.csv",
        "row_map": f"audit/{safe_stem}.row_map.csv",
        "primary_key": keys, "duplicate_policy": policy if keys else None,
        "fields": list(field_stats.values()),
    }
    return {"name": name, "path": path, "config": config, "headers": headers,
            "rows": rows, "raw_rows": raw_rows, "source_for_header": source_for_header,
            "retained": retained, "keys": keys, "report": report, "changes": changes,
            "issues": issues, "unresolved": unresolved, "duplicates": duplicate_groups}


def cross_table_alignment(results):
    by_signature = {}
    for result in results:
        if result["keys"]:
            by_signature.setdefault(tuple(result["keys"]), []).append(result)
    alignments = []
    conflicts = []
    for signature, tables in by_signature.items():
        if len(tables) < 2:
            continue
        entities = {}
        for result in tables:
            for idx in sorted(result["retained"]):
                row = result["rows"][idx]
                normalized = tuple(clean.norm_key(row[key]) for key in signature)
                entities.setdefault(normalized, {})[result["name"]] = idx + 1
        alignments.append({"primary_key": list(signature), "tables": [r["name"] for r in tables],
                           "entities": [{"key": list(key), "rows": rows} for key, rows in sorted(entities.items())]})
        shared = set(tables[0]["headers"])
        for result in tables[1:]:
            shared.intersection_update(result["headers"])
        shared.difference_update(signature)
        for entity, locations in entities.items():
            if len(locations) < 2:
                continue
            for field in sorted(shared):
                values = {}
                numeric_values = {}
                for result in tables:
                    if result["name"] not in locations:
                        continue
                    value = result["rows"][locations[result["name"]] - 1][field]
                    try:
                        number = clean.parse_number(value)
                        if number[1] == "ok":
                            numeric_values[result["name"]] = number[0]
                            values[result["name"]] = decimal_text(number[0])
                    except (InvalidOperation, ValueError):
                        continue
                # Decimal equality treats 1.5 and 1.50 as equal; display retains scale.
                if len(set(numeric_values.values())) > 1:
                    conflicts.append({"primary_key": list(signature), "key": list(entity),
                                      "field": field, "values": values,
                                      "decision": "flag_conflict; no averaging or imputation"})
    return alignments, conflicts


def evaluate_workorder(rules, task_text, results, unresolved):
    steps = rules.get("workorder") if isinstance(rules.get("workorder"), list) else extract_workorder(task_text)
    output = []
    for index, step in enumerate(steps, start=1):
        if isinstance(step, str):
            step = {"requirement": step, "action": "custom"}
        action = str(step.get("action", "custom")).lower()
        status = "done"
        evidence = ["quality_report.json"]
        if action in {"dedupe", "duplicate", "duplicates"}:
            if not results or any(not result["keys"] for result in results):
                status = "partial"
            if any(result["duplicates"] and result["config"].get("duplicate_policy", "report") == "report" for result in results):
                status = "partial"
            evidence.append("duplicates.json")
        elif action in {"unit", "convert", "conversion"}:
            if any(item.get("reason", "").startswith("未声明") for item in unresolved):
                status = "partial"
            evidence.append("change_records.jsonl")
        elif action in {"format", "parse"}:
            if any("解析失败" in item.get("reason", "") for item in unresolved):
                status = "partial"
        elif action == "outlier":
            if any("未执行范围判定" in item.get("reason", "") for item in unresolved):
                status = "partial"
        elif action == "encoding":
            if any("读取或处理失败" in item.get("reason", "") or "无法判定" in item.get("reason", "")
                   for item in unresolved):
                status = "partial"
        elif action in {"cross_table", "align"}:
            if sum(bool(result["keys"]) for result in results) < 2:
                status = "partial"
            evidence.append("cross_table_alignment.json")
        elif action in {"report", "quality_report"}:
            if not results:
                status = "partial"
        elif action == "missing":
            if not results:
                status = "partial"
        else:
            status = "needs_review"
        output.append({"step": step.get("step", index), "requirement": step.get("requirement", step.get("req", "")),
                       "action": action, "status": status, "evidence": evidence})
    return output


def contract_schema(case, task_text):
    contract = case.get("output_contract") or case.get("outputContract")
    if isinstance(contract, str):
        try:
            contract = json.loads(contract)
        except json.JSONDecodeError:
            contract = None
    if contract is not None:
        return contract, "case.output_contract"
    for block in re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", task_text, re.S):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and "output_contract" in data:
            return data["output_contract"], "task.md"
    return None, "default"


def contract_properties(contract):
    if contract is None:
        return {}
    if isinstance(contract, list):
        return {str(item): {} for item in contract}
    if not isinstance(contract, dict):
        return {}
    if isinstance(contract.get("result.json"), dict):
        contract = contract["result.json"]
    if isinstance(contract.get("properties"), dict):
        return contract["properties"]
    if isinstance(contract.get("fields"), dict):
        return contract["fields"]
    if isinstance(contract.get("fields"), list):
        return {str(item): {} for item in contract["fields"]}
    if isinstance(contract.get("required"), list):
        return {str(item): {} for item in contract["required"]}
    return {key: value for key, value in contract.items()
            if key not in {"title", "description", "$schema", "additionalProperties"}}


def fill_contract(properties, catalog, missing, prefix=""):
    result = {}
    aliases = {
        "cleaneddata": "cleaned_table", "cleanedfile": "cleaned_table", "cleanedtables": "cleaned_tables",
        "report": "quality_report", "qualityreport": "quality_report", "qualityreportpath": "quality_report",
        "rulesfile": "rules", "changes": "change_records", "changelog": "change_records",
        "inputid": "case_id", "runstatus": "status", "warnings": "uncertainty",
        "errors": "unresolved", "log": "logs", "workorder": "workorder_checklist",
    }
    for name, schema in properties.items():
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        source_key = name if name in catalog else aliases.get(key, key if key in catalog else None)
        if source_key in catalog:
            value = catalog[source_key]
            if isinstance(schema, dict) and schema.get("type") == "array" and not isinstance(value, list):
                value = [value]
            result[name] = value
        elif isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
            result[name] = fill_contract(schema["properties"], catalog, missing, f"{prefix}{name}.")
        else:
            result[name] = None
            missing.append(f"{prefix}{name}")
    return result


def render_report_md(report, path: Path):
    totals = report["summary"]
    lines = ["# 数据质量报告", "", f"- case_id: {report['case_id']}",
             f"- status: {report['status']}", f"- 原始表数: {totals['raw_tables']}",
             f"- 清洗后行数: {totals['cleaned_rows']}", f"- 改动单元格数: {totals['changed_cells']}",
             f"- 缺失单元格数: {totals['missing_cells']}", f"- 异常标记数: {totals['outlier_cells']}",
             f"- 重复组数: {totals['duplicate_groups']}", f"- 跨表冲突数: {totals['cross_table_conflicts']}", ""]
    for table in report["tables"]:
        lines.extend([f"## {table['table']}", "",
                      f"行数 {table['rows_raw']} → {table['rows_clean']}；编码 {table['encoding']}；分隔符 {table['delimiter']!r}。", "",
                      "| 字段 | 缺失(清洗后) | 缺失率 | 异常 | 重复组 | 转换 | 未改动 | 未解析 |", "|---|---:|---:|---:|---:|---:|---:|---:|"])
        for field in table["fields"]:
            lines.append(f"| {field['field']} | {field['missing_clean']} | {field['missing_rate']:.6f} | "
                         f"{field['outliers']} | {field['duplicate_groups']} | {field['converted_cells']} | "
                         f"{field['unchanged_cells']} | {field['unparsable']} |")
        lines.append("")
    lines.extend(["## 未解决与需人工确认", ""])
    if report["unresolved"]:
        for item in report["unresolved"]:
            lines.append(f"- `{json.dumps(item, ensure_ascii=False)}`")
    else:
        lines.append("无。")
    lines.extend(["", "## 方法边界", "", "仅修复转录、编码、存储与单位问题；缺失值只标记，不插补；未计算总体统计或假设检验。", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def run(args):
    case_path = Path(args.case).resolve()
    input_dir = Path(args.input_dir).resolve() if args.input_dir else case_path.parent
    output = Path(args.output).resolve()
    work = Path(args.work).resolve()
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    case = read_structured(case_path) if case_path.exists() else {}
    if not isinstance(case, dict):
        raise ValueError("case.json 顶层必须为对象")
    if args.task:
        task_path = Path(args.task).resolve()
    else:
        candidates = [input_dir / "task.md", case_path.parent / "task.md",
                      Path.cwd() / "task.md", Path("/app/task.md")]
        task_path = next((path for path in candidates if path.exists()), input_dir / "task.md")
    task_text = task_path.read_text(encoding="utf-8-sig") if task_path.exists() else ""
    case_id = str(case.get("case_id") or case.get("caseId") or case.get("id") or case_path.stem)

    # Early honest checkpoint: a later crash leaves a usable partial result.
    write_json(output / "result.json", {"case_id": case_id, "status": "partial",
                                        "uncertainty": ["流水线尚未完成；这是运行中的检查点"]})

    rules, rule_sources, rules_origin = load_rules(case, input_dir, args.rules)
    if rules_origin == "missing":
        rules = {}
    tables = discover_tables(case, case_path, input_dir, output, work)
    unresolved = []
    if rules_origin == "missing":
        unresolved.append({"reason": "未找到机读字段规则；请依据实际字典/工单提供 rules.json"})
    if not tables:
        unresolved.append({"reason": "未发现可处理的 CSV/TSV/TXT 表格"})

    results = []
    name_counts = {}
    stem_counts = {}
    for path in tables:
        name_counts[path.name] = name_counts.get(path.name, 0) + 1
        stem_counts[path.stem] = stem_counts.get(path.stem, 0) + 1
    for index, path in enumerate(tables, start=1):
        if not path.exists():
            unresolved.append({"table": str(path), "reason": "输入文件不存在"})
            continue
        display_name = path.name if name_counts[path.name] == 1 else f"{path.parent.name}/{path.name}"
        try:
            results.append(process_table(path, output, work, rules, index,
                                         display_name=display_name,
                                         unique_stem=stem_counts[path.stem] > 1))
        except (OSError, UnicodeError, ValueError, csv.Error) as exc:
            unresolved.append({"table": path.name, "reason": f"读取或处理失败：{exc}"})

    changes = [change for result in results for change in result["changes"]]
    issues = [issue for result in results for issue in result["issues"]]
    duplicates = [group for result in results for group in result["duplicates"]]
    unresolved.extend(item for result in results for item in result["unresolved"])
    alignments, conflicts = cross_table_alignment(results)
    for conflict in conflicts:
        unresolved.append({"reason": "跨表同指标冲突，需人工确认", "conflict": conflict})

    workorder = evaluate_workorder(rules, task_text, results, unresolved)
    for step in workorder:
        if step["status"] != "done":
            unresolved.append({"reason": f"工单步骤 {step['step']} 状态为 {step['status']}",
                               "requirement": step["requirement"]})

    reports = [result["report"] for result in results]
    summary = {
        "raw_tables": len(tables), "processed_tables": len(results),
        "raw_rows": sum(item["rows_raw"] for item in reports),
        "cleaned_rows": sum(item["rows_clean"] for item in reports),
        "raw_cols": sum(item["columns_raw"] for item in reports),
        "cleaned_cols": sum(item["columns_clean"] for item in reports),
        "changed_cells": sum(item["changed_cells"] for item in reports),
        "converted_cells": sum(item["converted_cells"] for item in reports),
        "missing_cells": sum(item["missing_cells"] for item in reports),
        "outlier_cells": sum(item["outlier_cells"] for item in reports),
        "duplicate_groups": sum(item["duplicate_groups"] for item in reports),
        "dropped_duplicate_rows": sum(item["dropped_duplicate_rows"] for item in reports),
        "cross_table_conflicts": len(conflicts),
    }
    nonempty = any(item["rows_raw"] > 0 for item in reports)
    status = "failed" if not nonempty else ("partial" if unresolved else "ok")

    sources = []
    for path, kind in [(case_path, "case"), (task_path, "task")] + [(p, "rules") for p in rule_sources] + [(p, "input") for p in tables]:
        if path.exists():
            raw = path.read_bytes()
            sources.append({"path": str(path), "sha256": sha256_bytes(raw), "kind": kind})
    write_json(output / "rules.json", {"pipeline_version": PIPELINE_VERSION,
                                       "rules_origin": rules_origin, "rules": rules})
    write_jsonl(output / "change_records.jsonl", changes)
    write_jsonl(output / "issues.jsonl", issues)
    write_json(output / "duplicates.json", duplicates)
    write_json(output / "cross_table_alignment.json",
               {"alignments": alignments, "conflicts": conflicts,
                "note": "Conflicts are flagged, never averaged or imputed."})
    write_json(output / "workorder_checklist.json", workorder)
    quality = {"case_id": case_id, "status": status, "summary": summary,
               "tables": reports, "unresolved": unresolved,
               "workorder_checklist": workorder}
    write_json(output / "quality_report.json", quality)
    render_report_md(quality, output / "quality_report.md")

    cleaned_tables = [item["cleaned_table"] for item in reports]
    catalog = {
        "case_id": case_id, "status": status, "summary": summary,
        "cleaned_table": cleaned_tables[0] if len(cleaned_tables) == 1 else cleaned_tables,
        "cleaned_tables": cleaned_tables,
        "quality_report": "quality_report.json", "quality_report_md": "quality_report.md",
        "rules": "rules.json", "change_records": "change_records.jsonl",
        "issues": "issues.jsonl", "duplicates": "duplicates.json",
        "cross_table_alignment": "cross_table_alignment.json",
        "workorder_checklist": workorder, "sources": sources,
        "uncertainty": [item.get("reason", json.dumps(item, ensure_ascii=False)) for item in unresolved],
        "unresolved": unresolved, "logs": "logs/run.log", "runtime": "logs/run.json",
        "code": "code/run_case.py", "reproduce": "reproduce.txt",
        "contract_source": None,
        "statistical_assumptions": {
            "population_inference": "not_performed",
            "reason": "Aggregate transcription cleaning only; no population statistics or hypothesis tests.",
        },
        "chart_choice": {"status": "not_generated_by_pipeline",
                         "reason": "Generate only when requested, from the cleaned table and stated analytical goal."},
    }
    contract, contract_source = contract_schema(case, task_text)
    catalog["contract_source"] = contract_source
    properties = contract_properties(contract)
    contract_missing = []
    contracted = fill_contract(properties, catalog, contract_missing) if properties else {}
    for name in contract_missing:
        unresolved.append({"reason": f"output_contract 字段无法由证据确定，保留 null: {name}"})
    if contract_missing:
        status = "partial" if status != "failed" else status
        quality["status"] = status
        catalog["status"] = status
        for key, value in list(contracted.items()):
            if key == "status":
                contracted[key] = status
    result = dict(catalog)
    result.update(contracted)
    result["case_id"] = case_id
    result["status"] = status
    result["unresolved"] = unresolved
    result["uncertainty"] = [item.get("reason", json.dumps(item, ensure_ascii=False)) for item in unresolved]
    result["summary"] = summary
    write_json(output / "contract_validation.json",
               {"contract_source": contract_source, "required_fields": sorted(properties),
                "null_or_unmapped_fields": contract_missing})
    write_json(output / "result.json", result)
    quality["unresolved"] = unresolved
    write_json(output / "quality_report.json", quality)
    render_report_md(quality, output / "quality_report.md")

    run_record = {"pipeline_version": PIPELINE_VERSION, "python": platform.python_version(),
                  "platform": platform.platform(), "case_id": case_id, "status": status,
                  "summary": summary, "rules_origin": rules_origin,
                  "random_seed": "not_used_deterministic_pipeline",
                  "dependencies": {"pandas": clean.pd.__version__, "numpy": clean.np.__version__}}
    write_json(work / "run.json", run_record)
    log_lines = [f"case_id={case_id}", f"status={status}", f"rules_origin={rules_origin}",
                 f"tables={len(results)}", f"changes={len(changes)}", f"unresolved={len(unresolved)}"]
    (output / "logs").mkdir(exist_ok=True)
    (output / "logs" / "run.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    write_json(output / "logs" / "run.json", run_record)
    code_dir = output / "code"
    code_dir.mkdir(exist_ok=True)
    for script_name in ("run_case.py", "clean.py", "verify_report.py"):
        source = Path(__file__).with_name(script_name).resolve()
        destination = (code_dir / script_name).resolve()
        if source != destination:
            shutil.copyfile(source, destination)
    command = [sys.executable, str(code_dir / "run_case.py"), "--case", str(case_path),
               "--task", str(task_path), "--input-dir", str(input_dir),
               "--work", str(work), "--output", str(output)]
    if args.rules:
        command += ["--rules", str(args.rules)]
    verify_command = [sys.executable, str(code_dir / "verify_report.py"), "--output", str(output)]
    reproduce = ["# Reproduce (replace paths only when relocating inputs)",
                 shlex.join(command), shlex.join(verify_command)]
    (output / "reproduce.txt").write_text("\n".join(reproduce) + "\n", encoding="utf-8")
    print(json.dumps(run_record, ensure_ascii=False, indent=2))
    return 0 if status != "failed" else 2


def main(argv=None):
    utf8_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--task", default=None)
    parser.add_argument("--input-dir", default=None)
    parser.add_argument("--rules", default=None)
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        # Preserve an explicit, machine-readable failure instead of only a console error.
        try:
            output = Path(args.output).resolve()
            output.mkdir(parents=True, exist_ok=True)
            result_path = output / "result.json"
            result = json.loads(result_path.read_text(encoding="utf-8-sig")) if result_path.exists() else {}
            result["case_id"] = result.get("case_id") or Path(args.case).stem
            result["status"] = "failed"
            unresolved = result.get("unresolved", [])
            unresolved.append({"reason": "流水线软件错误", "error": f"{type(exc).__name__}: {exc}"})
            result["unresolved"] = unresolved
            result["uncertainty"] = [item.get("reason", str(item)) for item in unresolved]
            write_json(result_path, result)
        except Exception as checkpoint_exc:
            print(f"CHECKPOINT_ERROR: {type(checkpoint_exc).__name__}: {checkpoint_exc}", file=sys.stderr)
        print(f"PIPELINE_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
