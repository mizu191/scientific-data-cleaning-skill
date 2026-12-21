# 自动清洗协议与规则参考

## 1. 模块职责

- `scripts/autopilot.py`：预检、规则编译、执行、契约产物、运行记录和内部复核。
- `scripts/contract.py`：输入发现、`output_contract` 规范化、产物路径与类型检查。
- `scripts/clean.py`：解码、表格解析、规则编译、单元格处理、去重、跨表核对和报告。
- `scripts/charts.py`：仅在显式配置下绘制非推断性图表。
- `scripts/verify_report.py`：独立重读快照与产物，执行机械复核，不修复数据。

平台标准调用：

```bash
python /skills/weekly-skill/scripts/autopilot.py \
  --case /input/case.json --input-dir /input \
  --work /app/work --output /app/output
python /skills/weekly-skill/scripts/verify_report.py --output /app/output
```

`--rules` 是可选的显式覆盖，不是运行前提。核心清洗仅使用 Python 标准库。

## 2. 输入发现

支持 `input_files`、`inputs`、`tables`、`materials`、`artifacts`、`resources`、`files`、`data` 等容器。文件引用可以是路径字符串，也可以是含 `path/file/filepath/location` 的对象；对象中的 `value` 或 `name` 只有具有明确文件扩展名时才作为路径。`role/kind/type` 用于区分数据表和规则材料。

无显式表格时，扫描输入目录中的 CSV/TSV/TXT，并排除名称含 dictionary、schema、workorder、QC、unit rules、README、task 的文件。JSON 输入按结构识别：对象数组，或含 `rows/records/data` 对象数组的对象，视为数据表；其他 JSON 作为规则候选。JSONL/NDJSON 每行必须是一个对象。JSON/JSONL 小数直接解析为 `Decimal`，拒绝非标准 `NaN/Infinity`，避免快照审计前发生二进制浮点缩略。

显式嵌套输入路径缺失时保持缺失，不回退到同名的根目录文件。自动扫描排除本次 `work` 和 `output` 目录，防止复跑时把生成物重新发现为输入。

支持的数据格式：

| 格式 | 要求 |
|---|---|
| CSV/TSV/TXT | 一致表头；引号内分隔符和换行按 CSV 规则解析；坏行明确失败 |
| JSON | 对象数组，或 `rows/records/data` 中的对象数组 |
| JSONL/NDJSON | 每行一个 JSON 对象；字段顺序按首次出现并集 |
| YAML | 仅用于规则；需要环境已有 PyYAML |
| Markdown | 仅解析明确的数据字典表格与编号工单，不从散文猜字段规则 |

## 3. 输出契约规范化

`case.output_contract` 优先；也可从 `task.md` 的 JSON 代码块提取。支持以下形态。

### JSON Schema 字段与 `value` 路径

```json
{
  "properties": {
    "case_id": {"type": "string"},
    "cleaned_table": {"type": "string", "value": "deliverables/final.csv"},
    "quality_report": {"type": "string", "value": "deliverables/report.json"},
    "summary": {"type": "object"}
  }
}
```

`cleaned_table` 和 `quality_report` 同时产生两项内容：`result.json` 中同名字段保存相对路径，实际文件写入 `value` 指定位置。非路径的 `value` 不被当作文件名，也不会被当作科学常量自动填入。

### 产物列表

```json
[
  {"name": "cleaned_table", "type": "table", "value": "out/data.csv"},
  {"name": "quality_report", "type": "file", "value": "out/report.md"},
  {"name": "chart", "type": "file", "value": "out/trend.png",
   "table": "data", "x": "time", "y": "value", "kind": "line"},
  {"name": "summary", "type": "object"}
]
```

产物 `kind` 只允许受控类型，如 `cleaned_table`、`quality_report`、`chart`；`line/bar/scatter` 是图形类型，不覆盖产物类型。多表共用一个清洗产物时必须用 `table` 明确选择，否则保持未决，不强行拼接不同结构的数据表。

### 其他兼容形态

支持 `result.json` 包装、`properties/required`、`fields` 对象或数组、字段名数组，以及 `artifacts/outputs` 对象或数组。所有路径限制在输出目录内并规范化 `..`；拒绝指向输出目录外的路径。显式路径键以及 `type: file/table` 的 `value` 接受任意文件扩展名；具有明确产物语义的字段名也允许未知扩展名或无扩展名，普通 `status/summary` 的标量 `value` 不会因此变成路径。字段名优先决定产物语义，路径仅在名称无法推断时回退。预检拒绝不同产物共用同一路径、复用名称指向不同路径、写入代码/快照及其他保留证据文件；物化时再次阻止覆盖清洗表、审计表、行映射或重复行文件。显式契约字符串解析失败或类型不受支持时直接报错，不静默回退到默认契约。

无法由证据映射的字段保留原名并写 `null`，加入 `unmapped_fields` 和 `unresolved`。声明产物生成失败时不回退成另一个默认产物，也不写伪造内容。

