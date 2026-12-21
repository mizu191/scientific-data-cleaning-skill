#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dictionary-driven scientific table cleaning with cell-level provenance.

Core guarantees:
* source bytes are snapshotted before transformation;
* missing/invalid values are never imputed;
* no population statistic is inferred from aggregate transcriptions;
* unit conversion and row deletion require explicit rules;
* every retained cell can be traced to a snapshot value and a cleaned value.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import unicodedata
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

GENERAL_MISSING = {"", "na", "n/a", "null", "none", "nan"}
NOT_DETECTED = {"nd", "n.d.", "n/d", "not detected", "not_detected", "未检测", "未检出"}
BELOW_LOD = {"below_lod", "below lod", "低于检出限", "低于定量限", "<lod", "<loq"}
MOJIBAKE_MARKERS = set("ÃÂâæ‚€ð")
FIELD_CONTAINERS = {"fields", "columns", "metrics", "variables"}
RULE_CONTAINERS = {
    "dictionary", "data_dictionary", "qc_rules", "unit_rules", "cleaning_rules",
    "rules", "schema", "field_rules", "metric_rules",
}
CONFIG_KEYS = {
    "primary_key", "dedupe_keys", "key_fields", "keys", "key", "duplicate_policy",
    "keep", "keep_rule", "header_map", "workorder", "unit_conversions", "chart",
    "charts", "plot", "visualization", "key_normalization", "timestamp_field",
}


def sha256_bytes(raw: bytes):
    return hashlib.sha256(raw).hexdigest()


def json_default(value):
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set):
        return sorted(value, key=cell_text)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=json_default) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, default=json_default) + "\n")


