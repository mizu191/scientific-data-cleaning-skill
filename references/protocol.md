# 运行协议与规则参考

## 1. 输入发现

`run_case.py` 接受显式路径：

```text
--case case.json --task task.md --input-dir INPUT --rules rules.json
--work WORK --output OUTPUT
```

`case.json` 支持 `case_id`（或 `id`）、`tables`/`inputs`/`materials` 等路径引用以及 `output_contract`。没有显式表格引用时，只扫描输入目录中的 CSV/TSV/TXT；名称含 dictionary、workorder、QC/unit rules 的文件作为参考资料而非数据表。规则优先级：`--rules` > `case.cleaning_rules/rules/dictionary` > 输入目录中的 JSON/YAML 字典。YAML 需要环境已有 PyYAML；JSON 无此要求。

没有机读规则时仍可生成结构修复和审计，但状态为 `partial`。Agent 应阅读实际字典/工单后补齐规则，不能凭列名推断。

## 2. 字段级规则 schema

顶层键：

| 键 | 类型与默认 | 含义 |
|---|---|---|
| `primary_key` | 字符串数组，默认无 | 真实主键；也可用 `dedupe_keys`、`key_fields` |
| `duplicate_policy` | `report`（默认）或 `drop` | `report` 只标组；`drop` 才允许删行 |
| `keep` | `first`（默认）或 `most_complete` | 删除重复时的保留优先级 |
| `header_map` | 对象 | 原始表头到规范表头的显式映射 |
| `fields` | 对象 | 每个字段的处理规则 |
| `tables` | 对象 | 按文件名或 stem 覆盖单表规则 |
| `unit_conversions` | 对象或数组 | 已声明的单位换算因子 |
| `workorder` | 数组 | 工单步骤及机器可核对动作 |

字段规则：

| 键 | 用途 |
|---|---|
| `semantic` | 字典中的字段语义，写入规则证据 |
| `dtype` | `numeric`、`integer`、`datetime`、`categorical`、`text` |
| `missing_sentinel` | 该字段的缺失写法；`-999` 必须显式列出 |
| `unit` / `unit_field` | 固定来源单位，或保存每行单位的字段 |
| `target_unit` | 字典指定的目标单位 |
| `factor` / `unit_conversion` | 字段级换算因子；也可放顶层映射 |
| `valid_min` / `valid_max` | 物理或 QC 合法范围 |
| `qc_unit` | 上下限的单位；省略时按目标/当前单位解释 |
| `decimal_places` | 显式小数位量化；未给不主动四舍五入 |
| `allowed_values` / `value_map` | 分类允许值与显式归一映射 |
| `normalize_structure` | 仅对声明字段执行全半角结构字符归一 |
| `normalise_datetime` | 显式要求时输出 ISO 日期时间 |
| `is_key` | 声明该字段参与主键 |

示例：

```json
{
  "primary_key": ["sample_id"],
  "duplicate_policy": "drop",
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
  "unit_conversions": {
    "mg/L->μg/mL": {"factor": "1"}
  }
}
```

单位映射同时支持 `mg/L->μg/mL`、`mg/L|μg/mL`、`mg/L,μg/mL` 三种对象键；数组形式使用 `{from, to, factor}`。只有字典声明的因子有效。`µ`（micro sign）与 `μ`（Greek mu）在单位比较时归一为同一微符号，原始值和最终映射均留痕。

## 3. 工单动作

机器可核对动作：

| `action` | 完成判据 |
|---|---|
| `encoding` | 编码/结构处理已执行，失败进入未决项 |
| `missing` | 缺失标记及字段统计已生成 |
| `outlier` | QC 标记与依据已生成 |
| `unit` | 无未声明单位/因子导致的未完成换算 |
| `format` / `parse` | 无未解析格式错误 |
| `dedupe` | 各表有声明主键；发现的重复组已按授权处理 |
| `cross_table` | 生成跨表对齐证据，冲突不被掩盖 |
| `report` | 报告与审计已生成 |
| `custom` | 始终 `needs_review`，由 Agent 另行提供证据 |

文本中自动提取的编号工单无法证明完成时保持 `needs_review`。最可靠做法是由 Agent 将实际工单翻译为上述动作，不能用文字自述代替产物。

