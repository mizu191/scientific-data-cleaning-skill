---
name: scientific-data-cleaning
description: 科研表格数据清洗与转录修复。当输入包含数据字典、逐指标单位/QC规则或清洗工单，并要求处理编码/存储故障、缺失值、异常值、重复记录、单位与格式转换、跨表主键对齐或数据质量报告时使用。先读实际文件，再生成字段级规则并运行 scripts/run_case.py；保留原始快照、逐格审计和可复跑证据。绝不插补缺失或无效来源值，绝不从聚合表推断总体统计，绝不静默改数。不用于原始实验数据建模、假设检验、出版级排版或数据库运维。
---

# 科研数据清洗与处理

## 1. 适用边界

适用于 CSV/TSV/TXT 科研表格、论文聚合表转录及其多表对齐，目标是交付可复核、可复跑的清洗结果。附近但不属于本技能的任务：统计建模、由原始观测推断总体参数、图表美化、实验设计、论文写作。

## 2. 不可违反的规则

1. **先读实际输入。** 完整读取 `case.json`、任务说明、数据字典、逐指标单位/QC 规则、清洗工单和实际表格；不得凭列名或领域标签猜语义。
2. **不插补。** 缺失、无效或无法恢复的来源值只标记和说明，不用均值、中位数、0、前向填充或跨表搬运伪造。
3. **不推断总体。** 聚合表转录修复不生成新的总体均值、标准差、置信区间、p 值或假设检验结论。
4. **区分语义。** `未检测`、`低于检出限`、录入缺失和真值 0 分别记录；`ND` 不是普通空值，`<0.1` 不改成 0。
5. **不静默改动。** 每处改动都记录 `原始值 → 新值 → 规则 → 依据`；原始文件只读，先做逐字节快照与 SHA-256。
6. **不擅自删行。** 主键、近似重复归并方式和保留优先级必须来自字典/工单；相似行可能属于不同批次。
7. **报告可复算。** 缺失、异常、重复、转换和未改动计数必须能从清洗表与逐格审计重新计算；交付前运行独立自检。

## 3. 最短可靠执行路径

平台运行目录：技能在 `/skills/weekly-skill`，输入在 `/input`，工作目录 `/app/work`，最终产物 `/app/output`。其他环境用实际路径替换。

### 3.1 读取并登记输入

读取 `/input/case.json` 和任务说明，提取 `case_id`、`output_contract`、表格及字典路径。列出真实材料，不假设存在 `quality-gold.md` 或预提取答案。优先在 `/app/work/rules.json` 写全字段规则；没有机读规则时，流水线只能给出部分结果。

### 3.2 将字典和工单写成字段级规则

规则 schema 详见 `references/protocol.md`，可直接从 `config/rules.example.json` 复制结构。最少填写：

```json
{
  "primary_key": ["sample_id"],
  "duplicate_policy": "report",
  "keep": "most_complete",
  "fields": {
    "sample_id": {"dtype": "categorical", "is_key": true},
    "conc": {
      "dtype": "numeric", "unit_field": "unit", "target_unit": "μg/mL",
      "valid_min": 0, "valid_max": 100, "qc_unit": "mg/L",
      "missing_sentinel": ["-999"]
    },
    "unit": {"dtype": "categorical"}
  },
  "unit_conversions": {"mg/L->μg/mL": {"factor": "1"}},
  "workorder": [{"step": 1, "requirement": "按字典处理", "action": "report"}]
}
```

- `duplicate_policy` 默认 `report`，只分组不删除；只有工单明确允许时才用 `drop`。
- 换算因子只能来自字典/工单。`qc_unit` 表示 QC 上下限的量纲；省略时上下限按清洗后单位解释。
- 每个字段都应有规则。未覆盖字段会在结果中明确标为未覆盖，不会按列名自动套用策略。

### 3.3 执行确定性流水线

```bash
python /skills/weekly-skill/scripts/run_case.py \
  --case /input/case.json \
  --task /input/task.md \
  --input-dir /input \
  --rules /app/work/rules.json \
  --work /app/work \
  --output /app/output
```

脚本会先写入诚实的 `partial` 检查点，再逐表执行：快照与解码、结构修复、字段解析、缺失标记、QC 标记、显式单位换算、主键重复识别、按授权去重、跨表核对、报告与契约输出。不得用预制答案代替实际运行。

### 3.4 处理未决项并复跑

检查 `result.json` 的 `status`、`uncertainty`、`unresolved` 和 `workorder_checklist.json`：

