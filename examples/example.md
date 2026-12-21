# 最小调用示例（合成数据，非正式案例）

`minimal/` 是人工构造的完整案例，用于演示 `input_files[]`、字典自动编译和 `output_contract.value` 自定义产物路径。数据含 `-999` 缺失哨兵、主键重复、真值 0、`ND`、`<0.1`、异常高值和双重编码单位；不包含正式测试案例或隐藏答案。

## 1. 输入

- `minimal/case.json`：案例标识、两个输入文件及输出契约；
- `minimal/raw.csv`：8 行合成记录；
- `minimal/dictionary.json`：字段语义、主键、去重授权、QC、单位映射和工单；
- `minimal/task.md`：合成任务说明。

契约要求把清洗表写入 `deliverables/final.csv`，把报告、变更记录和验证结果分别写入 `deliverables/report.json`、`deliverables/changes.jsonl`、`deliverables/verification.json`。示例使用 $1\,\mathrm{mg/L}=1\,\mathrm{\mu g/mL}$，因子 1 来自随附字典，而不是程序猜测。

## 2. 调用

平台安装路径下，无需另写规则文件：

```bash
python /skills/weekly-skill/scripts/autopilot.py \
  --case /skills/weekly-skill/examples/minimal/case.json \
  --task /skills/weekly-skill/examples/minimal/task.md \
  --input-dir /skills/weekly-skill/examples/minimal \
  --work /app/work/example \
  --output /app/output/example

python /skills/weekly-skill/scripts/verify_report.py \
  --output /app/output/example
```

## 3. 示意输出

以下是该合成案例的预期摘要，仅用于说明接口：

```json
{
  "case_id": "synthetic-contract-v4",
  "status": "ok",
  "cleaned_table": "deliverables/final.csv",
  "quality_report": "deliverables/report.json",
  "change_records": "deliverables/changes.jsonl",
  "verification": "deliverables/verification.json",
  "summary": {
    "raw_tables": 1,
    "raw_rows": 8,
    "cleaned_rows": 7,
    "missing_cells": 1,
    "outlier_cells": 1,
    "duplicate_groups": 1,
    "dropped_duplicate_rows": 1,
    "cross_table_conflicts": 0
  }
}
```

`A-02` 的 `-999` 与有效值构成重复主键组，`most_complete` 保留有效记录并保存被删行；`ND` 和 `<0.1` 保持原语义；`120` 保留原值并标记异常，不盖帽。所有行的单位字段均归一到 `μg/mL`，包括 ND 和低于检出限行；剩余一个缺失单元格来自 `note` 的原始空值。

完整证据还包括规范清洗表、逐格审计、原始快照、字段规则来源、连续变更记录、跨表核对、工单清单、契约检查、产物哈希、保存代码和复跑命令。`tests/test_end_to_end.py` 会自动重建并重复运行该案例，无需手工准备输出。
