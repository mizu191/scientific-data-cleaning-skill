# 输出模板与字段定义

正式案例的 `output_contract` 优先。以下是 `contract_source=default` 时由 `run_case.py` 生成的结构；所有路径均相对于案例输出目录。

## 1. `result.json`

```json
{
  "case_id": "<实际 case_id>",
  "status": "ok | partial | failed",
  "contract_source": "default | case.output_contract | task.md",
  "summary": {
    "raw_tables": 1,
    "processed_tables": 1,
    "raw_rows": 0,
    "cleaned_rows": 0,
    "raw_cols": 0,
    "cleaned_cols": 0,
    "changed_cells": 0,
    "converted_cells": 0,
    "missing_cells": 0,
    "outlier_cells": 0,
    "duplicate_groups": 0,
    "dropped_duplicate_rows": 0,
    "cross_table_conflicts": 0
  },
  "cleaned_table": "cleaned/table.csv",
  "cleaned_tables": ["cleaned/table.csv"],
  "quality_report": "quality_report.json",
  "quality_report_md": "quality_report.md",
  "rules": "rules.json",
  "change_records": "change_records.jsonl",
  "issues": "issues.jsonl",
  "duplicates": "duplicates.json",
  "cross_table_alignment": "cross_table_alignment.json",
  "workorder_checklist": [],
  "sources": [{"path": "<实际输入>", "sha256": "<SHA-256>", "kind": "input"}],
  "uncertainty": [],
  "unresolved": [],
  "logs": "logs/run.log",
  "runtime": "logs/run.json",
  "code": "code/run_case.py",
  "reproduce": "reproduce.txt",
  "statistical_assumptions": {
    "population_inference": "not_performed",
    "reason": "Aggregate transcription cleaning only; no population statistics or hypothesis tests."
  },
  "chart_choice": {
    "status": "not_generated_by_pipeline",
    "reason": "Generate only when requested, from the cleaned table and stated analytical goal."
  }
}
```

单表时 `cleaned_table` 为字符串，多表时为数组；`cleaned_tables` 始终为数组。若契约给出同义字段，使用契约原名。无法确定的契约字段为 `null` 并明确列入未决项。

## 2. `quality_report.json`

```json
{
  "case_id": "<实际 case_id>",
  "status": "ok",
  "summary": {"raw_tables": 1, "cleaned_rows": 0},
  "tables": [{
    "table": "raw.csv",
    "snapshot": "snapshots/raw_<hash>.csv",
    "sha256": "<SHA-256>",
    "encoding": "utf-8",
    "delimiter": ",",
    "rows_raw": 10,
    "rows_clean": 9,
    "columns_raw": 4,
    "columns_clean": 4,
    "changed_cells": 3,
    "converted_cells": 2,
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
      "missing_rate": 0.0,
      "not_detected": 1,
      "below_lod": 1,
      "true_zero": 1,
      "outliers": 1,
      "unparsable": 0,
      "out_of_dictionary": 0,
      "unknown_unit": 0,
      "changed_cells": 1,
      "unchanged_cells": 8,
      "converted_cells": 1,
      "duplicate_groups": 0,
      "rows_clean": 9
    }]
  }],
  "unresolved": [],
  "workorder_checklist": []
}
```

具体计数定义见 `protocol.md` 第 7 节。示例数字只说明结构，不是正式案例结果。

## 3. `change_records.jsonl`

每行一个实际改动：

```json
{"table":"raw.csv","row":3,"field":"conc","raw_value":"1.5","new_value":"1500","action":"convert_unit","rule_id":"unit-convert","source":"dictionary g/L->mg/L factor=1000"}
```

`raw_value == new_value` 的记录不会由 `add_change` 写入；单位字段本身的别名变化另有记录。异常保留、未检测和低于检出限属于状态/问题证据，不伪装成数值改动。删除重复行的记录以 `field=__row__`、`action=drop_duplicate` 保存整行原值和 `new_value=null`。

## 4. 逐格审计 `audit/*.cell_audit.csv`

```text
table,source_row,source_column,column,raw_value,cleaned_value,retained,status,rule_ids
raw.csv,1,conc,conc,1.5,1.5,true,,unit-convert
raw.csv,2,conc,conc,-999,,false,missing,missing-sentinel
```

- `source_column` 保留快照中的原始表头；`column` 是显式映射后的输出表头。
- `retained=false` 表示该行按已授权的重复策略删除。
- `status` 和 `rule_ids` 可同时含多个分号分隔值。
- 原始空字段在 CSV 中仍为空字符串；审计不做二次推断。

## 5. 状态与未决项

- `ok`：字段规则覆盖、契约映射和工单均完成，无未决项。
- `partial`：存在未声明单位、非法数值、未授权重复、跨表冲突、未覆盖字段、未知契约字段或未完成工单；可用产物仍保留。
- `failed`：没有任何可处理的非空表，或所有输入读取失败。

`unresolved` 每项至少包含 `reason`，并尽可能包含表、行、字段、原值和限制。`uncertainty` 是这些原因的可读列表，二者由同一来源生成。
