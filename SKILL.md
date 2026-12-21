---
name: scientific-data-cleaning
description: 科研表格与已发表聚合表转录的自动清洗、契约化交付和逐格核验。当输入含数据字典、逐指标单位/QC规则、清洗工单，或要求处理编码/存储故障、缺失值、异常值、真实主键重复、格式与单位转换、跨表对齐、图表选择、数据库字段、质量报告时使用。优先直接运行 scripts/autopilot.py，自动发现 input_files、编译规则并按 output_contract（含 value 文件路径）交付。有证据的推断（量纲分析、工单授权、数值推断的类型）直接执行并记录假设；无证据的项目保留为 partial。绝不插补缺失或无效来源值，绝不从聚合表推断总体统计，绝不静默改数或删行。不用于原始实验建模、假设检验或出版排版。
---

# 科研数据清洗与处理

## 1. 目标与原则

把 CSV/TSV/TXT/XLSX/JSON/JSONL 科研表格及其字典、QC 规则和工单，转换为可复核、可复跑的清洗产物。处理原则：**凡有证据支撑的步骤必须完成并留下依据；凡没有证据的项目如实保留为未决项。** 不得用 `partial` 代替可以完成的处理，也不得为了 `ok` 伪造依据。

本技能不用于原始实验数据建模、总体统计推断、假设检验、图表美化或论文写作。

## 2. 八条规则

1. **读取实际证据。** 读取 `/input/case.json`、实际 `task.md`、字典、QC 规则和工单。字段语义以字典为准；字典未描述的列按取值推断类型并记录假设。
2. **不插补。** 缺失、无效、无法恢复的来源值只标记并说明，不用均值、中位数、0、前向填充或跨表搬运替代。
3. **不推断总体。** 聚合表转录修复不生成新的总体均值、标准差、置信区间、p 值或假设检验。
4. **区分特殊值。** `ND`/未检测、`<LOD`/低于检出限、录入缺失和真值 0 分别记录；`<` 必须保留。
5. **不静默改动。** 原始文件只读并保存字节快照；每处修改形成连续变更链 `快照原值 → 中间值 → 最终值 → 规则 → 来源`。
6. **删除要有依据。** 真实主键来自字典/工单。工单要求去重时按主键删除重复并保留信息最完整的记录；工单只要求标记或没有工单时保留全部重复并报告。被删行、保留依据全部落盘。
7. **有证据就执行，无证据才保留。** 单位换算先查字典声明，再做前缀 SI 量纲分析（如 `mg/L = μg/mL`，`g/L → mg/L ×1000`）；需要摩尔质量等额外信息的换算不猜测。数值字段中的 `-999`/`-9999` 哨兵、`YYYY/MM/DD` 等明确日期格式直接处理并记录。不可解析值、缺失键、跨表冲突、未映射契约保留原值并记为 `partial`。
8. **交付前独立复核。** 报告数字、清洗值、审计原值、变更链和契约文件必须一致；不能只修改报告数字使其“通过”。

## 3. 首选执行方式：零配置自动流水线

平台路径：技能 `/skills/weekly-skill`，输入 `/input`，工作目录 `/app/work`，最终产物 `/app/output`。其他环境替换为实际路径。

### 第一步：直接运行，不先手写清洗脚本

```bash
python /skills/weekly-skill/scripts/autopilot.py \
  --case /input/case.json \
  --input-dir /input \
  --work /app/work \
  --output /app/output
```

若 `python` 不存在，改用 `python3`。`task.md` 按输入目录、案例目录、当前目录和 `/app/task.md` 顺序发现，也可用 `--task` 显式指定。脚本先写入诚实的 `partial` 检查点，随后自动完成：

- 发现 `input_files[]`、`tables/inputs/materials` 等输入引用，区分数据表与字典；
- 编译 JSON/YAML 字典、字段列表及结构化 Markdown 字典，合并逐表覆盖和单位/QC 规则；
- 解析 `output_contract` 的字段 schema、产物列表及 `value` 文件路径，生成 `preflight.json`；
- 快照、编码修复（含 UTF-8/UTF-16/GB18030、mojibake、全角字符）、字段解析、缺失与 QC 标记、单位换算、主键重复处理、跨表核对；
- 工单要求图表时按清洗后表结构选择趋势图或对比图并记录理由；始终输出字段级质量总览图；
- 生成 `field_catalog.csv`、`schema.sql`、`cleaned.sqlite`，以及契约指定产物、证据包、哈希清单，并调用独立验证器。

核心流水线只依赖 Python 标准库。读取 YAML 需要 PyYAML，读取 XLSX 需要 openpyxl，绘图需要 matplotlib；缺失时相应功能记为未决或不可用，其余照常完成。

### 第二步：检查结果与假设

读取 `result.json` 的 `status`、`summary`、`assumptions`、`uncertainty`、`unresolved`，以及 `workorder_checklist.json`、`contract_validation.json`、`verification.json`。

