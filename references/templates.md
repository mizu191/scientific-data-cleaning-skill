# 输出结构与证据模板

正式案例的 `output_contract` 优先。以下结构用于无显式契约时的默认证据包；示例值只说明类型，不是正式案例结果。

## 1. `result.json`

```json
{
  "case_id": "<实际 case_id>",
  "status": "ok | partial | failed",
  "summary": {
    "raw_tables": 1,
    "processed_tables": 1,
    "raw_rows": 8,
    "cleaned_rows": 7,
    "raw_cols": 4,
    "cleaned_cols": 4,
    "changed_cells": 5,
    "converted_cells": 9,
    "missing_cells": 1,
    "outlier_cells": 1,
    "duplicate_groups": 1,
    "dropped_duplicate_rows": 1,
    "cross_table_conflicts": 0
  },
  "cleaned_table": "cleaned/raw.csv",
  "cleaned_tables": ["cleaned/raw.csv"],
  "quality_report": "quality_report.json",
  "quality_report_md": "quality_report.md",
  "rules": "rules.json",
  "rule_evidence": "rule_evidence.json",
  "change_records": "change_records.jsonl",
  "issues": "issues.jsonl",
  "duplicates": "duplicates.json",
  "audit": ["audit/raw.cell_audit.csv"],
  "cross_table_alignment": "cross_table_alignment.json",
  "workorder_checklist": [],
  "sources": [{"path": "<实际输入>", "kind": "input", "sha256": "<SHA-256>", "bytes": 0}],
  "uncertainty": [],
  "unresolved": [],
  "logs": "logs/run.log",
  "runtime": "logs/run.json",
  "reproduce": "reproduce.txt",
  "manifest": "artifact_manifest.json",
  "verification": "verification.json",
  "code": "code/autopilot.py",
  "statistical_assumptions": {
    "population_inference": "not_performed",
    "reason": "Aggregate transcription cleaning only; no population estimates or hypothesis tests.",
    "missing_policy": "mark_only_no_imputation"
  },
  "chart_choice": {
    "status": "not_requested",
    "records": [],
    "reason": "Charts use retained cleaned values only when explicitly configured; no aggregation is inferred."
  }
}
```

契约存在时，其原字段名和类型优先。含 `value` 文件路径的字段保存契约路径，例如：

```json
{
  "cleaned_table": "deliverables/final.csv",
  "quality_report": "deliverables/report.json",
  "verification": "deliverables/verification.json"
}
```

规范产物仍保留，便于独立复核。无法确定的契约字段写 `null` 并列入未决项，不编造值。

## 2. `quality_report.json`

```json
{
  "case_id": "<实际 case_id>",
  "status": "ok",
  "summary": {"raw_tables": 1, "cleaned_rows": 7},
  "tables": [{
    "table": "raw.csv",
    "source_path": "<实际输入路径>",
    "snapshot": "snapshots/raw.csv",
    "sha256": "<SHA-256>",
    "encoding": "utf-8",
    "delimiter": ",",
    "source_format": "delimited",
    "rows_raw": 8,
    "rows_clean": 7,
    "columns_raw": 4,
    "columns_clean": 4,
    "changed_cells": 5,
    "converted_cells": 9,
    "missing_cells": 1,
    "outlier_cells": 1,
    "duplicate_groups": 1,
    "dropped_duplicate_rows": 1,
    "cleaned_table": "cleaned/raw.csv",
    "cell_audit": "audit/raw.cell_audit.csv",
    "row_map": "audit/raw.row_map.csv",
    "primary_key": ["sample_id"],
    "duplicate_policy": "drop",
    "fields": [{
      "field": "conc",
      "missing_raw": 1,
      "missing_clean": 0,
      "not_detected": 1,
      "below_lod": 1,
      "true_zero": 1,
      "outliers": 1,
      "unparsable": 0,
      "out_of_dictionary": 0,
      "unknown_unit": 0,
      "changed_cells": 1,
      "unchanged_cells": 6,
      "converted_cells": 6,
      "duplicate_groups": 0,
      "rows_clean": 7,
      "missing_rate": 0.0
    }]
  }],
  "unresolved": [],
  "workorder_checklist": [],
  "cross_table_conflicts": []
}
```

## 3. `change_records.jsonl`

每行一个实际变更，同一单元格可有多条连续记录：

```json
{"table":"raw.csv","row":7,"field":"unit","raw_value":"Ã‚Âµg/mL","new_value":"µg/mL","action":"repair_encoding","rule_id":"enc-mojibake","source":"raw snapshot + reversible round-trip"}
{"table":"raw.csv","row":7,"field":"unit","raw_value":"µg/mL","new_value":"μg/mL","action":"normalize_unit","rule_id":"unit-alias","source":"dictionary target_unit"}
```

第一条原值必须等于快照原值；后一条原值必须等于前一条新值；最后一条新值必须等于审计终值。重复行删除使用 `field=__row__`、`new_value=null`，并保存整行原值。

## 4. `contract_validation.json`

```json
{
  "contract_source": "case.output_contract",
  "required_fields": ["case_id", "cleaned_table"],
  "unmapped_fields": [],
  "field_checks": [{
    "field": "cleaned_table",
    "mapped": true,
    "value_is_null": false,
    "expected_type": "string",
    "type_matches": true
  }],
  "artifacts": [{
    "name": "cleaned_table",
    "kind": "cleaned_table",
    "path": "deliverables/final.csv",
    "exists": true,
    "table_selector": null
  }]
}
```

## 5. `artifact_manifest.json` 与 `verification.json`

清单逐项记录 `path/sha256/bytes`。验证结果包含：

```json
{
  "case_id": "<实际 case_id>",
  "status": "passed | failed",
  "checks_total": 0,
  "checks_failed": 0,
  "checks": [{"check": "<检查项>", "ok": true, "detail": ""}]
}
```

验证状态是机械一致性结论，与科学处理状态 `ok/partial/failed` 分开。`partial` 可以拥有 `verification.status=passed`，表示限制已如实披露且所有产物一致；它不等于科学任务全部完成。

## 6. 状态与未决项

- `ok`：字段规则覆盖（含已记录的类型推断）、契约映射、图表请求和工单均完成，无未决项。
- `partial`：存在无法换算的单位、非法数值、未授权重复、跨表冲突、未知契约、无法生成的产物或未完成工单。字典未描述的列、量纲分析可解的单位对、工单授权的去重和数值哨兵不再构成未决项，而是记录在 `assumptions` 中。
- `failed`：没有任何可处理的非空表，或运行/权限/依赖失败。

`unresolved` 每项至少包含 `reason`，并尽可能给出表、行、字段、原值、规则来源和限制；`uncertainty` 是这些原因的可读列表。`assumptions` 每项包含 `table`、`field`（适用时）、`kind`（`inferred_dtype`、`inferred_missing_sentinel`、`inferred_duplicate_policy`、`builtin_unit_factor`）、`value` 和 `evidence`。

## 7. 数据库产物

`field_catalog.csv` 列：`table, column, logical_type, sql_type, unit, is_key, rule_sources, inferred`。`schema.sql` 为每张清洗表给出 `CREATE TABLE`；`cleaned.sqlite` 含相同表及 `tables` 元数据表（来源路径、快照、SHA-256、清洗行数）。数值列使用 SQLite `NUMERIC` 亲和性，可无损存储的数字存为数值，`ND`、`<0.1` 等保持文本。
