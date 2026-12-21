#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Explicit, non-inferential charts from retained cleaned values only."""
from __future__ import annotations

import csv
import re
from pathlib import Path

import clean
from contract import safe_artifact_path

CHART_WORDS = re.compile(r"图|chart|plot|visual|趋势|分布|柱状|散点", re.I)
TIME_WORDS = re.compile(r"time|date|day|week|month|year|时间|日期", re.I)
NUMERIC_DTYPES = {"numeric", "number", "integer", "int", "float", "decimal"}


def _workorder_text(rules):
    steps = rules.get("workorder") if isinstance(rules.get("workorder"), list) else []
    return " ".join(clean.cell_text(step.get("requirement", step.get("description", "")) if isinstance(step, dict) else step) for step in steps)


def workorder_requests_chart(rules):
    return bool(CHART_WORDS.search(_workorder_text(rules)))


def _field_dtype(result, column):
    return str(result["config"].get("fields", {}).get(column, {}).get("dtype", "")).casefold()


def infer_chart_configs(rules, results):
    """Choose charts from the workorder and the cleaned table structure.

    A trend request uses a datetime/time column against numeric fields; a
    distribution/comparison request uses the declared key (or first text
    column) against numeric fields. The rationale is recorded per chart.
    """
    if not workorder_requests_chart(rules):
        return []
    configs = []
    for result in results:
        headers = result["headers"]
        numeric = [column for column in headers if _field_dtype(result, column) in NUMERIC_DTYPES]
        if not numeric:
            continue
        time_column = next((column for column in headers
                            if _field_dtype(result, column) in {"date", "datetime"} or TIME_WORDS.search(column)), None)
        stem = Path(result["report"]["cleaned_table"]).stem
        if time_column and time_column not in numeric:
            for y_field in numeric[:3]:
                configs.append({"name": f"{stem}_{y_field}_trend", "table": result["name"], "x": time_column,
                                "y": y_field, "kind": "line",
                                "rationale": f"workorder requests a chart; time column {time_column!r} against numeric {y_field!r}; retained cleaned values only"})
            continue
        key_column = (result["keys"] or [None])[0] or next((column for column in headers if column not in numeric), None)
        if key_column:
            for y_field in numeric[:3]:
                configs.append({"name": f"{stem}_{y_field}_by_{key_column}", "table": result["name"], "x": key_column,
                                "y": y_field, "kind": "bar",
                                "rationale": f"workorder requests a chart; no time column, so key {key_column!r} against numeric {y_field!r}; retained cleaned values only"})
    return configs


