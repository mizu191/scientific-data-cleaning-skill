# 科研数据清洗与处理 Skill

面向科研表格和已发表聚合表转录的自动清洗、契约化交付与逐格核验。覆盖缺失值、异常值、真实主键重复、编码/格式与单位转换、跨表核对和字段级质量报告。

本仓库是 [Agentic Science Playground](https://play.bohrium.com) 题目「科研数据清洗与处理」（`challenge-a0e888fa`）的公开作品。

## 一次命令完成清洗与复核

```bash
python scripts/autopilot.py \
  --case /input/case.json --input-dir /input \
  --work /app/work --output /app/output
python scripts/verify_report.py --output /app/output
```

无需先手写 `rules.json`。流水线自动发现 `input_files[]` 等材料，编译 JSON/YAML/结构化 Markdown 字典，解析 `output_contract` 字段及 `value` 文件路径，并保存完整证据。只有自动规则覆盖不足时，才依据实际字典通过 `--rules` 提供显式覆盖。

## 核心能力

- **契约优先**：支持 JSON Schema、字段/产物列表、`result.json` 包装和自定义产物路径；检查字段类型、映射与文件存在性。
- **可逆清洗**：原始字节快照、Decimal 数值、可逆编码修复、显式单位/QC 量纲与精度、特殊值单位归一。
- **真实主键**：单键或复合键、Unicode/大小写/空白归一、默认只报告重复，授权删除后复核键唯一性。
- **跨表核对**：保留多表行号，数值按 Decimal 相等性比较，冲突不平均、不搬运。
- **逐格证据**：每个原始单元格具有原值、终值、状态、规则与保留状态；变更链连续可查。
- **独立验证**：重新解码快照，核对变更链、审计、清洗表、报告、契约和产物哈希。
- **显式图表**：只有提供表和 x/y 字段时才生成，数据来自清洗后保留值，不进行未声明聚合。

## 目录

- `SKILL.md`：触发条件、执行协议、判定口径、输出和异常处理；
- `scripts/autopilot.py`：零配置优先的端到端入口；
- `scripts/contract.py`：输入发现与契约规划；
- `scripts/clean.py`：规则编译与确定性清洗引擎；
- `scripts/charts.py`：可选的非推断性图表；
- `scripts/verify_report.py`：独立机械复核；
- `references/protocol.md`：输入、契约、规则和算法定义；
- `references/templates.md`：实际输出结构与证据模板；
- `config/`：可复制的 JSON/YAML 规则模板；
- `examples/minimal/`：含自定义契约路径的合成最小案例；
- `tests/`：契约、核心、端到端、故障和篡改测试；
- `SUBMISSION.md`：任务价值、使用方法和验证证据。

## 依赖

Python 3.10+。核心流水线使用标准库，不要求 pandas 或 NumPy。读取 YAML 规则需要环境已有 PyYAML，读取 XLSX 需要 openpyxl，绘图需要 matplotlib；缺失时相应功能记为未决或不可用，其余处理照常完成。所有路径均可通过命令行参数替换，不依赖作者个人文件。

## 本地验证

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

若沙箱不允许系统临时目录，可预建可写目录并设置 `CLEANING_TEST_ROOT`。测试数据均为运行时合成或明确标注的合成示例，不含正式案例或隐藏答案。

## 许可

公开示例，供学习、复用和二次开发。
