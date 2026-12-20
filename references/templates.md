# 模板与默认输出契约

以下模板用于统一输出结构，便于第三方复算与逐字段核对。正式案例若在 `case.json` / `task.md` 中给出 `output_contract`，以其字段为准；否则使用本文件的默认 schema 并在结果中注明「按默认契约」。

## 1. 数据字典模板（供输入字典对齐，或输出规范化字典）

```yaml
dictionary:
  source: "<字典文件名/出处，含版本>"
  fields:
    - field: "<原始列名/规范化列名>"
      semantic: "<字段语义，字典原文>"
      dtype: numeric        # numeric | integer | datetime | categorical | text
      unit: "mg/L"          # 无单位写 null
      target_unit: "mg/L"   # 与 unit 相同则不需换算
      qc_rule:
        valid_min: 0.0
        valid_max: null     # null 表示字典未给
        precision: 2        # 有效位/小数位，按字典
        lod: null           # 检出限，若有
        allowed_values: null # 分类字段的允许值列表
      missing_sentinel: ["", "-999", "NA"]
      is_key: false
      note: ""
```

## 2. 字段级规则表模板（`rules.yaml`，处理依据）

```yaml
rules_version: "1"
case_id: "<case_id>"
generated_from: "<字典文件哈希>"
fields:
  - field: "<字段>"
    action: parse          # parse | convert | flag | dedupe | keep | drop(需依据)
    dtype: numeric
    unit_conversion: { from: "mg/L", to: "μg/mL", factor: "1", note: "恒等" }
    missing_policy: mark    # 固定为 mark；绝不 fill
    outlier_policy: flag    # keep | flag | winsorize | exclude
    outlier_criteria: "dict_range"   # dict_range | iqr1.5 | robust_z3
    key_norm: null          # 若为主键，写归一规则
    reason: "<依据：字典某字段/工单某步>"
```

## 3. 清洗工单执行清单模板（`workorder_checklist`）

把任务给的工单逐条转成勾选清单，作为「任务完成度」证据：

```yaml
workorder_checklist:
  - step: 1
    requirement: "<工单原文要求>"
    status: done          # done | partial | skipped(需理由) | failed
    evidence: "outputs/cleaned.csv；编码修复 12 处"
  - step: 2
    requirement: "<工单原文要求>"
    status: done
    evidence: "outputs/change_records.json；单位换算 3 处"
```

- 工单步骤与通用规则冲突时以工单为准，并在 `result.json.uncertainty` 说明。
- `skipped`/`failed` 必须写原因，不静默跳过。

## 4. 跨表对齐模板（`cross_table_alignment`）

```yaml
cross_table_alignment:
  primary_key: "sample_id"
  tables: ["table1.csv", "table2.csv", "table3.csv"]
  entities:
    - key: "A-01"
      rows: { table1.csv: 0, table2.csv: 2, table3.csv: 5 }
      unit_note: "mg/L 与 μg/mL 恒等，核对一致"
      conflict: false
    - key: "A-02"
      rows: { table1.csv: 1, table2.csv: 3 }
      conflict: true
      conflict_detail: "table1=2.3, table2=2.7（换算后仍不一致，标 conflict，不取均值）"
```

## 5. 数据质量报告模板（`quality_report.md`）

```markdown
# 数据质量报告

- case_id: <id>
- 生成时间: <ISO8601>
- 输入: <文件> (sha256: <hash>)
- 原始表数/行数/列数: T / N / M
- 清洗后行数/列数: n / m
- 改动单元格数: <count>
- 跨表冲突数: <count>
- status: ok | partial | failed

## 字段级问题清单

| 字段 | 类型 | 缺失数(率) | 异常数 | 重复组数 | 转换数(含编码/存储) | 未改动数 | 说明 |
|-|-|-|-|-|-|-|-|
| ... | ... | 3 (1.2%) | 1 | 0 | 12 | 250 | ... |

## 清洗工单执行清单

| 步骤 | 要求 | 状态 | 证据 |
|-|-|-|-|
| 1 | ... | done | ... |

## 跨表对齐

| 主键 | 各表行号 | 单位核对 | 冲突 |
|-|-|-|-|
| A-01 | t1:0, t2:2, t3:5 | 一致 | 否 |

## 处理动作与影响范围

| 动作 | 规则ID | 受影响行/字段 | 说明 |
|-|-|-|-|
| 编码修复 | enc-utf8-1 | 字段 X 全部 | mojibake 反转 |
| 单位换算 | unit-mgL-1 | 字段 Y 12 行 | ×1 |

## 转换记录（原始值 → 新值）

| 行 | 字段 | 原始值 | 新值 | 规则ID | 依据 |
|-|-|-|-|-|-|
| 3 | conc | 1.5 mg/L | 1.5 μg/mL | unit-1 | dictionary#conc |

## 未解决项

| 行 | 字段 | 值 | 状态 | 原因 |
|-|-|-|-|-|
| 7 | batch | ??? | undecodable | 乱码无法验证反转 |

## 一致性自检

- [x] 缺失率与结果表一致
- [x] 异常数与结果表标记一致
- [x] 重复组数与去重操作一致
- [x] 跨表冲突数与对齐映射一致
- [x] 未改动值与快照逐位一致
- [x] 无插补（未用统计量/跨表值填充空单元格）
- [x] 无总体统计推断（未产出均值/SD/CI/p 值）
```

## 6. 默认 `result.json` schema（当 `output_contract` 未显式给出）

```json
{
  "case_id": "<case_id>",
  "status": "ok",
  "contract_source": "default",
  "summary": {
    "raw_tables": 1, "raw_rows": 0, "raw_cols": 0,
    "cleaned_rows": 0, "cleaned_cols": 0,
    "changed_cells": 0,
    "missing_cells": 0, "outlier_cells": 0,
    "duplicate_groups": 0, "converted_cells": 0,
    "cross_table_conflicts": 0
  },
  "cleaned_table": "outputs/cleaned.csv",
  "cleaned_tables": ["outputs/cleaned.csv"],
  "quality_report": "outputs/quality_report.md",
  "rules": "outputs/rules.yaml",
  "change_records": "outputs/change_records.json",
  "workorder_checklist": [],
  "cross_table_alignment": {"primary_key": null, "tables": [], "entities": []},
  "sources": [
    {"path": "...", "sha256": "...", "kind": "input|dictionary|workorder|paper"}
  ],
  "uncertainty": ["..."],
  "unresolved": [{"row": 1, "field": "batch", "value": "???", "reason": "..."}],
  "logs": "outputs/logs/run.log",
  "reproduce": "outputs/reproduce.sh"
}
```

所有路径为输出目录内的相对路径；数值与结果表、报告严格一致。
