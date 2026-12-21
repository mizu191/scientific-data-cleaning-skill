#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Input discovery and output-contract normalization for the cleaning autopilot.

The module is deliberately independent of the cleaning engine. It accepts common
JSON/YAML case layouts, including input_files[] and artifact specifications whose
`value` is an output filename. It never invents a missing input or output path.
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from decimal import Decimal
from pathlib import Path

TABLE_SUFFIXES = {".csv", ".tsv", ".txt", ".jsonl", ".ndjson", ".json"}
RULE_SUFFIXES = {".json", ".yaml", ".yml", ".md", ".txt"}
PATH_SUFFIXES = TABLE_SUFFIXES | RULE_SUFFIXES | {
    ".png", ".svg", ".pdf", ".log", ".jsonl", ".ndjson", ".xlsx", ".py",
}
INPUT_KEYS = (
    "input_files", "inputs", "tables", "materials", "artifacts", "resources",
    "files", "data", "dictionary", "dictionaries", "data_dictionary",
    "qc_rules", "unit_rules", "cleaning_rules", "workorder", "documents",
)
PATH_KEYS = {
    "path", "file", "filepath", "file_path", "local_path", "input_path",
    "location", "filename", "value",
}
REFERENCE_WORDS = re.compile(
    r"dictionary|schema|dictionary|workorder|qc|unit[_-]?rules|cleaning[_-]?rules|readme|task",
    re.I,
)
METADATA_KEYS = {
    "title", "description", "$schema", "additionalproperties", "version",
    "required", "type", "properties", "fields", "artifacts", "outputs",
}
ARTIFACT_KINDS = {
    "cleaned_table", "quality_report", "rules", "change_records", "audit",
    "issues", "duplicates", "cross_table_alignment", "workorder_checklist",
    "chart", "verification", "manifest", "sources", "unresolved", "logs",
    "summary", "result", "reproduce", "unknown",
}


def read_structured(path: Path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in {".json", ".jsonl", ".ndjson"}:
        return json.loads(text, parse_float=Decimal,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"Non-standard JSON constant: {value}")))
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError(f"Reading {path.name} requires PyYAML; use JSON instead") from exc
    return yaml.safe_load(text)


def looks_like_path(value) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or "\n" in text:
        return False
    # A slash alone is not evidence of a filename: scientific units such as
    # mg/L and μg/mL must never be discovered as input files.
    return Path(text).suffix.lower() in PATH_SUFFIXES


def resolve_local(reference: str, input_dir: Path) -> Path:
    expanded = Path(reference).expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    # Never rebase a structured nested path onto an unrelated basename.
    return (input_dir / expanded).resolve()


def _role_for(item: dict, fallback: str = "") -> str:
    values = [fallback]
    for key in ("role", "kind", "type", "category", "name", "description"):
        if key in item and not isinstance(item[key], (dict, list)):
            values.append(str(item[key]))
    return " ".join(values).lower()


