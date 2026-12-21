#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-configuration-first entry point for evidence-preserving table cleaning.

Platform:
  python /skills/weekly-skill/scripts/autopilot.py \
    --case /input/case.json --input-dir /input \
    --work /app/work --output /app/output

An optional --rules JSON/YAML file is an explicit override, not a prerequisite.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import shlex
import shutil
import sys
from copy import deepcopy
from decimal import InvalidOperation
from pathlib import Path

import charts
import clean
from contract import (
    coerce_value, discover_inputs, get_contract, infer_kind, normalize_contract,
    read_structured, safe_artifact_path, type_matches, validate_artifact_plan,
)

PIPELINE_VERSION = "4.0"


def utf8_console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def file_source(path: Path, kind: str):
    raw = path.read_bytes()
    return {"path": str(path.resolve()), "kind": kind, "sha256": clean.sha256_bytes(raw), "bytes": len(raw)}


def extract_workorder(text: str):
    steps = []
    for line in text.splitlines():
        match = re.match(r"^\s*(?:\d+[.)]|[-*]\s+\[[ xX]\])\s+(.+?)\s*$", line)
        if match:
            steps.append({"step": len(steps) + 1, "requirement": match.group(1)})
    return steps


def load_documents(discovered, input_dir: Path, explicit_path: str | None):
    documents, sources, unresolved = [], [], []
    for item in discovered["rules"]:
        path = item["path"]
        if not path.exists():
            unresolved.append({"file": str(path), "reason": "Referenced rule/dictionary file does not exist"})
            continue
        try:
            if path.suffix.lower() in {".json", ".yaml", ".yml"}:
                data = read_structured(path)
                if isinstance(data, list):
                    data = {"fields": data}
                documents.append({"name": path.name, "data": data, "text": None})
            elif path.suffix.lower() in {".md", ".txt"}:
                documents.append({"name": path.name, "data": None, "text": path.read_text(encoding="utf-8-sig")})
            sources.append(file_source(path, "rules"))
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
            unresolved.append({"file": str(path), "reason": f"Rule/dictionary reading failed: {exc}"})
    override = None
    if explicit_path:
        candidate = Path(explicit_path).expanduser()
        path = candidate.resolve() if candidate.is_absolute() else (input_dir / candidate).resolve()
        if not path.exists():
            raise FileNotFoundError(f"Explicit rules do not exist: {path}")
        override = read_structured(path)
        if isinstance(override, list):
            override = {"fields": override}
        if not isinstance(override, dict):
            raise ValueError("Explicit rules must be an object or a field list")
        sources.append(file_source(path, "explicit_rules"))
    return documents, override, sources, unresolved


def unique_table_names(tables, input_dir: Path):
    name_counts, stem_counts = {}, {}
    for item in tables:
        name_counts[item["path"].name] = name_counts.get(item["path"].name, 0) + 1
        stem_counts[item["path"].stem] = stem_counts.get(item["path"].stem, 0) + 1
    names, used_safe, used_display = [], set(), set()
    for index, item in enumerate(tables, start=1):
        path = item["path"].resolve()
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", path.stem) or f"table_{index}"
        safe = f"{stem}_{index}" if stem_counts[path.stem] > 1 else stem
        if safe.casefold() in used_safe:
            safe = f"{stem}_{index}"
        suffix = index
        while safe.casefold() in used_safe:
            suffix += 1
            safe = f"{stem}_{suffix}"
        used_safe.add(safe.casefold())
        if name_counts[path.name] == 1:
            display = path.name
        else:
            try:
                display = path.relative_to(input_dir.resolve()).as_posix()
            except ValueError:
                display = str(path)
        if display.casefold() in used_display:
            display = f"{display}#table-{index}"
        used_display.add(display.casefold())
        names.append((safe, display))
    return names


