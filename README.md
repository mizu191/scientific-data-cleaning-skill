# 科研数据清洗与处理 Skill

面向科研表格和已发表聚合表转录的可执行清洗技能，覆盖缺失值、异常值、重复记录、编码/格式与单位转换、跨表主键核对及字段级数据质量报告。每个案例保留原始快照、逐格审计、变更记录和独立复核结果。

本仓库是 [Agentic Science Playground](https://play.bohrium.com) 题目「科研数据清洗与处理」（`challenge-a0e888fa`）的公开作品。

## 快速运行

```bash
python scripts/run_case.py \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --rules /app/work/rules.json --work /app/work --output /app/output
python scripts/verify_report.py --output /app/output
```

规则必须依据实际数据字典和工单生成；结构可参考 `config/rules.example.json`。流水线不插补缺失值、不推断总体统计、不擅自删除重复行。无法确定的来源值、单位和契约字段均明确保留为未决项。

## 目录

- `SKILL.md`：触发条件、执行步骤、判定口径、输出与异常处理；
- `scripts/run_case.py`：确定性端到端流水线；
- `scripts/clean.py`：编码、数值、去重等可复用函数；
- `scripts/verify_report.py`：原始快照—逐格审计—清洗表—报告的独立复核；
- `references/protocol.md`：规则 schema、算法口径和计数定义；
- `references/templates.md`：实际输出结构与示例字段；
- `config/`：JSON 与 YAML 规则模板；
- `examples/`：可直接运行的合成最小示例；
- `tests/`：核心、端到端重复运行及故障/篡改测试；
- `SUBMISSION.md`：任务价值、使用方法和效果证据。

## 依赖

Python 3.10+，pandas、NumPy；评测环境提供 scientific-python。核心流水线使用标准库 CSV/JSON 与 Decimal。只有读取 YAML 规则时才需要环境已有 PyYAML，JSON 规则无此依赖。

## 本地验证

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

若沙箱不允许系统临时目录，可预建可写目录并设置 `CLEANING_TEST_ROOT`。全部测试数据均在运行时合成，不含正式案例或隐藏答案。

## 许可

公开示例，供学习、复用和二次开发。
