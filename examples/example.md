# 最小调用示例（合成数据，非正式案例）

本示例演示真实接口和完整流程。`minimal/raw.csv` 是人工构造的转录表，含 `-999` 缺失哨兵、主键重复、真值 0、`ND`、`<0.1`、异常高值和双重编码的单位写法；不包含任何正式测试案例或隐藏答案。

## 1. 输入

- `minimal/case.json`：示例输入标识、表格路径与输出契约；
- `minimal/raw.csv`：8 行合成记录；
- `minimal/task.md`：示例任务说明；
- `../config/rules.example.json`：字段语义、主键、去重授权、QC、单位映射和工单。

示例使用 $1\,\mathrm{mg/L}=1\,\mathrm{\mu g/mL}$，换算因子为 1。换算关系必须来自字典，不能由程序猜测。

## 2. 调用

平台安装路径下：

```bash
python /skills/weekly-skill/scripts/run_case.py \
  --case /skills/weekly-skill/examples/minimal/case.json \
  --task /skills/weekly-skill/examples/minimal/task.md \
  --input-dir /skills/weekly-skill/examples/minimal \
  --rules /skills/weekly-skill/config/rules.example.json \
  --work /app/work/example \
  --output /app/output/example

python /skills/weekly-skill/scripts/verify_report.py --output /app/output/example
```

## 3. 示意输出

以下是该合成示例的**预期摘要**，仅用于说明接口，不是正式案例结果：

```json
{
  "case_id": "synthetic-minimal-example",
  "status": "ok",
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

`A-02` 的 `-999` 与有效值构成重复主键组，`most_complete` 保留有效记录并在变更记录中写入被删行；`ND` 和 `<0.1` 保持原语义；`120` 保留原值并标记异常，不盖帽。剩余一个缺失单元格来自 `note` 的原始空值，而不是把 `ND` 当成空值。

完整产物包括清洗表、逐格审计、原始快照、规则、变更记录、质量报告、工单清单、契约检查和 `verification.json`。测试夹具可由 `tests/test_end_to_end.py` 自动重建，无需手工准备输出。
