# 科研数据清洗与处理 Skill

一个可被 Agent 调用的科研数据清洗技能，聚焦**缺失值、异常值、重复记录、格式与单位转换、数据质量报告**五类处理，产出可复核、可复跑的清洗结果。

本仓库是 [Agentic Science Playground](https://play.bohrium.com) 题目「科研数据清洗与处理」（`challenge-a0e888fa`）的公开作品。

## 目录

- `SKILL.md` —— Skill 本体（含 YAML frontmatter 与完整协议，11 步工作流 + 铁律）
- `references/protocol.md` —— 详细处理协议与可复现代码模式（编码检测、mojibake 反转、数值解析、异常检测、去重、单位换算）
- `references/templates.md` —— 数据字典 / 字段级规则 / 质量报告 / `result.json` 默认契约模板
- `scripts/clean.py` —— 可复用清洗函数库 + 最小 CLI
- `scripts/verify_report.py` —— 报告 ↔ 结果表 一致性自检
- `config/rules.example.yaml` —— 外置字段级规则配置示例
- `examples/example.md` —— 最小调用示例（示意，非正式案例结果）
- `SUBMISSION.md` —— 提交说明（好任务 / 好作品 / 好效果）

## 核心原则

1. 先读数据字典、字段语义、逐指标单位/QC 规则与清洗工单，再碰数据。
2. **绝不插补缺失或无效的来源值**——只标记 + 说明。
3. **绝不从已发表的聚合表推断总体统计**。
4. 区分「未检测 / 低于检出限 / 录入缺失 / 真值 0」。
5. 每个改动留痕：`原始值 → 新值 → 规则 ID → 依据`。
6. **跨表主键对齐**：同一实体在多表出现时对齐；同指标统一单位后核对，不一致标冲突，不取均值。
7. 报告数字与结果表逐项一致（跑 `verify_report.py` 自检，含不插补/不推断自检）。

## 依赖与运行

- Python 3.9+，`pandas`、`numpy`（评测环境已提供 scientific-python 工具）。
- 脚本为纯文本，可直接 `python scripts/clean.py --help` 查看用法。
- 自检：`python scripts/verify_report.py --report quality_report.md --table cleaned.csv --keys sample_id --changes change_records.json --result result.json`

## 如何复用 / 二次开发

1. **换数据**：把 `config/rules.example.yaml` 按你的数据字典改写（字段语义、单位换算、QC 范围、真实主键、缺失哨兵）。
2. **写薄驱动层**：`import` `scripts/clean.py` 里的 `parse_table` / `try_mojibake_reverse` / `dedupe` / `align_across` / `reconcile_same_metric` / `build_report` / `verify_report`，按 13 步工作流串起来。
3. **改规则**：规则外置在 `rules.yaml`，改规则即重跑，增量更新只对新行追加变更记录。
4. **换领域**：本 Skill 面向「已发表聚合表转录 + 注入故障」的结构化表格修复，不适用于原始实验数据建模、统计推断与出版级排版。

## 许可

本作品为公开提交示例，供学习与复用。