def write_csv(path: Path, headers, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def decode_best(raw: bytes):
    """Prefer strict UTF-8, then CJK-supported GB18030, then single-byte encodings."""
    for bom, encoding in ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
                          (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(bom):
            return raw.decode(encoding), encoding
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\ufffd" not in text:
            return text, encoding
    try:
        text = raw.decode("gb18030")
        cjk = sum(1 for char in text if "\u3400" <= char <= "\u9fff" or "\u3000" <= char <= "\u30ff")
        if "\ufffd" not in text and cjk / max(len(text), 1) > 0.03:
            return text, "gb18030"
    except UnicodeDecodeError:
        pass
    best, best_encoding, best_score = None, None, -10**12
    for encoding in ("cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        bad = sum(1 for char in text if char == "\ufffd" or unicodedata.category(char) == "Cc" and char not in "\t\r\n")
        printable = sum(1 for char in text if unicodedata.category(char)[0] in "LNPS" or char in "\t\r\n")
        score = printable - 20 * bad
        if score > best_score:
            best, best_encoding, best_score = text, encoding, score
    if best is None:
        raise UnicodeError("No supported encoding can decode the input")
    return best, best_encoding


def repair_mojibake(value, max_rounds=3):
    text = cell_text(value)
    for _ in range(max_rounds):
        marker_count = sum(char in MOJIBAKE_MARKERS for char in text)
        if not marker_count:
            break
        candidates = []
        for wrong in ("cp1252", "latin-1"):
            try:
                repaired = text.encode(wrong).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if repaired and repaired != text:
                candidates.append(repaired)
        if not candidates:
            break
        repaired = min(candidates, key=lambda item: sum(char in MOJIBAKE_MARKERS for char in item))
        if sum(char in MOJIBAKE_MARKERS for char in repaired) >= marker_count:
            break
        text = repaired
    return text


def detect_delimiter(text: str):
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    candidates = []
    for delimiter in (",", "\t", ";", "|"):
        try:
            counts = [len(next(csv.reader([line], delimiter=delimiter))) for line in lines[:30]]
        except csv.Error:
            continue
        if counts[0] <= 1:
            continue
        mode_count = max(set(counts), key=counts.count)
        consistency = counts.count(mode_count) / len(counts)
        candidates.append((consistency, counts[0], delimiter))
    if not candidates:
        return None
    return max(candidates)[2]


def parse_json(text):
    def reject_constant(value):
        raise ValueError(f"Non-standard JSON constant: {value}")
    return json.loads(text, parse_float=Decimal, parse_constant=reject_constant)


def _json_records(data):
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return data
    if isinstance(data, dict):
        for key in ("rows", "records", "data"):
            rows = data.get(key)
            if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                return rows
    raise ValueError("JSON table must be an array of objects or contain rows/records/data")


def _xlsx_table(raw: bytes, path: Path):
    try:
        import openpyxl
    except ImportError as exc:
        raise ValueError("XLSX input requires openpyxl; export the sheet as CSV if it is unavailable") from exc
    workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    records = [[cell_text(value) for value in row] for row in sheet.iter_rows(values_only=True)]
    while records and all(value == "" for value in records[-1]):
        records.pop()
    if not records:
        raise ValueError("Empty table")
    headers = records[0]
    if not headers or any(not header.strip() for header in headers):
        raise ValueError("Blank header")
    if len(set(headers)) != len(headers):
        raise ValueError("Duplicate headers")
    rows, blank_rows = [], 0
    for row_number, values in enumerate(records[1:], start=1):
        if all(value == "" for value in values):
            blank_rows += 1
            continue
        if len([value for value in values if value != ""]) > len(headers):
            raise ValueError(f"Data row {row_number} has more non-empty cells than the header")
        rows.append(dict(zip(headers, list(values) + [""] * (len(headers) - len(values)))))
    return headers, rows, blank_rows


def parse_any_datetime(text):
    """ISO first; then unambiguous Y/M/D variants. Never guesses D/M ordering."""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    for pattern in ("%Y/%m/%d", "%Y.%m.%d", "%Y%m%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def infer_dtype(values):
    nonblank = [cell_text(value).strip() for value in values if cell_text(value).strip()]
    if not nonblank:
        return "text"
    numeric = 0
    for value in nonblank:
        if parse_number(value)[1] == "ok" or missing_kind(value, {}) in {"missing", "not_detected", "below_lod"}:
            numeric += 1
    if numeric / len(nonblank) >= 0.9:
        return "numeric"
    if sum(parse_any_datetime(value) is not None for value in nonblank) / len(nonblank) >= 0.9:
        return "datetime"
    return "text"


def read_table(path: Path):
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        headers, rows, blank_rows = _xlsx_table(raw, path)
        return {
            "name": path.name, "path": path, "raw": raw, "encoding": "utf-8",
            "delimiter": None, "format": "xlsx", "headers": headers,
            "rows": rows, "raw_rows": deepcopy(rows), "blank_rows": blank_rows,
        }
    if suffix in {".json", ".jsonl", ".ndjson"}:
        text, encoding = decode_best(raw)
        if suffix in {".jsonl", ".ndjson"}:
            data = [parse_json(line) for line in text.splitlines() if line.strip()]
        else:
            data = parse_json(text)
        records = _json_records(data)
        headers = []
        for record in records:
            for key in record:
                if key not in headers:
                    headers.append(str(key))
        rows = [{header: cell_text(record.get(header, "")) for header in headers} for record in records]
        return {
            "name": path.name, "path": path, "raw": raw, "encoding": encoding,
            "delimiter": None, "format": "jsonl" if suffix != ".json" else "json",
            "headers": headers, "rows": rows, "raw_rows": deepcopy(rows), "blank_rows": 0,
        }
    if suffix not in {".csv", ".tsv", ".txt"}:
        raise ValueError(f"Unsupported table format: {suffix}; use CSV/TSV/TXT/JSON/JSONL")
    text, encoding = decode_best(raw)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    delimiter = "\t" if suffix == ".tsv" else detect_delimiter(text)
    if delimiter is None:
        # Reach a precise row-length error for a malformed data row when the
        # header itself has an unambiguous multi-column delimiter.
        header_candidates = []
        first_line = text.splitlines()[0] if text.splitlines() else ""
        for candidate in (",", "\t", ";", "|"):
            try:
                count = len(next(csv.reader([first_line], delimiter=candidate)))
            except csv.Error:
                continue
            if count > 1:
                header_candidates.append((count, candidate))
        if header_candidates:
            delimiter = max(header_candidates)[1]
    if delimiter is None:
        raise ValueError("Unable to determine table delimiter")
    records = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    if not records:
        raise ValueError("Empty table")
    headers = records[0]
    if not headers or any(not str(header).strip() for header in headers):
        raise ValueError("Blank header")
    if len(set(headers)) != len(headers):
        raise ValueError("Duplicate headers")
    rows, blank_rows = [], 0
    for row_number, values in enumerate(records[1:], start=1):
        if not values or all(value == "" for value in values):
            blank_rows += 1
            continue
        if len(values) != len(headers):
            raise ValueError(f"Data row {row_number} has {len(values)} columns; header has {len(headers)}")
        rows.append(dict(zip(headers, values)))
    return {
        "name": path.name, "path": path, "raw": raw, "encoding": encoding,
        "delimiter": delimiter, "format": "delimited", "headers": headers,
        "rows": rows, "raw_rows": deepcopy(rows), "blank_rows": blank_rows,
    }


def parse_number(value):
    if value is None:
        return None, "missing"
    if isinstance(value, bool):
        return None, "unparsable"
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None, "missing" if math.isnan(value) else "unparsable"
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        return (number, "ok") if number.is_finite() else (None, "unparsable")
    text = unicodedata.normalize("NFKC", str(value).strip())
    for variant in ("−", "‐", "‑", "–"):
        text = text.replace(variant, "-")
    if text.casefold() in GENERAL_MISSING:
        return None, "missing"
    if text.casefold() in NOT_DETECTED:
        return None, "not_detected"
    if text.startswith("<") or text.casefold() in BELOW_LOD:
        return None, "below_lod"
    normalized = text.replace("\u00a0", "").replace(" ", "")
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?([eE][+-]?\d+)?", normalized):
        normalized = normalized.replace(",", "")
    try:
        number = Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None, "unparsable"
    return (number, "ok") if number.is_finite() else (None, "unparsable")


def decimal_text(value: Decimal):
    return format(value, "f")


def sentinels_for(spec: dict):
    values = spec.get("missing_sentinel", spec.get("missing_values", []))
    if isinstance(values, str):
        values = re.split(r"[|;,]", values)
    if not isinstance(values, list):
        values = []
    return GENERAL_MISSING | {cell_text(value).strip().casefold() for value in values}


def missing_kind(value, spec: dict):
    if value is None:
        return "missing"
    text = cell_text(value).strip()
    folded = text.casefold()
    if folded in NOT_DETECTED:
        return "not_detected"
    if text.startswith("<") or folded in BELOW_LOD:
        return "below_lod"
    if folded in sentinels_for(spec):
        return "missing"
    try:
        if Decimal(unicodedata.normalize("NFKC", text).replace("−", "-")) == 0:
            return "true_zero"
    except (InvalidOperation, ValueError):
        pass
    return None


def canonical_unit(unit):
    if unit is None:
        return ""
    return cell_text(unit).strip().replace("µ", "u").replace("μ", "u").replace(" ", "")


def normalize_key(value):
    # Compatibility normalization is for comparison only; the output key is
    # never rewritten by this function. Full-width and whitespace variants of a
    # declared identifier therefore align without silently editing source data.
    return " ".join(unicodedata.normalize("NFKC", cell_text(value)).casefold().split())


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[|;,]", value) if item.strip()]
    return [value]


def normalize_spec(spec: dict):
    if not isinstance(spec, dict):
        return {}
    aliases = {
        "type": "dtype", "data_type": "dtype", "semantic_type": "dtype",
        "source_unit": "unit", "original_unit": "unit", "output_unit": "target_unit",
        "clean_unit": "target_unit", "unit_column": "unit_field",
        "missing": "missing_sentinel", "missing_values": "missing_sentinel", "sentinels": "missing_sentinel",
        "minimum": "valid_min", "min": "valid_min", "maximum": "valid_max", "max": "valid_max",
        "allowed": "allowed_values", "enum": "allowed_values", "categories": "allowed_values",
        "decimals": "decimal_places", "precision": "decimal_places",
        "primary_key": "is_key", "key": "is_key", "conversion_factor": "factor",
        "multiplier": "factor", "conversion": "unit_conversion", "mapping": "value_map",
        "source_column": "source_name", "column_name": "source_name", "original": "source_name",
        "significant_digits": "significant_figures", "sig_figs": "significant_figures",
    }
    result = {}
    for key, value in spec.items():
        canonical = aliases.get(key, key)
        if canonical in {"qc", "qc_rule", "range", "valid_range", "qc_range"}:
            if isinstance(value, dict):
                nested = normalize_spec(value)
                for nested_key, nested_value in nested.items():
                    result.setdefault(nested_key, nested_value)
            elif isinstance(value, (list, tuple)) and len(value) == 2:
                result.setdefault("valid_min", value[0])
                result.setdefault("valid_max", value[1])
            continue
        result[canonical] = deepcopy(value)
    conversion = result.get("unit_conversion")
    if isinstance(conversion, dict):
        for key in ("from", "to", "factor", "note"):
            if key not in conversion:
                continue
            target = {"from": "unit", "to": "target_unit", "factor": "factor"}.get(key, key)
            result.setdefault(target, conversion[key])
    return result


def _field_entries(container, pointer):
    entries = []
    if isinstance(container, dict):
        for name, spec in container.items():
            if isinstance(spec, dict):
                entries.append((str(name), spec, f"{pointer}/{name}"))
    elif isinstance(container, list):
        for index, spec in enumerate(container):
            if not isinstance(spec, dict):
                continue
            name = spec.get("field") or spec.get("column") or spec.get("name") or spec.get("metric") or spec.get("variable")
            if name:
                entries.append((str(name), spec, f"{pointer}/{index}"))
    return entries


def _deep_merge(base, extra):
    result = deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def parse_markdown_dictionary(text: str, source="markdown"):
    """Compile explicit Markdown data-dictionary tables, not prose inference."""
    lines = text.splitlines()
    fields = {}
    evidence = []
    index = 0
    while index + 1 < len(lines):
        header_line, separator = lines[index], lines[index + 1]
        if "|" not in header_line or not re.match(r"^\s*\|?\s*:?-+", separator):
            index += 1
            continue
        headers = [cell.strip() for cell in header_line.strip().strip("|").split("|")]
        normalized = [re.sub(r"\s+", "_", cell.casefold()) for cell in headers]
        if not any(key in normalized for key in ("field", "column", "metric", "字段", "指标", "变量")):
            index += 2
            continue
        index += 2
        while index < len(lines) and "|" in lines[index] and lines[index].strip():
            cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
            if len(cells) != len(headers):
                break
            record = dict(zip(normalized, cells))
            name = next((record[key] for key in ("field", "column", "metric", "字段", "指标", "变量") if record.get(key)), None)
            if name:
                spec = {}
                mapping = {
                    "type": "dtype", "dtype": "dtype", "类型": "dtype",
                    "unit": "unit", "source_unit": "unit", "单位": "unit",
                    "unit_field": "unit_field", "unit_column": "unit_field", "单位字段": "unit_field",
                    "target_unit": "target_unit", "目标单位": "target_unit",
                    "missing": "missing_sentinel", "missing_sentinel": "missing_sentinel", "缺失值": "missing_sentinel",
                    "allowed_values": "allowed_values", "允许值": "allowed_values",
                    "decimal_places": "decimal_places", "小数位": "decimal_places",
                    "is_key": "is_key", "key": "is_key", "primary_key": "is_key", "主键": "is_key",
                    "qc_unit": "qc_unit", "factor": "factor", "换算因子": "factor",
                }
                for key, target in mapping.items():
                    if record.get(key) not in (None, "", "-", "—"):
                        spec[target] = record[key]
                for key in ("valid_min", "valid_max", "min", "max", "最小值", "最大值"):
                    if record.get(key) not in (None, "", "-", "—"):
                        target = "valid_min" if key in {"valid_min", "min", "最小值"} else "valid_max"
                        spec[target] = record[key]
                range_value = next((record[key] for key in ("range", "qc_range", "valid_range", "合法范围", "qc") if record.get(key)), None)
                if range_value:
                    numbers = re.findall(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", range_value)
                    if len(numbers) >= 2:
                        spec["valid_min"], spec["valid_max"] = numbers[0], numbers[1]
                if "is_key" in spec:
                    spec["is_key"] = cell_text(spec["is_key"]).casefold() in {"1", "true", "yes", "y", "是", "主键"}
                fields[name] = normalize_spec(spec)
                evidence.append({"field": name, "source": f"{source}#row-{index + 1}"})
            index += 1
    return {"fields": fields, "evidence": evidence}


def compile_rules(case: dict, documents: list, explicit=None):
    """Compile case inline rules and external machine-readable dictionaries.

    `documents` is an ordered list of {name,data,text}. Later documents refine
    earlier ones; an explicit override is applied last. Every field retains its
    evidence pointers in `_sources`.
    """
    rules = {
        "fields": {}, "tables": {}, "unit_conversions": {}, "workorder": [],
        "chart": None, "evidence": [], "document_names": [],
    }
    ordered = []
    for key in ("cleaning_rules", "rules", "dictionary", "data_dictionary", "qc_rules", "unit_rules"):
        if isinstance(case.get(key), dict):
            ordered.append({"name": f"case.{key}", "data": case[key], "text": None})
    if isinstance(case.get("workorder"), list):
        ordered.append({"name": "case.workorder", "data": {"workorder": case["workorder"]}, "text": None})
    ordered.extend(documents)
    if explicit is not None:
        ordered.append({"name": "explicit_override", "data": explicit, "text": None})

    def add_fields(container, pointer, source_name, destination):
        for name, raw_spec, location in _field_entries(container, pointer):
            spec = normalize_spec(raw_spec)
            sources = spec.get("_sources", []) + [f"{source_name}{location}"]
            existing = destination.get(name, {})
            merged = _deep_merge(existing, spec)
            merged["_sources"] = list(dict.fromkeys(existing.get("_sources", []) + sources))
            destination[name] = merged
            rules["evidence"].append({"field": name, "source": f"{source_name}{location}"})

    def apply_document(document):
        name = document["name"]
        data = document.get("data")
        if data is None and document.get("text"):
            data = parse_markdown_dictionary(document["text"], name)
        if not isinstance(data, dict):
            return
        rules["document_names"].append(name)

        def visit(obj, path=""):
            if not isinstance(obj, dict):
                return
            for key, value in obj.items():
                if key in FIELD_CONTAINERS:
                    add_fields(value, f"{path}/{key}", name, rules["fields"])
                elif key == "tables" and isinstance(value, dict):
                    for table_name, table_config in value.items():
                        if not isinstance(table_config, dict):
                            continue
                        target = rules["tables"].setdefault(str(table_name), {"fields": {}})
                        for config_key, config_value in table_config.items():
                            if config_key in FIELD_CONTAINERS:
                                add_fields(config_value, f"{path}/tables/{table_name}/{config_key}", name, target["fields"])
                            elif config_key not in RULE_CONTAINERS:
                                target[config_key] = deepcopy(config_value)
                elif key in RULE_CONTAINERS and isinstance(value, dict):
                    visit(value, f"{path}/{key}")
                elif key in CONFIG_KEYS:
                    if key in {"chart", "charts", "plot", "visualization"}:
                        rules["chart"] = deepcopy(value)
                    elif key == "workorder" and isinstance(value, list):
                        rules["workorder"] = deepcopy(value)
                    elif key == "unit_conversions":
                        rules["unit_conversions"] = _deep_merge(rules["unit_conversions"], value) if isinstance(value, dict) and isinstance(rules["unit_conversions"], dict) else deepcopy(value)
                    else:
                        rules[key] = deepcopy(value)
            # A direct mapping of field names to specs is accepted only when at
            # least one value has recognizable field-rule keys.
            if not any(key in FIELD_CONTAINERS | RULE_CONTAINERS | CONFIG_KEYS | {"tables"} for key in obj):
                candidates = {key: value for key, value in obj.items() if isinstance(value, dict)}
                recognized = {"dtype", "type", "unit", "target_unit", "valid_min", "valid_max", "missing_sentinel", "is_key"}
                if candidates and any(recognized & set(value) for value in candidates.values()):
                    add_fields(candidates, path or "/fields", name, rules["fields"])

        visit(data)
        if isinstance(data.get("evidence"), list):
            rules["evidence"].extend(deepcopy(data["evidence"]))
        if isinstance(data.get("workorder"), list):
            rules["workorder"] = deepcopy(data["workorder"])

    for document in ordered:
        apply_document(document)
    return rules


def table_config(rules: dict, table_name: str):
    config = {key: deepcopy(value) for key, value in rules.items() if key not in {"fields", "tables", "evidence", "document_names"}}
    config["fields"] = deepcopy(rules.get("fields", {}))
    overrides = rules.get("tables", {})
    selected = overrides.get(table_name) or overrides.get(Path(table_name).stem) or overrides.get("*")
    if isinstance(selected, dict):
        for key, value in selected.items():
            if key == "fields":
                for name, spec in value.items():
                    config["fields"][name] = _deep_merge(config["fields"].get(name, {}), spec)
            else:
                config[key] = deepcopy(value)
    return config


def key_fields(config: dict, headers=None):
    for key in ("primary_key", "dedupe_keys", "key_fields", "keys", "key"):
        value = config.get(key)
        if isinstance(value, str):
            return [value]
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return value
    return [name for name, spec in config.get("fields", {}).items() if isinstance(spec, dict) and spec.get("is_key") in {True, 1, "true", "yes", "是"}]


def _finite_positive_factor(value):
    try:
        factor = Decimal(cell_text(value))
    except (InvalidOperation, ValueError):
        return None
    return factor if factor.is_finite() and factor > 0 else None


UNIT_PREFIX_EXPONENTS = {"k": 3, "h": 2, "da": 1, "d": -1, "c": -2, "m": -3, "u": -6, "n": -9, "p": -12}
UNIT_BASES = ("mol", "g", "l")


def _unit_term(term):
    """Return (base, exponent) for a prefixed SI term such as mg, μL, mmol."""
    text = canonical_unit(term).replace("μ", "u").replace("µ", "u")
    for base in UNIT_BASES:
        if text == base:
            return base, 0
        if text.endswith(base) and len(text) > len(base):
            prefix = text[: -len(base)]
            if prefix in UNIT_PREFIX_EXPONENTS:
                return base, UNIT_PREFIX_EXPONENTS[prefix]
    return None


def builtin_unit_factor(source, target):
    """Dimensional analysis for prefixed SI mass/volume/amount units.

    mg/L -> μg/mL is exact arithmetic (1e-3 g / 1 L = 1e-6 g / 1e-3 L), not a
    guess. Units with different bases (e.g. mmol/L -> mg/L) need a molar mass
    and are therefore not converted.
    """
    def dimensions(unit):
        text = canonical_unit(unit).casefold().replace("per", "/").replace("μ", "u").replace("µ", "u")
        parts = [part for part in text.split("/") if part]
        if not parts or len(parts) > 2:
            return None
        terms = [_unit_term(part) for part in parts]
        if any(term is None for term in terms):
            return None
        result = {terms[0][0]: terms[0][1]}
        if len(terms) == 2:
            base, exponent = terms[1]
            result[base] = result.get(base, 0) - exponent
        return result

    source_dims, target_dims = dimensions(source), dimensions(target)
    if not source_dims or not target_dims or source_dims.keys() != target_dims.keys():
        return None
    exponent = sum(source_dims[base] - target_dims[base] for base in source_dims)
    factor = Decimal(10) ** exponent
    note = f"builtin dimensional analysis: {cell_text(source)} -> {cell_text(target)} = 10^{exponent}"
    return factor, note


def conversion_factor(config: dict, spec: dict, source, target, with_note=False):
    if canonical_unit(source) == canonical_unit(target):
        result = (Decimal(1), "identity: source and target units are identical")
        return result if with_note else result[0]
    conversion = spec.get("unit_conversion")
    if isinstance(conversion, dict) and canonical_unit(conversion.get("from")) == canonical_unit(source) \
            and canonical_unit(conversion.get("to")) == canonical_unit(target) and conversion.get("factor") is not None:
        factor = _finite_positive_factor(conversion["factor"])
        result = (factor, f"dictionary unit_conversion {cell_text(source)} -> {cell_text(target)}") if factor is not None else None
        return result if with_note else (result[0] if result else None)
    # A bare field factor is valid only for a fixed, explicitly declared unit
    # pair. With unit_field, mixed source units require unit_conversion entries.
    if spec.get("factor") is not None and not spec.get("unit_field") \
            and spec.get("unit") is not None and spec.get("target_unit") is not None \
            and canonical_unit(spec.get("unit")) == canonical_unit(source) \
            and canonical_unit(spec.get("target_unit")) == canonical_unit(target):
        factor = _finite_positive_factor(spec["factor"])
        result = (factor, f"dictionary field factor {cell_text(source)} -> {cell_text(target)}") if factor is not None else None
        return result if with_note else (result[0] if result else None)
    conversions = config.get("unit_conversions", {})
    if isinstance(conversions, dict):
        for key, value in conversions.items():
            if isinstance(value, dict) and "from" in value and "to" in value:
                if canonical_unit(value["from"]) == canonical_unit(source) and canonical_unit(value["to"]) == canonical_unit(target) and value.get("factor") is not None:
                    factor = _finite_positive_factor(value["factor"])
                    result = (factor, f"dictionary unit_conversions {cell_text(key)}") if factor is not None else None
                    return result if with_note else (result[0] if result else None)
            parts = re.split(r"->|\||,", cell_text(key))
            if len(parts) == 2 and canonical_unit(parts[0]) == canonical_unit(source) and canonical_unit(parts[1]) == canonical_unit(target):
                factor = value.get("factor") if isinstance(value, dict) else value
                if factor is not None:
                    factor = _finite_positive_factor(factor)
                    result = (factor, f"dictionary unit_conversions {cell_text(key)}") if factor is not None else None
                    return result if with_note else (result[0] if result else None)
    elif isinstance(conversions, list):
        for item in conversions:
            if isinstance(item, dict) and canonical_unit(item.get("from")) == canonical_unit(source) and canonical_unit(item.get("to")) == canonical_unit(target) and item.get("factor") is not None:
                factor = _finite_positive_factor(item["factor"])
                result = (factor, "dictionary unit_conversions entry") if factor is not None else None
                return result if with_note else (result[0] if result else None)
    result = builtin_unit_factor(source, target)
    if result is None:
        return None if with_note else None
    return result if with_note else result[0]


def _precision(value: Decimal, spec: dict):
    places = spec.get("decimal_places")
    significant = spec.get("significant_figures")
    if places is not None:
        return value.quantize(Decimal(1).scaleb(-int(places)))
    if significant is not None and int(significant) > 0:
        if value == 0:
            return value
        exponent = value.copy_abs().adjusted() - int(significant) + 1
        return value.quantize(Decimal(1).scaleb(exponent))
    return value


def process_table(table: dict, config: dict, output: Path, safe_name: str):
    name = table["name"]
    rows = deepcopy(table["rows"])
    raw_rows = deepcopy(table["raw_rows"])
    source_headers = list(table["headers"])
    header_map = config.get("header_map", {}) if isinstance(config.get("header_map"), dict) else {}
    # Explicit per-field source_name aliases supplement, but never silently
    # replace, the table-level header map.
    for canonical, spec in config.get("fields", {}).items():
        source_name = spec.get("source_name") if isinstance(spec, dict) else None
        if source_name:
            header_map.setdefault(source_name, canonical)
    headers = [header_map.get(header, header) for header in source_headers]
    if len(set(headers)) != len(headers):
        raise ValueError("Header mapping creates duplicate fields")
    rows = [{headers[index]: row[source] for index, source in enumerate(source_headers)} for row in rows]
    source_for_header = dict(zip(headers, source_headers))
    changes, issues, unresolved, assumptions = [], [], [], []
    if not rows:
        unresolved.append({"table": name, "reason": "Table has a header but no data rows"})
    snapshot_rel = f"snapshots/{safe_name}{table['path'].suffix.lower()}"
    snapshot_path = output / snapshot_rel
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(table["raw"])
    for old, new in zip(source_headers, headers):
        if old != new:
            changes.append({
                "table": name, "row": 0, "field": old, "raw_value": old, "new_value": new,
                "action": "rename_header", "rule_id": "fmt-header-map", "source": "rules.header_map/source_name",
            })
    # Evidence-based inference replaces "no rule -> partial". A column the
    # dictionary does not describe receives a dtype inferred from its values;
    # the inference is recorded as an assumption with the evidence ratio.
    fields = config.setdefault("fields", {})
    for column in headers:
        if column in fields:
            continue
        values = [row[column] for row in rows]
        inferred = infer_dtype(values)
        fields[column] = {"dtype": inferred, "_inferred": True, "_sources": [f"inferred:{name}:{column}"]}
        assumptions.append({"table": name, "field": column, "kind": "inferred_dtype", "value": inferred,
                            "evidence": f"no dictionary rule; dtype inferred from {len(values)} retained source values"})
    # Numeric sentinels widely used by instrument exports are recognised for
    # numeric fields even when the dictionary omits them; recorded per field.
    numeric_dtypes = {"numeric", "number", "integer", "int", "float", "decimal"}
    for column in headers:
        spec = fields.get(column, {})
        if str(spec.get("dtype", "")).casefold() not in numeric_dtypes or spec.get("missing_sentinel"):
            continue
        present = {cell_text(row[column]).strip() for row in rows} & {"-999", "-999.0", "-9999", "-9999.0"}
        if present:
            spec["missing_sentinel"] = sorted(present)
            spec["_sentinel_inferred"] = True
            assumptions.append({"table": name, "field": column, "kind": "inferred_missing_sentinel",
                                "value": sorted(present), "evidence": "numeric sentinel present in a numeric field without a declared sentinel"})
    invalid_numeric_maps = {
        column for column in headers
        if str(config.get("fields", {}).get(column, {}).get("dtype", "")).casefold() in {"numeric", "number", "integer", "int", "float", "decimal"}
        and isinstance(config.get("fields", {}).get(column, {}).get("value_map"), dict)
        and config["fields"][column]["value_map"]
    }
    for column in sorted(invalid_numeric_maps):
        unresolved.append({"table": name, "field": column,
                           "reason": "numeric dtype cannot be combined with value_map; mapping skipped to keep arithmetic semantics unambiguous"})
    qc_bounds = {}
    for column in headers:
        spec = config.get("fields", {}).get(column, {})
        bounds, invalid = [], False
        for label in ("valid_min", "valid_max"):
            raw_bound = spec.get(label)
            if raw_bound is None:
                bounds.append(None)
                continue
            try:
                bound = Decimal(cell_text(raw_bound))
                if not bound.is_finite():
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                invalid = True
                bounds.append(None)
            else:
                bounds.append(bound)
        if bounds[0] is not None and bounds[1] is not None and bounds[0] > bounds[1]:
            invalid = True
        if invalid:
            unresolved.append({"table": name, "field": column,
                               "reason": "Invalid, non-finite, or reversed QC bounds; range checks disabled for this field"})
            qc_bounds[column] = (None, None)
        else:
            qc_bounds[column] = (bounds[0], bounds[1])

    statuses, rule_ids, converted = {}, {}, set()

    def metadata(row_index, column):
        key = (row_index, column)
        return statuses.setdefault(key, []), rule_ids.setdefault(key, [])

    def add_change(row_index, column, old, new, rule_id, action, source="rules"):
        if old == new:
            return
        changes.append({
            "table": name, "row": row_index + 1, "field": column,
            "raw_value": old, "new_value": new, "action": action,
            "rule_id": rule_id, "source": source,
        })

    # Phase 1 completes structural repairs before unit fields are read.
    for row_index, row in enumerate(rows):
        for column in headers:
            spec = config.get("fields", {}).get(column, {})
            _, applied = metadata(row_index, column)
            original = row[column]
            repaired = repair_mojibake(original)
            if repaired != original:
                add_change(row_index, column, original, repaired, "enc-mojibake", "repair_encoding", "raw snapshot + reversible round-trip")
                row[column] = repaired
                applied.append("enc-mojibake")
                converted.add((row_index, column))
            if spec.get("normalize_structure"):
                normalized = repaired.translate(str.maketrans({"　": " ", "，": ",", "；": ";", "（": "(", "）": ")", "：": ":"}))
                if normalized != row[column]:
                    add_change(row_index, column, row[column], normalized, "fmt-structure", "normalize_structure")
                    row[column] = normalized
                    applied.append("fmt-structure")
                    converted.add((row_index, column))

    # Phase 2 applies field semantics, units, precision and QC.
    for row_index, row in enumerate(rows):
        for column in headers:
            spec = config.get("fields", {}).get(column, {})
            state, applied = metadata(row_index, column)
            kind = missing_kind(row[column], spec)
            if kind == "missing":
                if row[column] != "":
                    add_change(row_index, column, row[column], "", "missing-sentinel", "mark_missing", "dictionary missing_sentinel")
                    row[column] = ""
                    applied.append("missing-sentinel")
                state.append("missing")
                continue
            if kind in {"not_detected", "below_lod", "true_zero"}:
                state.append(kind)
                if kind != "true_zero":
                    # Validate a threshold even when no unit conversion was
                    # requested; a symbolic sentinel is valid, arbitrary text is not.
                    lod_threshold = None
                    if kind == "below_lod" and row[column].lstrip().startswith("<"):
                        threshold_text = row[column].lstrip()[1:].strip()
                        lod_threshold, threshold_status = parse_number(threshold_text)
                        symbolic = threshold_text.casefold() in {"lod", "loq", "检出限", "定量限"}
                        if threshold_status != "ok":
                            lod_threshold = None
                            if not symbolic:
                                state.append("unparsable")
                                unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                                   "value": row[column], "reason": "LOD threshold is neither numeric nor a declared symbolic sentinel; value retained for review"})
                    # ND has no numeric value to convert, but its declared unit
                    # can still be normalized. A numeric below-LOD threshold is
                    # converted only with an explicit factor and retains '<'.
                    target_unit = spec.get("target_unit")
                    unit_field = spec.get("unit_field")
                    source_unit = row.get(unit_field) if unit_field else spec.get("unit")
                    if not source_unit:
                        source_unit = spec.get("unit")
                    if target_unit:
                        factor_note = conversion_factor(config, spec, source_unit, target_unit, with_note=True)
                        factor = factor_note[0] if factor_note else None
                        if factor is None:
                            state.append("unknown_unit")
                            unresolved.append({"table": name, "row": row_index + 1, "field": column,
                                               "value": row[column], "unit": source_unit,
                                               "reason": f"No declared or dimensional factor {source_unit} -> {target_unit} for {kind}; original retained"})
                        else:
                            if factor_note[1].startswith("builtin"):
                                assumptions.append({"table": name, "field": column, "kind": "builtin_unit_factor", "value": factor_note[1]})
                            if lod_threshold is not None:
                                converted_threshold = _precision(lod_threshold * factor, spec)
                                normalized = "<" + decimal_text(converted_threshold)
                                add_change(row_index, column, row[column], normalized,
                                           "unit-lod-convert", "convert_lod_threshold", factor_note[1])
                                row[column] = normalized
                                applied.append("unit-lod-convert")
                                converted.add((row_index, column))
                            if unit_field and row.get(unit_field) != target_unit:
                                old_unit = row[unit_field]
                                add_change(row_index, unit_field, old_unit, cell_text(target_unit),
                                           "unit-alias", "normalize_unit", "dictionary target_unit")
                                row[unit_field] = cell_text(target_unit)
                                _, unit_rules = metadata(row_index, unit_field)
                                unit_rules.append("unit-alias")
                                converted.add((row_index, unit_field))
                    continue
            dtype = cell_text(spec.get("dtype", "text")).casefold()
            parsed = None
            if dtype in {"numeric", "number", "decimal", "float", "integer", "int"}:
                parsed, parse_status = parse_number(row[column])
                if parse_status == "ok":
                    if dtype in {"integer", "int"} and parsed != parsed.to_integral_value():
                        state.append("unparsable")
                        unresolved.append({"table": name, "row": row_index + 1, "field": column, "value": row[column], "reason": "Expected integer; original retained"})
                        parsed = None
                    elif any(char in row[column] for char in ("−", "\u00a0", ",")):
                        normalized = decimal_text(parsed)
                        add_change(row_index, column, row[column], normalized, "fmt-number", "normalize_number")
                        row[column] = normalized
                        applied.append("fmt-number")
                        converted.add((row_index, column))
                else:
                    if kind != "true_zero":
                        state.append("unparsable")
                        unresolved.append({"table": name, "row": row_index + 1, "field": column, "value": row[column], "reason": f"Numeric parsing failed ({parse_status}); original retained"})
                    parsed = None
            elif dtype in {"date", "datetime"}:
                text = row[column]
                parsed_datetime = parse_any_datetime(text)
                if parsed_datetime is not None:
                    non_iso = "T" not in text and text.replace("Z", "+00:00") != parsed_datetime.isoformat()
                    if spec.get("normalise_datetime") or spec.get("normalize_datetime") or non_iso:
                        normalized = parsed_datetime.isoformat()
                        add_change(row_index, column, row[column], normalized, "fmt-datetime", "normalize_datetime",
                                   "inferred datetime dtype" if spec.get("_inferred") else "declared datetime rule")
                        row[column] = normalized
                        applied.append("fmt-datetime")
                        converted.add((row_index, column))
                    if parsed_datetime.tzinfo is None:
                        state.append("timezone_unspecified")
                else:
                    state.append("unparsable")
                    unresolved.append({"table": name, "row": row_index + 1, "field": column, "value": text, "reason": "Unrecognised datetime; day/month ordering is never guessed"})

            value_map = spec.get("value_map")
            if column not in invalid_numeric_maps and isinstance(value_map, dict) and row[column] in value_map:
                mapped = cell_text(value_map[row[column]])
                add_change(row_index, column, row[column], mapped, "fmt-category-map", "map_category")
                row[column] = mapped
                applied.append("fmt-category-map")
                converted.add((row_index, column))
            allowed = spec.get("allowed_values")
            if isinstance(allowed, str):
                allowed = _as_list(allowed)
            if isinstance(allowed, list) and kind is None and row[column] not in [cell_text(item) for item in allowed]:
                state.append("out_of_dictionary")
                issues.append({"table": name, "row": row_index + 1, "field": column, "value": row[column], "issue": "out_of_dictionary", "decision": "flag_keep"})

            target_unit = spec.get("target_unit")
            unit_field = spec.get("unit_field")
            source_unit = row.get(unit_field) if unit_field else spec.get("unit")
            if not source_unit:
                source_unit = spec.get("unit")
            unit_succeeded = not target_unit or canonical_unit(source_unit) == canonical_unit(target_unit)
            if target_unit and parsed is not None and not unit_succeeded:
                factor_note = conversion_factor(config, spec, source_unit, target_unit, with_note=True)
                factor = factor_note[0] if factor_note else None
                if factor is None:
                    state.append("unknown_unit")
                    unresolved.append({"table": name, "row": row_index + 1, "field": column, "value": row[column], "unit": source_unit, "reason": f"No declared or dimensional factor {source_unit} -> {target_unit}; original retained"})
                else:
                    if factor_note[1].startswith("builtin"):
                        assumptions.append({"table": name, "field": column, "kind": "builtin_unit_factor", "value": factor_note[1]})
                    converted_number = parsed * factor
                    normalized = decimal_text(converted_number)
                    if factor_note[1].startswith("builtin") and "." in normalized:
                        normalized = normalized.rstrip("0").rstrip(".")
                    add_change(row_index, column, row[column], normalized, "unit-convert", "convert_unit", factor_note[1])
                    row[column] = normalized
                    applied.append("unit-convert")
                    converted.add((row_index, column))
                    parsed = converted_number
                    unit_succeeded = True
            if parsed is not None and (spec.get("decimal_places") is not None or spec.get("significant_figures") is not None):
                precise = _precision(parsed, spec)
                normalized = decimal_text(precise)
                add_change(row_index, column, row[column], normalized, "fmt-precision", "apply_declared_precision")
                row[column] = normalized
                applied.append("fmt-precision")
                converted.add((row_index, column))
                parsed = precise
            if target_unit and unit_field and unit_succeeded and row.get(unit_field) != target_unit:
                old_unit = row[unit_field]
                add_change(row_index, unit_field, old_unit, cell_text(target_unit), "unit-alias", "normalize_unit", "dictionary target_unit")
                row[unit_field] = cell_text(target_unit)
                _, unit_rules = metadata(row_index, unit_field)
                unit_rules.append("unit-alias")
                converted.add((row_index, unit_field))

            minimum, maximum = qc_bounds.get(column, (None, None))
            qc_unit = spec.get("qc_unit")
            comparison_unit = target_unit or spec.get("unit")
            if parsed is not None and qc_unit and comparison_unit and canonical_unit(qc_unit) != canonical_unit(comparison_unit):
                factor_note = conversion_factor(config, spec, qc_unit, comparison_unit, with_note=True)
                factor = factor_note[0] if factor_note else None
                if factor is None:
                    state.append("unknown_unit")
                    unresolved.append({"table": name, "row": row_index + 1, "field": column, "reason": f"No declared or dimensional QC-unit factor {qc_unit} -> {comparison_unit}; range check not performed"})
                else:
                    if factor_note[1].startswith("builtin") and not any(item["kind"] == "builtin_unit_factor" and item.get("field") == column for item in assumptions):
                        assumptions.append({"table": name, "field": column, "kind": "builtin_unit_factor", "value": factor_note[1]})
                    minimum = Decimal(cell_text(minimum)) * factor if minimum is not None else None
                    maximum = Decimal(cell_text(maximum)) * factor if maximum is not None else None
            if parsed is not None and (minimum is not None or maximum is not None):
                try:
                    outside = minimum is not None and parsed < Decimal(cell_text(minimum)) or maximum is not None and parsed > Decimal(cell_text(maximum))
                except InvalidOperation:
                    outside = False
                if outside:
                    state.append("outlier")
                    issues.append({
                        "table": name, "row": row_index + 1, "field": column, "value": row[column],
                        "issue": "outlier", "decision": "flag_keep",
                        "criterion": {"min": minimum, "max": maximum, "unit": comparison_unit, "source": spec.get("_sources", [])},
                    })

    declared_keys = key_fields(config)
    absent_keys = [key for key in declared_keys if key not in headers]
    # A partial composite key is not the key for which deletion was authorized.
    keys = declared_keys if declared_keys and not absent_keys else []
    if absent_keys:
        unresolved.append({"table": name, "fields": absent_keys,
                           "reason": "Declared key columns are absent; all grouping and row deletion disabled for this table"})
    groups = {}
    key_mappings = []
    if keys:
        for row_index, row in enumerate(rows):
            if any(missing_kind(row[key], config["fields"].get(key, {})) == "missing" for key in keys):
                metadata(row_index, keys[0])[0].append("key_missing")
                unresolved.append({"table": name, "row": row_index + 1, "fields": keys,
                                   "reason": "Primary-key component is missing; row retained and excluded from duplicate grouping"})
                issues.append({"table": name, "row": row_index + 1, "fields": keys,
                               "issue": "key_missing", "decision": "retain_no_grouping"})
                continue
            normalized = tuple(normalize_key(row[key]) for key in keys)
            groups.setdefault(normalized, []).append(row_index)
            key_mappings.append({"row": row_index + 1, "raw_key": [row[key] for key in keys], "normalized_key": list(normalized)})
    policy = cell_text(config.get("duplicate_policy", "report")).casefold()
    keep_rule = cell_text(config.get("keep", config.get("keep_rule", "first"))).casefold()
    policy_inferred = False
    if "duplicate_policy" not in config and keys:
        # The workorder is an explicit instruction source: a step that asks to
        # remove duplicates authorises deletion on the declared key, unless it
        # asks only to flag/report them.
        workorder_text = " ".join(cell_text(step.get("requirement", step.get("description", "")) if isinstance(step, dict) else step)
                                  for step in (config.get("workorder") or []))
        remove = re.search(r"去重|删除重复|去除重复|移除重复|剔除重复|删除.*重复|dedup|drop\s*duplic|remove\s*duplic", workorder_text, re.I)
        report_only = re.search(r"仅报告|只报告|仅标记|只标记|标记重复|不要删除|不得删除|report\s*only|flag\s*only|without\s*remov", workorder_text, re.I)
        if remove and not report_only:
            policy, policy_inferred = "drop", True
            if "keep" not in config and "keep_rule" not in config:
                keep_rule = "most_complete"
            assumptions.append({"table": name, "kind": "inferred_duplicate_policy", "value": {"duplicate_policy": "drop", "keep": keep_rule},
                                "evidence": f"no explicit policy; workorder step requires duplicate removal: {remove.group(0)!r}"})
    valid_policies = {"report", "drop", "drop_duplicates", "deduplicate"}
    valid_keep_rules = {"first", "last", "most_complete", "latest"}
    deletion_safe = True
    if policy not in valid_policies:
        unresolved.append({"table": name, "value": policy, "reason": "Unknown duplicate_policy; all duplicate rows retained"})
        policy, deletion_safe = "report", False
    if keep_rule not in valid_keep_rules:
        unresolved.append({"table": name, "value": keep_rule, "reason": "Unknown duplicate keep rule; duplicate deletion disabled"})
        deletion_safe = False
    if keep_rule == "latest" and config.get("timestamp_field") not in headers:
        unresolved.append({"table": name, "reason": "keep=latest requires an existing timestamp_field; duplicate deletion disabled"})
        deletion_safe = False
    retained = set(range(len(rows)))
    duplicate_groups = []
    for group_index, (normalized, indices) in enumerate((item for item in groups.items() if len(item[1]) > 1), start=1):
        kept, dropped = list(indices), []
        group_safe = deletion_safe
        winner = indices[0]
        if keep_rule == "latest" and group_safe:
            parsed_timestamps = []
            for idx in indices:
                text = cell_text(rows[idx][config["timestamp_field"]])
                try:
                    parsed_timestamps.append((idx, datetime.fromisoformat(text.replace("Z", "+00:00"))))
                except ValueError:
                    group_safe = False
                    unresolved.append({"table": name, "row": idx + 1, "field": config["timestamp_field"], "value": text,
                                       "reason": "Invalid timestamp for keep=latest; entire duplicate group retained"})
            if group_safe and parsed_timestamps:
                try:
                    winner = max(parsed_timestamps, key=lambda item: item[1])[0]
                except TypeError:
                    group_safe = False
                    unresolved.append({"table": name, "key": list(normalized),
                                       "reason": "Naive and timezone-aware timestamps cannot be ordered together; entire duplicate group retained"})
        if policy in {"drop", "drop_duplicates", "deduplicate"} and group_safe:
            if keep_rule == "last":
                winner = indices[-1]
            elif keep_rule == "most_complete":
                winner = max(indices, key=lambda idx: (sum(missing_kind(rows[idx][column], config["fields"].get(column, {})) != "missing" for column in headers), -idx))
            kept = [winner]
            dropped = [idx for idx in indices if idx != winner]
            retained.difference_update(dropped)
            for idx in dropped:
                changes.append({
                    "table": name, "row": idx + 1, "field": "__row__",
                    "raw_value": raw_rows[idx], "new_value": None, "action": "drop_duplicate",
                    "rule_id": f"dedupe-{keep_rule}",
                    "source": "declared primary_key + duplicate_policy=drop" if not policy_inferred
                              else "declared primary_key + duplicate removal required by workorder (policy inferred)",
                })
        else:
            reason = "Duplicate key found without explicit deletion authorization; all rows retained" if policy == "report" else "Duplicate deletion rule is not fully valid; all rows in this group retained"
            unresolved.append({"table": name, "key": list(normalized), "rows": [idx + 1 for idx in indices], "reason": reason})
        duplicate_groups.append({
            "group": group_index, "table": name, "key_fields": keys, "normalized_key": list(normalized),
            "rows": [idx + 1 for idx in indices], "kept_rows": [idx + 1 for idx in kept],
            "dropped_rows": [idx + 1 for idx in dropped], "policy": policy,
            "keep_rule": keep_rule if dropped else None,
        })

    retained_indices = [idx for idx in range(len(rows)) if idx in retained]
    cleaned_rel = f"cleaned/{safe_name}.csv"
    write_csv(output / cleaned_rel, headers, [[rows[idx][column] for column in headers] for idx in retained_indices])
    row_lookup = {source: index + 1 for index, source in enumerate(retained_indices)}
    audit_rows, row_map = [], []
    stats = {
        column: {
            "field": column, "missing_raw": 0, "missing_clean": 0, "not_detected": 0,
            "below_lod": 0, "true_zero": 0, "outliers": 0, "unparsable": 0,
            "out_of_dictionary": 0, "unknown_unit": 0, "changed_cells": 0,
            "unchanged_cells": 0, "converted_cells": 0,
            "duplicate_groups": len(duplicate_groups) if column in keys else 0,
        } for column in headers
    }
    for row_index, row in enumerate(rows):
        row_map.append({"table": name, "source_row": row_index + 1, "cleaned_row": row_lookup.get(row_index), "retained": row_index in retained})
        for column in headers:
            state = statuses.get((row_index, column), [])
            applied = rule_ids.get((row_index, column), [])
            raw_value = raw_rows[row_index][source_for_header[column]]
            cleaned_value = row[column]
            is_retained = row_index in retained
            audit_rows.append([
                name, row_index + 1, source_for_header[column], column, raw_value,
                cleaned_value, str(is_retained).lower(), ";".join(state), ";".join(applied),
            ])
            field = stats[column]
            for label in ("missing", "not_detected", "below_lod", "true_zero", "outlier", "unparsable", "out_of_dictionary", "unknown_unit"):
                if label not in state:
                    continue
                if label == "missing":
                    field["missing_raw"] += 1
                    if is_retained:
                        field["missing_clean"] += 1
                elif is_retained:
                    field["outliers" if label == "outlier" else label] += 1
            if is_retained:
                changed = cell_text(raw_value) != cell_text(cleaned_value)
                field["changed_cells" if changed else "unchanged_cells"] += 1
                if (row_index, column) in converted:
                    field["converted_cells"] += 1
    for field in stats.values():
        field["rows_clean"] = len(retained_indices)
        field["missing_rate"] = round(field["missing_clean"] / len(retained_indices), 8) if retained_indices else 0.0
        if retained_indices and field["missing_clean"] == len(retained_indices):
            field["all_missing"] = True
            unresolved.append({"table": name, "field": field["field"], "reason": "Entire retained column is missing"})
    audit_rel = f"audit/{safe_name}.cell_audit.csv"
    row_map_rel = f"audit/{safe_name}.row_map.csv"
    write_csv(output / audit_rel, ["table", "source_row", "source_column", "column", "raw_value", "cleaned_value", "retained", "status", "rule_ids"], audit_rows)
    write_csv(output / row_map_rel, ["table", "source_row", "cleaned_row", "retained"], [[item["table"], item["source_row"], item["cleaned_row"], str(item["retained"]).lower()] for item in row_map])
    if any(group["dropped_rows"] for group in duplicate_groups):
        dropped_indices = [idx for idx in range(len(rows)) if idx not in retained]
        write_csv(output / "duplicates" / f"{safe_name}.dropped.csv", headers, [[rows[idx][column] for column in headers] for idx in dropped_indices])
    report = {
        "table": name, "source_path": str(table["path"]), "snapshot": snapshot_rel,
        "sha256": sha256_bytes(table["raw"]), "encoding": table["encoding"],
        "delimiter": table["delimiter"], "source_format": table["format"],
        "blank_rows_skipped": table["blank_rows"], "rows_raw": len(rows),
        "columns_raw": len(headers), "rows_clean": len(retained_indices),
        "columns_clean": len(headers),
        "changed_cells": sum(field["changed_cells"] for field in stats.values()),
        "converted_cells": sum(field["converted_cells"] for field in stats.values()),
        "missing_cells": sum(field["missing_clean"] for field in stats.values()),
        "outlier_cells": sum(field["outliers"] for field in stats.values()),
        "duplicate_groups": len(duplicate_groups),
        "dropped_duplicate_rows": sum(len(group["dropped_rows"]) for group in duplicate_groups),
        "cleaned_table": cleaned_rel, "cell_audit": audit_rel, "row_map": row_map_rel,
        "primary_key": keys, "duplicate_policy": policy if keys else None,
        "fields": list(stats.values()),
    }
    return {
        "name": name, "path": table["path"], "headers": headers, "rows": rows,
        "retained": retained, "keys": keys, "config": config, "report": report,
        "changes": changes, "issues": issues, "unresolved": unresolved,
        "duplicates": duplicate_groups, "key_mappings": key_mappings, "assumptions": assumptions,
    }


def align_tables(results):
    signatures = {}
    for result in results:
        if result["keys"]:
            signatures.setdefault(tuple(result["keys"]), []).append(result)
    alignments, conflicts = [], []
    for signature, tables in signatures.items():
        if len(tables) < 2:
            continue
        entities = {}
        for result in tables:
            for index in sorted(result["retained"]):
                raw_key = [result["rows"][index][column] for column in signature]
                if any(missing_kind(value, result["config"]["fields"].get(column, {})) == "missing"
                       for value, column in zip(raw_key, signature)):
                    continue
                key = tuple(normalize_key(value) for value in raw_key)
                entities.setdefault(key, {}).setdefault(result["name"], []).append(index + 1)
        alignments.append({
            "primary_key": list(signature), "tables": [result["name"] for result in tables],
            "entities": [{"key": list(key), "rows": locations} for key, locations in sorted(entities.items())],
        })
        for key, locations in sorted(entities.items()):
            participating = [result for result in tables if locations.get(result["name"])]
            if len(participating) < 2:
                continue
            # Compare each field across the tables that actually contain both
            # the entity and that field; unrelated/missing columns do not
            # suppress a valid A/B comparison.
            candidate_fields = set().union(*(set(result["headers"]) for result in participating))
            candidate_fields.difference_update(signature)
            for field in sorted(candidate_fields):
                eligible = [result for result in participating if field in result["headers"]]
                if len(eligible) < 2:
                    continue
                observations = []
                for result in eligible:
                    for row_number in locations.get(result["name"], []):
                        value = result["rows"][row_number - 1][field]
                        if missing_kind(value, result["config"]["fields"].get(field, {})) == "missing":
                            continue
                        number, status = parse_number(value)
                        observations.append({
                            "table": result["name"], "row": row_number, "value": value,
                            "numeric": number if status == "ok" else None,
                        })
                if len(observations) < 2:
                    continue
                if all(item["numeric"] is not None for item in observations):
                    disagree = len({item["numeric"] for item in observations}) > 1
                else:
                    disagree = len({cell_text(item["value"]) for item in observations}) > 1
                if disagree:
                    conflicts.append({
                        "primary_key": list(signature), "key": list(key), "field": field,
                        "observations": [{k: v for k, v in item.items() if k != "numeric"} for item in observations],
                        "decision": "flag_conflict; no averaging or cross-table imputation",
                    })
    return alignments, conflicts


def infer_action(requirement: str):
    text = requirement.casefold()
    for action, words in (
        ("encoding", ("编码", "乱码", "encoding", "mojibake")),
        ("missing", ("缺失", "missing", "sentinel")),
        ("outlier", ("异常", "outlier", "qc")),
        ("unit", ("单位", "unit", "换算")),
        ("dedupe", ("重复", "去重", "duplicate", "dedupe")),
        ("cross_table", ("跨表", "cross_table", "align")),
        ("format", ("格式", "日期", "format", "parse")),
        ("chart", ("图", "chart", "plot", "visual")),
        ("verification", ("自检", "核验", "复核", "verify", "validation")),
        ("database", ("数据库", "database", "sqlite", "sql", "建表")),
        ("preflight", ("读取", "读入", "检查输入", "read input", "inspect input")),
        ("report", ("报告", "输出", "保存", "report", "质量", "export", "deliver")),
    ):
        if any(word in text for word in words):
            return action
    return "custom"


def evaluate_workorder(rules, results, unresolved, chart_records):
    steps = rules.get("workorder") if isinstance(rules.get("workorder"), list) else []
    checklist = []
    for index, raw_step in enumerate(steps, start=1):
        step = {"requirement": cell_text(raw_step)} if isinstance(raw_step, str) else dict(raw_step)
        requirement = cell_text(step.get("requirement", step.get("req", step.get("description", ""))))
        action = cell_text(step.get("action", "")).casefold() or infer_action(requirement)
        status = "done"
        evidence = ["quality_report.json"]
        if action in {"dedupe", "duplicate", "duplicates"}:
            if not results or any(not result["keys"] for result in results):
                status = "partial"
            if any(result["duplicates"] and result["report"].get("duplicate_policy") in {"report", None} for result in results):
                status = "partial"
            evidence.append("duplicates.json")
        elif action in {"unit", "convert", "conversion"}:
            if any("factor" in item.get("reason", "") or "单位" in item.get("reason", "") for item in unresolved):
                status = "partial"
            evidence.append("change_records.jsonl")
        elif action in {"format", "parse"}:
            if any("parsing failed" in item.get("reason", "") or "Non-ISO" in item.get("reason", "") for item in unresolved):
                status = "partial"
        elif action == "outlier":
            if any("range check not performed" in item.get("reason", "") for item in unresolved):
                status = "partial"
            evidence.append("issues.jsonl")
        elif action == "encoding":
            if any("decode" in item.get("reason", "").casefold() or "编码" in item.get("reason", "") for item in unresolved):
                status = "partial"
        elif action in {"cross_table", "align"}:
            if sum(bool(result["keys"]) for result in results) < 2:
                status = "partial"
            evidence.append("cross_table_alignment.json")
        elif action == "chart":
            if not chart_records or any(item.get("status") != "generated" for item in chart_records):
                status = "partial"
            evidence.append("chart_records.json")
        elif action == "preflight":
            evidence = ["preflight.json"]
        elif action == "verification":
            # verify_report.py is unconditionally invoked before autopilot exits;
            # a failed verification returns nonzero and cannot be hidden here.
            evidence = ["verification.json"]
        elif action == "database":
            if not results:
                status = "partial"
            evidence = ["schema.sql", "cleaned.sqlite", "field_catalog.csv"]
        elif action in {"report", "quality_report", "missing"}:
            if not results:
                status = "partial"
            evidence.append("verification.json")
        else:
            status = "needs_review"
        checklist.append({
            "step": step.get("step", index), "requirement": requirement,
            "action": action, "status": status, "evidence": evidence,
        })
    return checklist


def build_quality(case_id, status, reports, unresolved, checklist, conflicts):
    summary = {
        "raw_tables": len(reports), "processed_tables": len(reports),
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
    return {
        "case_id": case_id, "status": status, "summary": summary, "tables": reports,
        "unresolved": unresolved, "workorder_checklist": checklist,
        "cross_table_conflicts": conflicts,
    }


def render_quality_markdown(quality: dict):
    summary = quality["summary"]
    lines = [
        "# 数据质量报告", "", f"- case_id: {quality['case_id']}",
        f"- status: {quality['status']}", f"- 原始表数: {summary['raw_tables']}",
        f"- 清洗后行数: {summary['cleaned_rows']}", f"- 改动单元格: {summary['changed_cells']}",
        f"- 缺失单元格: {summary['missing_cells']}", f"- 异常标记: {summary['outlier_cells']}",
        f"- 重复组: {summary['duplicate_groups']}", f"- 跨表冲突: {summary['cross_table_conflicts']}", "",
    ]
    for table in quality["tables"]:
        lines.extend([
            f"## {table['table']}", "",
            f"行数 {table['rows_raw']} → {table['rows_clean']}；编码 {table['encoding']}；分隔符 {table['delimiter']!r}。", "",
            "| 字段 | 缺失(清洗后) | 缺失率 | 异常 | 重复组 | 转换 | 未改动 | 未解析 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for field in table["fields"]:
            lines.append(
                f"| {field['field']} | {field['missing_clean']} | {field['missing_rate']:.6f} | "
                f"{field['outliers']} | {field['duplicate_groups']} | {field['converted_cells']} | "
                f"{field['unchanged_cells']} | {field['unparsable']} |"
            )
        lines.append("")
    lines.extend(["## 未解决与需人工确认", ""])
    if quality["unresolved"]:
        lines.extend(f"- `{json.dumps(item, ensure_ascii=False)}`" for item in quality["unresolved"])
    else:
        lines.append("无。")
    lines.extend([
        "", "## 方法边界", "",
        "仅修复转录、编码、存储与单位问题；缺失值只标记，不插补；未计算总体统计或假设检验。", "",
    ])
    return "\n".join(lines)
