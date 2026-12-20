# 最小调用示例（示意，非正式案例结果）

> 以下数据与输出均为**构造的示意示例**，用于说明接口与完整流程；不代表任何正式案例的输入或答案。

## 输入

三张转录表 + 数据字典（示意）。`table1.csv`（含 mojibake、重复、缺失哨兵）：

```text
sample_id,conc,unit,note
A-01,1.5,mg/L,
A-02,<0.1,mg/L,below LOD
A-02,1.50,mg/L,duplicate
A-03,-999,mg/L,missing
A-04,2.3,Ã‚Âµg/mL,
```

`table2.csv`（同一样品、不同单位、近似重复键）：

```text
sample_id,conc,unit
a-01 ,1.5,ug/mL
A-04,2.7,mg/L
```

## 调用方式

1. 读字典与工单，生成 `rules.yaml`（字段语义、单位换算、QC 范围、真实主键、缺失哨兵）。
2. 运行薄驱动层（示意）：

```python
from clean import (parse_table, try_mojibake_reverse, dedupe, align_across,
                   reconcile_same_metric, build_report, verify_report)

# 解码 + 分隔符 + 引号感知；随后做 mojibake 迭代反转
df1, _ = parse_table(open("table1.csv", "rb").read())
df1["unit"] = df1["unit"].map(try_mojibake_reverse)   # "Ã‚Âµg/mL" -> "µg/mL"

# 表内去重（真实主键，保留信息更完整者）
kept1, dups = dedupe(df1, ["sample_id"])

# 跨表对齐：键归一后对齐；同字段统一单位后核对
mapping = align_across({"table1.csv": kept1, "table2.csv": df2}, "sample_id")
conv, conflict = reconcile_same_metric(
    {"table1.csv": kept1.loc[0, "conc"], "table2.csv": df2.loc[0, "conc"]},
    factors={("mg/L", "mg/L"): ("1", ""), ("µg/mL", "mg/L"): ("1", "µg/mL == mg/L"),
             ("ug/mL", "mg/L"): ("1", "别名归一")},
    src_unit_by_table={"table1.csv": "mg/L", "table2.csv": "ug/mL"}, dst_unit="mg/L")
# conflict=True 表示换算后仍不一致 -> 标 conflict，不取均值

report = build_report(kept1, changes, meta)
assert not verify_report(report, kept1)
```

3. 自检：

```bash
python verify_report.py --report out/quality_report.json --table out/cleaned.csv \
    --keys sample_id --changes out/change_records.json --result out/result.json
```

## 示意输出（quality_report.md 片段）

| 字段 | 缺失数(率) | 异常数 | 重复组数 | 转换数 | 说明 |
|-|-|-|-|-|-|
| sample_id | 0 (0%) | 0 | 1 | 0 | 保留信息更完整的一条 |
| conc | 1 (20%) | 0 | 0 | 1 | -999 标记缺失不填充；µg/mL→mg/L 恒等 |
| unit | 0 (0%) | 0 | 0 | 1 | mojibake "Ã‚Âµg/mL"→"µg/mL" |
| note | 1 (20%) | 0 | 0 | 0 | below LOD 保留 < 语义，不改成 0 |

跨表对齐：A-01 在 table1 与 table2 各出现一次，单位核对一致；A-04 两表换算后 2.3 vs 2.7 不一致 → 标 `conflict`，不取均值。

`result.json` 含 `case_id`、`status`、`summary`、`sources`、`uncertainty`、`unresolved`、`workorder_checklist`、`cross_table_alignment` 等字段（见 `references/templates.md`）。