- `assumptions` 列出每项推断及其证据（量纲分析、工单授权、哨兵、推断类型）。它们是已执行并留痕的处理，不需要再处理。
- `unresolved` 是无证据支持的项目。若字典、工单或任务文本里有可用证据而脚本未编译到，写 `/app/work/rules.override.json` 补充后复跑：

```bash
python /skills/weekly-skill/scripts/autopilot.py \
  --case /input/case.json --input-dir /input \
  --rules /app/work/rules.override.json \
  --work /app/work --output /app/output
```

覆盖规则只能写入实际证据中存在的单位因子、主键、缺失哨兵、去重策略或契约内容。规则结构见 `references/protocol.md` 与 `config/rules.example.json`。

### 第三步：独立复核

```bash
python /skills/weekly-skill/scripts/verify_report.py --output /app/output
```

验证器独立重读快照、变更记录、逐格审计、清洗表、报告、契约与哈希清单。退出码：自动入口 `0` 表示机械复核通过（科学状态可为 `ok` 或 `partial`），`1` 表示复核失败，`2` 表示没有可处理的非空表或运行失败。验证失败时修复后完整复跑，不得改状态掩盖。

## 4. 五类处理的统一口径

### 缺失值

字段级 `missing_sentinel` 优先；数值字段中未声明但出现的 `-999`/`-9999` 按哨兵处理并记录假设。录入缺失在清洗表中写空字符串，原值与状态保留在逐格审计。`ND` 和 `<LOD` 不改写为 0，不计作普通缺失。

### 异常值

字典/QC 上下限优先，默认 `flag_keep`，不自动剔除或盖帽，剔除或盖帽需字典或工单另有声明。QC 上下限单位与字段单位不同时按字典或量纲分析换算。无法区分类真实高值与录入错误时保留原值并标记。

### 重复记录

按声明的单个或复合真实主键比较，键比较做 Unicode 归一、大小写与空白归一。工单要求去重时默认保留 `most_complete`，也支持 `first`、`last` 和时间字段驱动的 `latest`。被删行、保留依据和行映射全部落盘。

### 格式与单位

支持 UTF-8/UTF-16/GB18030 检测、可逆 mojibake 修复、引号感知分隔符、JSON/JSONL、XLSX 首个工作表、Decimal 数值、全角数字、ISO 与 `YYYY/MM/DD` 日期、显式分类映射、单位换算和声明精度。ND 的单位也可归一；`<LOD` 只在因子明确时换算阈值并保留 `<`。

### 数据质量报告

`quality_report.json/.md` 从最终逐格审计生成，包含字段级缺失率、异常数、重复组、转换数、未改动数、未解析值、全列缺失、未解决项和已记录假设。汇总与字段计数必须能独立重算；`charts/quality_overview.png` 给出字段级问题总览。

## 5. 跨表、图表、数据库与统计边界

两张以上表格声明同一真实主键时才对齐。数值按 Decimal 相等性核对，`1.5` 与 `1.50` 不产生伪冲突；不一致列出表名、行号和值，不平均、不互相填充。

工单要求绘图时：存在时间/日期列则生成数值字段随时间的折线图，否则生成按主键分组的柱状图；每张图在 `chart_records.json` 记录选择理由，只用清洗后保留值，不做未声明的聚合。未请求图表时记为 `not_requested`。统计假设与图表选择记录写入 `analysis_plan.json`。

`field_catalog.csv` 列出每个清洗表的字段、逻辑类型、SQL 类型、单位、是否主键与规则来源；`schema.sql` 与 `cleaned.sqlite` 由清洗表派生，清洗 CSV 仍是权威结果。

## 6. 默认产物与状态

`/app/output` 至少包含：

- `result.json`：实际 `case_id`、全部原契约字段、状态、主结果、来源、假设与未决项；
- `cleaned/`、`quality_report.json/.md`、`rules.json`、`rule_evidence.json`；
- `audit/`、`snapshots/`、`change_records.jsonl`、`issues.jsonl`、`duplicates.json`；
- `cross_table_alignment.json`、`workorder_checklist.json`、`analysis_plan.json`、`chart_records.json`；
- `field_catalog.csv`、`schema.sql`、`cleaned.sqlite`；
- `preflight.json`、`contract_validation.json`、`artifact_manifest.json`；
- `logs/`、`code/`、`reproduce.txt`、`verification.json`；
- 契约指定的其他文件名或目录。

`ok` 表示规则覆盖、契约和工单均完成且无未决项；`partial` 表示已保存可用产物但有明确限制；`failed` 表示没有可处理的非空表或运行失败。状态不得为观感而手工改写。

## 7. 合成示例与测试

`examples/minimal/` 使用 `input_files[]` 和多个 `output_contract.value` 自定义路径，全部数据均为合成。调用说明见 `examples/example.md`。本地测试：

```bash
python -m unittest discover -s /skills/weekly-skill/tests -p "test_*.py" -v
```

测试覆盖契约、规则编译、单表/跨表/图表案例、量纲分析、工单授权去重、哨兵与类型推断、数据库产物、重复运行、故障与篡改；不包含正式案例、隐藏答案或预生成官方结果。