## 4. 缺失与数值口径

1. `ND`、`not detected`、`未检测` 记为 `not_detected`，保留原值。
2. `<0.1`、低于检出/定量限记为 `below_lod`，保留 `<`。
3. 字段哨兵和通用空值记为 `missing`，清洗表写空字符串；绝不填数。
4. 数值 0 记为 `true_zero`，不与缺失合并。
5. 数值用 `Decimal` 解析，支持科学计数法、U+2212 负号、非换行空格及无歧义千分位；`1,5` 这类小数逗号歧义保留原值并标 `unparsable`。
6. `NaN`/无穷大不能进入数值比较；非法数值不转换为 0 或缺失替代值。

## 5. 编码与结构修复

- 合法且无替换字符的 UTF-8 优先；含较高 CJK 占比的合法 GB18030 其次；最后才考虑 Latin-1/CP1252。
- mojibake 仅在标记字符数减少时迭代反转，例如 `Ã‚Âµ → µ`、`æ±‚è§£ → 求解`；合法 `µg/mL`、正常英文和科学符号不被改写。
- 所有结构修复先于字段语义和单位换算，避免先读到尚未修复的单位列。
- 行尾归一和引号感知分隔符解析不改变单元格语义；行列数不一致明确报错，不静默丢弃坏行。

## 6. 去重与跨表

比较键只用于分组：`strip + casefold + 连续空白归一`。原始键值不因此改写。缺失主键的行不合并。`most_complete` 计算完整度时将缺失哨兵排除，真实 0、未检测和低于检出限均是有语义的值。

跨表仅处理具有相同声明主键的表。对共享字段的已清洗数值做一致性核对；冲突列出各方值并标记，不平均、不搬运、不插补。不同键或没有键时不强行合并。

## 7. 审计与报告的计数定义

每张表生成：

- `cleaned/<stem>.csv`：最终保留行；
- `audit/<stem>.cell_audit.csv`：每个原始单元格的 `source_row/source_column/column/raw_value/cleaned_value/retained/status/rule_ids`；
- `audit/<stem>.row_map.csv`：原始行到清洗行的映射；
- `snapshots/`：原始字节副本。

字段报告由审计重算：

- `missing_raw`：所有原始行中 `status=missing` 的格数；
- `missing_clean`：保留行中 `status=missing` 的格数；
- `missing_rate = missing_clean / rows_clean`，空表率为 0；
- `outliers`：保留行中 `status=outlier` 的格数；
- `changed_cells`：保留行中 `raw_value != cleaned_value`；
- `unchanged_cells`：保留行中二者相同；
- `converted_cells`：保留行中含 `enc-`、`fmt-` 或 `unit-` 规则的格数；
- `duplicate_groups`：主键字段记录所在表的重复组数，非主键字段为 0；
- 全列缺失单独标 `all_missing`。

`verify_report.py` 还会把审计中的每个 `raw_value` 与快照逐格对照，并把每个保留的 `cleaned_value` 与清洗表对照。因此只改报告或只改审计均不能通过。输出中的 `code/` 保存三个执行脚本，`logs/run.json` 记录 Python/依赖版本、平台、流水线版本及未使用随机数的说明；`reproduce.txt` 使用这些代码副本生成复跑与复核命令。

## 8. 输出契约

支持 `case.output_contract` 为 JSON Schema（`properties`/`required`）、字段数组或字段对象；也支持任务说明 JSON 代码块中的 `output_contract`。已知字段由实际产物填充，数组类型自动使用列表。未知字段保留原名并写 `null`，同时进入 `contract_validation.json` 和未决项。契约不存在时使用默认证据结构并标 `contract_source=default`。

## 9. 本地测试

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

- `test_core.py`：编码、精度、缺失语义、去重和未知单位；
- `test_end_to_end.py`：同一合成案例完整运行三次，比较科学产物字节一致性；
- `test_faults.py`：空表、坏行、全列缺失、未知单位、无授权重复、非法数值、GBK、未知契约字段，以及对报告/清洗表/审计的篡改检测。

沙箱若不允许系统临时目录，可先把 `CLEANING_TEST_ROOT` 设为预先创建的可写目录。测试均为合成数据，不包含正式案例结果。