- 修正可证据化的规则遗漏后重跑；
- 未声明单位、无法解析值、主键缺失、跨表冲突等保留为 `partial`，不得猜测；
- 若有 `output_contract`，结果必须保留其全部原字段名并附 `case_id`。无法由证据确定的字段写 `null` 并说明，不编造。

### 3.5 独立自检

```bash
python /skills/weekly-skill/scripts/verify_report.py --output /app/output
```

自检重新读取原始快照、逐格审计和清洗表，验证原值、终值、各字段计数、重复组、跨表冲突、契约字段及不插补约束。失败项必须修正或明确保留为部分完成；不得只修改报告数字。

## 4. 五类处理的判定口径

### 缺失值

字段级 `missing_sentinel` 优先；通用空值/NA 只标缺失。`-999` 只有字典声明时才作为哨兵。清洗表中录入缺失为空字符串，语义与原始值保留在 `audit/*.cell_audit.csv`；未检测和低于检出限保留原标记。

### 异常值

字典/QC 物理上下限优先，默认 `flag_keep`，不自动剔除或盖帽。无依据时不自行套用 3σ；任务明确要求分布诊断时，记录方法、阈值、字段和理由。无法区分真实高值与录入错误时保留原值并标不确定。

### 重复记录

只按声明的真实主键比较；比较键可做空格、大小写归一，但输出中的原键不因此改写。默认报告重复组。授权删除时支持 `first` 或 `most_complete`，被删行、保留依据和组号全部落盘。

### 格式与单位

支持严格 UTF-8/GB18030 检测、可逆 mojibake 修复、引号感知分隔符解析、Decimal 数值、ISO 日期时间、显式分类映射和单位映射。精度不因二进制浮点或静默四舍五入丢失；`decimal_places` 只有显式声明才启用。

### 数据质量报告

`quality_report.json/.md` 由最终审计生成，包含字段级缺失率、异常数、重复组、转换数、未改动数、未解析值、全列缺失和未解决项。报告与结果不一致时，以原始快照和审计为准排查，不能改数字凑一致。

## 5. 跨表对齐

只有两张以上表格声明同一真实主键时才对齐。同一实体同一指标先按各自规则换算到目标单位，再核对：一致则记录；不一致写入 `cross_table_alignment.json` 的 `conflicts`，列出各方值，不取均值、不互相填充。不同字段不因跨表存在而自动推导。

## 6. 统计假设与图表选择记录

默认 `statistical_assumptions.population_inference = not_performed`，原因是聚合表转录修复。工单若要求图表或图形选择，只使用清洗后的已发表值，记录分析目的、字段类型、聚合口径和选择理由；不得把清洗差异解释为原始实验现象。流水线不自动生成统计图或检验结果。

## 7. 输出与状态

`/app/output` 至少包括：

- `result.json`：`case_id`、契约字段、状态、主结果、来源、未决项；
- `cleaned/*.csv`：清洗表，保留字段顺序；
- `quality_report.json`、`quality_report.md`：字段级报告；
- `audit/*.cell_audit.csv`、`audit/*.row_map.csv`：逐格原值/终值与行映射；
- `rules.json`、`change_records.jsonl`、`issues.jsonl`、`duplicates.json`；
- `cross_table_alignment.json`、`workorder_checklist.json`；
- `snapshots/`、`logs/run.log`、`logs/run.json`、`code/`、`reproduce.txt`、`contract_validation.json`；代码副本、依赖版本与确定性运行记录随结果保存；
- 自检后生成 `verification.json`。

`ok` 表示规则覆盖和工单均完成且无未决项；`partial` 表示已保存可用产物但存在明确限制；`failed` 表示没有可处理的非空表。状态不得为提高观感而改写。

## 8. 异常与预算

空表、全列缺失、乱码无法验证、单位不明、主键冲突、文件损坏、依赖或权限不足均要明确报告。先保存快照和检查点，再完善规则；优先一次读全材料、一次运行主流程，把剩余时间用于未决项与自检。重复运行使用相同规则和确定性排序，科学产物应逐字节一致。

## 9. 示例与本地验证

`examples/example.md` 提供合成输入、调用方式和示意输出；`config/rules.example.json` 是可复制的规则模板。运行本技能的合成测试：

```bash
python -m unittest discover -s /skills/weekly-skill/tests -p "test_*.py" -v
```

测试不包含正式案例、隐藏答案或预生成正式结果。