def _path_from_item(item: dict) -> str | None:
    for key in ("path", "file", "filepath", "file_path", "local_path", "input_path", "location", "filename"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value
    value = item.get("value")
    if isinstance(value, str) and looks_like_path(value):
        return value
    name = item.get("name")
    if isinstance(name, str) and looks_like_path(name):
        return name
    return None


def _collect_input_items(value, found, fallback_role=""):
    if isinstance(value, str):
        if looks_like_path(value):
            found.append({"reference": value, "role": fallback_role, "raw": value})
    elif isinstance(value, list):
        for item in value:
            _collect_input_items(item, found, fallback_role)
    elif isinstance(value, dict):
        reference = _path_from_item(value)
        if reference:
            found.append({"reference": reference, "role": _role_for(value, fallback_role), "raw": value})
            # A file descriptor can still contain nested rule content; do not
            # interpret its scalar metadata as additional files.
            return
        for key, item in value.items():
            if key.lower() in INPUT_KEYS or isinstance(item, (dict, list)):
                _collect_input_items(item, found, f"{fallback_role} {key}".strip())


def _classify(path: Path, role: str) -> str:
    suffix = path.suffix.lower()
    combined = f"{role} {path.name}".lower()
    is_rule = bool(re.search(r"dictionary|schema|workorder|qc|unit|rule|字段|字典|工单", combined))
    if suffix in {".yaml", ".yml", ".md"}:
        return "rules"
    if suffix in {".json", ".jsonl", ".ndjson"}:
        if is_rule:
            return "rules"
        if suffix in {".jsonl", ".ndjson"}:
            return "table"
        # JSON is ambiguous. Explicit table/data roles win; otherwise inspect
        # the top-level shape later and retain it as a rule candidate too.
        if re.search(r"table|data|record|input|表格|数据", combined) and not is_rule:
            return "table"
        return "json_unknown"
    if suffix in {".csv", ".tsv", ".txt", ".xlsx"}:
        return "rules" if is_rule else "table"
    return "document"


def discover_inputs(case: dict, input_dir: Path, exclude_dirs=()):
    """Return classified inputs while preserving explicit case order.

    JSON files with ambiguous roles are probed structurally: arrays of records
    and objects containing rows/records/data arrays are tables; other objects
    remain rule/document candidates. No content is modified during discovery.
    """
    found = []
    for key in INPUT_KEYS:
        if key in case:
            _collect_input_items(case[key], found, key)
    records = []
    seen = set()
    for item in found:
        path = resolve_local(item["reference"], input_dir)
        if any(Path(excluded).resolve() == path or Path(excluded).resolve() in path.parents for excluded in exclude_dirs):
            continue
        identity = (str(path), item["role"])
        if identity in seen:
            continue
        seen.add(identity)
        kind = _classify(path, item["role"])
        if kind == "json_unknown" and path.exists():
            try:
                data = read_structured(path)
                if isinstance(data, list) and all(isinstance(row, dict) for row in data):
                    kind = "table"
                elif isinstance(data, dict) and any(isinstance(data.get(key), list) for key in ("rows", "records", "data")):
                    kind = "table"
                else:
                    kind = "rules"
            except Exception:
                kind = "rules"
        records.append({"path": path, "role": item["role"], "kind": kind, "raw": item["raw"]})

    # If no explicit tabular input was found, scan conventional delimited files.
    if not any(item["kind"] == "table" for item in records):
        for path in sorted(input_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in {".csv", ".tsv", ".txt"}:
                continue
            if REFERENCE_WORDS.search(path.name):
                continue
            resolved = path.resolve()
            if any(Path(excluded).resolve() == resolved or Path(excluded).resolve() in resolved.parents for excluded in exclude_dirs):
                continue
            records.append({"path": resolved, "role": "discovered_table", "kind": "table", "raw": None})

    tables, rules, documents = [], [], []
    table_seen, rule_seen = set(), set()
    for item in records:
        path = item["path"]
        if item["kind"] == "table" and path not in table_seen:
            tables.append(item)
            table_seen.add(path)
        elif item["kind"] in {"rules", "json_unknown"} and path not in rule_seen:
            rules.append(item)
            rule_seen.add(path)
        elif item["kind"] == "document":
            documents.append(item)
    return {"tables": tables, "rules": rules, "documents": documents, "all": records}


def _contract_from_task(task_text: str):
    for block in re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", task_text, re.S):
        try:
            value = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "output_contract" in value:
            return value["output_contract"]
    return None


def get_contract(case: dict, task_text: str):
    contract = case.get("output_contract", case.get("outputContract"))
    source = "case.output_contract"
    if isinstance(contract, str):
        try:
            contract = json.loads(contract, parse_float=Decimal)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Explicit output_contract is not valid JSON: {exc}") from exc
    if contract is not None and not isinstance(contract, (dict, list)):
        raise ValueError("Explicit output_contract must be an object, list, or JSON string")
    if contract is None:
        contract = _contract_from_task(task_text)
        source = "task.md" if contract is not None else "default"
    return contract, source


def _infer_kind_text(value: str) -> str:
    text = value.lower().replace("-", "_")
    if re.search(r"clean.*table|cleaned.*csv|clean_data|清洗", text):
        return "cleaned_table"
    if re.search(r"quality.*report|report|质量报告", text):
        return "quality_report"
    if "rule" in text or "dictionary" in text or "规则" in text:
        return "rules"
    if re.search(r"change|changelog|conversion.*record|变更|转换记录", text):
        return "change_records"
    if "cell_audit" in text or re.search(r"\baudit\b", text):
        return "audit"
    if re.search(r"issue|problem|异常清单", text):
        return "issues"
    if re.search(r"duplicate|dedupe|重复", text):
        return "duplicates"
    if re.search(r"cross.*table|alignment|跨表", text):
        return "cross_table_alignment"
    if re.search(r"workorder|checklist|工单", text):
        return "workorder_checklist"
    if re.search(r"chart|figure|plot|图", text):
        return "chart"
    if re.search(r"verif|self.*check|核验", text):
        return "verification"
    if re.search(r"manifest|inventory|清单", text):
        return "manifest"
    if re.search(r"source|provenance|来源", text):
        return "sources"
    if re.search(r"unresolved|uncertainty|未决|不确定", text):
        return "unresolved"
    if re.search(r"log|日志", text):
        return "logs"
    if re.search(r"summary|摘要", text):
        return "summary"
    if "result" in text:
        return "result"
    if "reproduce" in text or "rerun" in text:
        return "reproduce"
    return "unknown"


def infer_kind(name: str, path: str = "") -> str:
    # The explicit field/artifact name carries semantics; a path such as
    # cleaned/data.csv must not turn a quality_report into a cleaned table.
    inferred = _infer_kind_text(str(name or ""))
    if inferred != "unknown" or not path:
        return inferred
    return _infer_kind_text(str(path))


def _schema_type(value, fallback="string"):
    if isinstance(value, str) and value.lower() in {"string", "array", "object", "number", "integer", "boolean", "null"}:
        return {"type": value.lower()}
    if isinstance(value, dict):
        return dict(value)
    return {"type": fallback}


def _artifact_path(spec: dict):
    for key in ("path", "file", "filepath", "file_path", "output", "filename"):
        value = spec.get(key)
        if isinstance(value, str) and value.strip() and "\n" not in value:
            return value
    value = spec.get("value")
    if isinstance(value, str) and value.strip() and "\n" not in value:
        if looks_like_path(value) or spec.get("type") in {"file", "table"}:
            return value
    return None


def normalize_contract(contract, source="default"):
    """Normalize supported contract forms to fields + concrete artifact paths.

    A field and an artifact may share a name: the JSON field then receives the
    artifact's relative path, while the artifact is materialized separately.
    """
    fields = OrderedDict()
    artifacts = []

    def add_field(name, schema=None):
        if not name:
            return
        fields[str(name)] = _schema_type(schema if schema is not None else fields.get(name, {}))

    def add_artifact(name, path, spec=None):
        spec = spec if isinstance(spec, dict) else {}
        semantic_kind = infer_kind(str(name or ""))
        candidate = spec.get("value")
        if not path and semantic_kind not in {"unknown", "summary"} \
                and spec.get("type") in {None, "string", "file", "table"} \
                and isinstance(candidate, str) and candidate.strip() and "\n" not in candidate:
            # A recognized artifact name may use any filename extension, or no
            # extension; value="ok" on an ordinary status/summary stays scalar.
            path = candidate
        if not path:
            return
        declared_kind = spec.get("artifact_kind") or spec.get("role")
        if not declared_kind and spec.get("kind") in ARTIFACT_KINDS:
            declared_kind = spec.get("kind")
        artifact = {
            "name": str(name or Path(path).stem),
            "path": str(path).replace("\\", "/"),
            "kind": str(declared_kind or infer_kind(str(name or ""), str(path))),
            "schema": _schema_type(spec),
            "table": spec.get("table") or spec.get("table_name") or spec.get("input"),
        }
        identity = (artifact["name"], artifact["path"])
        if identity not in {(item["name"], item["path"]) for item in artifacts}:
            artifacts.append(artifact)

    def visit_mapping(mapping):
        # JSON Schema or a result.json wrapper.
        if isinstance(mapping.get("result.json"), dict):
            visit_mapping(mapping["result.json"])
        if isinstance(mapping.get("properties"), dict):
            for name, spec in mapping["properties"].items():
                add_field(name, spec)
                if isinstance(spec, dict):
                    add_artifact(name, _artifact_path(spec), spec)
        if isinstance(mapping.get("fields"), dict):
            for name, spec in mapping["fields"].items():
                add_field(name, spec)
                if isinstance(spec, dict):
                    add_artifact(name, _artifact_path(spec), spec)
        elif isinstance(mapping.get("fields"), list):
            visit_list(mapping["fields"])
        if isinstance(mapping.get("required"), list) and not fields:
            for name in mapping["required"]:
                add_field(name, {})
        for container in ("artifacts", "outputs"):
            values = mapping.get(container)
            if isinstance(values, list):
                visit_list(values)
            elif isinstance(values, dict):
                for name, spec in values.items():
                    if isinstance(spec, dict):
                        add_artifact(name, _artifact_path(spec), spec)
                        add_field(name, spec)
                    elif isinstance(spec, str) and looks_like_path(spec):
                        add_artifact(name, spec, {})
                        add_field(name, {"type": "string"})
        handled = {
            "result.json", "properties", "fields", "required", "artifacts", "outputs",
            "title", "description", "$schema", "additionalProperties", "version", "type",
        }
        for name, spec in mapping.items():
            if name in handled:
                continue
            if isinstance(spec, dict):
                # Nested result objects remain fields; artifact descriptors also
                # produce a concrete file. JSON Schema `value` is not treated as
                # a scientific constant unless it is a path.
                add_field(name, spec)
                add_artifact(name, _artifact_path(spec), spec)
            elif isinstance(spec, str) and looks_like_path(spec):
                add_field(name, {"type": "string"})
                add_artifact(name, spec, {})
            elif isinstance(spec, str) and spec.lower() in {"string", "array", "object", "number", "integer", "boolean", "null"}:
                add_field(name, {"type": spec.lower()})
            elif isinstance(spec, list) and name not in METADATA_KEYS:
                add_field(name, {"type": "array"})
            elif spec is not None:
                add_field(name, {})

    def visit_list(items):
        for item in items:
            if isinstance(item, str):
                if looks_like_path(item):
                    name = Path(item).stem
                    add_artifact(name, item, {})
                    add_field(name, {"type": "string"})
                else:
                    add_field(item, {})
            elif isinstance(item, dict):
                name = item.get("name") or item.get("field") or item.get("key") or item.get("id")
                path = _artifact_path(item)
                if not name and path:
                    name = Path(path).stem
                if name:
                    add_field(name, item)
                    add_artifact(name, path, item)
                elif len(item) == 1:
                    key, value = next(iter(item.items()))
                    if isinstance(value, dict):
                        add_field(key, value)
                        add_artifact(key, _artifact_path(value), value)
                    elif isinstance(value, str) and looks_like_path(value):
                        add_field(key, {"type": "string"})
                        add_artifact(key, value, {})

    if isinstance(contract, list):
        visit_list(contract)
    elif isinstance(contract, dict):
        # A single artifact descriptor is also accepted.
        if _artifact_path(contract) and any(key in contract for key in ("name", "field", "kind", "type")):
            visit_list([contract])
        else:
            visit_mapping(contract)
    return {"source": source, "raw": contract, "fields": fields, "artifacts": artifacts}


def safe_artifact_path(output: Path, reference: str):
    candidate = Path(reference)
    resolved = candidate.resolve() if candidate.is_absolute() else (output / candidate).resolve()
    try:
        relative = resolved.relative_to(output.resolve())
    except ValueError as exc:
        raise ValueError(f"Contract artifact escapes output directory: {reference}") from exc
    if not relative.parts or str(relative) in {".", ".."}:
        raise ValueError(f"Invalid contract artifact path: {reference}")
    return resolved, relative.as_posix()


def validate_artifact_plan(plan, output: Path):
    """Mark colliding/reserved contract artifacts before any file is written."""
    errors = []
    seen_paths, seen_names = {}, {}
    reserved = {
        "result.json": "result", "verification.json": "verification",
        "artifact_manifest.json": "manifest", "quality_report.json": "quality_report",
        "quality_report.md": "quality_report", "rules.json": "rules",
        "change_records.jsonl": "change_records", "issues.jsonl": "issues",
        "duplicates.json": "duplicates", "cross_table_alignment.json": "cross_table_alignment",
        "workorder_checklist.json": "workorder_checklist", "logs/run.log": "logs",
        "rule_evidence.json": "__reserved__", "analysis_plan.json": "__reserved__",
        "chart_records.json": "__reserved__", "contract_validation.json": "__reserved__",
        "preflight.json": "__reserved__", "logs/run.json": "__reserved__",
        "reproduce.txt": "reproduce",
    }
    for index, artifact in enumerate(plan.get("artifacts", [])):
        name = artifact["name"]
        if name in seen_names and seen_names[name][1] != artifact["path"]:
            artifact["error"] = f"Contract artifact name is reused for different paths: {name}"
            plan["artifacts"][seen_names[name][0]].setdefault("error", artifact["error"])
        else:
            seen_names[name] = (index, artifact["path"])
        try:
            _, relative = safe_artifact_path(output, artifact["path"])
            canonical = relative.casefold()
            if canonical in seen_paths and seen_paths[canonical][1] != name:
                artifact["error"] = f"Contract artifacts share one output path: {relative}"
                other_index = seen_paths[canonical][0]
                plan["artifacts"][other_index].setdefault("error", artifact["error"])
            else:
                seen_paths[canonical] = (index, name)
            if canonical.startswith("code/") or canonical.startswith("snapshots/"):
                artifact["error"] = f"Contract artifact targets a reserved internal path: {relative}"
            expected_kind = reserved.get(canonical)
            if expected_kind and artifact["kind"] != expected_kind:
                artifact["error"] = f"Contract artifact kind {artifact['kind']} conflicts with reserved path {relative}"
        except ValueError as exc:
            artifact["error"] = str(exc)
        if artifact.get("error"):
            errors.append({"artifact": name, "path": artifact["path"], "reason": artifact["error"]})
    return [{"artifact": item["name"], "path": item["path"], "reason": item["error"]}
            for item in plan.get("artifacts", []) if item.get("error")]


def expected_types(schema: dict):
    value = schema.get("type") if isinstance(schema, dict) else None
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [value]
    return []


def type_matches(value, schema: dict):
    types = expected_types(schema)
    if not types or value is None:
        return True
    checks = {
        "string": lambda x: isinstance(x, str),
        "array": lambda x: isinstance(x, list),
        "object": lambda x: isinstance(x, dict),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "boolean": lambda x: isinstance(x, bool),
        "null": lambda x: x is None,
        "file": lambda x: isinstance(x, str),
        "table": lambda x: isinstance(x, (str, list)),
    }
    return any(checks.get(kind, lambda x: True)(value) for kind in types)


def coerce_value(value, schema: dict):
    """Perform only lossless, contract-directed container coercions."""
    types = expected_types(schema)
    if not types or value is None:
        return value
    if "array" in types and not isinstance(value, list):
        return [value]
    if "string" in types and isinstance(value, Path):
        return str(value)
    return value