def quality_overview(quality: dict, output: Path):
    """Default field-level issue chart; counts come from the final audit report."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        return {"name": "quality_overview", "status": "unavailable", "reason": f"matplotlib unavailable: {exc}"}
    labels, missing, outliers, unparsable = [], [], [], []
    for table in quality.get("tables", []):
        for field in table.get("fields", []):
            if field["missing_clean"] + field["outliers"] + field["unparsable"] == 0:
                continue
            labels.append(f"{table['table']}:{field['field']}")
            missing.append(field["missing_clean"])
            outliers.append(field["outliers"])
            unparsable.append(field["unparsable"])
    figure, axis = plt.subplots(figsize=(max(7.2, 0.5 * max(len(labels), 1)), 4.4), dpi=150)
    if labels:
        positions = range(len(labels))
        axis.bar(positions, missing, label="missing", color="#c0504d")
        axis.bar(positions, outliers, bottom=missing, label="outlier (flag_keep)", color="#e8a33d")
        axis.bar(positions, unparsable, bottom=[m + o for m, o in zip(missing, outliers)], label="unparsable", color="#8064a2")
        axis.set_xticks(list(positions))
        axis.set_xticklabels(labels, rotation=30, ha="right", fontsize=8)
        axis.legend(fontsize=8)
    else:
        axis.text(0.5, 0.5, "No field-level issues in retained rows", ha="center", va="center")
        axis.set_xticks([])
        axis.set_yticks([])
    axis.set_ylabel("cells (retained rows)")
    axis.set_title(f"Field-level data quality issues: {quality.get('case_id', '')}")
    figure.tight_layout()
    destination = output / "charts" / "quality_overview.png"
    destination.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(destination, bbox_inches="tight")
    plt.close(figure)
    return {"name": "quality_overview", "status": "generated", "path": "charts/quality_overview.png",
            "reason": "default overview of missing/outlier/unparsable counts per field from the final audit report"}


def _configs(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        if any(key in value for key in ("x", "x_field", "y", "y_field")):
            return [value]
        configs = []
        for name, item in value.items():
            if isinstance(item, dict):
                config = dict(item)
                config.setdefault("name", str(name))
                configs.append(config)
        return configs
    return []


def generate_charts(value, results, output: Path):
    records, unresolved = [], []
    configs = _configs(value)
    if not configs:
        return records, unresolved
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        return records, [{"reason": "Chart requested but matplotlib is unavailable", "error": str(exc)}]
    used_paths = set()
    for index, config in enumerate(configs, start=1):
        name = str(config.get("name") or f"chart_{index}")
        x_field = config.get("x") or config.get("x_field")
        y_field = config.get("y") or config.get("y_field")
        selector = config.get("table") or config.get("table_name")
        candidates = [result for result in results if not selector or result["name"] in {selector, f"{selector}.csv"} or result["path"].stem == selector]
        if len(candidates) != 1:
            unresolved.append({"chart": name, "reason": "Chart table selector is absent, ambiguous, or unmatched"})
            records.append({"name": name, "status": "partial", "reason": "table_selection"})
            continue
        result = candidates[0]
        if not x_field or not y_field or x_field not in result["headers"] or y_field not in result["headers"]:
            unresolved.append({"chart": name, "reason": "Chart requires explicit existing x and y fields"})
            records.append({"name": name, "status": "partial", "reason": "field_selection"})
            continue
        points, skipped = [], 0
        for row_index in sorted(result["retained"]):
            row = result["rows"][row_index]
            y_value, y_status = clean.parse_number(row[y_field])
            if y_status != "ok":
                skipped += 1
                continue
            x_value, x_status = clean.parse_number(row[x_field])
            x = x_value if x_status == "ok" else row[x_field]
            points.append((x, y_value))
        if not points:
            unresolved.append({"chart": name, "reason": "No plottable retained numeric y values"})
            records.append({"name": name, "status": "partial", "reason": "no_numeric_values"})
            continue
        kind = str(config.get("kind") or config.get("chart_type") or "").casefold()
        numeric_x = all(hasattr(point[0], "as_tuple") for point in points)
        if not kind:
            kind = "scatter" if numeric_x else "bar"
        if kind not in {"bar", "line", "scatter"}:
            unresolved.append({"chart": name, "reason": f"Unsupported chart kind: {kind}"})
            records.append({"name": name, "status": "partial", "reason": "unsupported_kind"})
            continue
        reference = config.get("output") or config.get("path") or config.get("value") or f"charts/{name}.png"
        try:
            destination, relative = safe_artifact_path(output, str(reference))
        except ValueError as exc:
            unresolved.append({"chart": name, "reason": str(exc)})
            records.append({"name": name, "status": "partial", "reason": "unsafe_path"})
            continue
        if destination.suffix.lower() != ".png":
            destination = destination.with_suffix(".png")
            relative = destination.relative_to(output).as_posix()
        data_destination = destination.with_suffix(".data.csv")
        internal_paths = set()
        for item in results:
            report = item["report"]
            for key in ("cleaned_table", "cell_audit", "row_map", "snapshot"):
                internal_paths.add((output / report[key]).resolve())
            internal_paths.add((output / "duplicates" / f"{Path(report['cleaned_table']).stem}.dropped.csv").resolve())
        if destination.resolve() in internal_paths or data_destination.resolve() in internal_paths:
            unresolved.append({"chart": name, "reason": "Chart output or sidecar would overwrite internal evidence"})
            records.append({"name": name, "status": "partial", "reason": "internal_evidence_collision"})
            continue
        canonical = relative.casefold()
        if canonical in used_paths:
            unresolved.append({"chart": name, "reason": f"Chart output path is reused: {relative}"})
            records.append({"name": name, "status": "partial", "reason": "duplicate_output_path"})
            continue
        used_paths.add(canonical)
        destination.parent.mkdir(parents=True, exist_ok=True)
        figure, axis = plt.subplots(figsize=(7.2, 4.4), dpi=150)
        x_values = [float(point[0]) if hasattr(point[0], "as_tuple") else point[0] for point in points]
        y_values = [float(point[1]) for point in points]
        if kind == "bar":
            axis.bar([str(value) for value in x_values], y_values)
        elif kind == "line":
            axis.plot(x_values, y_values, marker="o")
        else:
            axis.scatter(x_values, y_values)
        axis.set_xlabel(str(config.get("x_label") or x_field))
        axis.set_ylabel(str(config.get("y_label") or y_field))
        axis.set_title(str(config.get("title") or f"{y_field} by {x_field}"))
        axis.grid(axis="y", alpha=0.2)
        figure.tight_layout()
        figure.savefig(destination, bbox_inches="tight")
        plt.close(figure)
        # Derive the sidecar from the already validated image destination;
        # an untrusted chart name is never used as a filesystem component.
        data_destination = destination.with_suffix(".data.csv")
        data_rel = data_destination.relative_to(output).as_posix()
        data_destination.parent.mkdir(parents=True, exist_ok=True)
        with data_destination.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow([x_field, y_field])
            writer.writerows([[clean.decimal_text(point[0]) if hasattr(point[0], "as_tuple") else point[0], clean.decimal_text(point[1])] for point in points])
        records.append({
            "name": name, "status": "generated", "table": result["name"], "kind": kind,
            "x": x_field, "y": y_field, "path": relative, "data": data_rel,
            "points": len(points), "skipped_non_numeric": skipped,
            "selection_reason": config.get("rationale") or "explicit chart configuration; no aggregation or population inference",
        })
    return records, unresolved