## 4. 字段规则

顶层常用键：

| 键 | 默认与含义 |
|---|---|
| `primary_key` | 字符串或字符串数组；也支持 `dedupe_keys/key_fields/keys/key` |
| `duplicate_policy` | `report`（默认）或 `drop`；未声明时，工单步骤要求删除重复即视为 `drop` 授权并记录假设 |
| `keep` / `keep_rule` | `first`（默认）、`last`、`most_complete`、`latest`；工单推断的删除默认 `most_complete` |
| `timestamp_field` | `latest` 使用的显式时间字段 |
| `header_map` | 原始表头到规范表头的显式映射 |
| `fields` | 字段规则对象或数组 |
| `tables` | 按文件名、stem 或 `*` 的逐表覆盖 |
| `unit_conversions` | 显式单位因子映射 |
| `workorder` | 工单步骤及动作 |
| `chart/charts/plot` | 可选的显式图表配置；未配置且工单要求绘图时按表结构自动选择 |
| `workorder` | 工单步骤及动作；也是去重授权、图表选择和数据库导出的依据 |

字典未描述的列不产生未决项：按取值推断 `numeric`（≥90% 可解析或特殊值）、`datetime`（≥90% 可解析日期）或 `text`，推断结果写入 `result.json` 与 `quality_report.json` 的 `assumptions`，以及 `field_catalog.csv` 的 `inferred` 列。

字段键及别名：

| 规范键 | 常见别名 | 含义 |
|---|---|---|
| `dtype` | `type/data_type` | `numeric/integer/datetime/categorical/text` |
| `unit` | `source_unit/original_unit` | 固定来源单位 |
| `unit_field` | `unit_column` | 每行单位所在字段 |
| `target_unit` | `output_unit/clean_unit` | 目标单位 |
| `factor` | `conversion_factor/multiplier` | 字段级换算因子 |
| `unit_conversion` | `conversion` | `{from,to,factor,note}` |
| `missing_sentinel` | `missing/missing_values/sentinels` | 字段级缺失写法 |
| `valid_min/valid_max` | `min/max/minimum/maximum` | QC 合法范围 |
| `qc_unit` | — | QC 上下限单位 |
| `decimal_places` | `decimals/precision` | 显式小数位量化 |
| `significant_figures` | `significant_digits/sig_figs` | 显式有效数字量化 |
| `allowed_values` | `allowed/enum/categories` | 分类允许值 |
| `value_map` | `mapping` | 显式分类映射 |
| `is_key` | `key/primary_key` | 字段是否参与真实主键 |
| `source_name` | `source_column/column_name` | 规范字段对应的原始列名 |
| `normalize_structure` | — | 仅归一声明字段的结构字符 |
| `normalise_datetime` | `normalize_datetime` | 显式 ISO 日期时间输出 |

`qc_rule/qc/range/valid_range/qc_range` 可嵌套范围。字段数组使用 `field/column/name/metric/variable` 提供字段名。每个规范字段的 `_sources` 保存字典文件和 JSON/Markdown 位置，写入 `rule_evidence.json`。

## 5. 数值、缺失与单位口径

1. 通用空值仅含空串、NA、N/A、null、None、NaN；字段 `missing_sentinel` 优先。数值字段中未声明但出现的 `-999`、`-9999` 按缺失哨兵处理，并按字段记录 `inferred_missing_sentinel` 假设；其他数字不推断。
2. `ND/not detected/未检测/未检出` 标为 `not_detected`，保留原值。
3. `<0.1` 等标为 `below_lod`，保留 `<`；阈值换算需要明确因子，且不当作普通观测执行 QC。`<LOD/<LOQ` 作为声明的符号哨兵处理；`<abc` 等既非数值也非符号哨兵的内容，无论是否声明目标单位都标为未解析，不因恒等因子而静默通过。
4. 数值 0 标为 `true_zero`，不与缺失合并。
5. 数值用有限 `Decimal` 解析，支持科学计数法、U+2212 负号、非换行空格和无歧义千分位。NaN、无穷大和非法数值不参与比较，不转成 0。
6. `decimal_places` 和 `significant_figures` 只有显式声明才启用；固定点输出保留声明的小数位和尾零。
7. 单位因子首先来自字典/工单，必须是有限正数。裸 `factor` 只作用于固定且明确声明的 `unit → target_unit`；存在 `unit_field` 的混合单位行由 `unit_conversion` 或顶层单位映射逐对声明。
8. 字典未声明的单位对按前缀 SI 量纲分析换算，仅限质量（g）、体积（L）、物质的量（mol）及其比值，例如 `mg/L → μg/mL = ×1`、`g/L → mg/L = ×1000`、`mg/dL → mg/L = ×10`；每条变更的 `source` 记录推导式，`assumptions` 记录 `builtin_unit_factor`。基准不同的单位（如 `mmol/L → mg/L`，需要摩尔质量）不换算并保留为未决。非法声明的因子阻断该单位对，不回退到量纲分析。`qc_unit` 同样适用。QC 上下限先统一验证为有限 Decimal；非法、非有限或上下限颠倒时禁用该字段范围检查并记为未决，不能呈现为“无异常”。
9. 数值字段不允许同时使用 `value_map`；该组合会保留数值语义、跳过映射并记为未决，避免映射后的文本继续参与旧数值的换算或精度处理。