def _copy_bytes(source: Path, destination: Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != destination.resolve():
        shutil.copyfile(source, destination)


def _write_records(path: Path, records):
    if path.suffix.lower() in {".jsonl", ".ndjson"}:
        clean.write_jsonl(path, records)
    elif path.suffix.lower() == ".csv":
        headers = []
        for record in records:
            for key in record:
                if key not in headers:
                    headers.append(key)
        clean.write_csv(path, headers, [[clean.cell_text(record.get(header, "")) for header in headers] for record in records])
    else:
        clean.write_json(path, records)


def _selected_result(artifact, results):
    selector = artifact.get("table")
    if selector:
        matches = [result for result in results if result["name"] in {selector, f"{selector}.csv"} or result["path"].stem == selector]
        return matches[0] if len(matches) == 1 else None
    return results[0] if len(results) == 1 else None


def _internal_evidence_collision(output: Path, results, destination: Path, kind: str, selected=None):
    allowed = set()
    if selected is not None:
        if kind == "cleaned_table":
            allowed.add((output / selected["report"]["cleaned_table"]).resolve())
        elif kind == "audit":
            allowed.add((output / selected["report"]["cell_audit"]).resolve())
    for result in results:
        report = result["report"]
        internal = [report[key] for key in ("cleaned_table", "cell_audit", "row_map", "snapshot")]
        safe_stem = Path(report["cleaned_table"]).stem
        internal.append(f"duplicates/{safe_stem}.dropped.csv")
        for reference in internal:
            candidate = (output / reference).resolve()
            if candidate == destination.resolve() and candidate not in allowed:
                return reference
    return None


def materialize_artifacts(plan, results, output: Path, context, only_kind=None):
    values, unresolved = {}, []
    for artifact in plan["artifacts"]:
        kind = artifact["kind"]
        if artifact.get("error"):
            unresolved.append({"artifact": artifact["name"], "path": artifact.get("path"), "reason": artifact["error"]})
            continue
        if only_kind and kind != only_kind:
            continue
        if kind in {"result", "verification", "manifest"} and kind in values:
            continue
        try:
            destination, relative = safe_artifact_path(output, artifact["path"])
        except ValueError as exc:
            unresolved.append({"artifact": artifact["name"], "reason": str(exc)})
            continue
        selected = _selected_result(artifact, results) if kind in {"cleaned_table", "audit"} else None
        collision = _internal_evidence_collision(output, results, destination, kind, selected)
        if collision:
            unresolved.append({"artifact": artifact["name"], "path": relative,
                               "reason": f"Contract artifact would overwrite internal evidence: {collision}"})
            continue
        values[artifact["name"]] = relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if kind == "result":
            continue  # Written after result.json is assembled.
        if kind == "verification":
            if not destination.exists():
                clean.write_json(destination, {"status": "pending", "reason": "Independent verification has not run yet"})
            continue
        if kind == "manifest":
            if not destination.exists():
                clean.write_json(destination, {"status": "pending", "reason": "Artifact manifest has not been finalized yet"})
            continue  # Written near the end; self-hashing is intentionally excluded.
        if kind == "cleaned_table":
            result = _selected_result(artifact, results)
            if result is None:
                unresolved.append({"artifact": artifact["name"], "reason": "A single cleaned-table artifact requires one table or an explicit valid table selector"})
                continue
            _copy_bytes(output / result["report"]["cleaned_table"], destination)
        elif kind == "quality_report":
            if destination.suffix.lower() in {".md", ".txt"}:
                destination.write_text(clean.render_quality_markdown(context["quality"]), encoding="utf-8")
            else:
                clean.write_json(destination, context["quality"])
        elif kind == "rules":
            clean.write_json(destination, context["rules_bundle"])
        elif kind == "change_records":
            _write_records(destination, context["changes"])
        elif kind == "issues":
            _write_records(destination, context["issues"])
        elif kind == "duplicates":
            clean.write_json(destination, context["duplicates"])
        elif kind == "cross_table_alignment":
            clean.write_json(destination, context["alignment"])
        elif kind == "workorder_checklist":
            clean.write_json(destination, context["checklist"])
        elif kind == "sources":
            clean.write_json(destination, context["sources"])
        elif kind == "unresolved":
            clean.write_json(destination, context["unresolved"])
        elif kind == "summary":
            clean.write_json(destination, context["quality"]["summary"])
        elif kind == "logs":
            _copy_bytes(output / "logs" / "run.log", destination)
        elif kind == "reproduce":
            _copy_bytes(output / "reproduce.txt", destination)
        elif kind == "audit":
            result = _selected_result(artifact, results)
            if result is not None:
                _copy_bytes(output / result["report"]["cell_audit"], destination)
            elif results:
                # Cell-audit schemas are identical, so concatenation preserves
                # every row and its table identifier without joining data tables.
                rows, header = [], []
                for item in results:
                    with (output / item["report"]["cell_audit"]).open(encoding="utf-8-sig", newline="") as handle:
                        reader = csv.reader(handle)
                        current_header = next(reader, [])
                        if not header:
                            header = current_header
                        if current_header != header:
                            raise ValueError("Cell-audit headers differ; combined audit would be ambiguous")
                        rows.extend(list(reader))
                clean.write_csv(destination, header, rows)
            else:
                unresolved.append({"artifact": artifact["name"], "reason": "No audit table is available"})
        elif kind == "chart":
            matches = [item for item in context["chart_records"] if item.get("status") == "generated" and (item["name"] == artifact["name"] or item["path"] == relative)]
            if not matches and len([item for item in context["chart_records"] if item.get("status") == "generated"]) == 1:
                matches = [item for item in context["chart_records"] if item.get("status") == "generated"]
            if matches:
                _copy_bytes(output / matches[0]["path"], destination)
            else:
                unresolved.append({"artifact": artifact["name"], "reason": "Requested chart lacks an explicit valid table/x/y configuration"})
        else:
            unresolved.append({"artifact": artifact["name"], "path": relative, "kind": kind, "reason": "Contract artifact cannot be mapped to generated evidence; no placeholder scientific content written"})
    for item in unresolved:
        values.pop(item.get("artifact"), None)
    return values, unresolved


def _catalog(context):
    reports = context["results"]
    cleaned = [result["report"]["cleaned_table"] for result in reports]
    return {
        "case_id": context["case_id"], "status": context["status"], "summary": context["quality"]["summary"],
        "cleaned_table": cleaned[0] if len(cleaned) == 1 else cleaned,
        "cleaned_tables": cleaned,
        "quality_report": "quality_report.json", "quality_report_md": "quality_report.md",
        "rules": "rules.json", "rule_evidence": "rule_evidence.json",
        "change_records": "change_records.jsonl", "issues": "issues.jsonl",
        "duplicates": "duplicates.json", "audit": [result["report"]["cell_audit"] for result in reports],
        "cross_table_alignment": "cross_table_alignment.json",
        "workorder_checklist": context["checklist"], "sources": context["sources"],
        "uncertainty": [item.get("reason", json.dumps(item, ensure_ascii=False)) for item in context["unresolved"]],
        "unresolved": context["unresolved"], "logs": "logs/run.log", "runtime": "logs/run.json",
        "reproduce": "reproduce.txt", "manifest": "artifact_manifest.json",
        "verification": "verification.json", "code": "code/autopilot.py",
        "statistical_assumptions": context["analysis_plan"]["statistical_assumptions"],
        "chart_choice": context["analysis_plan"]["chart_choice"],
        "inference_policy": context["analysis_plan"]["inference_policy"],
        "assumptions": context["assumptions"],
        "database": context.get("database") or {},
        "quality_overview": context.get("quality_overview", {}),
    }


def _field_value(name, schema, catalog, artifact_values, context):
    if name in context.get("artifact_names", set()) and name not in artifact_values:
        return None, False
    types = schema.get("type") if isinstance(schema, dict) else None
    type_list = types if isinstance(types, list) else [types]
    if name in artifact_values and (not type_list or any(kind in {None, "string", "file", "table"} for kind in type_list)):
        return artifact_values[name], True
    key = re.sub(r"[^a-z0-9]", "", name.casefold())
    aliases = {
        "inputid": "case_id", "runstatus": "status", "cleaneddata": "cleaned_table",
        "cleanedfile": "cleaned_table", "cleanedfiles": "cleaned_tables",
        "cleanedcsv": "cleaned_table", "report": "quality_report",
        "qualityreport": "quality_report", "qualityreportpath": "quality_report",
        "rulesfile": "rules", "changes": "change_records", "changelog": "change_records",
        "warnings": "uncertainty", "errors": "unresolved", "log": "logs",
        "workorder": "workorder_checklist", "cross_table": "cross_table_alignment",
        "chart": "chart_choice", "plot": "chart_choice", "outputs": "cleaned_tables",
    }
    source_key = name if name in catalog else aliases.get(key, key if key in catalog else None)
    if source_key in catalog:
        value = catalog[source_key]
    elif name in artifact_values:
        value = artifact_values[name]
    else:
        return None, False
    # Object/array contracts receive evidence itself rather than a path string.
    if isinstance(schema, dict) and schema.get("type") == "object":
        object_values = {
            "quality_report": context["quality"], "summary": context["quality"]["summary"],
            "statistical_assumptions": context["analysis_plan"]["statistical_assumptions"],
            "chart_choice": context["analysis_plan"]["chart_choice"],
            "cross_table_alignment": context["alignment"], "rules": context["rules_bundle"],
        }
        value = object_values.get(source_key, value)
    elif isinstance(schema, dict) and schema.get("type") == "array":
        array_values = {
            "change_records": context["changes"], "issues": context["issues"],
            "duplicates": context["duplicates"], "unresolved": context["unresolved"],
            "workorder_checklist": context["checklist"], "sources": context["sources"],
            "audit": catalog["audit"], "cleaned_table": catalog["cleaned_tables"],
        }
        value = array_values.get(source_key, value)
    return coerce_value(value, schema), True


def build_result(plan, catalog, context):
    missing, checks = [], []
    contracted = {}
    for name, schema in plan["fields"].items():
        value, found = _field_value(name, schema, catalog, context["artifact_values"], context)
        if not found:
            missing.append(name)
        contracted[name] = value
        checks.append({
            "field": name, "mapped": found, "value_is_null": value is None,
            "expected_type": schema.get("type") if isinstance(schema, dict) else None,
            "type_matches": type_matches(value, schema),
        })
    result = dict(catalog)
    result.update(contracted)
    result["case_id"] = context["case_id"]
    result["status"] = context["status"]
    result["summary"] = context["quality"]["summary"]
    result["unresolved"] = context["unresolved"]
    result["uncertainty"] = [item.get("reason", json.dumps(item, ensure_ascii=False)) for item in context["unresolved"]]
    return result, missing, checks


def write_code_and_reproduce(output: Path, work: Path, args, case_path: Path, task_path: Path, input_dir: Path):
    code_dir = output / "code"
    code_dir.mkdir(parents=True, exist_ok=True)
    for source in Path(__file__).parent.glob("*.py"):
        _copy_bytes(source, code_dir / source.name)
    command = [sys.executable, str(code_dir / "autopilot.py"), "--case", str(case_path),
               "--task", str(task_path), "--input-dir", str(input_dir),
               "--work", str(work), "--output", str(output)]
    if args.rules:
        command.extend(["--rules", str(args.rules)])
    verify = [sys.executable, str(code_dir / "verify_report.py"), "--output", str(output)]
    (output / "reproduce.txt").write_text(
        "# Reproduce from the saved code; relocate input paths only when needed\n" +
        shlex.join(command) + "\n" + shlex.join(verify) + "\n", encoding="utf-8",
    )


SQL_TYPES = {"numeric": "NUMERIC", "number": "NUMERIC", "integer": "NUMERIC", "int": "NUMERIC",
             "float": "NUMERIC", "decimal": "NUMERIC", "date": "TEXT", "datetime": "TEXT"}


def write_database_artifacts(results, output: Path):
    """Field catalog, DDL and a SQLite copy derived from the cleaned tables.

    The cleaned CSV files remain authoritative; NUMERIC affinity lets SQLite
    store lossless numbers while preserving text such as ND or <0.1 as text.
    """
    import sqlite3
    catalog, schema = [], ["-- Derived from cleaned tables; cleaned CSV files remain the authoritative result."]
    connection = sqlite3.connect(output / "cleaned.sqlite")
    try:
        connection.execute('DROP TABLE IF EXISTS "tables"')
        connection.execute('CREATE TABLE "tables" (name TEXT PRIMARY KEY, source_path TEXT, snapshot TEXT, sha256 TEXT, rows_clean INTEGER)')
        for result in results:
            report = result["report"]
            table_name = Path(report["cleaned_table"]).stem
            connection.execute('DROP TABLE IF EXISTS "' + table_name + '"')
            columns = []
            for column in result["headers"]:
                spec = result["config"].get("fields", {}).get(column, {})
                dtype = str(spec.get("dtype", "text")).casefold()
                sql_type = SQL_TYPES.get(dtype, "TEXT")
                columns.append(f'"{column}" {sql_type}')
                catalog.append({
                    "table": table_name, "column": column, "logical_type": dtype, "sql_type": sql_type,
                    "unit": spec.get("target_unit") or spec.get("unit"), "is_key": column in result["keys"],
                    "rule_sources": spec.get("_sources", []), "inferred": bool(spec.get("_inferred")),
                })
            schema.append(f'CREATE TABLE "{table_name}" (' + ", ".join(columns) + ");")
            connection.execute('CREATE TABLE "' + table_name + '" (' + ", ".join(columns) + ")")
            placeholders = ", ".join("?" for _ in result["headers"])
            connection.executemany(
                f'INSERT INTO "{table_name}" VALUES ({placeholders})',
                [[result["rows"][index][column] for column in result["headers"]] for index in sorted(result["retained"])],
            )
            connection.execute('INSERT INTO "tables" VALUES (?, ?, ?, ?, ?)',
                               (table_name, report["source_path"], report["snapshot"], report["sha256"], report["rows_clean"]))
        connection.commit()
    finally:
        connection.close()
    (output / "schema.sql").write_text("\n".join(schema) + "\n", encoding="utf-8")
    clean.write_csv(output / "field_catalog.csv", list(catalog[0]) if catalog else ["table", "column"],
                    [[clean.cell_text(item.get(key, "")) if not isinstance(item.get(key), list) else ";".join(item[key])
                      for key in (catalog[0] if catalog else {"table": "", "column": ""})] for item in catalog])
    return {"sqlite": "cleaned.sqlite", "schema": "schema.sql", "field_catalog": "field_catalog.csv", "tables": len(results)}


def write_artifact_manifest(output: Path, plan, artifact_values, case_id: str):
    excluded = {Path("artifact_manifest.json"), Path("verification.json")}
    for artifact in plan["artifacts"]:
        if artifact["kind"] in {"verification", "manifest"} and artifact["name"] in artifact_values:
            excluded.add(Path(artifact_values[artifact["name"]]))
    manifest_files = []
    for path in sorted(output.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(output)
        if relative in excluded:
            continue
        raw = path.read_bytes()
        manifest_files.append({"path": relative.as_posix(), "sha256": clean.sha256_bytes(raw), "bytes": len(raw)})
    clean.write_json(output / "artifact_manifest.json", {"case_id": case_id, "files": manifest_files})
    for artifact in plan["artifacts"]:
        if artifact["kind"] == "manifest" and artifact["name"] in artifact_values:
            _copy_bytes(output / "artifact_manifest.json", output / artifact_values[artifact["name"]])


def run(args):
    case_path = Path(args.case).resolve()
    input_dir = Path(args.input_dir).resolve() if args.input_dir else case_path.parent
    output, work = Path(args.output).resolve(), Path(args.work).resolve()
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    case = read_structured(case_path) if case_path.exists() else {}
    if not isinstance(case, dict):
        raise ValueError("case.json must contain an object")
    case_id = str(case.get("case_id") or case.get("caseId") or case.get("id") or case_path.stem)
    clean.write_json(output / "result.json", {"case_id": case_id, "status": "partial", "uncertainty": ["Pipeline is still running; this is an early checkpoint"]})
    if args.task:
        task_path = Path(args.task).resolve()
    else:
        candidates = [input_dir / "task.md", case_path.parent / "task.md", Path.cwd() / "task.md", Path("/app/task.md")]
        task_path = next((path for path in candidates if path.exists()), input_dir / "task.md")
    task_text = task_path.read_text(encoding="utf-8-sig") if task_path.exists() else ""
    contract_raw, contract_source = get_contract(case, task_text)
    plan = normalize_contract(contract_raw, contract_source)
    contract_errors = validate_artifact_plan(plan, output)
    discovered = discover_inputs(case, input_dir, exclude_dirs=(output, work))
    names = unique_table_names(discovered["tables"], input_dir)
    clean.write_json(output / "preflight.json", {
        "case_id": case_id, "contract_source": contract_source,
        "contract_fields": list(plan["fields"]), "contract_artifacts": plan["artifacts"],
        "tables": [{"path": str(item["path"]), "role": item["role"]} for item in discovered["tables"]],
        "rule_files": [{"path": str(item["path"]), "role": item["role"]} for item in discovered["rules"]],
        "table_names": [{"safe_name": safe, "display_name": display} for safe, display in names],
        "contract_errors": contract_errors,
    })
    documents, override, rule_sources, unresolved = load_documents(discovered, input_dir, args.rules)
    unresolved = contract_errors + unresolved
    rules = clean.compile_rules(case, documents, override)
    if not rules.get("workorder"):
        rules["workorder"] = extract_workorder(task_text)
    if not rules["fields"]:
        unresolved.append({"reason": "No machine-readable field rules were compiled; inspect rule_evidence.json and provide an explicit override if available"})
    sources = []
    for path, kind in [(case_path, "case"), (task_path, "task")]:
        if path.exists():
            sources.append(file_source(path, kind))
    sources.extend(rule_sources)
    for item in discovered["tables"]:
        if item["path"].exists():
            sources.append(file_source(item["path"], "input"))
    results = []
    for item, (safe_name, display_name) in zip(discovered["tables"], names):
        path = item["path"]
        if not path.exists():
            unresolved.append({"table": str(path), "reason": "Input table does not exist"})
            continue
        try:
            table = clean.read_table(path)
            table["name"] = display_name
            config = clean.table_config(rules, path.name)
            results.append(clean.process_table(table, config, output, safe_name))
        except (OSError, UnicodeError, ValueError, csv.Error, json.JSONDecodeError, InvalidOperation) as exc:
            unresolved.append({"table": str(path), "reason": f"Table reading/processing failed: {exc}"})
    changes = [change for result in results for change in result["changes"]]
    issues = [issue for result in results for issue in result["issues"]]
    duplicates = [group for result in results for group in result["duplicates"]]
    unresolved.extend(item for result in results for item in result["unresolved"])
    alignments, conflicts = clean.align_tables(results)
    for conflict in conflicts:
        unresolved.append({"reason": "Cross-table same-entity conflict requires review", "conflict": conflict})
    chart_records, chart_unresolved = charts.generate_charts(rules.get("chart"), results, output)
    unresolved.extend(chart_unresolved)
    # Contract chart descriptors can carry the explicit chart configuration.
    if not chart_records:
        chart_configs = [artifact["schema"] for artifact in plan["artifacts"] if artifact["kind"] == "chart" and artifact["schema"].get("x") and artifact["schema"].get("y")]
        if chart_configs:
            chart_records, chart_unresolved = charts.generate_charts(chart_configs, results, output)
            unresolved.extend(chart_unresolved)
    clean.write_json(output / "chart_records.json", chart_records)
    # A workorder step that asks for a chart selects charts from the cleaned
    # table structure; the rationale is recorded with every generated chart.
    if not any(item.get("status") == "generated" for item in chart_records) and charts.workorder_requests_chart(rules):
        inferred_configs = charts.infer_chart_configs(rules, results)
        if inferred_configs:
            chart_records, chart_unresolved = charts.generate_charts(inferred_configs, results, output)
            unresolved.extend(chart_unresolved)
            clean.write_json(output / "chart_records.json", chart_records)
    assumptions = [item for result in results for item in result["assumptions"]]
    database = write_database_artifacts(results, output) if results else None
    checklist = clean.evaluate_workorder(rules, results, unresolved, chart_records)
    for step in checklist:
        if step["status"] != "done":
            unresolved.append({"reason": f"Workorder step {step['step']} is {step['status']}", "requirement": step["requirement"]})
    nonempty = any(result["report"]["rows_raw"] > 0 for result in results)
    status = "failed" if not nonempty else ("partial" if unresolved else "ok")
    reports = [result["report"] for result in results]
    quality = clean.build_quality(case_id, status, reports, unresolved, checklist, conflicts)
    quality["summary"]["raw_tables"] = len(discovered["tables"])
    quality["summary"]["processed_tables"] = len(results)
    alignment = {"alignments": alignments, "conflicts": conflicts, "note": "Conflicts are flagged, never averaged or imputed."}
    rules_bundle = {"pipeline_version": PIPELINE_VERSION, "rules": rules}
    analysis_plan = {
        "inference_policy": {
            "policy": "evidence_based_with_recorded_assumptions",
            "rule": "Execute every transformation that has evidence (dictionary, workorder, dimensional analysis, value-derived dtype) and record it under assumptions; leave partial only what no evidence supports.",
            "recorded_assumptions": len(assumptions),
        },
        "statistical_assumptions": {
            "population_inference": "not_performed",
            "reason": "Aggregate transcription cleaning only; no population estimates or hypothesis tests.",
            "missing_policy": "mark_only_no_imputation",
        },
        "chart_choice": {
            "status": "generated" if any(item.get("status") == "generated" for item in chart_records) else ("partial" if chart_records else "not_requested"),
            "records": chart_records,
            "reason": "Charts use retained cleaned values only when explicitly configured; no aggregation is inferred.",
        },
    }
    clean.write_json(output / "rules.json", rules_bundle)
    clean.write_json(output / "rule_evidence.json", rules.get("evidence", []))
    clean.write_jsonl(output / "change_records.jsonl", changes)
    clean.write_jsonl(output / "issues.jsonl", issues)
    clean.write_json(output / "duplicates.json", duplicates)
    clean.write_json(output / "cross_table_alignment.json", alignment)
    clean.write_json(output / "workorder_checklist.json", checklist)
    clean.write_json(output / "analysis_plan.json", analysis_plan)
    clean.write_json(output / "quality_report.json", quality)
    (output / "quality_report.md").write_text(clean.render_quality_markdown(quality), encoding="utf-8")
    (output / "logs").mkdir(exist_ok=True)
    run_record = {
        "pipeline_version": PIPELINE_VERSION, "case_id": case_id, "status": status,
        "python": platform.python_version(), "platform": platform.platform(),
        "random_seed": "not_used_deterministic_pipeline", "rules_documents": rules["document_names"],
        "summary": quality["summary"],
    }
    clean.write_json(work / "run.json", run_record)
    clean.write_json(output / "logs" / "run.json", run_record)
    (output / "logs" / "run.log").write_text(
        f"case_id={case_id}\nstatus={status}\ntables={len(results)}\nchanges={len(changes)}\nunresolved={len(unresolved)}\n",
        encoding="utf-8",
    )
    write_code_and_reproduce(output, work, args, case_path, task_path, input_dir)
    context = {
        "case_id": case_id, "status": status, "results": results, "quality": quality,
        "rules_bundle": rules_bundle, "changes": changes, "issues": issues,
        "duplicates": duplicates, "alignment": alignment, "checklist": checklist,
        "sources": sources, "unresolved": unresolved, "chart_records": chart_records,
        "analysis_plan": analysis_plan, "assumptions": assumptions, "database": database,
    }
    artifact_values, artifact_unresolved = materialize_artifacts(plan, results, output, context)
    unresolved.extend(artifact_unresolved)
    context["artifact_values"] = artifact_values
    context["artifact_names"] = {artifact["name"] for artifact in plan["artifacts"]}
    catalog = _catalog(context)
    result, missing, field_checks = build_result(plan, catalog, context)
    for name in missing:
        unresolved.append({"reason": f"output_contract field has no evidence-backed mapping; null retained: {name}"})
    for check in field_checks:
        if check["mapped"] and not check["type_matches"]:
            unresolved.append({"field": check["field"],
                               "reason": f"output_contract field type mismatch: expected {check['expected_type']}"})
    # Remove duplicate reports of the same preflight/materialization error while
    # preserving the first occurrence and its evidence order.
    unique_unresolved, seen_unresolved = [], set()
    for item in unresolved:
        identity = json.dumps(item, ensure_ascii=False, sort_keys=True, default=clean.json_default)
        if identity not in seen_unresolved:
            seen_unresolved.add(identity)
            unique_unresolved.append(item)
    unresolved[:] = unique_unresolved
    status = "failed" if not nonempty else ("partial" if unresolved else "ok")
    context["status"] = status
    quality["status"] = status
    quality["unresolved"] = unresolved
    result["status"] = status
    result["unresolved"] = unresolved
    result["uncertainty"] = [item.get("reason", json.dumps(item, ensure_ascii=False)) for item in unresolved]
    quality["assumptions"] = assumptions
    overview = charts.quality_overview(quality, output)
    clean.write_json(output / "quality_overview.json", overview)
    context["quality_overview"] = overview
    result["quality_overview"] = overview
    run_record["status"] = status
    # Finalize status-dependent artifacts only after all contract mappings and
    # type checks have contributed their limitations.
    clean.write_json(output / "quality_report.json", quality)
    (output / "quality_report.md").write_text(clean.render_quality_markdown(quality), encoding="utf-8")
    clean.write_json(work / "run.json", run_record)
    clean.write_json(output / "logs" / "run.json", run_record)
    (output / "logs" / "run.log").write_text(
        f"case_id={case_id}\nstatus={status}\ntables={len(results)}\nchanges={len(changes)}\nunresolved={len(unresolved)}\n",
        encoding="utf-8",
    )
    for kind in ("quality_report", "unresolved", "summary", "logs"):
        materialize_artifacts(plan, results, output, context, only_kind=kind)
    clean.write_json(output / "result.json", result)
    for artifact in plan["artifacts"]:
        if artifact["kind"] == "result" and artifact["name"] in artifact_values:
            clean.write_json(output / artifact_values[artifact["name"]], result)
    artifact_checks = []
    for artifact in plan["artifacts"]:
        relative = artifact_values.get(artifact["name"])
        exists = bool(relative and (output / relative).exists())
        artifact_checks.append({"name": artifact["name"], "kind": artifact["kind"], "path": relative, "exists": exists, "table_selector": artifact.get("table")})
    clean.write_json(output / "contract_validation.json", {
        "contract_source": contract_source, "required_fields": list(plan["fields"]),
        "unmapped_fields": missing, "field_checks": field_checks, "artifacts": artifact_checks,
    })
    write_artifact_manifest(output, plan, artifact_values, case_id)
    from verify_report import verify_output
    verification = verify_output(output)
    if verification["status"] != "passed":
        failed_names = [item["check"] for item in verification["checks"] if not item["ok"]]
        unresolved.append({"reason": "Independent verification failed; delivery status downgraded",
                           "checks": failed_names[:10]})
        status = "failed" if not nonempty else "partial"
        context["status"] = status
        quality["status"] = status
        quality["unresolved"] = unresolved
        result["status"] = status
        result["unresolved"] = unresolved
        result["uncertainty"] = [item.get("reason", json.dumps(item, ensure_ascii=False)) for item in unresolved]
        run_record["status"] = status
        clean.write_json(output / "quality_report.json", quality)
        (output / "quality_report.md").write_text(clean.render_quality_markdown(quality), encoding="utf-8")
        clean.write_json(work / "run.json", run_record)
        clean.write_json(output / "logs" / "run.json", run_record)
        (output / "logs" / "run.log").write_text(
            f"case_id={case_id}\nstatus={status}\ntables={len(results)}\nchanges={len(changes)}\nunresolved={len(unresolved)}\n",
            encoding="utf-8",
        )
        for kind in ("quality_report", "unresolved", "summary", "logs"):
            materialize_artifacts(plan, results, output, context, only_kind=kind)
        clean.write_json(output / "result.json", result)
        for artifact in plan["artifacts"]:
            if artifact["kind"] == "result" and artifact["name"] in artifact_values:
                clean.write_json(output / artifact_values[artifact["name"]], result)
        # Rehash every status-dependent artifact before the final verification.
        write_artifact_manifest(output, plan, artifact_values, case_id)
        verification = verify_output(output)
    for artifact in plan["artifacts"]:
        if artifact["kind"] == "verification" and artifact["name"] in artifact_values:
            _copy_bytes(output / "verification.json", output / artifact_values[artifact["name"]])
    # Persist the same independent-mode verification in both canonical and
    # contract-bound copies; a subsequent standalone run is byte-stable.
    verification = verify_output(output, check_contract_verification=True)
    for artifact in plan["artifacts"]:
        if artifact["kind"] == "verification" and artifact["name"] in artifact_values:
            _copy_bytes(output / "verification.json", output / artifact_values[artifact["name"]])
    print(json.dumps({"case_id": case_id, "status": status, "verification": verification["status"],
                      "checks_total": verification["checks_total"], "checks_failed": verification["checks_failed"],
                      "contract_fields": len(plan["fields"]), "contract_artifacts": len(plan["artifacts"])} , ensure_ascii=False, indent=2))
    if verification["status"] != "passed":
        return 1
    return 2 if status == "failed" else 0


def main(argv=None):
    utf8_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--task", default=None)
    parser.add_argument("--input-dir", default=None)
    parser.add_argument("--rules", default=None, help="Optional explicit rule override")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--output", default="/app/output")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        try:
            output = Path(args.output).resolve()
            output.mkdir(parents=True, exist_ok=True)
            result_path = output / "result.json"
            result = json.loads(result_path.read_text(encoding="utf-8-sig")) if result_path.exists() else {}
            result["case_id"] = result.get("case_id") or Path(args.case).stem
            result["status"] = "failed"
            unresolved = result.get("unresolved", [])
            unresolved.append({"reason": "Pipeline software/runtime error", "error": f"{type(exc).__name__}: {exc}"})
            result["unresolved"] = unresolved
            result["uncertainty"] = [item.get("reason", str(item)) for item in unresolved]
            clean.write_json(result_path, result)
        except Exception as checkpoint_exc:
            print(f"CHECKPOINT_ERROR: {type(checkpoint_exc).__name__}: {checkpoint_exc}", file=sys.stderr)
        print(f"PIPELINE_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
