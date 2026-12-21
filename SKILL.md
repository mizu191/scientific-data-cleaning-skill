---
name: scientific-data-cleaning
description: 科研表格与已发表聚合表转录的自动清洗、契约化交付和逐格核验。当输入含数据字典、逐指标单位/QC规则、清洗工单，或要求处理编码/存储故障、缺失值、异常值、真实主键重复、格式与单位转换、跨表对齐、质量报告时使用。优先直接运行 scripts/autopilot.py，自动发现 input_files、编译规则并按 output_contract（含 value 文件路径）交付。绝不插补缺失或无效来源值，绝不从聚合表推断总体统计，绝不静默改数或删行。不用于原始实验建模、假设检验、出版排版或数据库运维。
---

# 科研数据清洗与处理

## 1. 目标与边界

把 CSV/TSV/TXT/JSON/JSONL 科研表格及其字典、QC 规则和工单，转换为可复核、可复跑的清洗产物。重点不是支持格式的数量，而是字段依据、数据口径和产物契约均可机械核验。

本技能不用于原始实验数据建模、总体统计推断、假设检验、图表美化、数据库运维或论文写作。附近但不触发的情况：用户只要求统计分析且没有表格清洗或转录修复任务。

## 2. 不可违反的规则

1. **读取实际证据。** 读取 `/input/case.json`、实际 `task.md`、字典、QC 规则和工单；不得根据列名、文件名或领域标签猜字段语义。
2. **不插补。** 缺失、无效、无法恢复的来源值只标记并说明，不用均值、中位数、0、前向填充或跨表搬运替代。
3. **不推断总体。** 聚合表转录修复不生成新的总体均值、标准差、置信区间、p 值或假设检验。
4. **区分特殊值。** `ND`/未检测、`<LOD`/低于检出限、录入缺失和真值 0 分别记录；`<` 必须保留。
5. **不静默改动。** 原始文件只读并保存字节快照；每处修改形成连续变更链 `快照原值 → 中间值 → 最终值 → 规则 → 来源`。
6. **不擅自删行。** 真实主键来自字典/工单；`duplicate_policy` 默认 `report`，只有显式 `drop` 才允许删除。
7. **不猜测未知项。** 未声明单位、不可解析值、缺失键、跨表冲突、未覆盖字段和未映射契约均保留为 `partial`，不得伪造完成状态。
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

`task.md` 会按输入目录、案例目录、当前目录和 `/app/task.md` 顺序发现，也可用 `--task` 显式指定。脚本在开始时写入诚实的 `partial` 检查点，随后自动完成：

- 发现 `input_files[]`、`tables/inputs/materials` 等输入引用，区分数据表与字典；`mg/L` 等单位不会被误判为路径；
- 编译 JSON/YAML 字典、字段列表及结构化 Markdown 字典，合并逐表覆盖和显式单位/QC 规则；
- 解析 `output_contract` 的字段 schema、产物列表及 `value` 文件路径，生成 `preflight.json`；
- 快照、编码修复、字段解析、缺失与 QC 标记、单位换算、主键重复处理、跨表核对、审计和报告；
- 生成契约指定产物、默认证据包、产物哈希清单，并调用独立验证器。

核心流水线只依赖 Python 标准库。读取 YAML 时需要环境已有 PyYAML；只有显式请求图表时才使用 matplotlib。

### 第二步：检查规则覆盖与未决项

至少读取：

- `result.json` 的 `status`、`summary`、`uncertainty`、`unresolved`；
- `preflight.json` 的输入清单、契约字段与产物规划；
- `rule_evidence.json` 的字段规则来源；
- `contract_validation.json` 的字段类型、映射和文件存在性；
- `verification.json` 的失败项。

只有字典无法自动编译或映射错误时，才依据实际证据写 `/app/work/rules.override.json`，然后复跑：

```bash
python /skills/weekly-skill/scripts/autopilot.py \
  --case /input/case.json --input-dir /input \
  --rules /app/work/rules.override.json \
  --work /app/work --output /app/output
```

