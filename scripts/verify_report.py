#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
报告 ↔ 结果表 一致性自检（独立脚本）。

用法:
    python verify_report.py --report quality_report.json --table cleaned.csv
    python verify_report.py --report quality_report.md --table cleaned.csv \
        --keys sample_id --changes change_records.json --result result.json

只做「可机械核对」的检查：
  1. 报告缺失数/率 与 结果表逐列一致；
  2. 报告异常数 与 结果表状态标记一致（若结果表有 _status/status 列）；
  3. 报告重复组数 与 结果表主键分组一致（若提供 --keys）；
  4. 不插补自检：变更记录中是否把缺失/哨兵值填成统计量或跨表值（--changes）；
  5. 不推断总体统计自检：result.json 中是否出现 mean/std/CI/p 值等键（--result）。
退出码: 0 = 通过；非 0 = 存在不一致。
"""
from __future__ import annotations

import argparse
import json
import re
import sys

import pandas as pd


def load_report(path: str):
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    # Markdown 报告：解析字段级表格（宽松解析）
    with open(path, encoding="utf-8") as f:
        text = f.read()
    fields = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not cells[0]:
            continue
        if cells[0].startswith(("-", "字段", "field")):
            continue
        m = re.match(r"(\d+)\s*\(([\d.]+)%\)", cells[2] or "")
        if m:
            fields.append({"field": cells[0], "missing": int(m.group(1))})
    return {"fields": fields}


MISSING_TOKENS = {"", "na", "n/a", "null", "none", "nan", "-999", "-9999",
                  "-999.0", "#n/a", "n.d.", "nd"}
STRUCTURAL_PREFIXES = ("enc", "parse", "unit", "fmt", "dedupe", "key")
POPULATION_STAT_KEYS = ("mean", "std", "sd", "ci", "confidence", "p_value",
                        "pvalue", "t_test", "anova", "correlation", "regression")


def check_no_imputation(changes_path: str) -> list:
    with open(changes_path, encoding="utf-8") as f:
        changes = json.load(f)
    changes = changes if isinstance(changes, list) else changes.get("changes", [])
    violations = []
    for rec in changes:
        raw = rec.get("raw_value")
        new = rec.get("new_value")
        rule = str(rec.get("rule_id", ""))
        is_missing = raw is None or str(raw).strip().lower() in MISSING_TOKENS
        structural = rule.split("-")[0] in STRUCTURAL_PREFIXES
        if is_missing and new is not None and new != "" and not structural:
            violations.append(rec)
    return violations


def check_no_population_stats(result_path: str) -> list:
    with open(result_path, encoding="utf-8") as f:
        data = json.load(f)
    hits = [k for k in data.keys()
            if any(b in str(k).lower() for b in POPULATION_STAT_KEYS)]
    return hits


def _force_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv=None):
    _force_utf8()
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", required=True)
    ap.add_argument("--table", required=True)
    ap.add_argument("--keys", help="主键列，逗号分隔")
    ap.add_argument("--changes", help="change_records.json，用于不插补自检")
    ap.add_argument("--result", help="result.json，用于不推断总体统计自检")
    args = ap.parse_args(argv)

    report = load_report(args.report)
    df = pd.read_csv(args.table, keep_default_na=False, encoding="utf-8-sig")
    problems = []

    for f in report.get("fields", []):
        col = f.get("field")
        if col not in df.columns:
            problems.append(f"字段 '{col}' 不在结果表中")
            continue
        actual_missing = int((df[col] == "").sum() + df[col].isna().sum())
        if "missing" in f and actual_missing != int(f["missing"]):
            problems.append(
                f"字段 '{col}' 缺失数不一致: 报告={f['missing']} 实际={actual_missing}")

    for col in df.columns:
        if col.lower() in ("_status", "status", "flag", "_flag"):
            n_flagged = int(df[col].astype(str).str.strip().str.lower()
                            .isin({"outlier", "uncertain", "flag", "anomaly"}).sum())
            rep = next((x for x in report.get("fields", []) if x.get("field") == col), None)
            if rep and rep.get("outliers") is not None and n_flagged != int(rep["outliers"]):
                problems.append(f"字段 '{col}' 异常数不一致")

    if args.keys:
        keys = [k.strip() for k in args.keys.split(",")]
        # 清洗后表按主键应无重复（去重已完成）；报告里的 duplicate_groups 指清洗前移除的组数，
        # 二者语义不同，不直接比较。
        n_dup_rows = int(df.duplicated(keys, keep=False).sum())
        if n_dup_rows > 0:
            problems.append(f"清洗后仍存在重复主键 {n_dup_rows} 行")

    if args.changes:
        vio = check_no_imputation(args.changes)
        if vio:
            problems.append(f"发现疑似插补改动 {len(vio)} 条（应撤销并改为标记）")

    if args.result:
        hits = check_no_population_stats(args.result)
        if hits:
            problems.append(f"发现总体统计键 {hits}（聚合表转录不应产出这些）")

    if problems:
        print("发现不一致:")
        for p in problems:
            print("  -", p)
        return 1
    print("一致性自检通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