## 6. 编码与结构

严格 UTF-8 优先；带 BOM 的 UTF-16/UTF-32 按 BOM 解码；合法且含较高 CJK 占比的 GB18030 其次；最后才回退 CP1252/Latin-1。mojibake 只在高置信标记字符减少时迭代反转，例如 `Ã‚Âµ → µ`、`æ±‚è§£ → 求解`。合法 `µg/mL`、中文和科学符号不改动。数值解析先做 NFKC 归一，因此全角数字与各类负号可直接解析。XLSX 读取第一个工作表，需要 openpyxl。

所有单元格的结构修复先于字段语义处理，避免单位列尚未修复就开始换算。原始字节在解析前复制到 `snapshots/` 并记录 SHA-256。

## 7. 去重与跨表

比较键执行 `Unicode NFKC + casefold + 连续空白归一`，只用于比较，不改写输出键。缺失主键分量的行保留、记入未决项且不合并；复合主键任一声明列缺失时，整张表禁用分组与删除，不能退化为剩余列去重。`most_complete` 将声明缺失和通用空值排除在完整度之外，ND、低于检出限和真值 0 均是有语义的值。

默认 `report` 保留所有重复行并产生未决项。显式 `drop`，或未声明策略且工单步骤要求去重/删除重复（不含“仅标记/不要删除”字样）而推断出的 `drop`，按 `keep` 删除并保存 `duplicates/*.dropped.csv`、组号、键映射和行映射；推断过程记录 `inferred_duplicate_policy` 假设，变更记录来源标明“workorder”。未知策略或保留规则会禁用删除；`latest` 必须具有可解析的时间字段，任一时间无效或时区状态不可比较时保留整个重复组。验证器逐组检查实际授权删除的键是否只剩一行，同时允许异常组以未决状态完整保留。

跨表对齐保留每张表的行号数组，不因重复键而覆盖先前记录；缺失键不参与实体构造。每个字段只在实际包含该实体及该字段的表之间比较，第三张表缺少该列不会掩盖前两张表的冲突。数值按 Decimal 比较，否则按清洗后文本比较。缺失值不用于填补或强行制造一致，冲突列出所有观测。

## 8. 审计与报告计数

每个原始单元格在 `audit/*.cell_audit.csv` 中记录：

```text
table,source_row,source_column,column,raw_value,cleaned_value,retained,status,rule_ids
```

- `missing_raw`：所有原始行中 `status=missing` 的格数；
- `missing_clean`：保留行中的缺失格数；
- `missing_rate = missing_clean / rows_clean`，空表率为 0；
- `changed_cells`：保留行中 `raw_value != cleaned_value`；
- `unchanged_cells`：保留行中二者相同；
- `converted_cells`：保留行中含 `enc-/fmt-/unit-` 规则的格数；
- `duplicate_groups`：主键字段记录所在表重复组数，非主键字段为 0；
- `outliers/unparsable/unknown_unit` 等均按保留行状态重算。

变更记录允许同一单元格有多条，但必须形成连续链。验证器检查第一条 `raw_value` 等于快照原值、相邻记录前后值相等、最后一条 `new_value` 等于审计终值。没有变更记录的单元格必须与原值一致。

## 9. 产物清单与独立验证

`artifact_manifest.json` 保存产物相对路径、字节数和 SHA-256；自引用清单及验证文件不纳入自身哈希。清单必须存在，路径必须位于输出目录且不得重复，列出的文件集合必须与实际产物集合一致；未列出的新增文件也会导致失败。契约指定的验证副本和清单副本分别与规范验证结果、规范清单比对，不能通过替换副本掩盖篡改。

验证器逐项检查：

- `case_id/status` 一致，契约字段存在、已映射且类型匹配；
- 契约指定文件存在，清单内文件大小与哈希一致；
- 汇总计数、字段计数、重复组与跨表冲突数可重算；
- 快照原值、审计原值、审计终值和清洗表逐格一致；
- 缺失值未插补，变更链连续，实际授权去重的组保持键唯一；
- 工单步骤无未完成项，结果不含新的总体统计字段。

任何失败均写入 `verification.json` 并返回非零；验证器不修改清洗数据或报告。自动入口若内部复核失败，会把科学交付状态降为 `partial`，刷新报告、未决项、结果、日志及清单后再次复核，不允许最终以 `result=ok` 掩盖验证失败。