覆盖规则只修正有证据的字段，不得为了消除 `partial` 而猜单位、主键、缺失哨兵或契约内容。规则结构见 `references/protocol.md` 与 `config/rules.example.json`。

### 第三步：独立复核

```bash
python /skills/weekly-skill/scripts/verify_report.py --output /app/output
```

验证器独立重读快照、变更记录、逐格审计、清洗表、报告、契约与哈希清单。自动入口和独立命令均须成功；若验证失败，修复数据或代码后完整复跑，不得改状态掩盖。

退出码：自动入口 `0` 表示机械复核通过（科学状态可为 `ok` 或 `partial`），`1` 表示复核失败，`2` 表示没有可处理的非空表或运行失败。独立验证器 `0` 表示全部适用检查通过。

## 4. 五类处理的统一口径

### 缺失值

字段级 `missing_sentinel` 优先；`-999` 只有字典声明时才作为缺失。录入缺失在清洗表中写空字符串，原值与状态保留在逐格审计。`ND` 和 `<LOD` 不改写为 0，不计作普通缺失。

### 异常值

字典/QC 上下限优先，默认 `flag_keep`，不自动剔除或盖帽。QC 上下限的单位通过 `qc_unit` 显式声明并同步换算。无法区分类真实高值与录入错误时保留原值并标记，不自行套用总体假设。

### 重复记录

按声明的单个或复合真实主键比较。比较键使用 Unicode 兼容归一、大小写与连续空白归一，输出中的原键不因此改写。支持 `first`、`last`、`most_complete` 和显式时间字段驱动的 `latest`；被删行、保留依据和行映射全部落盘。

### 格式与单位

支持严格 UTF-8/GB18030 检测、可逆 mojibake 修复、引号感知分隔符、JSON/JSONL 记录、Decimal 数值、ISO 日期时间、显式分类映射、单位换算和声明精度。ND 的单位也可归一；`<LOD` 只在因子明确时换算阈值并保留 `<`。未知因子不猜测。

### 数据质量报告

`quality_report.json/.md` 从最终逐格审计生成，包含字段级缺失率、异常数、重复组、转换数、未改动数、未解析值、全列缺失和未解决项。汇总与字段计数必须能独立重算。

## 5. 跨表、图表与统计边界

只有两张以上表格声明同一真实主键时才对齐。同一实体的共享字段先按各自规则处理，再比较：数值按 Decimal 相等性核对，因此 `1.5` 与 `1.50` 不产生伪冲突；不一致列出表名、行号和值，不平均、不互相填充。

图表只有工单或契约明确给出表、x/y 字段时才生成，且仅使用清洗后保留值；不进行未声明的聚合或总体推断。统计假设与图表选择记录写入 `analysis_plan.json`。未请求图表时明确记为 `not_requested`。

## 6. 默认产物与状态

`/app/output` 至少包含：

- `result.json`：实际 `case_id`、全部原契约字段、状态、主结果、来源与未决项；
- `cleaned/`、`quality_report.json/.md`、`rules.json`、`rule_evidence.json`；
- `audit/`、`snapshots/`、`change_records.jsonl`、`issues.jsonl`、`duplicates.json`；
- `cross_table_alignment.json`、`workorder_checklist.json`、`analysis_plan.json`；
- `preflight.json`、`contract_validation.json`、`artifact_manifest.json`；
- `logs/`、`code/`、`reproduce.txt`、`verification.json`；
- 契约指定的其他文件名或目录。

`ok` 表示规则覆盖、契约和工单均完成且无未决项；`partial` 表示已保存可用产物但有明确限制；`failed` 表示没有可处理的非空表或运行失败。状态不得为观感而手工改写。

## 7. 合成示例与测试

`examples/minimal/` 使用 `input_files[]` 和多个 `output_contract.value` 自定义路径，全部数据均为合成。调用说明见 `examples/example.md`。本地测试：

```bash
python -m unittest discover -s /skills/weekly-skill/tests -p "test_*.py" -v
```

测试覆盖契约、规则编译、单表/跨表/JSON 图表案例、重复运行、保存代码复跑、故障与篡改；不包含正式案例、隐藏答案或预生成官方结果。
